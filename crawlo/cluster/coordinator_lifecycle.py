#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""ClusterMixin 生命周期子 Mixin（弃用 shim）

1.8 起（CLU-03）实现迁至 ``crawlo.core.cluster_node.ClusterNode``；本模块只保留弃用 shim：
方法发 DeprecationWarning 后委托 ``self._cluster_node``，2.0 删除。
"""

from crawlo.cluster.coordinator import make_delegating_method


class ClusterLifecycleMixin:
    """已弃用：委托 ClusterNode（2.0 删除）"""

    _init_cluster = make_delegating_method('_init_cluster')
    _apply_worker_id_to_log_file = make_delegating_method(
        '_apply_worker_id_to_log_file'
    )
    _start_cluster_tasks = make_delegating_method('_start_cluster_tasks')
    _shutdown_cluster = make_delegating_method('_shutdown_cluster')
    _drain_inflight_tasks = make_delegating_method('_drain_inflight_tasks')


__all__ = ['ClusterLifecycleMixin']
