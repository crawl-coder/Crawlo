"""
PERF-04 Redis Stream 批量读取（真实 Redis）：
- 设置 ``_read_budget`` 后一次 XREADGROUP 读多条，读到的全部进入本 consumer 的 PEL，条数不超过 budget；
- 缓冲中的消息与直接读到的一样可 ACK；
- 关闭时缓冲中未处理的消息不 ACK，留在 PEL，回收后由其他 consumer 重新消费（不丢不重）。
"""

import uuid

import pytest

from crawlo import Request
from crawlo.http.request import RequestPriority
from tests.queue.test_backend_consistency import REDIS_UP, _cleanup_redis
from tests.queue.test_que05_stream import _open

pytestmark = pytest.mark.skipif(not REDIS_UP, reason="Redis (127.0.0.1:6379) 不可达")


@pytest.fixture
async def project():
    name = f"perf04_{uuid.uuid4().hex[:10]}"
    yield name
    await _cleanup_redis(name)


async def _pending(queue, stream):
    summary = await queue._redis.xpending(stream, queue.group_name)
    return int(summary["pending"])


async def test_batch_read_bounded_by_budget_and_ackable(project):
    manager = await _open(project)
    queue = manager.backend
    try:
        for i in range(10):
            await manager.put(Request(f"http://a.com/{i}"), priority=0)
        queue._read_budget = 4
        first = await manager.try_get()
        assert first.url == "http://a.com/0"
        # 一次读 4 条：PEL = 4，其中 3 条在本地缓冲
        assert await _pending(queue, queue.stream) == 4
        assert len(queue._read_buffer) == 3
        rest = [await manager.try_get() for _ in range(3)]
        assert [r.url for r in rest] == [f"http://a.com/{i}" for i in (1, 2, 3)]
        for request in [first, *rest]:
            await manager.ack(request.meta["__stream_message_id"])
        assert await _pending(queue, queue.stream) == 0
    finally:
        await manager.close()


async def test_high_priority_first_within_batch(project):
    manager = await _open(project)
    queue = manager.backend
    try:
        await manager.put(Request("http://a.com/normal"), priority=0)
        await manager.put(Request("http://a.com/hi"), priority=-RequestPriority.HIGH)
        queue._read_budget = 8
        got = [await manager.try_get(), await manager.try_get()]
        assert [r.url for r in got] == ["http://a.com/hi", "http://a.com/normal"]
    finally:
        await manager.close()


async def test_buffered_messages_left_in_pel_on_close_and_recovered(project):
    worker = await _open(project)
    worker.backend._read_budget = 5
    for i in range(5):
        await worker.put(Request(f"http://a.com/{i}"), priority=0)
    taken = await worker.try_get()
    await worker.ack(taken.meta["__stream_message_id"])
    old_consumer = worker.backend.consumer_name
    assert len(worker.backend._read_buffer) == 4
    await worker.close()  # 缓冲中的 4 条不 ACK

    other = await _open(project)
    try:
        queue = other.backend
        assert await _pending(queue, queue.stream) == 4
        recovered = await queue.recover_pending(
            min_idle_ms=0, consumers=[old_consumer], reason="failover"
        )
        assert recovered == 4
        urls = []
        while True:
            request = await other.try_get()
            if request is None:
                break
            urls.append(request.url)
            await other.ack(request.meta["__stream_message_id"])
        assert sorted(urls) == [f"http://a.com/{i}" for i in range(1, 5)]
        assert await _pending(queue, queue.stream) == 0
    finally:
        await other.close()
