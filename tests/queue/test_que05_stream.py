"""
QUE-05 Redis Stream 队列：
- 高优流阈值（[03 B10]）：用户优先级 >= STREAM_HIGH_PRIORITY_THRESHOLD 才进高优流；
- 回执带流名：另一个进程 / 新实例也能 ack 高优流中的消息；
- 重试的 Lua 出错时不再退回 ACK（[03 B21]）：消息保持未确认、可被回收；
- 死信：摘除与写入死信流在同一个 Lua 中完成；
- Lua 以 EVALSHA 执行；高优流为空时不再每次阻塞 10ms。
"""

import time
import uuid

import pytest

from crawlo import Request
from crawlo.http.request import RequestPriority
from crawlo.queue.task_tracker import TaskResult
from tests.queue.test_backend_consistency import REDIS_UP, REDIS_URL, _cleanup_redis

pytestmark = pytest.mark.skipif(not REDIS_UP, reason="Redis (127.0.0.1:6379) 不可达")


async def _open(project, **extra):
    from crawlo.queue.config import QueueConfig
    from crawlo.queue.queue_manager import QueueManager

    settings = {
        "PROJECT_NAME": project,
        "SPIDER_NAME": "que05",
        "STREAM_SERIALIZATION_FORMAT": "json",
        **extra,
    }
    manager = QueueManager(
        QueueConfig(queue_type="redis_stream", redis_url=REDIS_URL, settings=settings)
    )
    await manager.initialize()
    return manager


@pytest.fixture
async def project():
    name = f"que05_{uuid.uuid4().hex[:10]}"
    yield name
    await _cleanup_redis(name)


async def _xlen(manager, key):
    return await manager.backend._redis.xlen(key)


async def test_high_priority_threshold(project):
    manager = await _open(project)
    queue = manager.backend
    try:
        # 内部值 = -用户优先级 - depth：默认 DEPTH_PRIORITY 让 depth=1 的普通请求内部值为 -1
        await manager.put(Request("http://a.com/normal-depth"), priority=-1)
        await manager.put(Request("http://a.com/medium"), priority=-50)
        await manager.put(Request("http://a.com/high"), priority=-RequestPriority.HIGH)
        assert await _xlen(manager, queue.high_stream) == 1
        assert await _xlen(manager, queue.stream) == 2
    finally:
        await manager.close()


async def test_threshold_configurable(project):
    manager = await _open(project, STREAM_HIGH_PRIORITY_THRESHOLD=10)
    try:
        await manager.put(Request("http://a.com/medium"), priority=-50)
        assert await _xlen(manager, manager.backend.high_stream) == 1
    finally:
        await manager.close()


async def test_qualified_receipt_acked_by_another_instance(project):
    producer = await _open(project)
    other = await _open(project)
    try:
        await producer.put(Request("http://a.com/hi"), priority=-RequestPriority.HIGH)
        request, receipt = await producer.get_with_receipt(timeout=1)
        assert request.url == "http://a.com/hi"
        assert receipt.startswith(producer.backend.high_stream + "|")
        # 另一个实例没有本进程的 id→流 映射，仅凭回执即可定位高优流
        await other.ack(receipt)
        assert await other.pending_count() == 0
        assert await _xlen(other, other.backend.high_stream) == 0
        # 后端方法本身仍返回纯消息 ID（1.7 起的行为）
        await producer.put(Request("http://a.com/n"), priority=0)
        _, plain = await producer.backend.get_with_receipt(timeout=1)
        assert "|" not in plain
    finally:
        await producer.close()
        await other.close()


async def test_retry_failure_does_not_ack(project, monkeypatch):
    manager = await _open(project)
    queue = manager.backend
    try:
        await manager.put(Request("http://a.com/x"), priority=0)
        _, receipt = await manager.get_with_receipt(timeout=1)

        async def broken(lua, keys, args):
            raise RuntimeError("NOSCRIPT / connection lost")

        monkeypatch.setattr(queue, "_eval", broken)
        await manager.nack(receipt, error="boom")
        monkeypatch.undo()
        assert await manager.pending_count() == 1  # 仍未确认（此前被 ACK，任务丢失）
        other = await _open(project)
        try:
            assert (
                await other.recover_stale(min_idle_sec=0) == 1
            )  # 可被其他 worker 回收重投
        finally:
            await other.close()
    finally:
        await manager.close()


async def test_dead_letter_is_atomic(project):
    manager = await _open(project)
    queue = manager.backend
    try:
        await manager.put(Request("http://a.com/dead"), priority=0)
        _, receipt = await manager.get_with_receipt(timeout=1)
        await manager.nack(receipt, error="fatal", result=TaskResult.DEAD_LETTER)
        assert await manager.pending_count() == 0
        assert await _xlen(manager, queue.stream) == 0
        dead = await queue._redis.xrange(queue.failed_stream)
        assert len(dead) == 1
        fields = dead[0][1]
        assert fields[b"dead_reason"] == b"fatal"
        assert b"original_message_id" in fields and b"data" in fields
        assert queue._scripts  # Lua 脚本经 EVALSHA 执行（已注册）
    finally:
        await manager.close()


async def test_empty_high_stream_does_not_block_each_read(project):
    manager = await _open(project)
    try:
        for i in range(20):
            await manager.put(Request(f"http://a.com/{i}"), priority=0)
        started = time.monotonic()
        for _ in range(20):
            assert await manager.get() is not None
        # 此前每次出队先对空的高优流阻塞 10ms：20 次至少 0.2 秒
        assert time.monotonic() - started < 0.15
    finally:
        await manager.close()
