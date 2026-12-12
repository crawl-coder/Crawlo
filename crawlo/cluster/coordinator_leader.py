#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""ClusterMixin Leader 子 Mixin（弃用 shim）

1.8 起（CLU-03）实现迁至 ``crawlo.core.cluster_node.ClusterNode``；本模块只保留弃用 shim：
方法发 DeprecationWarning 后委托 ``self._cluster_node``，2.0 删除。
"""

from crawlo.cluster.coordinator import make_delegating_method


class ClusterLeaderMixin:
    """已弃用：委托 ClusterNode（2.0 删除）"""

    _leader_shutdown_loop = make_delegating_method('_leader_shutdown_loop')
    _try_acquire_leader_lock = make_delegating_method('_try_acquire_leader_lock')
    _release_leader_lock = make_delegating_method('_release_leader_lock')
    _check_leader_shutdown_conditions = make_delegating_method(
        '_check_leader_shutdown_conditions'
    )


__all__ = ['ClusterLeaderMixin']
