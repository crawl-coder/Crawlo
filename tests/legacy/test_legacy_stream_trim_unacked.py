#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""TEST-11 开关矩阵：LEGACY_STREAM_TRIM_UNACKED 两种取值的行为用例

- False（1.8 默认）：Redis Stream 主队列不按 STREAM_MAX_LENGTH 裁剪，未消费的任务一个不少（QUE-06）；
- True（旧行为）：XADD MAXLEN ~ 近似裁剪，生产快于消费时未投递的任务被丢弃。

用 fakeredis 替换 redis 客户端，走 QueueManager → RedisStreamQueue 的真实入队路径，不需要 Redis 服务。
"""

import pytest

from crawlo import Request
from crawlo.queue.config import QueueConfig
from crawlo.queue.queue_manager import QueueManager

fakeredis = pytest.importorskip("fakeredis")

N = 300
MAX_LENGTH = 10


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
        "SPIDER_NAME": "trim",
        "STREAM_SERIALIZATION_FORMAT": "json",
        "STREAM_MAX_LENGTH": MAX_LENGTH,
        "REDIS_SCHEDULER_MAX_QUEUE_SIZE": 100000,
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


@pytest.mark.asyncio
async def test_new_value_false_keeps_all_unacked():
    manager = await _open(LEGACY_STREAM_TRIM_UNACKED=False)
    try:
        assert manager.backend.trim_unacked is False
        for i in range(N):
            assert await manager.put(Request(f"http://a.com/{i}"), priority=0)
        assert await manager.size() == N
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_old_value_true_trims_unacked():
    manager = await _open(LEGACY_STREAM_TRIM_UNACKED=True)
    try:
        assert manager.backend.trim_unacked is True
        for i in range(N):
            await manager.put(Request(f"http://a.com/{i}"), priority=0)
        assert await manager.size() < N  # 旧行为：未消费的任务被近似裁剪
    finally:
        await manager.close()
