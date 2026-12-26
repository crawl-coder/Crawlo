# -*- coding: UTF-8 -*-
"""SCN-C 分布式协作：多 worker 不重不漏、协调退出、跨 worker 去重、``--fresh`` 不清去重。"""

import time

import pytest

from tests.scenarios._scn_c.harness import (
    dist_settings,
    make_project,
    parsed_urls,
    per_worker_parsed,
    tree_paths,
    wait_all,
)

pytestmark = pytest.mark.scenario


def _assert_finished(workers):
    for w in workers:
        res = w.result()
        assert w.proc.returncode == 0, w.describe()
        assert res.get("reason") == "finished", w.describe()
        assert res.get("success") is True, w.describe()


def test_four_workers_no_dup_no_miss_coordinated_exit(
    redis_server, site, workdir, project_name, spawn
):
    """4 个 worker 抓一棵 2000 页的树（子请求由各 worker 产出）：每页恰好请求一次、全部解析，
    全部 worker 以 finished 正常结束，且由 leader 协调退出（早于空闲超时）。"""
    n, f = 2000, 8
    idle_timeout = 60
    proj = make_project(
        workdir,
        dist_settings(
            project_name, redis_server.url, DISTRIBUTED_WORKER_IDLE_TIMEOUT=idle_timeout
        ),
    )
    conf = {
        "base": site.base,
        "seeds": [f"/t/0?n={n}&f={f}&d=5"],
        "follow": True,
        "out_dir": str(workdir / "out"),
    }
    t0 = time.time()
    ws = spawn(proj, conf, n=4)
    wait_all(ws, timeout=180)
    elapsed = time.time() - t0
    _assert_finished(ws)

    expected = set(tree_paths(n, f, "&d=5"))
    counts = site.counts()
    fetched = {k: v for k, v in counts.items() if k.startswith("/t/")}
    assert set(fetched) == expected
    dups = {k: v for k, v in fetched.items() if v != 1}
    assert not dups, f"重复请求: {list(dups.items())[:10]}"

    parsed = parsed_urls(workdir / "out")
    assert len(parsed) == n and max(parsed.values()) == 1
    per_worker = per_worker_parsed(workdir / "out")
    assert len(per_worker) == 4 and min(per_worker.values()) > 0, per_worker
    # 协调退出：最后一页抓完后，由 leader 广播 finished，不必等满空闲超时
    assert elapsed < idle_timeout + 30, elapsed


def test_cross_worker_dedup_same_url_fetched_once(
    redis_server, site, workdir, project_name, spawn
):
    """20 个列表页（分散在 3 个 worker 上解析）都链接到同一组 300 个 URL：每个 URL 只抓一次。"""
    proj = make_project(workdir, dist_settings(project_name, redis_server.url))
    seeds = [f"/links?n=300&p=/s/&v={i}" for i in range(20)]
    conf = {
        "base": site.base,
        "seeds": seeds,
        "follow": True,
        "out_dir": str(workdir / "out"),
    }
    ws = spawn(proj, conf, n=3)
    wait_all(ws, timeout=120)
    _assert_finished(ws)
    counts = site.counts()
    leafs = {k: v for k, v in counts.items() if k.startswith("/s/")}
    assert len(leafs) == 300
    assert max(leafs.values()) == 1, [k for k, v in leafs.items() if v > 1][:10]
    # 列表页由多个 worker 解析（否则去重没有跨 worker）
    out = workdir / "out"
    owners = set()
    for path in out.glob("parsed.*.txt"):
        if any("/links?" in line for line in path.read_text().splitlines()):
            owners.add(path.name)
    assert len(owners) >= 2, owners


def test_fresh_does_not_clear_redis_dedup(
    redis_server, site, workdir, project_name, spawn
):
    """``--fresh`` 只删检查点、不清 Redis 去重指纹（cli-reference 写明的行为）：
    同一 PROJECT_NAME 第二次运行时已抓过的页面（含种子）全部被过滤。"""
    n, f = 200, 5
    proj = make_project(workdir, dist_settings(project_name, redis_server.url))
    conf = {
        "base": site.base,
        "seeds": [f"/t/0?n={n}&f={f}"],
        "follow": True,
        "out_dir": str(workdir / "out"),
    }
    first = spawn(proj, conf, n=2)
    wait_all(first, timeout=120)
    _assert_finished(first)
    before = sum(site.counts().values())
    assert before == n

    second = spawn(proj, conf, n=1, extra_args=["--fresh"])
    wait_all(second, timeout=120)
    _assert_finished(second)
    time.sleep(1.5)  # mock 站点计数约 1 秒落盘一次
    after = sum(site.counts().values())
    assert after == before, f"--fresh 之后又抓了 {after - before} 页"
    stats = second[0].result().get("stats") or {}
    assert stats.get("response_received_count", 0) == 0


