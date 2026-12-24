# -*- coding: UTF-8 -*-
"""SCN-C worker 崩溃：kill -9 后在途消息被存活 worker 回收（failover / XCLAIM）、最终不漏；
仍在心跳的慢 worker 的 pending 消息不被抢（读 ``crawlo/core/cluster_node.py``：
主动 stale 扫描经 ``live_consumer_checker`` 跳过存活 consumer，failover 只回收心跳超时 worker 的 PEL）。"""

import pytest

from tests.scenarios._scn_c.harness import (
    dist_settings,
    make_project,
    parsed_urls,
    per_worker_parsed,
    tree_paths,
    wait_all,
    wait_until,
)

pytestmark = pytest.mark.scenario


def _stat_sum(workers, key):
    return sum(int((w.result().get("stats") or {}).get(key, 0) or 0) for w in workers)


def _busiest(ws, out):
    """已解析页面最多的 worker（种子 worker 几乎抢不到请求，杀它测不到在途回收）"""
    parsed = per_worker_parsed(out)
    return max(ws, key=lambda w: parsed.get(w.pid, 0))


def test_kill9_worker_inflight_recovered(
    redis_server, site, workdir, project_name, spawn
):
    """4 个 worker 抓 800 页（每页 200ms）；抓到约 25% 时 kill -9 其中一个（非种子 worker 也无妨：
    种子只有一个），其 PEL 中的消息在心跳超时（8s）后被 leader failover 回收，最终全部页面被解析。"""
    n, f = 800, 6
    proj = make_project(
        workdir,
        dist_settings(
            project_name,
            redis_server.url,
            DISTRIBUTED_WORKER_IDLE_TIMEOUT=30,
            CONCURRENCY=8,
        ),
    )
    out = workdir / "out"
    conf = {
        "base": site.base,
        "seeds": [f"/t/0?n={n}&f={f}&d=200"],
        "follow": True,
        "out_dir": str(out),
    }
    ws = spawn(proj, conf, n=4)
    assert wait_until(lambda: site.total("/t/") >= n // 4, timeout=90)
    victim = _busiest(ws, out)
    victim.kill9()
    killed_parsed = per_worker_parsed(out).get(victim.pid, 0)
    survivors = [w for w in ws if w is not victim]
    wait_all(survivors, timeout=240)

    for w in survivors:
        res = w.result()
        assert w.proc.returncode == 0, w.describe()
        assert res.get("reason") == "finished", w.describe()

    expected = {site.base + p for p in tree_paths(n, f, "&d=200")}
    parsed = parsed_urls(out)
    missing = expected - set(parsed)
    assert not missing, f"漏抓 {len(missing)} 页，例如 {sorted(missing)[:5]}"
    # 至少一次：重复只允许来自被杀 worker 的在途消息（并发 8 + 预取），远小于总量
    dup = sum(v - 1 for v in parsed.values() if v > 1)
    assert dup <= 40, dup
    assert killed_parsed > 0
    recovered = _stat_sum(survivors, "cluster/worker/heartbeat_lost") + _stat_sum(
        survivors, "queue/xclaim/recovered_total"
    )
    assert recovered >= 1, [w.result().get("stats") for w in survivors]
    # 回收后再无 pending
    r = redis_server.client()
    for key in r.scan_iter(match=f"crawlo:{project_name}*stream*"):
        if r.type(key) == b"stream":
            for g in r.xinfo_groups(key):
                assert g["pending"] == 0, (key, g)


def test_slow_live_worker_not_robbed(redis_server, site, workdir, project_name, spawn):
    """慢 worker 每页解析 sleep 15s（> DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE=5s，但心跳正常）：
    空闲的快 worker 主动 XCLAIM 扫描不得抢走它的 pending 消息——每个 URL 只被请求一次。"""
    proj = make_project(
        workdir,
        dist_settings(
            project_name,
            redis_server.url,
            DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE=5,
            DISTRIBUTED_IDLE_XCLAIM_SCAN_INTERVAL=1,
            DISTRIBUTED_WORKER_IDLE_TIMEOUT=40,
        ),
    )
    out = workdir / "out"
    base_conf = {
        "base": site.base,
        "seed_range": ["/s/", 0, 80, ""],
        "follow": False,
        "out_dir": str(out),
    }
    slow_conf = dict(base_conf, parse_sleep=15)
    # 慢 worker 先启动，拿到种子角色并先读到一批消息
    slow = spawn(proj, slow_conf, n=1, prefix="slow", sets={"CONCURRENCY": 2})[0]
    assert wait_until(lambda: per_worker_parsed(out).get(slow.pid, 0) >= 1, timeout=30)
    fast = spawn(proj, base_conf, n=2, prefix="fast")
    wait_all([slow, *fast], timeout=200)
    for w in [slow, *fast]:
        assert w.proc.returncode == 0, w.describe()
        assert w.result().get("reason") == "finished", w.describe()

    counts = site.counts()
    leafs = {k: v for k, v in counts.items() if k.startswith("/s/")}
    assert len(leafs) == 80
    robbed = {k: v for k, v in leafs.items() if v > 1}
    assert not robbed, f"慢 worker 的消息被抢: {robbed}"
    assert per_worker_parsed(out).get(slow.pid, 0) >= 1
    assert _stat_sum(fast, "queue/xclaim/scan_runs") >= 1, (
        "快 worker 没有执行过 stale 扫描"
    )


def test_kill9_leaf_seeds_no_miss_no_misjudge(
    redis_server, site, workdir, project_name, spawn
):
    """纯种子形态（400 个叶子页，每页 300ms）：kill -9 一个正在抓取的 worker，其 PEL（含预读未派发的
    消息）在心跳超时后由空闲 worker 的 stale 扫描回收；重复只来自被杀时的在途请求；
    存活 worker 不被误判死亡（heartbeat_lost 至多计被杀的那 1 个）。

    观察：FailoverManager 的 suspect 确认时间写死为 30 秒（``ClusterNode.start`` 中
    ``suspect_timeout=30``），本场景下存活 worker 在确认前就已靠 stale 扫描回收并结束，
    所以 heartbeat_lost 通常为 0。"""
    proj = make_project(
        workdir,
        dist_settings(
            project_name, redis_server.url, DISTRIBUTED_WORKER_IDLE_TIMEOUT=40
        ),
    )
    out = workdir / "out"
    conf = {
        "base": site.base,
        "seed_range": ["/s/", 0, 400, "?d=300"],
        "follow": False,
        "out_dir": str(out),
    }
    concurrency = 4
    ws = spawn(proj, conf, n=3, sets={"CONCURRENCY": concurrency})
    assert wait_until(lambda: site.total("/s/") >= 60, timeout=60)
    victim = _busiest(ws, out)
    victim.kill9()
    survivors = [w for w in ws if w is not victim]
    wait_all(survivors, timeout=200)
    for w in survivors:
        assert w.proc.returncode == 0, w.describe()
        assert w.result().get("reason") == "finished", w.describe()
    counts = site.counts()
    leafs = {k: v for k, v in counts.items() if k.startswith("/s/")}
    assert len(leafs) == 400
    dup = sum(v - 1 for v in leafs.values())
    assert dup <= concurrency + 2, {k: v for k, v in leafs.items() if v > 1}
    assert _stat_sum(survivors, "queue/xclaim/recovered_total") >= 1
    assert _stat_sum(survivors, "cluster/worker/heartbeat_lost") <= 1
