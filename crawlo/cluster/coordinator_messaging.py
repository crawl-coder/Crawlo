#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""ClusterMixin 消息/故障子 Mixin（弃用 shim）

1.8 起（CLU-03）实现迁至 ``crawlo.core.cluster_node.ClusterNode``；本模块只保留弃用 shim：
方法发 DeprecationWarning 后委托 ``self._cluster_node``，2.0 删除。
"""

from crawlo.cluster.coordinator import make_delegating_method


class ClusterMessagingMixin:
    """已弃用：委托 ClusterNode（2.0 删除）"""

    _on_control_message = make_delegating_method('_on_control_message')
    _on_config_message = make_delegating_method('_on_config_message')
    _failover_loop = make_delegating_method('_failover_loop')
    _inc_stats_counter = make_delegating_method('_inc_stats_counter')


__all__ = ['ClusterMessagingMixin']
