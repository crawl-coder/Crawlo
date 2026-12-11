#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""Backpressure control module

Provides unified backpressure control entry point.

QUE-12（1.8）：「智能背压三件套」——``BackpressureMetricsCollector``（含其数据类
``QueueMetrics``）、``IntelligentBackpressureCalculator``、``BackpressureMonitor``——
在框架内不生效（仅已弃用的 MemoryQueue 会启动它们；QueueManager 构造的计算器没有
metrics_collector，延迟恒为 0），从本包访问时发出 DeprecationWarning，计划 2.0 删除。
框架内部改为直接从子模块导入，不触发警告。
"""

import asyncio
import importlib
import time
import warnings
from typing import TYPE_CHECKING, Optional, Dict, Any

from .interfaces import (
    PressureLevel,
    BackpressureMetrics,
    IBackpressureStrategy,
    BackpressureStrategyConfig,
)
from .strategies import (
    QueueSizeStrategy,
    AdaptiveStrategy,
    CompositeStrategy,
)

if TYPE_CHECKING:
    from .intelligent_calculator import IntelligentBackpressureCalculator


class BackpressureController:
    """
    Backpressure controller

    Manages backpressure strategies, provides concise backpressure control interface.

    Example:
        controller = BackpressureController(
            strategy=QueueSizeStrategy()
        )

        if await controller.should_apply(queue):
            delay = await controller.calculate_delay(queue)
            await asyncio.sleep(delay)
    """

    def __init__(
        self,
        strategy: Optional[IBackpressureStrategy] = None,
        enabled: bool = True,
        intelligent_calculator: Optional['IntelligentBackpressureCalculator'] = None,
    ):
        """
        Initialize controller

        Args:
            strategy: Backpressure strategy
            enabled: Whether to enable backpressure
            intelligent_calculator: Optional smart delay calculator for enhanced precision
        """
        self._strategy = strategy or QueueSizeStrategy()
        self._enabled = enabled
        self._active = False
        self._intelligent_calc = intelligent_calculator

        # Statistics
        self._apply_count = 0
        self._total_delay = 0.0
        self._last_apply_time = 0.0

    @property
    def enabled(self) -> bool:
        """Whether enabled"""
        return self._enabled

    @enabled.setter
    def enabled(self, value: bool) -> None:
        """Set enabled status"""
        self._enabled = value

    @property
    def active(self) -> bool:
        """Whether backpressure is currently being applied"""
        return self._active

    @property
    def strategy(self) -> IBackpressureStrategy:
        """Get current strategy"""
        return self._strategy

    @strategy.setter
    def strategy(self, value: IBackpressureStrategy) -> None:
        """Set strategy"""
        self._strategy = value

    async def should_apply(self, queue) -> bool:
        """
        Determine whether backpressure should be applied

        Args:
            queue: Queue instance

        Returns:
            bool: Whether backpressure should be applied
        """
        if not self._enabled:
            return False

        result = await self._strategy.should_apply(queue)

        if result != self._active:
            self._active = result
            self._last_apply_time = 0.0
            if result:
                self._apply_count += 1

        return result

    async def calculate_delay(self, queue) -> float:
        """
        Calculate backpressure delay

        Args:
            queue: Queue instance

        Returns:
            float: Delay time in seconds
        """
        if not self._enabled:
            return 0.0

        delay = await self._strategy.calculate_delay(queue)

        # 如果有智能计算器，用它增强精度
        if self._intelligent_calc and delay > 0:
            enhanced = await self._intelligent_calc.calculate_delay()
            if enhanced is not None:
                delay = max(delay, enhanced)  # 取最保守值

        if delay > 0:
            self._total_delay += delay

        return delay

    async def wait_for_capacity(self, queue, max_wait: float = 30.0) -> bool:
        """
        Wait for system to have enough capacity

        Args:
            queue: Queue instance
            max_wait: Maximum wait time in seconds

        Returns:
            bool: Whether capacity was successfully waited for
        """
        start_time = time.time()
        wait_time = 0.01

        while await self.should_apply(queue):
            if time.time() - start_time > max_wait:
                return False

            delay = await self.calculate_delay(queue)
            if delay > 0:
                await asyncio.sleep(delay)
            else:
                await asyncio.sleep(wait_time)

            wait_time = min(wait_time * 1.1, 1.0)

        return True

    async def get_metrics(self, queue):
        """
        Get backpressure metrics

        Args:
            queue: Queue instance

        Returns:
            BackpressureMetrics: Metric data
        """
        return await self._strategy.get_metrics(queue)

    def get_stats(self) -> Dict[str, Any]:
        """
        Get statistics

        Returns:
            dict: Statistics
        """
        return {
            'enabled': self._enabled,
            'active': self._active,
            'strategy': self._strategy.name,
            'apply_count': self._apply_count,
            'total_delay': round(self._total_delay, 3),
            'avg_delay': round(self._total_delay / self._apply_count, 3)
            if self._apply_count > 0
            else 0.0,
        }

    def reset(self) -> None:
        """Reset status"""
        self._active = False
        self._strategy.reset()
        self._apply_count = 0
        self._total_delay = 0.0


__all__ = [
    'BackpressureController',
    'PressureLevel',
    'BackpressureMetrics',
    'IBackpressureStrategy',
    'BackpressureStrategyConfig',
    'QueueSizeStrategy',
    'AdaptiveStrategy',
    'CompositeStrategy',
    # QUE-12：智能背压三件套已弃用，不再列入 __all__，仍可经 __getattr__ 访问
]

# 弃用名 -> 定义所在子模块
_DEPRECATED_INTELLIGENT = {
    'BackpressureMetricsCollector': 'metrics_collector',
    'QueueMetrics': 'metrics_collector',
    'IntelligentBackpressureCalculator': 'intelligent_calculator',
    'BackpressureMonitor': 'monitor',
}


def __getattr__(name: str) -> Any:
    submodule = _DEPRECATED_INTELLIGENT.get(name)
    if submodule is not None:
        warnings.warn(
            f"crawlo.queue.backpressure.{name} 已弃用（计划 2.0 删除）：智能背压组件在框架内"
            "不生效，请改用 BackpressureController + QueueSizeStrategy / AdaptiveStrategy",
            DeprecationWarning,
            stacklevel=2,
        )
        return getattr(importlib.import_module(f'{__name__}.{submodule}'), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
