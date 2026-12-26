#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
PeriodicExtension — 周期性扩展的基类（EXT-03）
=============================================

替代 ``BaseMonitorExtension`` 的内核（``BaseMonitorExtension`` 保留为本类的别名）：

- **每个 crawler 一个实例**：不再经进程级 ``MonitorManager`` 去重。此前同一进程中只有第一个
  crawler 的监控在运行；调度器模式下实例保持注册、``crawler`` / ``logger`` 被置 None，
  第二个及以后的 job 中全部监控不运行（[07 BUG-4]）。
- **普通的强引用**：crawler 结束时 ExtensionManager 被释放，引用链自然断开，不再需要
  ``WeakBound``、``logger=None`` 等补丁。
- **生命周期**：``spider_opened`` 时启动 ``_run()``（每 ``interval`` 秒调用一次 ``tick()``）；
  ``spider_closed`` / ``close()`` 时取消并等待任务结束，然后**同步等待**一次 ``final_tick()``
  （此前"最终报告"被安排成后台任务，执行时 logger 已被置 None，从不输出，[07 BUG-3]）。

子类二选一：实现 ``async tick()``（推荐），或沿用旧写法实现自带循环的 ``_monitor_loop()``。
"""

from __future__ import annotations

import asyncio
from typing import Any, List, Optional, Tuple

from crawlo.errors import NotConfigured
from crawlo.event import CrawlerEvent
from crawlo.logging import get_logger


class PeriodicExtension:
    """周期性扩展基类

    类属性：
        config_key: 启用开关的配置键（空表示总是启用）
        default_enabled: 未配置时是否启用
        interval: ``tick()`` 的间隔（秒）
        extra_events: 额外订阅的事件 ``[(方法名, 事件), ...]``（标准钩子由 ExtensionManager 按方法名订阅）
        monitor_id: 兼容旧代码的标识（不再用于进程级去重）
    """

    monitor_id: str = ''
    config_key: str = ''
    default_enabled: bool = False
    interval: float = 60.0
    extra_events: List[Tuple[str, CrawlerEvent]] = []

    def __init__(self, crawler: Any):
        self._crawler = crawler
        self._settings = getattr(crawler, 'settings', None)
        self.logger = get_logger(self.__class__.__name__)
        self.task: Optional[asyncio.Task] = None
        self.enabled: bool = True
        self._stopped = False

    # crawler / settings 保持为属性（frozen 签名）；普通强引用
    @property
    def crawler(self) -> Any:
        return self._crawler

    @crawler.setter
    def crawler(self, value: Any) -> None:
        self._crawler = value

    @property
    def settings(self) -> Any:
        return self._settings

    @settings.setter
    def settings(self, value: Any) -> None:
        self._settings = value

    # ---- 创建 ----

    @classmethod
    def create_instance(cls, crawler: Any) -> 'PeriodicExtension':
        if cls.config_key and not crawler.settings.get_bool(
            cls.config_key, cls.default_enabled
        ):
            raise NotConfigured(f"{cls.__name__}: {cls.config_key} is not enabled")
        instance = cls(crawler)
        cls._subscribe_events(crawler, instance)
        return instance

    @classmethod
    def from_crawler(cls, crawler: Any) -> 'PeriodicExtension':
        return cls.create_instance(crawler)

    @classmethod
    def _subscribe_events(cls, crawler: Any, instance: 'PeriodicExtension') -> None:
        """订阅 ``extra_events``（spider_opened / spider_closed 等标准钩子由 ExtensionManager 订阅）"""
        for method_name, event in cls.extra_events:
            method = getattr(instance, method_name, None)
            if method is not None:
                crawler.subscriber.subscribe(method, event=event)

    # ---- 生命周期 ----

    def _has_loop(self) -> bool:
        cls = type(self)
        return (
            cls.tick is not PeriodicExtension.tick
            or cls._monitor_loop is not PeriodicExtension._monitor_loop
        )

    async def spider_opened(self) -> None:
        if not self.enabled or self._stopped or not self._has_loop():
            return
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._run())
            self.logger.debug(f"{self.__class__.__name__} started (id={id(self)}).")

    async def spider_closed(self, reason: Any = None, **kwargs: Any) -> None:
        await self._stop()

    async def close(self) -> None:
        await self._stop()

    async def _stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        task, self.task = self.task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        try:
            self._on_spider_closed_cleanup()
        except Exception as e:
            self.logger.debug(f"{self.__class__.__name__} cleanup failed: {e}")
        if self.enabled:
            try:
                await self.final_tick()
            except Exception as e:
                self.logger.warning(
                    f"{self.__class__.__name__} final report failed: {e}"
                )

    async def _run(self) -> None:
        if type(self)._monitor_loop is not PeriodicExtension._monitor_loop:
            await self._monitor_loop()  # 旧写法：子类自带循环
            return
        while True:
            await asyncio.sleep(self.interval)
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.logger.error(f"{self.__class__.__name__}.tick() failed: {e}")

    # ---- 子类覆盖 ----

    async def tick(self) -> None:
        """每 ``interval`` 秒调用一次"""

    async def final_tick(self) -> None:
        """关闭时调用一次（任务已停止，logger 仍可用）"""

    async def _monitor_loop(self) -> None:
        """旧写法：自带循环的监控协程（实现了它就不再调用 tick()）"""

    def _on_spider_closed_cleanup(self) -> None:
        """旧写法：关闭时的同步清理钩子"""

    def _cancel_task(self) -> None:
        """兼容旧代码：同步取消任务（不等待）"""
        if self.task is not None:
            self.task.cancel()
            self.task = None

    @property
    def is_scheduler_mode(self) -> bool:
        """兼容旧代码；1.8 起不再区分调度器模式"""
        settings = self.settings
        return bool(settings and settings.get_bool('_INTERNAL_SCHEDULER_TASK', False))


__all__ = ['PeriodicExtension']
