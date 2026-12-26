"""
Phase 5: ClusterNode 覆盖率补全测试（CLU-03 由 ClusterMixin 迁移，面向 P1-4 门槛 25%）

覆盖 start 早退路径、集群后台任务启停、控制/配置消息、
Leader 锁获取/释放、协调退出条件、优雅关闭与在途任务 drain。
另保留少量 ClusterMixin 弃用 shim 用例（委托 self._cluster_node + DeprecationWarning）。
"""

import asyncio
import pytest
from unittest.mock import Mock, AsyncMock

from crawlo.cluster.coordinator import ClusterMixin
from tests.fixtures.cluster_node import make_node


class TestStartEarlyReturns:
    """start 非分布式/非 Redis 队列时直接返回"""

    async def _run(self, run_mode='standalone', queue_type='memory', **overrides):
        settings = {'RUN_MODE': run_mode, 'QUEUE_TYPE': queue_type}
        settings.update(overrides)
        node = make_node(settings)
        assert await node.start() is None
        return node

    @pytest.mark.asyncio
    async def test_standalone_returns(self):
        node = await self._run(run_mode='standalone', queue_type='redis_stream')
        assert node.state.worker_id is None

    @pytest.mark.asyncio
    async def test_distributed_non_redis_queue_returns(self):
        node = await self._run(run_mode='distributed', queue_type='memory')
        assert node.state.worker_id is None


class TestStartBackgroundTasks:
    """start_background_tasks 启动/跳过后台任务"""

    @pytest.mark.asyncio
    async def test_no_worker_id_returns(self):
        node = make_node()
        node.state.heartbeat = AsyncMock()
        await node.start_background_tasks()
        node.state.heartbeat.start.assert_not_called()

    @pytest.mark.asyncio
    async def test_starts_all_tasks(self):
        node = make_node()
        state = node.state
        state.worker_id = 'worker-1'
        state.heartbeat = Mock()
        state.heartbeat.start = AsyncMock(return_value=Mock())
        state.messenger = AsyncMock()
        state.failover = Mock()
        state.coordinated_shutdown_enabled = True
        state.dynamic_config = Mock()

        await node.start_background_tasks()

        state.heartbeat.start.assert_awaited_once()
        state.messenger.start.assert_awaited_once()
        state.messenger.subscribe.assert_any_await('control', node.on_control_message)
        state.messenger.subscribe.assert_any_await('config', node.on_config_message)
        # CLU-05：failover 与 leader 协调退出共用一个维护循环
        assert state.maintenance_task is not None
        assert state.failover_task is None
        assert state.leader_shutdown_task is None

        # 清理后台任务
        state.maintenance_task.cancel()
        await asyncio.gather(state.maintenance_task, return_exceptions=True)


class TestControlAndConfigMessages:
    """控制消息与配置消息处理"""

    @pytest.mark.asyncio
    async def test_pause_resume_shutdown(self):
        node = make_node()
        await node.on_control_message({'action': 'pause'})
        assert node.state.paused is True
        assert node.paused is True
        await node.on_control_message({'action': 'resume'})
        assert node.state.paused is False
        await node.on_control_message({'action': 'shutdown'})
        assert node.hooks.running is False
        # 人工 shutdown 关闭原因记为 shutdown（与轮询 control:state 路径一致）
        assert node.hooks.stop_reasons == ['shutdown']
        await node.on_control_message({'action': 'unknown'})

    @pytest.mark.asyncio
    async def test_rate_limit_message(self):
        node = make_node(scheduler=Mock())
        node.state.rate_limiter = AsyncMock()
        await node.on_config_message(
            {'action': 'rate_limit', 'domain': 'x.com', 'rate': 5}
        )
        # 先清旧覆盖再设置（未带 capacity 时回到默认桶容量）
        node.state.rate_limiter.remove_rate.assert_awaited_once_with('x.com')
        node.state.rate_limiter.set_rate.assert_awaited_once_with('x.com', 5.0, None)

    @pytest.mark.asyncio
    async def test_seed_urls_message(self):
        scheduler = Mock()
        scheduler.enqueue_request = AsyncMock()
        node = make_node(scheduler=scheduler)
        node.state.dynamic_config = AsyncMock()
        node.state.dynamic_config.pop_seed_urls = AsyncMock(
            return_value=['http://a.com', 'http://b.com']
        )
        await node.on_config_message({'action': 'seed_urls'})
        assert scheduler.enqueue_request.await_count == 2
        assert len(node.hooks.enqueued) == 2


