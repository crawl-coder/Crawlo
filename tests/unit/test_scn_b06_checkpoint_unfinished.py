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


# ----------------------------------------------------------------------
# 出队 await 中途被取消（关闭信号取消爬取任务）：已从后端取出的请求不丢
# ----------------------------------------------------------------------


def _gated_fetch(scheduler, gate, popped):
    """模拟 Redis ZSET 出队：后端先弹出请求（指纹已在去重集合），等 gate（网络往返）后才返回"""

    async def fetch():
        request = await scheduler.queue_manager.get()
        popped.set()
        await gate.wait()
        return request

    return fetch()


async def _cancel_during_dequeue(coordinator, scheduler, *, cancels=1):
    import asyncio

    gate, popped = asyncio.Event(), asyncio.Event()
    task = asyncio.ensure_future(
        coordinator.dequeue(_gated_fetch(scheduler, gate, popped))
    )
    await popped.wait()
    for _ in range(cancels):
        task.cancel()
        await asyncio.sleep(0)
    gate.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(5):  # 再次取消时由出队完成回调登记：让出几次事件循环
        await asyncio.sleep(0)


@pytest.mark.parametrize("cancels", [1, 2])
@pytest.mark.asyncio
async def test_request_popped_before_cancel_written_to_checkpoint(tmp_path, cancels):
    settings = _settings(tmp_path)
    coordinator = CheckpointCoordinator(settings)
    scheduler = await _memory_scheduler()
    try:
        req = Request("http://a.com/popped")
        await scheduler.dupe_filter.add_fingerprint_async(req.fingerprint())
        await scheduler.queue_manager.put(req, priority=req.priority)

        await _cancel_during_dequeue(coordinator, scheduler, cancels=cancels)
        assert await scheduler.queue_manager.size() == 0  # 已从队列取出

        await coordinator.save_checkpoint(scheduler, _Spider(), None, True)
        data = CheckpointManager("scn_b06", settings).storage.load()
        assert [r["url"] for r in data["requests"]] == ["http://a.com/popped"]
    finally:
        await scheduler.queue_manager.close()


@pytest.mark.asyncio
async def test_dequeue_registers_and_returns_request(tmp_path):
    coordinator = CheckpointCoordinator(_settings(tmp_path))
    req = Request("http://a.com/r")

    async def fetch():
        return req

    assert await coordinator.dequeue(fetch()) is req
    assert list(coordinator._unfinished.values()) == [req]

    async def empty():
        return None

    assert await coordinator.dequeue(empty()) is None
    assert len(coordinator._unfinished) == 1


@pytest.mark.asyncio
async def test_dequeue_without_checkpoint_is_plain_await():
    import asyncio

    coordinator = CheckpointCoordinator(SettingManager())
    gate = asyncio.Event()
    finished = []

    async def fetch():
        try:
            await gate.wait()
        except asyncio.CancelledError:
            finished.append("cancelled")
            raise

    task = asyncio.ensure_future(coordinator.dequeue(fetch()))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert finished == ["cancelled"]  # 未启用检查点：不屏蔽取消、不登记
    assert coordinator._unfinished == {}


@pytest.mark.parametrize("engine", ["runtime", "legacy"])
@pytest.mark.asyncio
async def test_engine_get_next_request_cancelled_mid_dequeue(tmp_path, engine):
    """新运行时与现有引擎的 _get_next_request：取消落在调度器出队 await 中途时请求仍被登记"""
    import asyncio
    from collections import Counter

    from crawlo.core.engine import Engine
    from crawlo.core.runtime.engine import RuntimeEngine

    coordinator = CheckpointCoordinator(_settings(tmp_path))
    req = Request("http://a.com/mid")
    gate, popped = asyncio.Event(), asyncio.Event()

    async def next_request(**kw):
        popped.set()
        await gate.wait()
        return req

    fake = SimpleNamespace(
        scheduler=SimpleNamespace(next_request=next_request),
        _checkpoint=coordinator,
        limiter=SimpleNamespace(saturated_domains=lambda pending: set()),
        _pending_by_domain=Counter(),
        _saturated_skips=0,
    )
    method = (RuntimeEngine if engine == "runtime" else Engine)._get_next_request
    task = asyncio.ensure_future(method(fake))
    await popped.wait()
    task.cancel()
    await asyncio.sleep(0)
    gate.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert list(coordinator._unfinished.values()) == [req]


