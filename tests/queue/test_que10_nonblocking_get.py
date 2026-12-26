"""
QUE-10：出队不再轮询 / 空等。
- ``QueueManager.try_get()``（新运行时经 ``Scheduler.nonblocking_get`` 使用）走后端的 ``try_get()``：
  队列为空时立即返回 None，由派发循环等待唤醒事件（此前每次 timeout=0.01：内存队列空等 10ms、
  ZSET 每 1ms 一次 ZPOPMIN、Stream BLOCK 10ms）；现有引擎的 ``get()`` 保持原行为；
- ZSET ``get(timeout)`` 空队列时按 5ms→50ms 退避重试（此前每 1ms 一次往返）；
- 未实现 ``try_get`` 的第三方后端退回 ``get(timeout=0.01)``。
"""

import time
import uuid

import pytest

from crawlo import Request
from crawlo.queue.protocol import SupportsTryGet, _BackendAdapter
from tests.queue.test_backend_consistency import REDIS_UP, REDIS_URL, _cleanup_redis


async def _qm(queue_type, project="que10", **settings):
    from crawlo.queue.config import QueueConfig
    from crawlo.queue.queue_manager import QueueManager

    s = {"PROJECT_NAME": project, "SPIDER_NAME": "que10", **settings}
    qm = QueueManager(
        QueueConfig(
            queue_type=queue_type,
            redis_url=REDIS_URL,
            settings=s,
            serialization_format="json",
        )
    )
    await qm.initialize()
    return qm


async def _empty_get_seconds(qm, n=20):
    started = time.monotonic()
    for _ in range(n):
        assert await qm.try_get() is None
    return time.monotonic() - started


async def test_memory_empty_get_does_not_wait():
    qm = await _qm("memory")
    try:
        assert qm._backend.has_try_get
        assert await _empty_get_seconds(qm) < 0.05  # 此前 20 × 10ms = 0.2s
        await qm.put(Request("http://a.com/1"))
        assert (await qm.try_get()).url == "http://a.com/1"
    finally:
        await qm.close()


@pytest.fixture
async def project():
    name = f"que10_{uuid.uuid4().hex[:10]}"
    yield name
    await _cleanup_redis(name)


@pytest.mark.skipif(not REDIS_UP, reason="Redis (127.0.0.1:6379) 不可达")
@pytest.mark.parametrize("queue_type", ["redis", "redis_stream"])
async def test_redis_empty_get_does_not_wait(queue_type, project):
    qm = await _qm(queue_type, project)
    try:
        assert qm._backend.has_try_get
        assert await _empty_get_seconds(qm) < 0.15  # 此前 ≥ 20 × 10ms
        await qm.put(Request("http://a.com/1"), priority=0)
        assert (await qm.try_get()).url == "http://a.com/1"
    finally:
        await qm.close()


@pytest.mark.skipif(not REDIS_UP, reason="Redis (127.0.0.1:6379) 不可达")
async def test_zset_timed_get_backs_off(project, monkeypatch):
    qm = await _qm("redis", project)
    queue = qm.backend
    try:
        await qm.get()  # 建立连接
        calls = []
        real = queue._eval

        async def counting(lua, keys, args):
            calls.append(1)
            return await real(lua, keys, args)

        monkeypatch.setattr(queue, "_eval", counting)
        assert await queue.get(timeout=0.3) is None
        assert len(calls) <= 12  # 此前约 300 次（每 1ms 一次）
    finally:
        await qm.close()


async def test_third_party_backend_without_try_get_falls_back():
    seen = []

    class Backend:
        async def put(self, request, priority=0):
            return True

        async def get(self, timeout=None):
            seen.append(timeout)
            return None

        async def size(self):
            return 0

    adapter = _BackendAdapter(Backend())
    assert not adapter.has_try_get
    assert not isinstance(Backend(), SupportsTryGet)
    assert await adapter.try_get() is None
    assert seen == [0.01]


async def test_runtime_scheduler_uses_try_get_legacy_keeps_get():
    from unittest.mock import AsyncMock, MagicMock

    from crawlo.core.scheduling.task_scheduler import Scheduler

    scheduler = Scheduler(MagicMock(), None, None, None)
    scheduler.queue_manager = MagicMock(get=AsyncMock(return_value=None))
    scheduler.queue_manager.try_get = AsyncMock(return_value=None)
    await scheduler.next_request()
    scheduler.queue_manager.get.assert_awaited_once()
    scheduler.nonblocking_get = True
    await scheduler.next_request(saturated={"a.com"})
    scheduler.queue_manager.try_get.assert_awaited_once_with(saturated={"a.com"})
