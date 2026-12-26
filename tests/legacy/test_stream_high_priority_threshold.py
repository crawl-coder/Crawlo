#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""TEST-11 开关矩阵：STREAM_HIGH_PRIORITY_THRESHOLD 两种取值的行为用例

- 100（1.8 默认，= RequestPriority.HIGH）：用户优先级 >= 100（内部值 <= -100）才进高优流（QUE-05）；
- 1（旧行为对应值：内部值 < 0 即进高优流）：默认 DEPTH_PRIORITY=1 产生的内部值 -1 也进高优流，双流形同虚设。

用 fakeredis 替换 redis 客户端，走 QueueManager → RedisStreamQueue 的真实入队路径，不需要 Redis 服务。
"""

import pytest

from crawlo import Request
from crawlo.queue.config import QueueConfig
from crawlo.queue.queue_manager import QueueManager

fakeredis = pytest.importorskip("fakeredis")


@pytest.fixture(autouse=True)
def fake_redis(monkeypatch):
    server = fakeredis.FakeServer()
    monkeypatch.setattr(
        "redis.asyncio.from_url",
        lambda *a, **k: fakeredis.aioredis.FakeRedis(server=server),
    )


async def _open(**extra):
    settings = {
        "PROJECT_NAME": "test11",
        "SPIDER_NAME": "threshold",
        "STREAM_SERIALIZATION_FORMAT": "json",
        **extra,
    }
    manager = QueueManager(
        QueueConfig(
            queue_type="redis_stream",
            redis_url="redis://127.0.0.1:6379/0",
            settings=settings,
        )
    )
    await manager.initialize()
    return manager


async def _lengths(manager):
    """(高优流长度, 普通流长度)"""
    queue = manager.backend
    return (
        await queue._redis.xlen(queue.high_stream),
        await queue._redis.xlen(queue.stream),
    )


async def _put_depth_and_high(manager):
    # 内部值 -1：深度优先产生的普通请求；内部值 -100：用户标度 HIGH
    await manager.put(Request("http://a.com/depth"), priority=-1)
    await manager.put(Request("http://a.com/high"), priority=-100)


@pytest.mark.asyncio
async def test_new_value_100_only_high_priority_goes_high_stream():
    manager = await _open()  # 默认 100
    try:
        assert manager.backend.high_priority_threshold == 100
        await _put_depth_and_high(manager)
        assert await _lengths(manager) == (1, 1)
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_old_value_1_any_negative_goes_high_stream():
    manager = await _open(STREAM_HIGH_PRIORITY_THRESHOLD=1)
    try:
        assert manager.backend.high_priority_threshold == 1
        await _put_depth_and_high(manager)
        assert await _lengths(manager) == (2, 0)
    finally:
        await manager.close()
