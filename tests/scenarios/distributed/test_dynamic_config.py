# -*- coding: UTF-8 -*-
"""SCN-C 动态配置与分布式全局限速（mock 站点侧测速率）。

- ``DISTRIBUTED_RATE_LIMIT_ENABLED``：所有 worker 共享 Redis 令牌桶，集群总速率受限；
- 运行中 ``DynamicConfig.set_rate_limit`` / ``remove_rate_limit``（Pub/Sub 下发）；
- 运行中 ``DynamicConfig.set_concurrency(worker_id, n)``（仅新运行时支持）。
"""

import asyncio
import json
import time

import pytest

from tests.scenarios._scn_c.harness import (
    dist_settings,
    make_project,
    wait_all,
    wait_until,
)

pytestmark = pytest.mark.scenario

DOMAIN = "127.0.0.1"


def _rate(times, start, end):
    n = sum(1 for t in times if start <= t < end)
    return n / max(end - start, 1e-6)


def _dynamic(redis_url, project, coro_name, *args):
    async def _run():
        import redis.asyncio as aioredis

        from crawlo.cluster.config import DynamicConfig
        from crawlo.cluster.messaging import ClusterMessenger
        from crawlo.utils.redis.keys import ClusterKeys

        r = aioredis.from_url(redis_url)
        ns = ClusterKeys(project, "scn").base
        dc = DynamicConfig(r, messenger=ClusterMessenger(r, ns), namespace=ns)
        try:
            return await getattr(dc, coro_name)(*args)
        finally:
            await r.aclose()

    return asyncio.run(_run())


def _rate_limit_run(
    redis_server, site, workdir, project_name, spawn, rate, capacity, n
):
    proj = make_project(
        workdir,
        dist_settings(
            project_name,
            redis_server.url,
            CONCURRENCY=16,
            DISTRIBUTED_RATE_LIMIT_ENABLED=True,
            DISTRIBUTED_RATE_LIMIT_DEFAULT_RATE=rate,
            DISTRIBUTED_RATE_LIMIT_CAPACITY=capacity,
        ),
    )
    conf = {"base": site.base, "seed_range": ["/rl/", 0, n, ""], "follow": False}
    ws = spawn(proj, conf, n=3)
    wait_all(ws, timeout=180)
    for w in ws:
        assert w.result().get("reason") == "finished", w.describe()
    return ws, site.rl_times()


def test_distributed_rate_limit_steady_state(
    redis_server, site, workdir, project_name, spawn
):
    """3 个 worker × 并发 16，全局限速 10 req/s：启动 2 秒后的稳态集群总速率 ≤ 10×1.15，
    且请求分布在多个 worker 上（全局令牌桶，而不是单 worker 限速）。"""
    rate, capacity, n = 10, 5, 200
    ws, times = _rate_limit_run(
        redis_server, site, workdir, project_name, spawn, rate, capacity, n
    )
    assert len(times) >= n * 0.9
    steady = [t for t in times if t >= times[0] + 2.0]
    assert len(steady) >= 50
    observed = (len(steady) - 1) / max(steady[-1] - steady[0], 1e-6)
    assert observed <= rate * 1.15, observed
    per_worker = [
        int((w.result().get("stats") or {}).get("response_received_count", 0))
        for w in ws
    ]
    assert sum(1 for x in per_worker if x > 0) >= 2, per_worker


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SCN-C-07: 启用分布式全局限速时，每个等令牌的请求各自并发 EVAL，worker 囤积的数百个请求（SCN-C-02）"
        "耗尽 Redis 连接池（max_connections=50，'Too many connections'）：限流器按'Redis 不可用'降级放行，"
        "启动瞬间突发远超桶容量；同一时刻的 XADD / ACK 也失败，种子丢失、消息卡在 PEL"
    ),
)
def test_distributed_rate_limit_no_startup_burst_no_loss(
    redis_server, site, workdir, project_name, spawn
):
    """全局限速 10 req/s、桶容量 5：任意 1 秒窗口内的请求数 ≤ 速率 + 桶容量，且 150 个种子一个不少。"""
    rate, capacity, n = 10, 5, 150
    _, times = _rate_limit_run(
        redis_server, site, workdir, project_name, spawn, rate, capacity, n
    )
    worst = max(sum(1 for t in times if s <= t < s + 1.0) for s in times)
    assert worst <= rate + capacity + 2, f"1 秒窗口最多 {worst} 个请求"
    assert len(times) == n


def _unlimited_project(workdir, project_name, redis_server):
    return make_project(
        workdir,
        dist_settings(
            project_name,
            redis_server.url,
            CONCURRENCY=4,
            DISTRIBUTED_RATE_LIMIT_ENABLED=True,
            DISTRIBUTED_RATE_LIMIT_DEFAULT_RATE=0,
            DISTRIBUTED_RATE_LIMIT_CAPACITY=5,
        ),
    )