def test_concurrency_128_no_redis_pool_exhaustion(
    redis_server, site, workdir, project_name, spawn
):
    """单 worker CONCURRENCY=128、每页 200ms 的 3000 页树：不应出现连接池耗尽，页面不漏。"""
    n, f = 3000, 20
    proj = make_project(
        workdir,
        dist_settings(
            project_name,
            redis_server.url,
            CONCURRENCY=128,
            CONNECTION_POOL_LIMIT=128,
            CONNECTION_POOL_LIMIT_PER_HOST=0,
        ),
    )
    conf = {"base": site.base, "seeds": [f"/t/0?n={n}&f={f}&d=200"], "follow": True}
    ws = spawn(proj, conf, n=1)
    wait_all(ws, timeout=180)
    assert ws[0].result().get("reason") == "finished", ws[0].describe()
    assert "Too many connections" not in ws[0].stderr()
    pages = [k for k in site.counts() if k.startswith("/t/")]
    assert len(pages) == n
    stats = ws[0].result().get("stats") or {}
    assert not stats.get("queue/put_failed"), stats
    assert not stats.get("scheduler/ack_failure_count"), stats


def _consumer_pending(client, project):
    """各 consumer 当前的 PEL 条数（全部 Stream 合计）"""
    pending: dict = {}
    for key in client.scan_iter(match=f"crawlo:{project}*", count=1000):
        try:
            if client.type(key) != b"stream":
                continue
            for group in client.xinfo_groups(key):
                for consumer in client.xinfo_consumers(key, group["name"]):
                    name = consumer["name"]
                    name = name.decode() if isinstance(name, bytes) else name
                    pending[name] = pending.get(name, 0) + int(consumer["pending"])
        except Exception:  # nosec B112 - 采样期间流 / 消费组可能被删除
            continue
    return pending


def test_runtime_worker_pel_bounded_by_ready_window(
    redis_server, site, workdir, project_name, spawn
):
    """SCN-C-02：新运行时每个 worker 的 PEL 峰值不超过就绪窗口 2×CONCURRENCY（+ 少量余量），
    消息不被少数 worker 囤积——3 个 worker（含种子 worker）都分到活，600 页不重不漏。"""
    n, concurrency = 600, 4
    proj = make_project(
        workdir,
        dist_settings(project_name, redis_server.url, CONCURRENCY=concurrency),
    )
    conf = {"base": site.base, "seed_range": ["/s/", 0, n, "?d=200"], "follow": False}
    ws = spawn(proj, conf, n=3)
    client = redis_server.client()
    peak: dict = {}
    deadline = time.time() + 180
    while any(w.alive() for w in ws) and time.time() < deadline:
        for name, count in _consumer_pending(client, project_name).items():
            peak[name] = max(peak.get(name, 0), count)
        time.sleep(0.1)
    wait_all(ws, timeout=60)
    _assert_finished(ws)
    assert peak and max(peak.values()) <= 2 * concurrency + 2, peak
    per_worker = [
        int((w.result().get("stats") or {}).get("response_received_count", 0))
        for w in ws
    ]
    assert min(per_worker) > 0, per_worker
    leafs = {k: v for k, v in site.counts().items() if k.startswith("/s/")}
    assert len(leafs) == n and max(leafs.values()) == 1


def test_legacy_worker_pel_bounded_by_ready_window(
    redis_server, site, workdir, project_name, spawn
):
    """STAB-08：现有引擎（LEGACY_ENGINE=True）分布式出队同样按"在途 + 已出队未派发 ≤ 2×CONCURRENCY"
    限额，每个 worker 的 PEL 峰值不超过 2×CONCURRENCY（+ 少量余量）；3 个 worker × 并发 8 都分到活，
    600 页不重不漏（此前约 140 条囤在各 worker 的 PEL 中）。"""
    n, concurrency = 600, 8
    proj = make_project(
        workdir,
        dist_settings(
            project_name,
            redis_server.url,
            CONCURRENCY=concurrency,
            LEGACY_ENGINE=True,
        ),
    )
    conf = {"base": site.base, "seed_range": ["/s/", 0, n, "?d=200"], "follow": False}
    ws = spawn(proj, conf, n=3)
    client = redis_server.client()
    peak: dict = {}
    deadline = time.time() + 180
    while any(w.alive() for w in ws) and time.time() < deadline:
        for name, count in _consumer_pending(client, project_name).items():
            peak[name] = max(peak.get(name, 0), count)
        time.sleep(0.1)
    wait_all(ws, timeout=60)
    _assert_finished(ws)
    assert peak and max(peak.values()) <= 2 * concurrency + 2, peak
    per_worker = [
        int((w.result().get("stats") or {}).get("response_received_count", 0))
        for w in ws
    ]
    assert min(per_worker) > 0, per_worker
    leafs = {k: v for k, v in site.counts().items() if k.startswith("/s/")}
    assert len(leafs) == n and max(leafs.values()) == 1
