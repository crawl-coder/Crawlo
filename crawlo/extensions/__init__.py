#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
Extensions 模块 — 框架扩展组件

合并原 extension/（单数）和 bot/ 到统一 extensions/ 包。

Subpackages:
- extensions.monitor: 监控扩展（MemoryMonitorExtension / MySQLMonitorExtension / RedisMonitorExtension 等）
- extensions.notifications: 通知系统（原 bot/，FeishuChannel / EmailChannel 等）

Public API:
- ExtensionManager: 扩展管理器（原定义于 extension/__init__.py）
- MemoryMonitorExtension, MySQLMonitorExtension, RedisMonitorExtension
- HealthCheckExtension, LogStats, LogIntervalExtension
- CustomLoggerExtension, RequestRecorderExtension
"""

import functools
import inspect
from typing import Any, Callable, List, Tuple
from pprint import pformat

from crawlo.logging import get_logger
from crawlo.settings.setting_manager import enabled_extensions
from crawlo.utils.misc import load_object
from crawlo.errors import ExtensionInitError
from crawlo.plugin import (
    register_extension,
    unregister_extension,
)


# 扩展钩子：方法名 → 事件（EXT-02：按方法名订阅，均须为 async def）
_HOOKS = (
    ('spider_opened', 'spider_opened'),
    ('spider_closed', 'spider_closed'),
    ('item_successful', 'item_successful'),
    ('item_discard', 'item_discard'),
    ('response_received', 'response_received'),
    ('request_scheduled', 'request_scheduled'),
)


def _adapt_hook(method: Callable) -> Callable:
    """按钩子签名裁剪事件参数：事件以固定的位置参数（item / response / request, spider 等）
    与关键字参数（spider_closed 的 ``reason``）通知，扩展的钩子可以只声明需要的参数。
    签名能接收全部参数（含 ``*args`` / ``**kwargs``）时直接返回原方法。"""
    try:
        params = list(inspect.signature(method).parameters.values())
    except (TypeError, ValueError):
        return method
    if any(p.kind is p.VAR_POSITIONAL for p in params) and any(
        p.kind is p.VAR_KEYWORD for p in params
    ):
        return method
    positional = [
        p for p in params if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
    ]
    var_positional = any(p.kind is p.VAR_POSITIONAL for p in params)
    var_keyword = any(p.kind is p.VAR_KEYWORD for p in params)
    keyword_names = {
        p.name for p in params if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)
    }

    @functools.wraps(method)
    async def adapter(*args: Any, **kwargs: Any) -> Any:
        if not var_positional:
            args = args[: len(positional)]
        if not var_keyword:
            taken = {p.name for p in positional[: len(args)]}
            kwargs = {
                k: v for k, v in kwargs.items() if k in keyword_names and k not in taken
            }
        return await method(*args, **kwargs)

    adapter.__crawlo_hook_of__ = method  # type: ignore[attr-defined]
    return adapter


class ExtensionManager:
    """扩展管理器（EXT-02 契约）

    - 扩展类提供 ``create_instance(crawler)`` 或 ``from_crawler(crawler)``；抛 ``NotConfigured``
      表示未启用；创建后 ``enabled`` 为 False 的实例跳过（不登记、不订阅）；
    - 按方法名订阅钩子（``spider_opened`` / ``spider_closed`` / ``item_successful`` /
      ``item_discard`` / ``response_received`` / ``request_scheduled``），钩子必须是 ``async def``，
      有同名同步方法的扩展在加载时报 ERROR 并跳过（不影响其余扩展）；钩子只需声明自己用到的参数（如 ``spider_closed(self, reason)``）；
    - 订阅幂等：扩展已自行订阅的同一方法不会重复订阅；
    - ``close()``：取消订阅并调用各扩展的 ``close()``（同步或异步），只执行一次；Crawler 关闭时调用。
    """

    def __init__(self, crawler: Any):
        self.crawler = crawler
        self.extensions: List = []
        self._subscriptions: List[Tuple[Callable, str]] = []
        self._closed = False
        # 是否启用只由 EXTENSIONS 决定；显式设置的旧 *_ENABLED 开关仍生效（SET-09，计划 2.0 删除）
        extensions = enabled_extensions(self.crawler.settings)
        self.logger = get_logger(self.__class__.__name__)
        self._add_extensions(extensions)
        self._subscribe_extensions()

    @classmethod
    def create_instance(cls, *args: Any, **kwargs: Any) -> 'ExtensionManager':
        return cls(*args, **kwargs)

    @classmethod
    def from_crawler(cls, crawler: Any) -> 'ExtensionManager':
        return cls(crawler)

    def _build(self, extension_path: str, extension_cls: Any) -> Any:
        factory = getattr(extension_cls, 'create_instance', None) or getattr(
            extension_cls, 'from_crawler', None
        )
        if factory is None:
            raise ExtensionInitError(
                f"Extension '{extension_path}' init failed: "
                "Must have method 'create_instance()' or 'from_crawler()'"
            )
        return factory(self.crawler)

    @staticmethod
    def _sync_hooks(extension: Any) -> List[str]:
        """返回扩展中不是 async def 的钩子方法名"""
        return [
            method_name
            for method_name, _event in _HOOKS
            if getattr(extension, method_name, None) is not None
            and not inspect.iscoroutinefunction(getattr(extension, method_name))
        ]

    def _add_extensions(self, extensions: List[str]) -> None:
        from crawlo.errors import NotConfigured

        enabled_extensions = []

        for extension_path in extensions:
            try:
                extension_cls = load_object(extension_path)
                extension = self._build(extension_path, extension_cls)
                if getattr(extension, 'enabled', True) is False:
                    self.logger.debug(f"Extension '{extension_path}' disabled")
                    continue
                sync_hooks = self._sync_hooks(extension)
                if sync_hooks:
                    # 只跳过该扩展，不影响其余扩展（LogStats / HealthCheck 等）
                    cls_name = type(extension).__name__
                    hooks = ', '.join(f"{cls_name}.{name}" for name in sync_hooks)
                    self.logger.error(
                        f"Extension '{extension_path}' skipped: {hooks} 必须是 async def"
                        "（扩展钩子按方法名订阅为事件处理器，同步方法不会被调用）；"
                        "其余扩展照常加载"
                    )
                    continue
                self.extensions.append(extension)
                enabled_extensions.append(extension_path)
            except NotConfigured as e:
                # 对于未配置启用的扩展，输出 DEBUG 级别日志（配置禁用是正常行为）
                self.logger.debug(f"Extension '{extension_path}' disabled: {e}")
            except ExtensionInitError:
                raise
            except Exception as e:
                self.logger.error(f"Failed to load extension '{extension_path}': {e}")
                raise ExtensionInitError(
                    f"Failed to load extension '{extension_path}': {e}"
                )

        # 只在有启用扩展时打印汇总信息
        if enabled_extensions:
            self.logger.info(f"Enabled extensions: \n{pformat(enabled_extensions)}")

    def _already_subscribed(self, method: Callable, event: str) -> bool:
        receivers = getattr(self.crawler.subscriber, '_subscribers', {}).get(event, {})
        for receiver in receivers:
            if (
                receiver == method
                or getattr(receiver, '__crawlo_hook_of__', None) == method
            ):
                return True
        return False

    def _subscribe_extensions(self) -> None:
        """按方法名把扩展钩子订阅到对应事件（幂等）"""
        subscriber = self.crawler.subscriber
        for extension in self.extensions:
            # 扩展可通过 subscribed_handlers() 声明实际要订阅的方法（EXT-04：
            # 计数下沉后 LogStats 不再订阅逐请求事件）；未声明时按方法是否存在订阅
            declared = getattr(extension, 'subscribed_handlers', None)
            wanted = set(declared()) if callable(declared) else None
            for method_name, event in _HOOKS:
                if wanted is not None and method_name not in wanted:
                    continue
                method = getattr(extension, method_name, None)
                if method is None or self._already_subscribed(method, event):
                    continue
                receiver = _adapt_hook(method)
                subscriber.subscribe(receiver, event=event)
                self.__dict__.setdefault('_subscriptions', []).append((receiver, event))

    async def close(self) -> None:
        """取消订阅并关闭各扩展（只执行一次）"""
        if getattr(self, '_closed', False):
            return
        self._closed = True
        subscriber = getattr(self.crawler, 'subscriber', None)
        if subscriber is not None:
            for receiver, event in getattr(self, '_subscriptions', []):
                subscriber.unsubscribe(receiver, event=event)
        self.__dict__.pop('_subscriptions', None)
        for extension in self.extensions:
            closer = getattr(extension, 'close', None)
            if not callable(closer):
                continue
            try:
                result = closer()
                if inspect.isawaitable(result):
                    await result
            except Exception as e:
                self.logger.warning(
                    f"Extension {type(extension).__name__}.close() failed: {e}"
                )


# ── 延迟导出扩展类（支持短路径：crawlo.extensions.LogIntervalExtension）──
def __getattr__(name):
    _MAPPING = {
        'LogIntervalExtension': 'crawlo.extensions.log_interval',
        'LogStats': 'crawlo.extensions.log_stats',
        'CustomLoggerExtension': 'crawlo.extensions.logging',
        'MemoryMonitorExtension': 'crawlo.extensions.monitor.memory',
        'MySQLMonitorExtension': 'crawlo.extensions.monitor.mysql',
        'RedisMonitorExtension': 'crawlo.extensions.monitor.redis',
        'HealthCheckExtension': 'crawlo.extensions.health_check',
        'RequestRecorderExtension': 'crawlo.extensions.request_recorder',
        'EventloopLagProbe': 'crawlo.extensions.eventloop_lag',
    }
    if name in _MAPPING:
        import importlib

        mod = importlib.import_module(_MAPPING[name])
        cls = getattr(mod, name)
        return cls
    raise AttributeError(f"module '{__name__}' has no attribute '{name}'")


__all__ = [
    'ExtensionManager',
    'register_extension',
    'unregister_extension',
    'LogIntervalExtension',
    'LogStats',
    'CustomLoggerExtension',
    'MemoryMonitorExtension',
    'MySQLMonitorExtension',
    'RedisMonitorExtension',
    'HealthCheckExtension',
    'RequestRecorderExtension',
    'EventloopLagProbe',
]
