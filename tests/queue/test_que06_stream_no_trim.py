"""
QUE-06：Redis Stream 主队列默认不按 STREAM_MAX_LENGTH 裁剪（裁剪的只会是未投递 / 未确认的任务，
[03 B20]）；LEGACY_STREAM_TRIM_UNACKED=True 恢复旧的 XADD MAXLEN ~ 裁剪
"""

import uuid

import pytest

from crawlo import Request
from tests.queue.test_backend_consistency import REDIS_UP, REDIS_URL, _cleanup_redis

pytestmark = pytest.mark.skipif(not REDIS_UP, reason="Redis (127.0.0.1:6379) 不可达")

N = 300
MAX_LENGTH = 10


async def _open(project, **extra):
    from crawlo.queue.config import QueueConfig
    from crawlo.queue.queue_manager import QueueManager

    settings = {
        "PROJECT_NAME": project,
        "SPIDER_NAME": "que06",
        "STREAM_SERIALIZATION_FORMAT": "json",
        "STREAM_MAX_LENGTH": MAX_LENGTH,
        "REDIS_SCHEDULER_MAX_QUEUE_SIZE": 100000,
        **extra,
    }
    manager = QueueManager(
        QueueConfig(queue_type="redis_stream", redis_url=REDIS_URL, settings=settings)
    )
    await manager.initialize()
    return manager


@pytest.fixture
async def project():
    name = f"que06_{uuid.uuid4().hex[:10]}"
    yield name
    await _cleanup_redis(name)


async def test_producer_faster_than_consumer_loses_nothing(project):
    manager = await _open(project)
    try:
        assert manager.backend.trim_unacked is False
        for i in range(N):
            assert await manager.put(Request(f"http://a.com/{i}"), priority=0)
        assert await manager.size() == N  # 未消费的任务一个不少

        # 取出一个、未确认就 nack 重新入队：同样不裁剪
        request, receipt = await manager.get_with_receipt(timeout=1)
        await manager.nack(receipt, error="boom")
        assert await manager.size() == N
    finally:
        await manager.close()


async def test_legacy_switch_restores_trimming(project):
    manager = await _open(project, LEGACY_STREAM_TRIM_UNACKED=True)
    try:
        assert manager.backend.trim_unacked is True
        for i in range(N):
            await manager.put(Request(f"http://a.com/{i}"), priority=0)
        assert await manager.size() < N  # 旧行为：未消费的任务被近似裁剪掉
    finally:
        await manager.close()
