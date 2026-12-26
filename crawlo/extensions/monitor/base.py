"""
Base Monitor Extension（兼容名）
================================
1.8 起监控扩展的内核是 :class:`crawlo.extensions.base.PeriodicExtension`（EXT-03）：
每个 crawler 一个实例、普通强引用、关闭时同步输出最终报告；不再经进程级 MonitorManager
去重，也不再区分调度器模式（修 [07 BUG-3] / [07 BUG-4]）。

``BaseMonitorExtension`` 保留为 ``PeriodicExtension`` 的别名，``monitor_id`` / ``config_key`` /
``default_enabled`` / ``extra_events`` / ``_monitor_loop()`` / ``_on_spider_closed_cleanup()``
继续生效。
"""

from crawlo.extensions.base import PeriodicExtension

BaseMonitorExtension = PeriodicExtension

__all__ = ['BaseMonitorExtension', 'PeriodicExtension']