class TestLeaderLock:
    """Leader 锁获取/释放"""

    @pytest.mark.asyncio
    async def test_acquire_no_lock_returns_false(self):
        node = make_node()
        node.state.leader_lock = None
        assert await node.try_acquire_leader_lock(30) is False

    @pytest.mark.asyncio
    async def test_acquire_extend_success(self):
        node = make_node()
        lock = Mock()
        lock.acquired = True
        lock.holder_id = 'me'
        lock.extend = AsyncMock(return_value=True)
        node.state.leader_lock = lock
        assert await node.try_acquire_leader_lock(30) is True
        lock.extend.assert_awaited_once_with(30)

    @pytest.mark.asyncio
    async def test_acquire_fresh(self):
        node = make_node()
        lock = Mock()
        lock.acquired = False
        lock.acquire = AsyncMock(return_value='lock-token')
        node.state.leader_lock = lock
        assert await node.try_acquire_leader_lock(30) is True
        lock.acquire.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_acquire_exception_returns_false(self):
        node = make_node()
        lock = Mock()
        lock.acquired = False
        lock.acquire = AsyncMock(side_effect=RuntimeError('redis down'))
        node.state.leader_lock = lock
        assert await node.try_acquire_leader_lock(30) is False

    @pytest.mark.asyncio
    async def test_release_no_lock(self):
        node = make_node()
        node.state.leader_lock = None
        await node.release_leader_lock()  # 不抛异常即可

    @pytest.mark.asyncio
    async def test_release_calls_release(self):
        node = make_node()
        lock = Mock()
        lock.release = AsyncMock()
        node.state.leader_lock = lock
        await node.release_leader_lock()
        lock.release.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_release_swallows_exception(self):
        node = make_node()
        lock = Mock()
        lock.release = AsyncMock(side_effect=RuntimeError('boom'))
        node.state.leader_lock = lock
        await node.release_leader_lock()  # 不抛异常即可


def _idle_scheduler(idle=True):
    scheduler = Mock()
    scheduler.async_idle = AsyncMock(return_value=idle)
    return scheduler


class TestLeaderShutdownConditions:
    """协调退出条件检查"""

    @pytest.mark.asyncio
    async def test_start_requests_source_not_exhausted(self):
        node = make_node()
        node.hooks.seeds_done = False
        assert await node.check_leader_shutdown_conditions() is False

    @pytest.mark.asyncio
    async def test_queue_not_empty(self):
        node = make_node(scheduler=_idle_scheduler(False))
        assert await node.check_leader_shutdown_conditions() is False

    @pytest.mark.asyncio
    async def test_inflight_pending(self):
        """本 Worker 仍有在途请求（hooks.inflight_count() > 0）时不是空闲"""
        node = make_node()
        node.hooks.pending = 1
        assert await node.check_leader_shutdown_conditions() is False

    @pytest.mark.asyncio
    async def test_worker_still_processing(self):
        node = make_node(scheduler=_idle_scheduler())
        node.state.worker_id = 'me'
        registry = Mock()
        registry.get_active_workers = AsyncMock(
            return_value=[
                {'id': 'me', 'tasks_processing': 0},
                {'id': 'other', 'tasks_processing': 2},
            ]
        )
        node.state.registry = registry
        assert await node.check_leader_shutdown_conditions() is False

    @pytest.mark.asyncio
    async def test_registry_error_returns_false(self):
        node = make_node(scheduler=_idle_scheduler())
        registry = Mock()
        registry.get_active_workers = AsyncMock(side_effect=RuntimeError('redis down'))
        node.state.registry = registry
        assert await node.check_leader_shutdown_conditions() is False

    @pytest.mark.asyncio
    async def test_all_idle_returns_true(self):
        node = make_node(scheduler=_idle_scheduler())
        node.state.worker_id = 'me'
        registry = Mock()
        registry.get_active_workers = AsyncMock(
            return_value=[
                {'id': 'me', 'tasks_processing': 0},
                {'id': 'other', 'tasks_processing': 0},
            ]
        )
        node.state.registry = registry
        # 2s 重检等待：接受真实 sleep
        assert await node.check_leader_shutdown_conditions() is True


class TestStopAndDrain:
    """优雅关闭与在途请求 drain"""

    @pytest.mark.asyncio
    async def test_stop_no_worker_id(self):
        node = make_node()
        await node.stop()

    @pytest.mark.asyncio
    async def test_stop_full_path(self):
        node = make_node()
        state = node.state
        state.worker_id = 'worker-1'
        state.registry = AsyncMock()
        state.messenger = AsyncMock()
        state.heartbeat = AsyncMock()
        await node.stop()
        state.registry.update_status.assert_awaited_once()
        state.messenger.stop.assert_awaited_once()
        state.heartbeat.stop.assert_awaited_once()
        state.registry.deregister.assert_awaited_once_with('worker-1')

    @pytest.mark.asyncio
    async def test_drain_no_inflight(self):
        node = make_node()
        await node.drain()

    @pytest.mark.asyncio
    async def test_drain_completes_tasks(self):
        node = make_node()

        async def slow():
            await asyncio.sleep(0.01)

        task = asyncio.create_task(slow())
        node.hooks.tasks.append(task)
        await node.drain()
        assert task.done()

    @pytest.mark.asyncio
    async def test_drain_timeout_cancels(self):
        node = make_node({'CLUSTER_GRACEFUL_SHUTDOWN_TIMEOUT': 1})

        async def slow():
            await asyncio.sleep(10)

        task = asyncio.create_task(slow())
        node.hooks.tasks.append(task)
        await node.drain()
        assert task.done()
        assert task.cancelled()


