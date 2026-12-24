# -*- coding: UTF-8 -*-
"""SCN-C-02 / SCN-C-07 修复的单元用例（不需要 Redis 服务）：

- 分布式全局限速：Redis 出错时不放行（退避重试），等待中的请求按最新速率取令牌，
  同一 worker 同一域名的取令牌串行；
- Redis Stream 队列：直连客户端使用阻塞连接池；XADD / ACK 出错时重试，ACK 最终失败抛出；
- 新运行时分布式出队余量（在途 + 已出队未占槽 + 等待派发 ≤ 就绪窗口）。
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from crawlo.cluster.rate_limiter import DistributedRateLimiter, DistributedTokenSource
from crawlo.core.runtime.dispatch import RuntimeDispatcher
from crawlo.queue.backends import redis_stream
from crawlo.queue.exceptions import QueueBackendUnavailable


class _FlakyRedis:
    """前 ``fail`` 次 eval 抛 ConnectionError，之后放行；记录最大并发 eval 数"""

    def __init__(self, fail=0, allowed=1):
        self.fail = fail
        self.allowed = allowed
        self.calls = 0
        self.active = 0
        self.max_active = 0

    async def eval(self, *args):
        self.calls += 1
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(0.001)
            if self.calls <= self.fail:
                raise ConnectionError("Too many connections")
            return [self.allowed, 0, 50]
        finally:
            self.active -= 1


async def test_rate_limiter_does_not_grant_on_redis_error():
    limiter = DistributedRateLimiter(_FlakyRedis(fail=10**6), "ns", default_rate=10)
    assert await limiter.acquire("a.com") is False
    assert await limiter.wait_and_acquire("a.com", timeout=0.25) is False


async def test_rate_limiter_retries_after_redis_error():
    redis = _FlakyRedis(fail=2)
    limiter = DistributedRateLimiter(redis, "ns", default_rate=10)
    assert await limiter.wait_and_acquire("a.com", timeout=5) is True
    assert redis.calls == 3


async def test_waiting_request_sees_rate_removal():
    redis = _FlakyRedis(allowed=0)  # 令牌一直不够
    limiter = DistributedRateLimiter(redis, "ns", default_rate=0)
    await limiter.set_rate("a.com", 10)
    task = asyncio.ensure_future(limiter.wait_and_acquire("a.com", timeout=30))
    await asyncio.sleep(0.12)
    assert not task.done()
    await limiter.remove_rate("a.com")
    assert await asyncio.wait_for(task, timeout=1.0) is True


async def test_token_source_serializes_per_domain():
    redis = _FlakyRedis()
    source = DistributedTokenSource(
        DistributedRateLimiter(redis, "ns", default_rate=1000)
    )
    await asyncio.gather(*(source.acquire("a.com") for _ in range(50)))
    assert redis.calls == 50
    assert redis.max_active == 1


async def test_stream_client_uses_blocking_pool():
    import redis.asyncio as aioredis

    queue = redis_stream.RedisStreamQueue(redis_url="redis://127.0.0.1:1/0")
    queue._redis = aioredis.from_url(
        queue.redis_url, max_connections=7, socket_timeout=3
    )
    queue._use_blocking_pool(aioredis)
    pool = queue._redis.connection_pool
    assert isinstance(pool, aioredis.BlockingConnectionPool)
    assert pool.max_connections == 7
    assert pool.timeout == redis_stream._POOL_TIMEOUT
    assert pool.connection_kwargs["socket_timeout"] == 3
    await queue._redis.aclose()


def _stream_queue(monkeypatch):
    monkeypatch.setattr(redis_stream, "_WRITE_RETRY_DELAYS", (0, 0))
    queue = redis_stream.RedisStreamQueue(redis_url="redis://127.0.0.1:1/0")
    queue._connected = True
    queue._redis = MagicMock()
    return queue


async def test_xadd_retries_then_succeeds(monkeypatch):
    from crawlo import Request

    queue = _stream_queue(monkeypatch)
    queue._redis.xadd = AsyncMock(side_effect=[ConnectionError("x"), b"1-0"])
    assert await queue.put(Request("http://a.com/")) is True
    assert queue._redis.xadd.await_count == 2


async def test_xadd_final_failure_returns_false(monkeypatch):
    from crawlo import Request

    queue = _stream_queue(monkeypatch)
    queue._redis.xadd = AsyncMock(side_effect=ConnectionError("x"))
    assert await queue.put(Request("http://a.com/")) is False
    assert queue._redis.xadd.await_count == 3


async def test_ack_retries_and_raises_on_final_failure(monkeypatch):
    queue = _stream_queue(monkeypatch)
    queue._eval = AsyncMock(side_effect=[ConnectionError("x"), "1"])
    assert await queue.ack("1-0") is True
    queue._eval = AsyncMock(side_effect=ConnectionError("x"))
    with pytest.raises(QueueBackendUnavailable):
        await queue.ack("1-0")
    assert queue._eval.await_count == 3


def test_distributed_room_counts_inflight_unslotted_and_pending():
    engine = SimpleNamespace(
        limiter=SimpleNamespace(in_use=4),
        _unslotted=3,
        _crawl_pending=1,
        _ready_window=8,
        _max_waiting=1000,
    )
    dispatcher = RuntimeDispatcher.__new__(RuntimeDispatcher)
    dispatcher.engine = engine
    assert dispatcher._distributed_room() == 0
    engine.limiter.in_use = 2
    assert dispatcher._distributed_room() == 2
