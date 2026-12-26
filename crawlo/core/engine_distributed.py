#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""
已弃用（CLU-03）：DistributedCoordinator 并入 ``crawlo.core.cluster_node.ClusterNode``

保留类名可导入；构造时发 DeprecationWarning，方法转发到 ``engine._cluster_node`` 的实现，2.0 删除。
经 ``Engine(distributed=...)`` / ``distributed_cls`` / ``ENGINE_DISTRIBUTED_CLASS`` 注入的子类若覆盖了
``check_control_state`` / ``handle_distributed_idle`` / ``try_claim_stale_pending``，ClusterNode 仍会调用它们。
"""

from __future__ import annotations

import warnings
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from crawlo.core.cluster_node import ClusterNode
    from crawlo.core.engine import Engine


class DistributedCoordinator:
    """已弃用：分布式协调已并入 ClusterNode（``engine._cluster_node``），2.0 删除。"""

    def __init__(self, engine: "Engine"):
        warnings.warn(
            "DistributedCoordinator 已弃用（CLU-03），分布式协调已并入 "
            "crawlo.core.cluster_node.ClusterNode（engine._cluster_node）；2.0 删除",
            DeprecationWarning,
            stacklevel=2,
        )
        self.engine = engine

    @property
    def _node(self) -> "ClusterNode":
        return self.engine._cluster_node

    async def check_control_state(self) -> bool:
        return await self._node._check_control_state()

    async def handle_distributed_idle(self, idle_count: int) -> bool:
        return await self._node._on_idle(idle_count)

    async def try_claim_stale_pending(self) -> int:
        return await self._node._claim_stale_pending()

    def _inc_stats_counter(self, key: str, count: int = 1) -> None:
        self._node.inc_stats_counter(key, count)


__all__ = ['DistributedCoordinator']
