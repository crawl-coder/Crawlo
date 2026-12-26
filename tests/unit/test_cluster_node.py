#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
CLU-03：ClusterNode + EngineHooks
=================================

- 本 Worker 空闲 / drain 以真实在途请求为准（``hooks.inflight_count()``），不看
  ``engine._background_tasks``（[01 B4] 回归）；
- Engine 组合 ClusterNode：旧的集群下划线方法 / 属性经 ``__getattr__`` 转发并发弃用警告；
- 注入的 1.x 协调器（``Engine(distributed=...)``）实现了旧方法时由 ClusterNode 优先调用；
- ClusterNode 的非分布式空操作路径。
"""

import asyncio
import time
from unittest.mock import AsyncMock, Mock

import pytest

from crawlo.cluster.coordinator import LEGACY_ATTRS, LEGACY_METHODS
from crawlo.core.cluster_node import ClusterNode, EngineClusterHooks
from crawlo.core.engine import Engine
from crawlo.core.scheduling.task_manager import TaskManager
from tests.fixtures.cluster_node import make_node


def _make_crawler(settings=None):
    data = dict(settings or {})
    crawler = Mock()
    crawler.settings = Mock()
    crawler.settings.get = Mock(
        side_effect=lambda key, default=None: data.get(key, default)
    )
    crawler.settings.get_int = Mock(
        side_effect=lambda key, default=0: int(data.get(key, default))
    )
    crawler.settings.get_float = Mock(
        side_effect=lambda key, default=0.0: float(data.get(key, default))
    )
    crawler.settings.get_bool = Mock(
        side_effect=lambda key, default=False: bool(data.get(key, default))
    )
    return crawler


def _make_engine():
    engine = Engine(_make_crawler())
    engine._start_requests_source = None
    return engine


# ----------------------------------------------------------------------
# [01 B4] 在途以真实请求任务为准
# ----------------------------------------------------------------------


class TestInflightUsesRealRequests:
    @pytest.mark.asyncio
    async def test_background_event_tasks_do_not_count_as_inflight(self):
        """_background_tasks 里只有事件通知任务时，本 Worker 视为空闲"""
        engine = _make_engine()
        hooks = engine._cluster_node.hooks
        gate = asyncio.Event()
        event_task = engine._create_background_task(gate.wait())
        try:
            assert engine._background_tasks
            assert hooks.inflight_count() == 0
            assert hooks.is_locally_idle() is True
        finally:
            gate.set()
            await event_task

    @pytest.mark.asyncio
    async def test_request_task_counts_even_if_background_tasks_empty(self):
        """请求任务只在 task_manager 中（包装任务已结束）时仍计为在途，leader 不判空闲"""
        engine = _make_engine()
        node = engine._cluster_node
        gate = asyncio.Event()
        task = await engine.task_manager.create_task(gate.wait())
        try:
            assert not engine._background_tasks
            assert node.hooks.inflight_count() == 1
            assert node.hooks.is_locally_idle() is False
            assert await node.check_leader_shutdown_conditions() is False
        finally:
            gate.set()
            await task

    @pytest.mark.asyncio
    async def test_request_waiting_for_slot_counts_as_inflight(self):
        """并发槽已满时，派发包装任务里等待信号量的请求也计入在途（_crawl_pending）"""
        engine = _make_engine()
        engine.task_manager = TaskManager(1)
        engine.running = True
        engine.spider = Mock()
        gate = asyncio.Event()
        holder = await engine.task_manager.create_task(gate.wait())
        waiting = asyncio.create_task(engine._crawl(Mock(meta={})))
        await asyncio.sleep(0)
        try:
            assert engine._crawl_pending == 1
            assert engine._cluster_node.hooks.inflight_count() == 2
        finally:
            waiting.cancel()
            gate.set()
            await asyncio.gather(holder, waiting, return_exceptions=True)
        assert engine._crawl_pending == 0

    @pytest.mark.asyncio
    async def test_drain_waits_for_real_request_tasks(self):
        """drain 等待的是请求任务本身，而不是已结束的派发包装任务"""
        node = make_node()
        done = []

        async def request_work():
            await asyncio.sleep(0.05)
            done.append(True)

        node.hooks.tasks = [asyncio.create_task(request_work())]
        await node.drain()
        assert done == [True]

    @pytest.mark.asyncio
    async def test_drain_timeout_cancels_pending(self):
        node = make_node({'CLUSTER_GRACEFUL_SHUTDOWN_TIMEOUT': 0})
        task = asyncio.create_task(asyncio.sleep(10))
        node.hooks.tasks = [task]
        await node.drain()
        assert task.cancelled()

    def test_engine_hooks_inflight_without_task_manager(self):
        engine = Mock(spec=['task_manager', '_crawl_pending'])
        engine.task_manager = None
        engine._crawl_pending = 0
        hooks = EngineClusterHooks(engine)
        assert hooks.inflight_tasks() == []
        assert hooks.inflight_count() == 0


# ----------------------------------------------------------------------
# Engine 组合与旧名转发
# ----------------------------------------------------------------------


class TestEngineLegacyForwarding:
    def test_engine_no_longer_inherits_cluster_mixin(self):
        from crawlo.cluster import ClusterMixin

        assert not issubclass(Engine, ClusterMixin)
        assert isinstance(_make_engine()._cluster_node, ClusterNode)

    @pytest.mark.parametrize('old, new', sorted(LEGACY_METHODS.items()))
    def test_legacy_methods_forward_with_warning(self, old, new):
        engine = _make_engine()
        with pytest.warns(DeprecationWarning, match=old):
            forwarded = getattr(engine, old)
        assert forwarded == getattr(engine._cluster_node, new)

    @pytest.mark.parametrize('old, new', sorted(LEGACY_ATTRS.items()))
    def test_legacy_attrs_forward_with_warning(self, old, new):
        engine = _make_engine()
        with pytest.warns(DeprecationWarning, match=old):
            value = getattr(engine, old)
        assert value is getattr(engine._cluster_node, new)

    def test_cluster_state_is_node_state(self):
        engine = _make_engine()
        with pytest.warns(DeprecationWarning):
            assert engine._cluster_state is engine._cluster_node.state

    @pytest.mark.asyncio
    async def test_legacy_call_still_works(self):
        engine = _make_engine()
        with pytest.warns(DeprecationWarning):
            assert await engine._check_control_state() is True

    def test_unknown_attribute_raises_without_warning(self, recwarn):
        engine = _make_engine()
        with pytest.raises(AttributeError):
            engine._no_such_attribute
        assert not [w for w in recwarn if w.category is DeprecationWarning]

    def test_engine_without_node_raises_attribute_error(self):
        engine = Engine.__new__(Engine)
        with pytest.raises(AttributeError):
            engine._cluster_state


# ----------------------------------------------------------------------
# 注入的 1.x 协调器
# ----------------------------------------------------------------------


class TestLegacyCoordinator:
    @pytest.mark.asyncio
    async def test_injected_methods_take_precedence(self):
        class CustomCoordinator:
            def __init__(self, engine):
                self.engine = engine

            check_control_state = AsyncMock(return_value=False)
            handle_distributed_idle = AsyncMock(return_value=True)
            try_claim_stale_pending = AsyncMock(return_value=7)

        engine = Engine(_make_crawler(), distributed_cls=CustomCoordinator)
        node = engine._cluster_node
        assert await node.check_control_state() is False
        assert await node.on_idle(3) is True
        assert await node.claim_stale_pending() == 7
        CustomCoordinator.handle_distributed_idle.assert_awaited_once_with(3)

    @pytest.mark.asyncio
    async def test_coordinator_without_methods_falls_back(self):
        class Bare:
            def __init__(self, engine):
                pass

        engine = Engine(_make_crawler(), distributed_cls=Bare)
        assert await engine._cluster_node.check_control_state() is True


# ----------------------------------------------------------------------
# 非分布式空操作 / 基本行为
# ----------------------------------------------------------------------


class TestStandaloneNoop:
    @pytest.mark.asyncio
    async def test_start_standalone_returns_none(self):
        node = make_node({'RUN_MODE': 'standalone'})
        assert await node.start() is None
        assert node.worker_id is None

    @pytest.mark.asyncio
    async def test_acquire_seed_role_standalone_is_true(self):
        node = make_node({'RUN_MODE': 'standalone'})
        assert await node.acquire_seed_role() is True
        assert node.seed_renewal_task is None

    @pytest.mark.asyncio
    async def test_ack_without_worker_id_is_noop(self):
        scheduler = Mock(ack_request=AsyncMock(), nack_request=AsyncMock())
        node = make_node(scheduler=scheduler)
        request = Mock(meta={'__stream_message_id': '1-0'})
        await node.ack(request, success=True)
        await node.ack(request, success=False, error=RuntimeError())
        scheduler.ack_request.assert_not_awaited()
        scheduler.nack_request.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_ack_classifies_error_with_task_tracker(self):
        from crawlo.queue.task_tracker import TaskTracker

        scheduler = Mock(ack_request=AsyncMock(), nack_request=AsyncMock())
        node = make_node(scheduler=scheduler)
        node.state.worker_id = 'w-1'
        node.state.task_tracker = TaskTracker('w-1')
        request = Mock(meta={'__stream_message_id': '1-0'})
        error = ConnectionError('reset')
        await node.ack(request, success=False, error=error)
        scheduler.nack_request.assert_awaited_once_with(
            '1-0', result=node.classify_error(error)
        )

    @pytest.mark.asyncio
    async def test_on_idle_dispatches_recovered_request(self):
        request = Mock()
        scheduler = Mock(next_request_blocking=AsyncMock(return_value=request))
        node = make_node(scheduler=scheduler)
        node.idle_since = time.monotonic()
        assert await node.on_idle(1) is False
        assert node.hooks.dispatched == [request]
        assert node.idle_since is None

    @pytest.mark.asyncio
    async def test_control_shutdown_close_reason(self):
        # 人工 shutdown 记为 shutdown（与轮询 control:state 一致）；leader 协调退出不改变关闭原因
        node = make_node()
        await node.on_control_message({'action': 'shutdown'})
        assert node.hooks.stop_reasons == ['shutdown']
        node = make_node()
        await node.on_control_message({'action': 'shutdown', 'reason': 'finished'})
        assert node.hooks.stop_reasons == [None]
