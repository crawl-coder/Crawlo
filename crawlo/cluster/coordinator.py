#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""
集群协调：状态容器、Stream ACK 原语与 1.x 兼容 shim

1.8 起（CLU-03）集群协调由 ``crawlo.core.cluster_node.ClusterNode`` 实现，Engine 以组合方式
持有它（``engine._cluster_node``），不再继承 ``ClusterMixin``。本模块保留：

- ``ClusterState``：集群组件状态容器（ClusterNode 的 ``state``）；
- ``ack_stream_message``：分布式 ACK/NACK 原语（不依赖 Engine）；
- ``_ack_message``：旧的"以 engine 为参数"的 ACK 入口（读 ``engine._cluster_state``）；
- ``ClusterMixin``：弃用 shim，方法委托 ``self._cluster_node`` 并发 DeprecationWarning，2.0 删除；
- ``LEGACY_METHODS`` / ``LEGACY_ATTRS``：旧下划线名 → ClusterNode 新名（Engine 的 ``__getattr__``
  转发与 ClusterMixin shim 共用这一份映射）。
"""

import logging
import warnings
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

#: 旧的集群方法名（ClusterMixin / DistributedCoordinator / Engine 薄代理）→ ClusterNode 方法名
LEGACY_METHODS: Dict[str, str] = {
    # 生命周期
    '_init_cluster': 'start',
    '_start_cluster_tasks': 'start_background_tasks',
    '_shutdown_cluster': 'stop',
    '_drain_inflight_tasks': 'drain',
    '_apply_worker_id_to_log_file': 'apply_worker_id_to_log_file',
    # leader
    '_leader_shutdown_loop': 'leader_shutdown_loop',
    '_try_acquire_leader_lock': 'try_acquire_leader_lock',
    '_release_leader_lock': 'release_leader_lock',
    '_check_leader_shutdown_conditions': 'check_leader_shutdown_conditions',
    # 消息 / 故障检测
    '_on_control_message': 'on_control_message',
    '_on_config_message': 'on_config_message',
    '_failover_loop': 'failover_loop',
    '_inc_stats_counter': 'inc_stats_counter',
    # 种子锁
    '_list_active_worker_ids': 'list_active_worker_ids',
    '_release_seed_lock': 'release_seed_role',
    '_renew_seed_lock': 'renew_seed_role',
    '_try_acquire_seed_lock_atomic': 'try_acquire_seed_lock_atomic',
    # DistributedCoordinator 薄代理
    '_check_control_state': 'check_control_state',
    '_handle_distributed_idle': 'on_idle',
    '_try_claim_stale_pending': 'claim_stale_pending',
}

#: 旧的 Engine 集群属性名 → ClusterNode 属性名（只读转发）
LEGACY_ATTRS: Dict[str, str] = {
    '_cluster_state': 'state',
    '_seed_lock_key': 'seed_lock_key',
    '_seed_renewal_task': 'seed_renewal_task',
    '_idle_since': 'idle_since',
    '_idle_scan_counter': 'idle_scan_counter',
    '_worker_idle_timeout': 'idle_timeout',
    '_distributed_idle_xclaim_scan_interval': 'xclaim_scan_interval',
    '_distributed_idle_xclaim_min_idle': 'xclaim_min_idle',
    '_distributed_idle_xclaim_batch': 'xclaim_batch',
    '_SEED_LOCK_LUA': 'SEED_LOCK_LUA',
    '_SEED_UNLOCK_LUA': 'SEED_UNLOCK_LUA',
}


def warn_legacy_cluster_name(owner: str, name: str, replacement: str) -> None:
    """旧集群下划线名的统一弃用警告（2.0 删除）"""
    warnings.warn(
        f"{owner}.{name} 已弃用（CLU-03），请改用 ClusterNode.{replacement}"
        "（engine._cluster_node）；旧名将在 2.0 删除",
        DeprecationWarning,
        stacklevel=3,
    )


async def ack_stream_message(
    request,
    *,
    worker_id: Optional[str],
    scheduler,
    success: bool,
    error: Optional[Exception] = None,
    task_tracker=None,
    logger=None,
    stats=None,
    result=None,
) -> None:
    """分布式 ACK/NACK 原语：成功 XACK，失败按错误分类 NACK（``result`` 显式给出时不再分类）。

    非分布式（无 worker_id）、请求没有 Stream 消息 ID、或没有调度器时什么都不做。
    """
    if not worker_id:
        return
    meta = getattr(request, 'meta', None) if request else None
    if not meta:
        return
    message_id = meta.get('__stream_message_id')
    # 注意：必须用 `is None` 而非 `not`，因为 Scheduler 实现了 __len__
    # 当队列为空时 __len__ 返回 0，`not scheduler` 为 True（误判为无 scheduler）
    if not message_id or scheduler is None:
        return

    try:
        if success:
            await scheduler.ack_request(message_id)
        elif result is not None:
            await scheduler.nack_request(message_id, result=result)
        elif task_tracker is not None and error is not None:
            result = task_tracker.classify_error(error)
            await scheduler.nack_request(message_id, result=result)
        else:
            # 无法分类时按 nack_request 的默认结果（RETRY）处理
            await scheduler.nack_request(message_id)
    except Exception as ack_err:
        # ACK 失败会导致任务被重复投递或卡在 PEL，NACK 失败会导致死任务不进死信，
        # 记录警告日志 + 统计计数，便于运维定位问题（不再静默吞错）
        (logger or logging.getLogger(__name__)).warning(
            f"ACK/NACK failed for message {message_id} "
            f"(success={success}, error={ack_err!r})"
        )
        if stats is not None:
            try:
                stats.inc_value('scheduler/ack_failure_count')
            except Exception as _exc:  # nosec B110
                logging.getLogger(__name__).debug("Suppressed exception: %s", _exc)


async def _ack_message(
    request, engine, success: bool, error: Optional[Exception] = None
):
    """旧的分布式 ACK 入口（以 engine 为参数）。

    框架内部已改用 ``ClusterNode.ack``；本函数保留给 1.x 的调用方，读 ``engine._cluster_state``。
    """
    state = engine._cluster_state
    crawler = getattr(engine, 'crawler', None)
    await ack_stream_message(
        request,
        worker_id=state.worker_id,
        scheduler=engine.scheduler,
        success=success,
        error=error,
        task_tracker=state.task_tracker,
        logger=engine.logger,
        stats=getattr(crawler, 'stats', None) if crawler is not None else None,
    )


@dataclass
class ClusterState:
    """集群组件状态容器（ClusterNode.state）。

    将 Engine 的 18 个 _cluster_*/_leader_*/_task_tracker 字段收入此 dataclass。
    """

    registry: Optional[Any] = None  # WorkerRegistry
    heartbeat: Optional[Any] = None  # HeartbeatDaemon
    failover: Optional[Any] = None  # FailoverManager
    lock: Optional[Any] = None  # DistributedLock (for failover)
    progress: Optional[Any] = None  # ProgressAggregator
    monitor: Optional[Any] = None  # ClusterMonitor
    rate_limiter: Optional[Any] = None  # DistributedRateLimiter
    messenger: Optional[Any] = None  # ClusterMessenger
    dynamic_config: Optional[Any] = None  # DynamicConfig
    worker_id: Optional[str] = None  # Worker ID
    heartbeat_task: Optional[Any] = None  # asyncio.Task
    failover_task: Optional[Any] = None  # asyncio.Task
    paused: bool = False  # pause flag from control channel
    redis: Optional[Any] = None  # Redis client
    leader_lock: Optional[Any] = None  # DistributedLock for leader election
    leader_shutdown_task: Optional[Any] = None  # asyncio.Task
    task_tracker: Optional[Any] = None  # TaskTracker
    coordinated_shutdown_enabled: bool = True
    # CLU-05：failover 与 leader 协调退出共用的维护循环（failover_task /
    # leader_shutdown_task 保留字段，默认不再单独启动）
    maintenance_task: Optional[Any] = None  # asyncio.Task


def make_delegating_method(old_name: str) -> Callable:
    """生成 ClusterMixin shim 方法：发弃用警告后委托 ``self._cluster_node`` 的同义方法"""
    new_name = LEGACY_METHODS[old_name]

    def method(self, *args, **kwargs):
        warn_legacy_cluster_name(type(self).__name__, old_name, new_name)
        node = self.__dict__.get('_cluster_node')
        if node is None:
            raise AttributeError(
                f"{type(self).__name__}.{old_name} 需要 self._cluster_node"
                "（ClusterNode）；1.8 起集群逻辑不再由 Mixin 实现"
            )
        return getattr(node, new_name)(*args, **kwargs)

    method.__name__ = old_name
    method.__qualname__ = f"ClusterMixin.{old_name}"
    method.__doc__ = f"已弃用：委托 ``ClusterNode.{new_name}``（2.0 删除）"
    return method


from crawlo.cluster.coordinator_seed import ClusterSeedMixin  # noqa: E402
from crawlo.cluster.coordinator_lifecycle import ClusterLifecycleMixin  # noqa: E402
from crawlo.cluster.coordinator_leader import ClusterLeaderMixin  # noqa: E402
from crawlo.cluster.coordinator_messaging import ClusterMessagingMixin  # noqa: E402


class ClusterMixin(
    ClusterSeedMixin, ClusterLifecycleMixin, ClusterLeaderMixin, ClusterMessagingMixin
):
    """已弃用（CLU-03）：Engine 不再继承本类，集群逻辑由 ClusterNode 实现。

    保留可导入（frozen）；方法委托 ``self._cluster_node`` 并发 DeprecationWarning，2.0 删除。
    """

    # 1.x 的 _check_control_state / _handle_distributed_idle / _try_claim_stale_pending
    # 由 Engine 薄代理提供，这里一并补齐，便于旧子类迁移
    _check_control_state = make_delegating_method('_check_control_state')
    _handle_distributed_idle = make_delegating_method('_handle_distributed_idle')
    _try_claim_stale_pending = make_delegating_method('_try_claim_stale_pending')


__all__ = [
    'ClusterMixin',
    'ClusterState',
    'LEGACY_ATTRS',
    'LEGACY_METHODS',
    'ack_stream_message',
    'make_delegating_method',
    'warn_legacy_cluster_name',
]
