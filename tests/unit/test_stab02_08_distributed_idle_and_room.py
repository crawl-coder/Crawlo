"""STAB-02 / STAB-08 单元用例（不需要 Redis 服务）。

STAB-02：Redis 故障 / 卡住不计为空闲——

- 本 Worker 仍有在途请求时不算空闲（之前留下的空闲起点不会让它立即退出）；
- 空闲阻塞出队远超请求的等待时间才返回（读超时 / 等待连接，如 ``CLIENT PAUSE``）不计入空闲；
- 主循环取到请求时结束空闲期（``mark_active``），两种引擎的主循环都调用。

STAB-08：现有引擎分布式出队余量 = 2×CONCURRENCY − (在途 + 已派发等待并发槽)。
"""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from crawlo.core.engine_dispatch import RequestDispatcher
from crawlo.settings.setting_manager import SettingManager
from tests.fixtures.cluster_node import make_node


def _node(next_request_blocking, idle_timeout=1):
    scheduler = Mock(next_request_blocking=next_request_blocking)
    node = make_node(
        {"DISTRIBUTED_WORKER_IDLE_TIMEOUT": idle_timeout}, scheduler=scheduler
    )
    node._control_poll_interval = 0
    node.claim_stale_pending = AsyncMock(return_value=0)
    return node


# ----------------------------------------------------------------------
# STAB-02：ClusterNode 空闲计时
# ----------------------------------------------------------------------


async def test_stale_idle_start_does_not_exit_while_requests_inflight():
    """早先留下的空闲起点已超过空闲超时，但本 Worker 仍有在途请求：不退出、不开始计时"""
    node = _node(AsyncMock(return_value=None))
    node.idle_since = time.monotonic() - 100
    node.hooks.pending = 3  # 已派发、在途
    assert await node.on_idle(1) is False
    assert node.idle_since is None


async def test_idle_starts_after_inflight_drained():
    node = _node(AsyncMock(return_value=None))
    node.hooks.pending = 1
    assert await node.on_idle(1) is False
    assert node.idle_since is None
    node.hooks.pending = 0
    assert await node.on_idle(2) is False
    assert node.idle_since is not None


async def test_normal_idle_timeout_still_exits():
    """没有在途、队列一直为空：按空闲超时退出（行为不变）"""
    node = _node(AsyncMock(return_value=None), idle_timeout=1)
    node.idle_since = time.monotonic() - 2
    assert await node.on_idle(1) is True


async def test_read_within_requested_wait_counts_as_idle():
    """读取在请求的等待时间内返回 None（真的没有消息）：照常计入空闲"""
    node = _node(AsyncMock(return_value=None), idle_timeout=10)
    idle_start = time.monotonic() - 5
    node.idle_since = idle_start
    assert await node.on_idle(1) is False
    assert node.idle_since == idle_start
    node.logger.warning.assert_not_called()


async def test_stalled_read_shifts_idle_start():
    async def slow_none(timeout=30.0):
        await asyncio.sleep(0.2)
        return None

    node = _node(slow_none, idle_timeout=10)
    node._QUEUE_STALL_GRACE = -0.9  # 请求 1 秒、实际 0.2 秒 > 1 - 0.9：视为卡住
    idle_start = time.monotonic() - 9.5  # 剩余 0.5 秒 → 请求的等待时间取下限 1 秒
    node.idle_since = idle_start
    assert await node.on_idle(1) is False
    assert node.idle_since > idle_start + 0.15
    node.logger.warning.assert_called()


async def test_mark_active_ends_idle_period():
    node = _node(AsyncMock(return_value=None))
    node.idle_since = time.monotonic() - 100
    node.idle_scan_counter = 5.0
    node.mark_active()
    assert node.idle_since is None and node.idle_scan_counter == 0.0


# ----------------------------------------------------------------------
# 主循环：取到请求时 mark_active；现有引擎分布式出队限额
# ----------------------------------------------------------------------


class _Node:
    control_enabled = False
    state = None
    paused = False

    def __init__(self):
        self.active_marks = 0
        self.idle_calls = 0

    def mark_active(self):
        self.active_marks += 1

    async def on_idle(self, idle_count):
        self.idle_calls += 1
        return True  # 结束主循环


class _TaskManager:
    def __init__(self, concurrency):
        self._concurrency_limit = concurrency
        self.current_task = set()
        self.semaphore = SimpleNamespace(current_value=concurrency)


def _legacy_engine(queue, concurrency=4, distributed=True):
    settings = SettingManager()
    settings.set("RUN_MODE", "distributed" if distributed else "standalone")
    settings.set("CONCURRENCY", concurrency)
    engine = SimpleNamespace(
        settings=settings,
        running=True,
        _start_requests_source=None,
        _request_available=asyncio.Event(),
        _background_tasks=set(),
        _crawl_pending=0,
        task_manager=_TaskManager(concurrency),
        _cluster_node=_Node(),
        logger=Mock(),
        dequeued=[],
        dispatched=[],
    )

    async def get_next():
        if queue:
            request = queue.pop(0)
            engine.dequeued.append(request)
            return request
        return None

    engine._get_next_request = get_next
    return engine


def _dispatcher(engine):
    dispatcher = RequestDispatcher(engine)

    async def dispatch_requests(requests, max_inflight):
        engine.dispatched.extend(requests)
        engine._crawl_pending += len(requests)  # 已派发、等待并发槽

    dispatcher.dispatch_requests = dispatch_requests
    return dispatcher


def test_legacy_distributed_room_counts_running_and_pending():
    engine = _legacy_engine([], concurrency=4)
    dispatcher = _dispatcher(engine)
    assert dispatcher._distributed_room() == 8
    done = Mock(done=Mock(return_value=True))
    running = Mock(done=Mock(return_value=False))
    engine.task_manager.current_task.update({running, done})
    engine._crawl_pending = 3
    # 8 - (1 在途 + 3 等槽)，已结束的任务不算
    assert dispatcher._distributed_room() == 4


async def test_legacy_distributed_dequeue_bounded_by_window():
    """现有引擎分布式：已派发未结束的请求达到 2×CONCURRENCY 后不再出队"""
    engine = _legacy_engine([f"r{i}" for i in range(100)], concurrency=4)
    dispatcher = _dispatcher(engine)
    task = asyncio.ensure_future(dispatcher.run_main_loop())
    await asyncio.sleep(0.05)
    assert len(engine.dequeued) == 8  # 2 × CONCURRENCY
    assert engine._cluster_node.active_marks >= 1  # 取到请求时结束空闲期（STAB-02）
    # 4 个请求结束 → 再出队 4 个
    engine._crawl_pending -= 4
    dispatcher._notify_slot_available()
    await asyncio.sleep(0.05)
    assert len(engine.dequeued) == 12
    engine.running = False
    dispatcher._notify_slot_available()
    await asyncio.wait_for(task, 2)


async def test_legacy_standalone_dequeue_not_limited():
    engine = _legacy_engine(
        [f"r{i}" for i in range(30)], concurrency=4, distributed=False
    )
    dispatcher = _dispatcher(engine)
    dispatcher.should_exit = AsyncMock(return_value=(False, None))
    task = asyncio.ensure_future(dispatcher.run_main_loop())
    await asyncio.sleep(0.05)
    assert len(engine.dequeued) == 30
    assert engine._cluster_node.active_marks == 0
    engine.running = False
    await asyncio.wait_for(task, 2)
