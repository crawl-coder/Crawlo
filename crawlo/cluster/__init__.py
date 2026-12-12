#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
集群管理模块

提供 Worker 注册、心跳检测、故障转移、进度聚合等分布式协调功能。

注意：ClusterMixin / ClusterState 从原 crawlo.core.engine_cluster 迁入并统一导出。
1.8 起（CLU-03）集群协调由 crawlo.core.cluster_node.ClusterNode 实现，Engine 组合持有；
ClusterState 是 ClusterNode 的状态容器，ClusterMixin 仅为弃用 shim（2.0 删除）。
"""

from crawlo.cluster.registry import WorkerRegistry
from crawlo.cluster.heartbeat import HeartbeatDaemon
from crawlo.cluster.lock import DistributedLock
from crawlo.cluster.failover import FailoverManager
from crawlo.cluster.progress import ProgressAggregator
from crawlo.cluster.rate_limiter import DistributedRateLimiter
from crawlo.cluster.monitor import ClusterMonitor
from crawlo.cluster.config import DynamicConfig
from crawlo.cluster.messaging import ClusterMessenger
from crawlo.cluster.coordinator import (
    ClusterMixin,
    ClusterState,
    _ack_message,
)

__all__ = [
    'WorkerRegistry',
    'HeartbeatDaemon',
    'DistributedLock',
    'FailoverManager',
    'ProgressAggregator',
    'DistributedRateLimiter',
    'ClusterMonitor',
    'DynamicConfig',
    'ClusterMessenger',
    # Engine 集群 Mixin / 状态（从 crawlo.core.engine_cluster 迁入）
    'ClusterMixin',
    'ClusterState',
    '_ack_message',
]