def test_persisted_rate_limit_loaded_at_start(
    redis_server, site, workdir, project_name, spawn
):
    """启动前 set_rate_limit(127.0.0.1, 15)（写入 config:rate_limits）：worker 加入集群时加载，
    集群稳态速率 ≤ 15×1.15（默认速率为 0 = 不限）。"""
    _dynamic(redis_server.url, project_name, "set_rate_limit", DOMAIN, 15.0)
    proj = _unlimited_project(workdir, project_name, redis_server)
    conf = {"base": site.base, "seed_range": ["/rl/", 0, 120, "?d=20"], "follow": False}
    ws = spawn(proj, conf, n=3)
    wait_all(ws, timeout=180)
    for w in ws:
        assert w.result().get("reason") == "finished", w.describe()
        assert "Loaded 1 persisted rate limit" in w.stderr(), w.describe()
    times = site.rl_times()
    assert len(times) >= 110
    steady = [t for t in times if t >= times[0] + 2.0]
    observed = (len(steady) - 1) / max(steady[-1] - steady[0], 1e-6)
    assert observed <= 15 * 1.15, observed


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SCN-C-02（后果）: 运行中 set_rate_limit 只对之后才进入 Limiter 的请求生效；worker 已囤积的请求"
        "（几乎整个队列）在速率为 0 时已越过令牌检查，继续不限速抓取"
    ),
)
def test_dynamic_set_rate_limit_applies_promptly(
    redis_server, site, workdir, project_name, spawn
):
    """运行中 set_rate_limit(127.0.0.1, 15)：速率从不限（约 120/s）在 3 秒内降到 ≤ 15×1.3。"""
    proj = _unlimited_project(workdir, project_name, redis_server)
    conf = {
        "base": site.base,
        "seed_range": ["/rl/", 0, 1200, "?d=100"],
        "follow": False,
    }
    ws = spawn(proj, conf, n=3)
    assert wait_until(lambda: site.total("/rl/") >= 150, timeout=60)
    t_set = time.time()
    _dynamic(redis_server.url, project_name, "set_rate_limit", DOMAIN, 15.0)
    time.sleep(8)
    for w in ws:
        w.terminate()
    times = site.rl_times()
    before = _rate(times, t_set - 1, t_set)
    limited = _rate(times, t_set + 3, t_set + 8)
    assert before > 60, before
    assert limited <= 15 * 1.3, (before, limited)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SCN-C-02（后果）: remove_rate_limit 后，已在 wait_and_acquire 中等令牌的请求仍按旧速率取令牌"
        "（速率在进入等待时取定），囤积的请求全部按旧速率放行，撤销限速在本次运行中基本不生效"
    ),
)
def test_dynamic_remove_rate_limit_applies_promptly(
    redis_server, site, workdir, project_name, spawn
):
    """限速 10 req/s 运行中 remove_rate_limit：3 秒后速率应明显回升（> 30/s）。"""
    _dynamic(redis_server.url, project_name, "set_rate_limit", DOMAIN, 10.0)
    proj = _unlimited_project(workdir, project_name, redis_server)
    conf = {"base": site.base, "seed_range": ["/rl/", 0, 600, "?d=20"], "follow": False}
    ws = spawn(proj, conf, n=3)
    assert wait_until(lambda: site.total("/rl/") >= 40, timeout=60)
    time.sleep(5)  # 越过启动突发（SCN-C-07），进入 10 req/s 稳态
    t_rm = time.time()
    _dynamic(redis_server.url, project_name, "remove_rate_limit", DOMAIN)
    time.sleep(7)
    for w in ws:
        w.terminate()
    times = site.rl_times()
    limited = _rate(times, t_rm - 2, t_rm)
    after = _rate(times, t_rm + 3, t_rm + 7)
    assert limited <= 13, limited
    assert after > 30, (limited, after)


def test_dynamic_set_concurrency(redis_server, site, workdir, project_name, spawn):
    """运行中 set_concurrency(worker_id, 16)：并发 2 → 16，每页 200ms，速率约 10/s → 约 80/s。"""
    n = 800
    proj = make_project(
        workdir,
        dist_settings(project_name, redis_server.url, CONCURRENCY=2),
    )
    conf = {"base": site.base, "seed_range": ["/rl/", 0, n, "?d=200"], "follow": False}
    ws = spawn(proj, conf, n=1)
    assert wait_until(lambda: site.total("/rl/") >= 20, timeout=60)
    c = redis_server.client()
    key = f"crawlo:{project_name}:scn:registry:workers"
    # 注意：注册表 HASH 的字段名是 "worker:<id>"（docs/concepts/redis-keys.md 写的是 worker_id），
    # set_concurrency 需要值 JSON 里的 id；用字段名调用会被静默忽略（SCN-C-06）
    worker_ids = [json.loads(v)["id"] for v in c.hvals(key)]
    assert len(worker_ids) == 1, (key, worker_ids)
    assert c.hkeys(key)[0].decode() == f"worker:{worker_ids[0]}"
    t_set = time.time()
    _dynamic(redis_server.url, project_name, "set_concurrency", worker_ids[0], 16)
    wait_all(ws, timeout=180)
    assert ws[0].result().get("reason") == "finished", ws[0].describe()
    assert "Concurrency updated: 16" in ws[0].stderr()
    times = site.rl_times()
    assert len(times) == n
    before = _rate(times, t_set - 2, t_set)
    after = _rate(times, t_set + 1, t_set + 4)
    assert before <= 12, before
    assert after >= 4 * before, (before, after)
