"""
QUE-04：QueueManager.put 路径只保留一层容量控制（硬上限 + 种子水位）：
- 默认不建内存队列 Semaphore、不做队列侧背压延迟（此前队列过半后每次入队 sleep，[03 W5]）；
- ``put(..., wait=False)`` 是 ``block=False`` 的别名，供子请求使用；
- LEGACY_QUEUE_BACKPRESSURE=True 恢复旧行为。
"""

import asyncio
import time

import pytest

from crawlo import Request


async def _memory_qm(max_size=10, **settings):
    from crawlo.queue.config import QueueConfig
    from crawlo.queue.queue_manager import QueueManager
    from crawlo.settings.setting_manager import SettingManager

    s = SettingManager()
    s.set("MEMORY_SCHEDULER_MAX_QUEUE_SIZE", max_size)
    s.set("SCHEDULER_MAX_QUEUE_SIZE", max_size)
    for k, v in settings.items():
        s.set(k, v)
    qm = QueueManager(
        QueueConfig(
            queue_type="memory",
            max_queue_size=max_size,
            settings=s,
            backpressure_ratio=0.1,
            backpressure_delay_base=0.05,
            backpressure_delay_max=0.05,
        )
    )
    await qm.initialize()
    assert qm._queue is not None
    return qm


@pytest.mark.asyncio
async def test_no_semaphore_and_no_soft_delay_by_default():
    qm = await _memory_qm(10)
    try:
        assert qm.legacy_backpressure is False
        assert qm._queue_semaphore is None
        started = time.monotonic()
        for i in range(9):  # 超过背压阈值（10%）但未到硬上限
            assert await qm.put(Request(f"http://a.com/{i}"))
        assert time.monotonic() - started < 0.05  # 不再逐个 sleep
        assert await qm.size() == 9
    finally:
        await qm.close()


@pytest.mark.asyncio
async def test_hard_limit_still_blocks_and_wait_false_bypasses():
    from crawlo.queue.exceptions import QueueFullTimeout

    qm = await _memory_qm(3)
    try:
        for i in range(3):
            await qm.put(Request(f"http://a.com/{i}"))
        with pytest.raises(QueueFullTimeout):
            await qm.put(Request("http://a.com/full"), timeout=0.05)
        # 子请求：不受上限阻塞
        assert await qm.put(Request("http://a.com/child"), wait=False)
        assert await qm.size() == 4

        # 出队腾出空间后，阻塞中的 put 被唤醒
        waiter = asyncio.create_task(qm.put(Request("http://a.com/late"), timeout=1))
        await asyncio.sleep(0.01)
        assert not waiter.done()
        await qm.get()
        await qm.get()
        assert await asyncio.wait_for(waiter, 1)
    finally:
        await qm.close()


@pytest.mark.asyncio
async def test_legacy_switch_restores_semaphore_and_delay():
    qm = await _memory_qm(10, LEGACY_QUEUE_BACKPRESSURE=True)
    try:
        assert qm.legacy_backpressure is True
        assert qm._queue_semaphore is not None
        started = time.monotonic()
        for i in range(5):
            await qm.put(Request(f"http://a.com/{i}"))
        assert time.monotonic() - started >= 0.05  # 超过阈值后入队被延迟
    finally:
        await qm.close()


@pytest.mark.asyncio
async def test_wait_for_capacity_raises_after_timeout_and_counts_pending():
    from crawlo.queue.exceptions import QueueFullTimeout

    qm = await _memory_qm(2)
    try:
        await qm.put(Request("http://a.com/1"))
        await qm.wait_for_capacity(0.01)  # 未满：立即返回
        await qm.put(Request("http://a.com/2"))
        waiter = asyncio.create_task(qm.wait_for_capacity(1))
        await asyncio.sleep(0.01)
        assert qm.pending_enqueue_count == 1  # 等待期间计入，引擎不会判定空闲
        await qm.get()
        await asyncio.wait_for(waiter, 1)
        assert qm.pending_enqueue_count == 0
        await qm.put(Request("http://a.com/3"))
        with pytest.raises(QueueFullTimeout):
            await qm.wait_for_capacity(0.02)
    finally:
        await qm.close()


@pytest.mark.asyncio
async def test_scheduler_owns_capacity_decision():
    """QUE-04：Scheduler 先按满时策略等待容量，再以 wait=False 入队"""
    from unittest.mock import AsyncMock, MagicMock

    from crawlo.core.scheduling.task_scheduler import Scheduler
    from crawlo.queue.exceptions import QueueFullTimeout

    scheduler = Scheduler(MagicMock(), MagicMock(), MagicMock(), 0)
    scheduler.dupe_filter = None
    qm = MagicMock(legacy_backpressure=False, use_priority_calculator=False)
    qm.config = MagicMock(
        enqueue_full_policy="drop_with_counter", enqueue_drop_timeout=0.01
    )
    qm.put = AsyncMock(return_value=True)
    qm.wait_for_capacity = AsyncMock(return_value=None)
    scheduler.queue_manager = qm

    request = Request("http://a.com/x", dont_filter=True)
    assert await scheduler.enqueue_request(request) is True
    qm.wait_for_capacity.assert_awaited_once_with(0.01)
    assert qm.put.await_args.kwargs["wait"] is False

    qm.wait_for_capacity = AsyncMock(
        side_effect=QueueFullTimeout(
            queue_name="q", waited_seconds=0.01, queue_size=3, max_size=3
        )
    )
    qm.put.reset_mock()
    assert await scheduler.enqueue_request(request) is False  # 按策略丢弃
    qm.put.assert_not_awaited()
