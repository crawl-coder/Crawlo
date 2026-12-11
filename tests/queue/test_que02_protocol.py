"""QUE-02 队列后端协议：三个内置后端与用户注册的后端经同一组 QueueManager 公开方法使用。"""

import pytest

from crawlo import Request
from crawlo.queue.protocol import (
    QueueBackend,
    QueueSnapshot,
    SupportsPendingInfo,
    SupportsReceipt,
    SupportsRecovery,
)
from tests.queue.test_backend_consistency import (  # noqa: F401  fixtures
    backends,
    drain,
    open_qm,
    project,
    put,
    qm,
)

# 各后端应声明的可选能力
_CAPS = {
    "memory": set(),
    "zset": set(),
    "stream": {"receipt", "recovery", "pending"},
}


@pytest.mark.parametrize("qm", backends(), indirect=True)
async def test_backend_conforms_and_capabilities(qm):
    backend = qm.backend
    assert isinstance(backend, QueueBackend)
    caps = set()
    if isinstance(backend, SupportsReceipt):
        caps.add("receipt")
    if isinstance(backend, SupportsRecovery):
        caps.add("recovery")
    if isinstance(backend, SupportsPendingInfo):
        caps.add("pending")
    backend_name = {"memory": "memory", "redis": "zset", "redis_stream": "stream"}[
        qm._queue_type.value
    ]
    assert caps == _CAPS[backend_name]


@pytest.mark.parametrize("qm", backends(), indirect=True)
async def test_get_with_receipt_then_ack(qm):
    await put(qm, Request("http://example.com/receipt"))
    result = None
    for _ in range(50):
        result = await qm.get_with_receipt(timeout=0.2)
        if result:
            break
    assert result is not None
    request, receipt = result
    assert request.url == "http://example.com/receipt"
    if qm._queue_type.value == "redis_stream":
        assert receipt is not None
        assert await qm.pending_count() == 1
    else:
        assert receipt is None  # 出队即视为完成
    await qm.ack(receipt)
    assert await qm.pending_count() == 0
    assert await qm.async_empty() is True


@pytest.mark.parametrize("qm", backends(), indirect=True)
async def test_snapshot_and_size_nowait(qm):
    await put(qm, Request("http://example.com/a"))
    await put(qm, Request("http://example.com/b"))
    snap = await qm.snapshot()
    assert isinstance(snap, QueueSnapshot)
    assert snap.size == 2
    assert snap.max_size == qm.max_size
    assert snap.pending == 0
    assert snap.pending_enqueue == 0
    assert snap.queue_type == qm._queue_type.value
    assert 0 < snap.utilization < 1
    if qm._queue_type.value == "memory":
        assert qm.size_nowait() == 2
    else:
        assert qm.size_nowait() is None
    await drain(qm, 2)


@pytest.mark.parametrize(
    "qm", backends(skip={"stream": "Stream 支持回执"}), indirect=True
)
async def test_receipt_operations_are_noops_without_capability(qm):
    await qm.ack(None)
    await qm.nack(None, error="x")
    await qm.ack("not-a-receipt")
    assert await qm.recover_stale(min_idle_sec=0) == 0
    assert await qm.pending_count() == 0


class _ListBackend:
    """用户自定义后端：不继承任何基类，只实现基本操作（put 返回 None 视为成功）"""

    def __init__(self):
        self.items = []
        self.closed = False

    async def put(self, request, priority=0):
        self.items.append((priority, len(self.items), request))
        self.items.sort(key=lambda t: (t[0], t[1]))

    async def get(self, timeout=0.0):
        return self.items.pop(0)[2] if self.items else None

    async def size(self):
        return len(self.items)

    async def close(self):
        self.closed = True


async def test_user_registered_backend_works_through_manager():
    from crawlo.queue.config import QueueConfig
    from crawlo.queue.queue_manager import (
        QueueManager,
        register_queue_backend,
        unregister_queue_backend,
    )
    from crawlo.queue.queue_types import QueueType

    backend = _ListBackend()

    async def build(manager):
        return backend

    register_queue_backend(QueueType.MEMORY, build)
    try:
        manager = QueueManager(QueueConfig(queue_type="memory", settings={}))
        await manager.initialize()
        assert manager.backend is backend
        assert isinstance(backend, QueueBackend)
        assert await manager.put(Request("http://example.com/2"), priority=2)
        assert await manager.put(Request("http://example.com/1"), priority=1)
        assert await manager.size() == 2
        assert (await manager.get()).url == "http://example.com/1"
        request, receipt = await manager.get_with_receipt(timeout=0)
        assert (request.url, receipt) == ("http://example.com/2", None)
        assert await manager.async_empty() is True
        assert await manager.recover_stale(0) == 0
        await manager.close()
        assert backend.closed
    finally:
        unregister_queue_backend(QueueType.MEMORY)