# ----------------------------------------------------------------------
# 入队中途被取消（关闭信号取消种子生成 / 在途任务）：已通过去重的请求必须进入队列
# ----------------------------------------------------------------------


class _GatedFilter:
    """去重往返已在后端生效（指纹已登记）、结果要等 gate 才返回：模拟 Redis SADD 往返中被取消"""

    def __init__(self):
        import asyncio

        self.seen = set()
        self.gate = asyncio.Event()
        self.entered = asyncio.Event()

    async def requested_async(self, request):
        fp = request.fingerprint()
        duplicate = fp in self.seen
        self.seen.add(fp)
        self.entered.set()
        await self.gate.wait()
        return duplicate

    def log_stats(self, request):
        pass


async def _scheduler(tmp_path, *, checkpoint=True, max_queue_size=1000):
    from crawlo.core.scheduling.task_scheduler import Scheduler
    from crawlo.queue.config import QueueConfig
    from crawlo.queue.queue_manager import QueueManager

    crawler = MagicMock()
    crawler.settings = _settings(tmp_path) if checkpoint else SettingManager()
    scheduler = Scheduler(crawler, _GatedFilter(), None, 0)
    qm = QueueManager(
        QueueConfig(
            queue_type="memory",
            max_queue_size=max_queue_size,
            settings=SettingManager(),
        )
    )
    await qm.initialize()
    scheduler.queue_manager = qm
    return scheduler


@pytest.mark.asyncio
async def test_enqueue_cancelled_after_dedup_still_queued(tmp_path):
    import asyncio

    scheduler = await _scheduler(tmp_path)
    try:
        req = Request("http://a.com/seed")
        task = asyncio.ensure_future(scheduler.enqueue_request(req))
        await scheduler.dupe_filter.entered.wait()
        task.cancel()
        await asyncio.sleep(0)
        scheduler.dupe_filter.gate.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await scheduler.queue_manager.size() == 1
        assert (await scheduler.queue_manager.get()).url == req.url
    finally:
        await scheduler.queue_manager.close()


@pytest.mark.asyncio
async def test_enqueue_cancelled_on_duplicate_not_queued(tmp_path):
    import asyncio

    scheduler = await _scheduler(tmp_path)
    try:
        req = Request("http://a.com/dup")
        scheduler.dupe_filter.seen.add(req.fingerprint())
        task = asyncio.ensure_future(scheduler.enqueue_request(req))
        await scheduler.dupe_filter.entered.wait()
        task.cancel()
        await asyncio.sleep(0)
        scheduler.dupe_filter.gate.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await scheduler.queue_manager.size() == 0  # 重复请求不因取消而入队
    finally:
        await scheduler.queue_manager.close()


@pytest.mark.asyncio
async def test_enqueue_cancelled_while_waiting_capacity_put_without_blocking(tmp_path):
    """队列满、正在等容量时被取消：不再等待，直接不阻塞入队（否则关闭会卡在等容量上）"""
    import asyncio

    scheduler = await _scheduler(tmp_path, max_queue_size=1)
    scheduler.dupe_filter.gate.set()
    try:
        await scheduler.enqueue_request(Request("http://a.com/first"))
        task = asyncio.ensure_future(
            scheduler.enqueue_request(Request("http://a.com/second"))
        )
        for _ in range(5):
            await asyncio.sleep(0)
        assert not task.done()  # 队列已满：等待容量
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)
        urls = sorted(r.url for r in scheduler.queue_manager.pending_requests())
        assert urls == ["http://a.com/first", "http://a.com/second"]
    finally:
        await scheduler.queue_manager.close()


@pytest.mark.asyncio
async def test_enqueue_without_checkpoint_not_shielded(tmp_path):
    import asyncio

    scheduler = await _scheduler(tmp_path, checkpoint=False)
    try:
        task = asyncio.ensure_future(
            scheduler.enqueue_request(Request("http://a.com/plain"))
        )
        await scheduler.dupe_filter.entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await scheduler.queue_manager.size() == 0  # 未启用检查点：行为不变
    finally:
        await scheduler.queue_manager.close()