class TestFailoverLoop:
    """故障检测循环（单轮迭代）"""

    @pytest.mark.asyncio
    async def test_loop_with_dead_workers(self):
        node = make_node()
        state = node.state
        state.failover = Mock()
        state.failover.failover_interval = 0.01

        async def check_and_recover():
            node.hooks.running = False  # 单轮后退出
            return {'dead_workers': 2}

        state.failover.check_and_recover = check_and_recover
        node.inc_stats_counter = Mock()
        await node.failover_loop()
        node.inc_stats_counter.assert_called_once_with(
            'cluster/worker/heartbeat_lost', 2
        )

    @pytest.mark.asyncio
    async def test_loop_exception_continues(self):
        node = make_node()
        state = node.state
        state.failover = Mock()
        state.failover.failover_interval = 0.01
        calls = {'n': 0}

        async def check_and_recover():
            calls['n'] += 1
            if calls['n'] == 1:
                raise RuntimeError('boom')
            node.hooks.running = False
            return {}

        state.failover.check_and_recover = check_and_recover
        await node.failover_loop()
        assert calls['n'] == 2


class TestLeaderShutdownLoop:
    """Leader 协调退出循环"""

    @pytest.mark.asyncio
    async def test_no_dynamic_config_returns(self):
        node = make_node()
        node.state.dynamic_config = None
        await node.leader_shutdown_loop()

    @pytest.mark.asyncio
    async def test_shutdown_path(self):
        node = make_node()
        state = node.state
        state.dynamic_config = AsyncMock()
        state.dynamic_config.get_control_state = AsyncMock(return_value='running')
        state.dynamic_config._announce_finished = AsyncMock()
        state.leader_lock = Mock()
        state.leader_lock.is_holder = AsyncMock(return_value=True)

        node.try_acquire_leader_lock = AsyncMock(return_value=True)
        node.check_leader_shutdown_conditions = AsyncMock(return_value=True)

        await node.leader_shutdown_loop()

        state.dynamic_config._announce_finished.assert_awaited_once_with()
        state.dynamic_config.shutdown_cluster.assert_not_awaited()
        assert node.hooks.running is False

    @pytest.mark.asyncio
    async def test_control_state_shutdown_breaks(self):
        node = make_node()
        state = node.state
        state.dynamic_config = AsyncMock()
        state.dynamic_config.get_control_state = AsyncMock(return_value='shutdown')
        state.leader_lock = Mock()
        state.leader_lock.is_holder = AsyncMock(return_value=True)
        node.try_acquire_leader_lock = AsyncMock(return_value=True)

        await node.leader_shutdown_loop()

        assert node.hooks.running is False

    @pytest.mark.asyncio
    async def test_fenced_leader_aborts_shutdown(self):
        """fencing 校验失败（陈旧 Leader）时不得广播关闭"""
        node = make_node()
        state = node.state
        state.dynamic_config = AsyncMock()
        state.dynamic_config.get_control_state = AsyncMock(return_value='running')
        state.dynamic_config._announce_finished = AsyncMock()
        state.leader_lock = Mock()
        state.leader_lock.is_holder = AsyncMock(return_value=False)
        node.try_acquire_leader_lock = AsyncMock(return_value=True)
        node.check_leader_shutdown_conditions = AsyncMock(return_value=True)

        await node.leader_shutdown_loop()

        state.dynamic_config._announce_finished.assert_not_awaited()
        assert node.hooks.running is False


class TestClusterMixinShim:
    """ClusterMixin 弃用 shim：方法委托 self._cluster_node 并发 DeprecationWarning（2.0 删除）"""

    def _mixin(self):
        class _Legacy(ClusterMixin):
            pass

        obj = _Legacy()
        obj._cluster_node = make_node()
        return obj

    @pytest.mark.asyncio
    async def test_shim_delegates_to_cluster_node(self):
        obj = self._mixin()
        with pytest.warns(DeprecationWarning, match='ClusterNode.on_control_message'):
            await obj._on_control_message({'action': 'pause'})
        assert obj._cluster_node.state.paused is True

        lock = Mock()
        lock.release = AsyncMock()
        obj._cluster_node.state.leader_lock = lock
        with pytest.warns(DeprecationWarning, match='release_leader_lock'):
            await obj._release_leader_lock()
        lock.release.assert_awaited_once()

    def test_shim_without_cluster_node_raises(self):
        class _Legacy(ClusterMixin):
            pass

        obj = _Legacy()
        with pytest.warns(DeprecationWarning):
            with pytest.raises(AttributeError, match='_cluster_node'):
                obj._init_cluster()
