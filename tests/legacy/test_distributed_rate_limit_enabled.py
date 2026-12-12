"""
DISTRIBUTED_RATE_LIMIT_ENABLED（CLU-07）：
- False（默认）：集群节点不创建限流器，Limiter 没有令牌来源，请求不经 Redis 取令牌；
- True：DistributedRateLimiter 作为 Limiter 的 TokenSource，所有 worker 共享域名配额
  （1.7 中该开关完全无效，[08 B19]）。
"""

import time
import uuid

import pytest
import redis.asyncio as aioredis

from crawlo.cluster.rate_limiter import DistributedRateLimiter, DistributedTokenSource
from tests.queue.test_backend_consistency import REDIS_UP, REDIS_URL


async def test_disabled_never_touches_redis():
    class Exploding:
        async def eval(self, *a, **k):
            raise AssertionError("不应访问 Redis")

    limiter = DistributedRateLimiter(Exploding(), "ns", enabled=False, default_rate=5)
    assert limiter.rate_for("a.com") == 0
    await DistributedTokenSource(limiter).acquire("a.com")  # 立即返回


@pytest.mark.skipif(not REDIS_UP, reason="Redis (127.0.0.1:6379) 不可达")
async def test_enabled_limits_rate_via_redis_token_bucket():
    client = aioredis.from_url(REDIS_URL)
    ns = f"crawlo:drle_{uuid.uuid4().hex[:8]}"
    try:
        limiter = DistributedRateLimiter(
            client, ns, enabled=True, default_rate=10, default_capacity=1
        )
        source = DistributedTokenSource(limiter)
        started = time.monotonic()
        for _ in range(6):
            await source.acquire("a.com")
        assert (
            time.monotonic() - started >= 0.5 * 0.9
        )  # 首个令牌立即可用，其余 5 个各 0.1 秒
        assert await client.ttl(f"{ns}:rate:a.com") > 0  # 单 HASH + TTL
    finally:
        await client.delete(f"{ns}:rate:a.com")
        await client.aclose()
