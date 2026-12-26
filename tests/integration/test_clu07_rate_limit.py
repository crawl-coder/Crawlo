"""
CLU-07：分布式全局限速首次生效（修 [08 B19]：DISTRIBUTED_RATE_LIMIT_ENABLED=True 此前完全无效）。
- DistributedRateLimiter 作为新运行时 Limiter 的 TokenSource：请求占槽之前先取 Redis 令牌；
- 令牌桶用 Redis TIME（不依赖各 worker 本机时钟）、单 HASH + TTL；
- 两个进程共享同一域名配额，合计速率误差 < 10%。
"""

import asyncio
import subprocess
import sys
import textwrap
import time
import uuid

import pytest
import redis.asyncio as aioredis

from tests.integration.test_exit_baseline_cluster import (
    REDIS_URL,
    _redis_available,
    _settings,
    _start,
    site,  # noqa: F401  （模块级 fixture）
)

pytestmark = pytest.mark.skipif(not _redis_available(), reason="需要 Redis")

_WORKER = textwrap.dedent(
    """
    import asyncio, sys, time
    import redis.asyncio as aioredis
    from crawlo.cluster.rate_limiter import DistributedRateLimiter, DistributedTokenSource

    async def main(ns, seconds, start_at):
        r = aioredis.from_url(sys.argv[4])
        source = DistributedTokenSource(
            DistributedRateLimiter(r, ns, enabled=True, default_rate=10, default_capacity=1)
        )
        while time.time() < start_at:
            await asyncio.sleep(0.005)
        n = 0
        while time.time() < start_at + seconds:
            await source.acquire("rate.example")
            n += 1
        print(n)
        await r.aclose()

    asyncio.run(main(sys.argv[1], float(sys.argv[2]), float(sys.argv[3])))
    """
)


def test_two_processes_share_one_quota():
    ns = f"crawlo:clu07_{uuid.uuid4().hex[:8]}"
    seconds = 4.0
    start_at = time.time() + 1.5  # 两个进程同时开始
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", _WORKER, ns, str(seconds), str(start_at), REDIS_URL],
            stdout=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    counts = [int(p.communicate(timeout=30)[0].strip()) for p in procs]
    total = sum(counts)
    expected = 10 * seconds  # 10 req/s 共享配额（不计初始的 1 个令牌）
    assert abs(total - expected) / expected < 0.10, counts
    assert all(c > 0 for c in counts)  # 两个进程都拿到了令牌


def _timed_spider(base, pages):
    from crawlo import Request, Spider

    class RateProbeSpider(Spider):
        name = f"rate_probe_{uuid.uuid4().hex[:6]}"
        times: list = []

        def start_requests(self):
            for i in range(pages):
                yield Request(f"{base}/rate/{i}")

        def parse(self, response):
            type(self).times.append(time.monotonic())

    RateProbeSpider.times = []
    return RateProbeSpider


async def _parse_span(site, pages, persisted_rate=None, **extra):
    """首末两次解析的时间跨度（不含启动与空闲退出等待）

    ``persisted_rate=(rate, capacity)``：启动前经 ``DynamicConfig.set_rate_limit`` 写入
    ``config:rate_limits``（模拟 worker 加入前已下发的域名级速率）
    """
    project = f"clu07_{uuid.uuid4().hex[:8]}"
    client = aioredis.from_url(REDIS_URL)
    try:
        spider_cls = _timed_spider(site, pages)
        if persisted_rate is not None:
            from crawlo.cluster.config import DynamicConfig

            rate, capacity = persisted_rate
            await DynamicConfig(
                client, None, f"crawlo:{project}:{spider_cls.name}", enabled=False
            ).set_rate_limit("127.0.0.1", rate, capacity=capacity)
        await asyncio.wait_for(
            # 分布式限速只接入新运行时（旧引擎测试轮里也显式使用新运行时）
            _start(
                spider_cls,
                _settings(project, CONCURRENCY=8, LEGACY_ENGINE=False, **extra),
            ),
            60,
        )
        times = sorted(spider_cls.times)
        assert len(times) == pages
        return times[-1] - times[0]
    finally:
        async for key in client.scan_iter(f"crawlo:{project}:*"):
            await client.delete(key)
        await client.aclose()


async def test_distributed_crawl_is_rate_limited(site):
    # 关闭：并发 8、无延迟，12 页的解析时间跨度很短
    fast = await _parse_span(site, 12)
    # 开启：全局 4 req/s（容量 1）→ 12 个请求至少间隔 11 / 4 = 2.75 秒
    slow = await _parse_span(
        site,
        12,
        DISTRIBUTED_RATE_LIMIT_ENABLED=True,
        DISTRIBUTED_RATE_LIMIT_DEFAULT_RATE=4,
        DISTRIBUTED_RATE_LIMIT_CAPACITY=1,
    )
    assert slow >= 2.75 * 0.9, (fast, slow)
    assert fast < slow / 2, (fast, slow)


async def test_persisted_domain_rate_applies_to_late_joining_worker(site):
    """set_rate_limit 写入 config:rate_limits 的域名级速率：之后启动的 worker 加载并生效
    （此前只在收到 Pub/Sub 时在线的 worker 上生效）。默认速率为 0（不限）"""
    slow = await _parse_span(
        site,
        12,
        persisted_rate=(4, 1),
        DISTRIBUTED_RATE_LIMIT_ENABLED=True,
        DISTRIBUTED_RATE_LIMIT_DEFAULT_RATE=0,
    )
    assert slow >= 2.75 * 0.9, slow
