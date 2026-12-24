# -*- coding: UTF-8 -*-
"""SCN-C 分布式极限规模（``-m extreme``；结果写到 ``$SCN_C_TMP/reports``）。

- 5 worker × 10 万页面，"种子 + 子请求"形态（一个种子，子请求由各 worker 产出）与"纯种子"形态对比
  （rc1 已知限制：纯种子时吞吐受限于种子生成，约 800 个/秒）；
- 一页 10 万个链接：一个 worker 的回调产出 10 万个子请求写入 Redis Stream，其他 worker 消费；
- 单 worker ``CONCURRENCY=1000``（分布式模式）：Redis 连接池 / ACK 是否跟得上。

记录：吞吐、各 worker 页面数（负载均衡）、各 worker RSS 峰值 / FD 峰值、事件循环延迟 p99、
Redis 内存与每页命令数。
"""

import time

import pytest

from tests.scenarios._scn_c.harness import (
    ProcSampler,
    closed_info,
    dist_settings,
    make_project,
    wait_all,
    write_report,
)

pytestmark = [pytest.mark.scenario, pytest.mark.extreme]


def _cmdstats(client):
    return {k: int(v.get("calls", 0)) for k, v in client.info("commandstats").items()}


def _run_cluster(
    redis_server, site, workdir, project_name, spawn, name, conf, workers, **settings
):
    defaults = dict(
        DISTRIBUTED_WORKER_IDLE_TIMEOUT=10,
        CONCURRENCY=32,
        LOG_LEVEL="WARNING",
        DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE=60,
    )
    defaults.update(settings)
    proj = make_project(
        workdir, dist_settings(project_name, redis_server.url, **defaults)
    )
    conf = dict(conf, out_dir=str(workdir / "out"), log_parsed=False)
    client = redis_server.client()
    before = _cmdstats(client)
    ws = spawn(proj, conf, n=workers)
    sampler = ProcSampler(lambda: [w.pid for w in ws if w.alive()]).start()
    redis_peak = 0.0
    t0 = time.time()
    while any(w.alive() for w in ws) and time.time() - t0 < 840:
        used = int(client.info("memory").get("used_memory", 0)) / 1048576
        redis_peak = max(redis_peak, used)
        time.sleep(1)
    sampler.stop()
    wait_all(ws, timeout=60)
    after = _cmdstats(client)
    infos = closed_info(workdir / "out")
    first = min(i["first"] for i in infos if i.get("first"))
    last = max(i["last"] for i in infos if i.get("last"))
    per_worker = [
        int((w.result().get("stats") or {}).get("response_received_count", 0))
        for w in ws
    ]
    pages = sum(per_worker)
    calls = sum(after.get(k, 0) - before.get(k, 0) for k in after)
    proc = sampler.summary()
    report = {
        "workers": workers,
        "pages": pages,
        "seconds": round(last - first, 2),
        "pages_per_s": round(pages / max(last - first, 1e-6)),
        "per_worker_pages": per_worker,
        "reasons": [w.result().get("reason") for w in ws],
        "exit_codes": [w.proc.returncode for w in ws],
        "redis_cmds_per_page": round(calls / max(pages, 1), 1),
        "redis_peak_mb": round(redis_peak, 1),
        "worker_rss_peak_mb": [v["rss_peak_mb"] for v in proc.values()],
        "worker_fd_peak": [v["fd_peak"] for v in proc.values()],
        "lag_p99_ms": [i.get("lag", {}).get("p99_ms") for i in infos],
        "errors": sorted(
            {
                line.split(" - ", 2)[-1][:120]
                for w in ws
                for line in w.stderr().splitlines()
                if " - ERROR: " in line
            }
        )[:10],
    }
    write_report(name, report)
    print(name, report)
    return report


