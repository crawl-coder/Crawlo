#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
队列背压配置 Mixin

提供 QueueManager 的背压控制相关方法。
"""


class QueueBackpressureMixin:
    """队列背压配置混入类"""

    def _apply_redis_backpressure_config(self):
        """应用Redis队列的背压配置（用于AUTO模式）"""
        self._apply_backpressure_config('REDIS', 'Redis')

    def _apply_memory_backpressure_config(self):
        """应用内存队列的背压配置（用于AUTO模式或降级场景）"""
        self._apply_backpressure_config('MEMORY', 'Memory')

    def _apply_backpressure_config(self, prefix: str, label: str):
        """按队列类型更新 QueueConfig 的容量与背压参数（读取逻辑只在
        :func:`crawlo.queue.config.backpressure_config` 一处，SET-09）"""
        from crawlo.queue.config import backpressure_config

        settings = (
            self.config.settings  # type: ignore
            if hasattr(self.config, 'settings') and self.config.settings  # type: ignore
            else {}
        )
        cfg = backpressure_config(settings, prefix)
        self.config.max_queue_size = cfg['max_queue_size']  # type: ignore
        self.config.backpressure_ratio = cfg['backpressure_ratio']  # type: ignore
        self.config.backpressure_delay_base = cfg['backpressure_delay_base']  # type: ignore
        self.config.backpressure_delay_max = cfg['backpressure_delay_max']  # type: ignore
        if hasattr(self.config, 'extra_config') and self.config.extra_config:  # type: ignore
            extra = self.config.extra_config  # type: ignore
            extra['backpressure_warning_threshold'] = cfg[
                'backpressure_warning_threshold'
            ]
            extra['backpressure_critical_threshold'] = cfg[
                'backpressure_critical_threshold'
            ]

        self.logger.debug(  # type: ignore
            f"Applied {label} backpressure config: "
            f"max_size={self.config.max_queue_size}, "  # type: ignore
            f"ratio={self.config.backpressure_ratio}, "  # type: ignore
            f"delay_base={self.config.backpressure_delay_base}s, "  # type: ignore
            f"delay_max={self.config.backpressure_delay_max}s"  # type: ignore
        )

        # 重要：重新创建背压控制器以应用新配置
        self._recreate_backpressure_controller()

    def _recreate_backpressure_controller(self):
        """
        重新创建背压控制器以应用更新后的配置

        当AUTO模式检测到Redis可用或不可用时，会更新self.config的背压参数，
        需要重新创建背压控制器才能使新配置生效。
        """
        from crawlo.queue.backpressure import (
            BackpressureController,
            QueueSizeStrategy,
            BackpressureStrategyConfig,
        )
        from crawlo.utils.misc import safe_get_config

        # 获取背压策略类型配置
        strategy_type = safe_get_config(
            self.config.settings,  # type: ignore
            'BACKPRESSURE_STRATEGY',
            'queue_size',
        )

        # 使用更新后的配置创建新的策略配置
        bp_config = BackpressureStrategyConfig(
            threshold=self.config.backpressure_ratio,  # type: ignore
            base_delay=self.config.backpressure_delay_base,  # type: ignore
            max_delay=self.config.backpressure_delay_max,  # type: ignore
        )

        # 根据配置创建对应策略
        if strategy_type == 'adaptive':
            from crawlo.queue.backpressure import AdaptiveStrategy

            strategy = AdaptiveStrategy(config=bp_config)
        elif strategy_type == 'composite':
            from crawlo.queue.backpressure import CompositeStrategy

            strategy = CompositeStrategy([QueueSizeStrategy(config=bp_config)])
        else:  # 默认使用queue_size策略
            strategy = QueueSizeStrategy(config=bp_config)

        # 创建新的背压控制器
        self._backpressure_controller = BackpressureController(  # type: ignore
            strategy=strategy, enabled=True
        )

        self._backpressure_strategy_type = strategy_type  # type: ignore

        self.logger.info(  # type: ignore
            f"Backpressure controller recreated with strategy: {strategy_type} "
            f"(threshold: {bp_config.threshold:.0%}, "
            f"base_delay: {bp_config.base_delay}s, "
            f"max_delay: {bp_config.max_delay}s)"
        )
