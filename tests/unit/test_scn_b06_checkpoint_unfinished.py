"""
SCN-B-06 回归：保存检查点时"已出队未完成"的请求与未耗尽的种子不丢失

- CheckpointCoordinator 登记引擎出队的请求，处理结束（成功 / 失败处理）后注销；被取消的请求
  保存检查点前直接放回队列（绕过去重），从而进入检查点的待处理请求；
- start_requests 未耗尽时检查点带 ``seeds_pending``，续爬恢复请求与指纹后仍执行 start_requests；
- 持久化队列（Redis 等，不支持快照）非空时不重复入队检查点中的请求；
- 检查点格式向后兼容：旧检查点无 ``seeds_pending`` 时行为不变；JSON / SQLite 均可往返。
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from crawlo import Request, Spider
from crawlo.checkpoint.manager import CheckpointManager
from crawlo.core.checkpoint_coordinator import CheckpointCoordinator
from crawlo.settings.setting_manager import SettingManager


class _Spider(Spider):
    name = "scn_b06"


def _settings(tmp_path, **extra):
    s = SettingManager()
    s.set("CHECKPOINT_ENABLED", True)
    s.set("CHECKPOINT_DIR", str(tmp_path))
    for k, v in extra.items():
        s.set(k, v)
    return s


async def _memory_scheduler():
    from crawlo.filters.memory_filter import MemoryFilter
    from crawlo.queue.config import QueueConfig
    from crawlo.queue.queue_manager import QueueManager

    qm = QueueManager(QueueConfig(queue_type="memory", settings=SettingManager()))
    await qm.initialize()
    crawler = MagicMock()
    crawler.settings = SettingManager()
    dupe_filter = MemoryFilter(crawler)
    return SimpleNamespace(queue_manager=qm, dupe_filter=dupe_filter)


# ----------------------------------------------------------------------
# 未完成请求登记
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unfinished_requests_written_to_checkpoint(tmp_path):
    settings = _settings(tmp_path)
    coordinator = CheckpointCoordinator(settings)
    scheduler = await _memory_scheduler()
    try:
        queued = Request("http://a.com/queued")
        await scheduler.queue_manager.put(queued, priority=queued.priority)
        done = Request("http://a.com/done")
        inflight = Request("http://a.com/inflight")
        prefetched = Request("http://a.com/prefetched")
        for r in (queued, done, inflight, prefetched):
            await scheduler.dupe_filter.add_fingerprint_async(r.fingerprint())
        for r in (done, inflight, prefetched):
            coordinator.request_dequeued(r)
        coordinator.request_finished(done)

        await coordinator.save_checkpoint(scheduler, _Spider(), None, True)

        data = CheckpointManager("scn_b06", settings).storage.load()
        urls = sorted(r["url"] for r in data["requests"])
        assert urls == [
            "http://a.com/inflight",
            "http://a.com/prefetched",
            "http://a.com/queued",
        ]
        assert data["pending_count"] == 3
        assert "seeds_pending" not in data  # 未登记种子：不写该字段
    finally:
        await scheduler.queue_manager.close()


def test_tracking_disabled_without_checkpoint():
    coordinator = CheckpointCoordinator(SettingManager())
    coordinator.request_dequeued(Request("http://a.com/x"))
    assert coordinator._unfinished == {}
    source = iter([1, 2])
    assert coordinator.track_seeds(source, False) is source


@pytest.mark.asyncio
async def test_save_not_on_signal_keeps_nothing(tmp_path):
    settings = _settings(tmp_path)
    coordinator = CheckpointCoordinator(settings)
    scheduler = MagicMock()
    scheduler.queue_manager.put = AsyncMock(return_value=True)
    coordinator.request_dequeued(Request("http://a.com/x"))
    await coordinator.save_checkpoint(scheduler, _Spider(), None, False)
    scheduler.queue_manager.put.assert_not_called()
    assert not CheckpointManager("scn_b06", settings).storage.exists()


# ----------------------------------------------------------------------
# 种子是否耗尽
# ----------------------------------------------------------------------


def test_sync_seeds_tracking(tmp_path):
    coordinator = CheckpointCoordinator(_settings(tmp_path))
    wrapped = coordinator.track_seeds(iter([1, 2]), False)
    assert coordinator._seeds_pending is True
    assert next(wrapped) == 1
    assert coordinator._seeds_pending is True
    assert list(wrapped) == [2]
    assert coordinator._seeds_pending is False


@pytest.mark.asyncio
async def test_async_seeds_tracking_and_close(tmp_path):
    closed = []

    async def gen():
        try:
            for i in range(3):
                yield i
        finally:
            closed.append(True)

    coordinator = CheckpointCoordinator(_settings(tmp_path))
    wrapped = coordinator.track_seeds(gen(), True)
    assert await wrapped.__anext__() == 0
    await wrapped.aclose()  # 关闭时种子生成被取消
    assert closed == [True]
    assert coordinator._seeds_pending is True

    coordinator2 = CheckpointCoordinator(_settings(tmp_path))
    items = [i async for i in coordinator2.track_seeds(gen(), True)]
    assert items == [0, 1, 2]
    assert coordinator2._seeds_pending is False


@pytest.mark.asyncio
async def test_seeds_pending_saved_and_resume_runs_start_requests(tmp_path):
    settings = _settings(tmp_path)
    coordinator = CheckpointCoordinator(settings)
    wrapped = coordinator.track_seeds(iter([Request("http://a.com/s0")]), False)
    assert wrapped is not None
    scheduler = await _memory_scheduler()
    try:
        await scheduler.queue_manager.put(Request("http://a.com/q"), priority=0)
        await scheduler.dupe_filter.add_fingerprint_async(
            Request("http://a.com/q").fingerprint()
        )
        await coordinator.save_checkpoint(scheduler, _Spider(), None, True)
    finally:
        await scheduler.queue_manager.close()
    data = CheckpointManager("scn_b06", settings).storage.load()
    assert data["seeds_pending"] is True

    # 续爬：请求与指纹照常恢复，但返回 False → 调用方仍执行 start_requests
    enqueued = []
    new_scheduler = await _memory_scheduler()

    async def enqueue_request(request, **kw):
        enqueued.append(request.url)
        return True

    new_scheduler.enqueue_request = enqueue_request
    try:
        resumed = await CheckpointCoordinator(settings).resume_from_checkpoint(
            _Spider(), new_scheduler
        )
        assert resumed is False
        assert enqueued == ["http://a.com/q"]
        assert new_scheduler.dupe_filter.snapshot() == {
            Request("http://a.com/q").fingerprint()
        }
    finally:
        await new_scheduler.queue_manager.close()


# ----------------------------------------------------------------------
# 持久化队列 / 格式兼容
# ----------------------------------------------------------------------


def _resume_scheduler(*, pending, size):
    scheduler = MagicMock()
    scheduler.queue_manager.pending_requests = MagicMock(return_value=pending)
    scheduler.queue_manager.size = AsyncMock(return_value=size)
    scheduler.enqueue_request = AsyncMock(return_value=True)
    return scheduler


@pytest.mark.asyncio
async def test_persistent_queue_not_reenqueued(tmp_path):
    settings = _settings(tmp_path)
    CheckpointManager("scn_b06", settings).storage.save(
        {"requests": [Request("http://a.com/r").to_dict()], "fingerprints": []}
    )
    scheduler = _resume_scheduler(pending=None, size=1)  # Redis：不支持快照且非空
    assert await CheckpointCoordinator(settings).resume_from_checkpoint(
        _Spider(), scheduler
    )
    scheduler.enqueue_request.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("pending, size", [(None, 0), ([], 0)])
async def test_old_checkpoint_restored_as_before(tmp_path, pending, size):
    """旧格式检查点（无 seeds_pending）：请求照常入队、返回 True（跳过 start_requests）"""
    settings = _settings(tmp_path)
    CheckpointManager("scn_b06", settings).storage.save(
        {"requests": [Request("http://a.com/r").to_dict()], "fingerprints": ["fp"]}
    )
    scheduler = _resume_scheduler(pending=pending, size=size)
    assert await CheckpointCoordinator(settings).resume_from_checkpoint(
        _Spider(), scheduler
    )
    scheduler.enqueue_request.assert_awaited_once()


@pytest.mark.parametrize("storage", ["json", "sqlite"])
def test_storage_roundtrip_seeds_pending(tmp_path, storage):
    settings = _settings(tmp_path, CHECKPOINT_STORAGE=storage)
    mgr = CheckpointManager("scn_b06", settings)
    mgr.storage.save({"requests": [], "fingerprints": ["a"], "seeds_pending": True})
    assert mgr.storage.load()["seeds_pending"] is True
    mgr.storage.save({"requests": [], "fingerprints": ["a"]})
    assert not mgr.storage.load().get("seeds_pending", False)


@pytest.mark.asyncio
async def test_stream_requests_not_requeued(tmp_path):
    """Redis Stream 出队的请求未 ACK 时留在 PEL 由空闲回收重投：不再放回，避免重复"""
    coordinator = CheckpointCoordinator(_settings(tmp_path))
    scheduler = MagicMock()
    scheduler.queue_manager.put = AsyncMock(return_value=True)
    stream_req = Request("http://a.com/s", meta={"__stream_message_id": "1-0"})
    plain_req = Request("http://a.com/p")
    coordinator.request_dequeued(stream_req)
    coordinator.request_dequeued(plain_req)
    assert await coordinator._requeue_unfinished(scheduler) == 1
    scheduler.queue_manager.put.assert_awaited_once()
    assert scheduler.queue_manager.put.await_args.args[0] is plain_req