def test_5_workers_100k_tree(redis_server, site, workdir, project_name, spawn):
    """种子 + 子请求：1 个种子、扇出 10 的 10 万页树"""
    n, f = 100_000, 10
    conf = {"base": site.base, "seeds": [f"/t/0?n={n}&f={f}"], "follow": True}
    report = _run_cluster(
        redis_server, site, workdir, project_name, spawn, "dist_5w_100k_tree", conf, 5
    )
    counts = site.counts()
    pages = {k: v for k, v in counts.items() if k.startswith("/t/")}
    report["distinct_fetched"] = len(pages)
    report["dup_fetches"] = sum(v - 1 for v in pages.values())
    write_report("dist_5w_100k_tree", report)
    assert report["exit_codes"] == [0] * 5
    assert set(report["reasons"]) == {"finished"}
    assert len(pages) == n
    assert report["dup_fetches"] == 0
    assert max(report["worker_rss_peak_mb"]) < 1500


def test_5_workers_100k_pure_seeds(redis_server, site, workdir, project_name, spawn):
    """纯种子：10 万个种子（rc1 已知瓶颈：种子生成约 800 个/秒）"""
    n = 100_000
    conf = {"base": site.base, "seed_range": ["/s/", 0, n, ""], "follow": False}
    report = _run_cluster(
        redis_server, site, workdir, project_name, spawn, "dist_5w_100k_seeds", conf, 5
    )
    counts = site.counts()
    pages = {k: v for k, v in counts.items() if k.startswith("/s/")}
    report["distinct_fetched"] = len(pages)
    report["dup_fetches"] = sum(v - 1 for v in pages.values())
    write_report("dist_5w_100k_seeds", report)
    assert report["exit_codes"] == [0] * 5
    assert len(pages) == n
    assert report["dup_fetches"] == 0


def test_distributed_100k_links_one_page(
    redis_server, site, workdir, project_name, spawn
):
    """一页 10 万个链接：解析该页的 worker 在一个回调里产出 10 万个子请求（逐个去重 + XADD），
    其余 worker 消费；全部抓到、不重复，解析该页的 worker 不被误判死亡"""
    n = 100_000
    conf = {"base": site.base, "seeds": [f"/links?n={n}&p=/s/"], "follow": True}
    report = _run_cluster(
        redis_server,
        site,
        workdir,
        project_name,
        spawn,
        "dist_3w_100k_links",
        conf,
        3,
        CLUSTER_WORKER_TIMEOUT=30,
    )
    counts = site.counts()
    leafs = {k: v for k, v in counts.items() if k.startswith("/s/")}
    report["distinct_fetched"] = len(leafs)
    report["dup_fetches"] = sum(v - 1 for v in leafs.values())
    write_report("dist_3w_100k_links", report)
    assert report["exit_codes"] == [0] * 3
    assert len(leafs) == n
    assert report["dup_fetches"] == 0


@pytest.mark.xfail(
    strict=True,
    reason="SCN-C-07: Redis 连接池（50，非阻塞）耗尽，ACK / XADD 失败，约 90% 页面丢失",
)
def test_distributed_single_worker_concurrency_1000(
    redis_server, site, workdir, project_name, spawn
):
    """分布式单 worker CONCURRENCY=1000（连接池 1000，单主机不限）、每页 200ms 的 2 万页树：
    不崩溃、不漏，ACK / XADD 不因 Redis 连接池耗尽而失败"""
    n, f = 20_000, 20
    conf = {"base": site.base, "seeds": [f"/t/0?n={n}&f={f}&d=200"], "follow": True}
    report = _run_cluster(
        redis_server,
        site,
        workdir,
        project_name,
        spawn,
        "dist_1w_c1000",
        conf,
        1,
        CONCURRENCY=1000,
        CONNECTION_POOL_LIMIT=1000,
        CONNECTION_POOL_LIMIT_PER_HOST=0,
    )
    counts = site.counts()
    pages = {k: v for k, v in counts.items() if k.startswith("/t/")}
    report["distinct_fetched"] = len(pages)
    write_report("dist_1w_c1000", report)
    assert report["exit_codes"] == [0]
    assert len(pages) == n, report["errors"]
    assert not any("Too many connections" in e for e in report["errors"]), report[
        "errors"
    ]
