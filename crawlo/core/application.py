#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
Application / ApplicationContext — 一次运行的上下文
===================================================

``Application``（BOOT-03）：一次运行的上下文，持有 ``settings`` 与共享资源，``close()`` 统一释放。
``CrawlerProcess`` 每实例创建并持有一个 Application，配置互不共享（修 [02 BUG-12]；
``LEGACY_SHARED_SETTINGS=True`` 恢复所有无参 ``CrawlerProcess()`` 共享同一配置对象）。

``Application.default()`` 是进程默认实例，旧入口通过兼容视图访问它：
    - ``get_global_context()``   → ``Application.default().context``
    - ``initialize_framework()`` → ``Application.default().settings`` 的来源（框架初始化得到的全局配置）
    - ``reset_global_context()`` / ``set_global_context()`` 用于测试隔离和高级用例

``ApplicationContext`` 由三个内聚子上下文组合而成（扩展 / 通知 / 监控 / Redis 池等私有状态，
迁出见 BOOT-05）：
    - RegistryContext      核心注册表
    - NotificationContext  Bot 通知
    - RuntimeContext       框架管理器 + MCP/工具 + 通用

DI 容器 ``default_container`` / ``Container`` / ``inject`` / ``Scope`` / ``create_context``
1.8 起弃用（访问时发出 DeprecationWarning，2.0 删除），框架内部不再读写容器；
构造 ``ApplicationContext()`` 也不再改写全局容器（修 [02 BUG-3/BUG-4/BUG-7]）。
"""

from __future__ import annotations

import asyncio
import enum
import functools
import inspect
import threading
import traceback
import uuid
import warnings
from dataclasses import dataclass, field
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Optional,
    Set,
    Type,
    TypeVar,
    TYPE_CHECKING,
    get_type_hints,
)

from crawlo.logging import get_logger

if TYPE_CHECKING:
    from crawlo.spider.spider import Spider
    from crawlo.core.component_registry import ComponentRegistry
    from crawlo.core.initialization.registry import InitializerRegistry
    from crawlo.crawler._framework import CrawloFramework
    from crawlo.extensions.notifications.core.notifier import NotificationDispatcher
    from crawlo.extensions.notifications.core.handlers import CrawlerNotificationHandler
    from crawlo.extensions.notifications.templates.manager import MessageTemplateManager
    from crawlo.extensions.notifications.monitoring.templates import (
        ResourceMonitorTemplateManager,
    )
    from crawlo.extensions.notifications.utils.deduplicator import MessageDeduplicator
    from crawlo.extensions.notifications.channels.dingtalk import DingTalkChannel
    from crawlo.extensions.notifications.channels.feishu import FeishuChannel
    from crawlo.extensions.notifications.channels.wecom import WeComChannel
    from crawlo.extensions.notifications.channels.email import EmailChannel
    from crawlo.extensions.notifications.channels.sms import SmsChannel
    from crawlo.extensions.monitor.monitor_manager import MonitorManager
    from crawlo.extensions.monitor.performance_monitor import PerformanceMonitor
    from crawlo.mcp.quick_fetcher import QuickFetcher
    from crawlo.utils.errors.error_handler import ErrorHandler
    from crawlo.utils.redis.pool import GlobalRedisManager
    from crawlo.core.initialization.core import CoreInitializer
    from crawlo.settings.setting_manager import SettingManager


# 1.8 起弃用的 DI 容器符号不再列入 __all__（星号导入不应触发弃用警告）
__all__ = [
    "Application",
    "RegistryContext",
    "NotificationContext",
    "RuntimeContext",
    "ApplicationContext",
    "register_context_ready_callback",
    "get_global_context",
    "reset_global_context",
    "set_global_context",
    "ContainerResolutionError",
]

# 初始化系统已迁移至 crawlo.core.initialization 子包。
# 以下符号通过模块级 __getattr__ 延迟 re-export，保持
# `from crawlo.core.application import initialize_framework` 向后兼容。
_INITIALIZATION_RE_EXPORTS = frozenset(
    {
        "InitializerRegistry",
        "InitializationContext",
        "CoreInitializer",
        "InitializationPhase",
        "PhaseResult",
        "PhaseDefinition",
        "PHASE_DEFINITIONS",
        "Initializer",
        "BaseInitializer",
        "create_initialization_result",
        "InitializationTimer",
        "get_global_registry",
        "register_initializer",
        "register_phase_function",
        "LoggingInitializer",
        "SettingsInitializer",
        "CoreComponentsInitializer",
        "ExtensionsInitializer",
        "FrameworkStartupLogger",
        "register_built_in_initializers",
        "initialize_framework",
        "is_framework_ready",
        "get_framework_context",
    }
)


# 1.8 起弃用的 DI 容器符号（BOOT-03，[02 B-10]）：访问时发出 DeprecationWarning，2.0 删除
_DEPRECATED_CONTAINER_NAMES = frozenset(
    {"default_container", "Container", "inject", "Scope", "create_context"}
)


def __getattr__(name: str):
    """对已迁出到 crawlo.core.initialization 的符号，延迟导入并返回。

    避免模块加载期触发 initialization 子包的重量级 import 链，
    同时保持 ``from crawlo.core.application import initialize_framework``
    等 23 处外部引用 100% 向后兼容。

    弃用的 DI 容器符号（``default_container`` 等）每次访问都发出 DeprecationWarning，
    不缓存进模块 globals。
    """
    if name in _DEPRECATED_CONTAINER_NAMES:
        warnings.warn(
            f"crawlo.core.application.{name} 已弃用（1.8，BOOT-03），2.0 删除；"
            "框架内部不再使用 DI 容器，请改用 Application.default() / get_global_context()",
            DeprecationWarning,
            stacklevel=2,
        )
        if name == "default_container":
            return _legacy_default_container()
        return _DEPRECATED_CONTAINER_OBJECTS[name]
    if name in _INITIALIZATION_RE_EXPORTS:
        from crawlo.core import initialization as _init

        value = getattr(_init, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module 'crawlo.core.application' has no attribute {name!r}")


@dataclass
class RegistryContext:
    """核心注册表子上下文。"""

    spider_registry: Dict[str, Type['Spider']] = field(default_factory=dict)
    component_registry: Optional['ComponentRegistry'] = None
    initializer_registry: Optional['InitializerRegistry'] = None
    # 1.8 起不再使用（CLI-09：定时任务注册表由 crawlo.commands.registry 自管），保留字段兼容
    job_registry: Optional[Any] = None
    framework: Optional['CrawloFramework'] = None
    components_registered: bool = False


@dataclass
class NotificationContext:
    """Bot 通知子上下文。"""

    notifier: Optional['NotificationDispatcher'] = None
    notifier_lock: Any = field(default_factory=threading.Lock)
    notification_handler: Optional['CrawlerNotificationHandler'] = None
    notification_handler_lock: Any = field(default_factory=threading.Lock)
    template_manager: Optional['MessageTemplateManager'] = None
    resource_monitor_manager: Optional['ResourceMonitorTemplateManager'] = None
    deduplicator: Optional['MessageDeduplicator'] = None
    deduplicator_lock: Any = field(default_factory=threading.Lock)
    bot_config_loaded: bool = False
    dingtalk_channel: Optional['DingTalkChannel'] = None
    feishu_channel: Optional['FeishuChannel'] = None
    wecom_channel: Optional['WeComChannel'] = None
    email_channel: Optional['EmailChannel'] = None
    sms_channel: Optional['SmsChannel'] = None


@dataclass
class RuntimeContext:
    """框架管理器 + MCP/工具 + 通用子上下文。"""

    error_handler_instance: Optional['ErrorHandler'] = None
    performance_monitor: Optional['PerformanceMonitor'] = None
    resource_managers: Dict[str, Any] = field(default_factory=dict)
    _monitor_manager: Optional['MonitorManager'] = None
    quick_fetcher: Optional['QuickFetcher'] = None
    mcp_fetcher: Optional['QuickFetcher'] = None
    mcp_fetcher_lock: Any = field(default_factory=threading.Lock)
    redis_manager: Optional['GlobalRedisManager'] = None
    connection_pools: Dict[str, Any] = field(default_factory=dict)
    queue_error_handler: Optional['ErrorHandler'] = None
    resources: Set[Any] = field(default_factory=set)
    crawlers: Dict[str, Any] = field(default_factory=dict)
    # CoreInitializer 实例挂 ctx（facade 走 ctx，SingletonMeta 兜底）
    initializer: Optional['CoreInitializer'] = None


@dataclass
class ApplicationContext:
    """框架全局状态容器，持有所有组件单例引用，支持上下文隔离。

    组合三个内聚子上下文，旧字段名通过 @property 委托
    保持 100% 向后兼容（外部代码无需修改）。
    """

    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    registries: RegistryContext = field(default_factory=RegistryContext)
    notifications: NotificationContext = field(default_factory=NotificationContext)
    runtime: RuntimeContext = field(default_factory=RuntimeContext)

    def _bind_to_container(self) -> None:
        """把三个子上下文实例 + 已创建的常用单例注册进（已弃用的）DI 容器。

        BOOT-03 起构造 ``ApplicationContext()`` 不再自动调用本方法（此前任何构造都会改写全局
        容器，[02 BUG-4]）；只在用户代码访问弃用的 ``default_container`` 时，由兼容层把
        **默认上下文**同步进容器，保持旧的 ``default_container.resolve(RuntimeContext)`` 等用法可用。

        注册分两层：
        1. 子上下文整体（RegistryContext / NotificationContext / RuntimeContext / ApplicationContext）
        2. 常用直接实例（非 None 的常用单例，如 notifications.notifier / runtime.redis_manager 等）
        """
        default_container = _default_container

        # 1. 子上下文整体（SINGLETON：进程内全局）
        default_container.register_instance(ApplicationContext, self)
        default_container.register_instance(RegistryContext, self.registries)
        default_container.register_instance(NotificationContext, self.notifications)
        default_container.register_instance(RuntimeContext, self.runtime)

        # 2. 直接实例（已存在时注册；延迟创建的组件后续通过 rebind_* 方法补充）
        n = self.notifications
        if n.notifier is not None:
            try:
                from crawlo.extensions.notifications.core.notifier import (
                    NotificationDispatcher,
                )  # noqa: WPS433

                default_container.register_instance(NotificationDispatcher, n.notifier)
            except Exception as e:
                get_logger(__name__).debug("Suppressed exception: %s", e)
        if n.template_manager is not None:
            try:
                from crawlo.extensions.notifications.templates.manager import (
                    MessageTemplateManager,
                )  # noqa: WPS433

                default_container.register_instance(
                    MessageTemplateManager, n.template_manager
                )
            except Exception as e:
                get_logger(__name__).debug("Suppressed exception: %s", e)
        if n.deduplicator is not None:
            try:
                from crawlo.extensions.notifications.utils.deduplicator import (
                    MessageDeduplicator,
                )  # noqa: WPS433

                default_container.register_instance(MessageDeduplicator, n.deduplicator)
            except Exception as e:
                get_logger(__name__).debug("Suppressed exception: %s", e)
        # 5 个 channel 类非 None → 注册
        self._rebind_channel("dingtalk", n.dingtalk_channel)
        self._rebind_channel("feishu", n.feishu_channel)
        self._rebind_channel("wecom", n.wecom_channel)
        self._rebind_channel("email", n.email_channel)
        self._rebind_channel("sms", n.sms_channel)

        r = self.runtime
        if r.error_handler_instance is not None:
            try:
                from crawlo.utils.errors import ErrorHandler  # noqa: WPS433

                default_container.register_instance(
                    ErrorHandler, r.error_handler_instance
                )
            except Exception as e:
                get_logger(__name__).debug("Suppressed exception: %s", e)
        if r.performance_monitor is not None:
            try:
                from crawlo.extensions.monitor.performance_monitor import (
                    PerformanceMonitor,
                )  # noqa: WPS433

                default_container.register_instance(
                    PerformanceMonitor, r.performance_monitor
                )
            except Exception as e:
                get_logger(__name__).debug("Suppressed exception: %s", e)
        if r._monitor_manager is not None:  # noqa: SLF001
            try:
                from crawlo.extensions.monitor.monitor_manager import MonitorManager  # noqa: WPS433

                default_container.register_instance(MonitorManager, r._monitor_manager)  # type: ignore[arg-type]  # noqa: SLF001
            except Exception as e:
                get_logger(__name__).debug("Suppressed exception: %s", e)
        if r.redis_manager is not None:
            try:
                from crawlo.utils.redis.pool import GlobalRedisManager  # noqa: WPS433

                default_container.register_instance(GlobalRedisManager, r.redis_manager)
            except Exception as e:
                get_logger(__name__).debug("Suppressed exception: %s", e)
        if r.initializer is not None:
            try:
                from crawlo.core.initialization.core import CoreInitializer  # noqa: WPS433

                default_container.register_instance(CoreInitializer, r.initializer)
            except Exception as e:
                get_logger(__name__).debug("Suppressed exception: %s", e)

        # registries 侧：已提前创建的核心注册表
        regs = self.registries
        if regs.component_registry is not None:
            try:
                from crawlo.core.component_registry import ComponentRegistry  # noqa: WPS433

                default_container.register_instance(
                    ComponentRegistry, regs.component_registry
                )
            except Exception as e:
                get_logger(__name__).debug("Suppressed exception: %s", e)
        if regs.initializer_registry is not None:
            try:
                from crawlo.core.initialization.registry import (  # noqa: WPS433
                    InitializerRegistry,
                )

                default_container.register_instance(
                    InitializerRegistry, regs.initializer_registry
                )
            except Exception as e:
                get_logger(__name__).debug("Suppressed exception: %s", e)

    # ------------------------------
    # 延迟组件的补充绑定 / 清理
    # ------------------------------

    def _rebind_channel(self, name: str, instance: Any) -> None:
        """把 notification 里的 5 个 channel 实例 rebind 进 container（type → import 动态找）。"""
        if instance is None:
            return
        mapping = {
            "dingtalk": (
                "crawlo.extensions.notifications.channels.dingtalk",
                "DingTalkChannel",
            ),
            "feishu": (
                "crawlo.extensions.notifications.channels.feishu",
                "FeishuChannel",
            ),
            "wecom": ("crawlo.extensions.notifications.channels.wecom", "WeComChannel"),
            "email": ("crawlo.extensions.notifications.channels.email", "EmailChannel"),
            "sms": ("crawlo.extensions.notifications.channels.sms", "SmsChannel"),
        }
        mod_name, cls_name = mapping[name]
        try:
            import importlib as _il

            mod = _il.import_module(mod_name)
            cls = getattr(mod, cls_name)
            _default_container.register_instance(cls, instance)
        except Exception as e:
            get_logger(__name__).debug("Suppressed exception: %s", e)

    def _unbind_from_container(self) -> None:
        """ApplicationContext cleanup 后：从 default_container 移除以 self.id 为 scope_id 的 request bucket。"""
        _default_container.clear(scope_id=self.id)

    # === Spider 注册表方法 ===

    def register_spider(self, name: str, spider_cls: Type['Spider']):
        """注册爬虫"""
        if name in self.registries.spider_registry:
            raise ValueError(f"Spider '{name}' already registered")
        self.registries.spider_registry[name] = spider_cls

    def get_spider(self, name: str) -> Optional[Type['Spider']]:
        """获取爬虫类"""
        return self.registries.spider_registry.get(name)

    def unregister_spider(self, name: str) -> bool:
        """取消注册爬虫"""
        if name in self.registries.spider_registry:
            del self.registries.spider_registry[name]
            return True
        return False

    # === 资源追踪 ===

    def add_resource(self, resource: Any):
        """添加资源追踪"""
        self.runtime.resources.add(resource)

    def remove_resource(self, resource: Any) -> bool:
        """移除资源追踪"""
        if resource in self.runtime.resources:
            self.runtime.resources.discard(resource)
            return True
        return False

    async def cleanup(self):
        """清理上下文资源"""
        logger = get_logger(__name__)
        for resource in list(self.runtime.resources):
            try:
                if hasattr(resource, 'close'):
                    close_method = resource.close
                    if inspect.iscoroutinefunction(close_method):
                        await close_method()
                    else:
                        close_method()
                elif hasattr(resource, 'cleanup'):
                    cleanup_method = resource.cleanup
                    if inspect.iscoroutinefunction(cleanup_method):
                        await cleanup_method()
                    else:
                        cleanup_method()
            except asyncio.CancelledError:
                logger.warning(
                    f"Resource cleanup cancelled for {type(resource).__name__}"
                )
                break
            except Exception as e:
                logger.error(
                    f"Error cleaning up resource {type(resource).__name__}: {e}",
                    exc_info=True,
                )

        self.runtime.resources.clear()
        self.registries.spider_registry.clear()
        self.runtime.crawlers.clear()

        # 上下文销毁后，清掉容器里 scope_id=self.id 的 REQUEST 作用域实例
        try:
            self._unbind_from_container()
        except Exception as exc:  # pragma: no cover - 防御式，不应影响清理主流程
            get_logger(__name__).warning(
                f"ApplicationContext._unbind_from_container failed: {exc}",
                exc_info=True,
            )


# ===================================================================
# Application —— 一次运行的上下文（BOOT-03）
# ===================================================================


async def _close_resource(resource: Any) -> None:
    """按 aclose / close / cleanup 的顺序找到释放方法并调用（同步、异步都支持）。"""
    for attr in ('aclose', 'close', 'cleanup'):
        method = getattr(resource, attr, None)
        if method is None or not callable(method):
            continue
        result = method()
        if inspect.isawaitable(result):
            await result
        return


class Application:
    """一次运行的上下文：持有 ``settings`` 与共享资源，``close()`` 统一释放。

    两类实例：

    - **进程默认实例** ``Application.default()``：``settings`` 即框架初始化得到的全局配置
      （``initialize_framework()`` 的结果，项目 settings.py 只加载一次），``context`` 即
      ``get_global_context()`` 返回的 ``ApplicationContext``。旧入口
      （``get_global_context`` / ``initialize_framework`` / ``reset_global_context``）
      都是它的兼容视图。
    - **独立实例** ``Application(settings)``：``CrawlerProcess`` 每实例创建一个，配置互不共享
      （修 [02 BUG-12]）。扩展 / 通知 / 监控 / Redis 池等私有状态迁出 ``ApplicationContext``
      之前（BOOT-05），``context`` 仍指向默认上下文。

    资源：``add_resource(obj)`` 登记的对象在 ``close()`` 时按登记的逆序释放
    （``aclose`` / ``close`` / ``cleanup`` 任一，同步异步均可）；默认实例的 ``close()``
    另外清理默认上下文并强制关闭进程级共享连接池（MySQL / Redis / Mongo，进程退出前调用）。
    共享池由 ``PoolRegistry`` 统一持有并按租约释放见 UTIL-02。
    """

    def __init__(
        self,
        settings: Optional['SettingManager'] = None,
        *,
        context: Optional[ApplicationContext] = None,
    ) -> None:
        self._settings: Optional['SettingManager'] = settings
        self._context: Optional[ApplicationContext] = context
        self._resources: List[Any] = []
        self._is_default = False
        self._closed = False

    # ------------------------------------------------------------------
    # 构造入口
    # ------------------------------------------------------------------

    @classmethod
    def default(cls, create_if_missing: bool = True) -> Optional['Application']:
        """进程默认 Application（DCL 线程安全，首次惰性创建）。

        Args:
            create_if_missing: 为 False 时，默认实例尚未创建则返回 None，不触发创建
                （import 期探测用，避免 ``import crawlo`` 就创建上下文）。
        """
        global _default_application
        app = _default_application
        if app is None and create_if_missing:
            created: Optional[ApplicationContext] = None
            with _context_lock:
                if _default_application is None:
                    created = ApplicationContext()
                    _default_application = cls._make_default(created)
                app = _default_application
            if created is not None:
                # 锁外通知注册的回调：ctx 已就绪（如 _SpiderRegistryProxy 同步 fallback）
                _sync_legacy_container(created, replace=False)
                _notify_context_ready(created)
        return app

    @classmethod
    def _make_default(cls, context: ApplicationContext) -> 'Application':
        app = cls(context=context)
        app._is_default = True
        return app

    @classmethod
    def for_process(cls, settings: Optional['SettingManager'] = None) -> 'Application':
        """为 ``CrawlerProcess`` 创建它持有的 Application。

        - 显式传入 ``settings``：包装调用方的配置对象（不复制，调用方自行管理）；
        - 未传入：以框架全局配置为基础创建**独立副本**，各 CrawlerProcess 互不影响；
          全局配置中 ``LEGACY_SHARED_SETTINGS=True`` 时返回 ``Application.default()``，
          恢复 1.7 的"所有无参 CrawlerProcess 共享同一配置对象"。
        """
        if settings:
            return cls(settings)
        default_app = cls.default()
        if default_app is None:  # pragma: no cover - create_if_missing=True 时必然存在
            raise RuntimeError("Application.default() 创建失败")
        base = default_app.settings
        if _legacy_shared_settings(base):
            return default_app
        from crawlo.settings.setting_manager import SettingManager  # noqa: WPS433

        if isinstance(base, SettingManager):
            return cls(base.copy())
        own = SettingManager()
        if base:
            own.update_attributes(dict(base))
        return cls(own)

    # ------------------------------------------------------------------
    # 属性
    # ------------------------------------------------------------------

    @property
    def is_default(self) -> bool:
        """是否为进程默认实例（``Application.default()``）。"""
        return self._is_default

    @property
    def settings(self) -> 'SettingManager':
        """本次运行的配置。

        默认实例：即 ``initialize_framework()`` 的结果——框架已初始化时是缓存的全局配置
        （同一对象）；未找到项目（脚本方式运行）时每次重新尝试初始化并返回兜底配置。
        独立实例：构造时传入的配置；未传入时惰性创建一份默认配置。
        """
        if self._is_default:
            from crawlo.core.initialization import initialize_framework  # noqa: WPS433

            return initialize_framework()
        if self._settings is None:
            from crawlo.settings.setting_manager import SettingManager  # noqa: WPS433

            self._settings = SettingManager()
        return self._settings

    @property
    def context(self) -> ApplicationContext:
        """兼容上下文：默认实例即全局 ``ApplicationContext``；独立实例在 BOOT-05 之前也指向它。"""
        if self._context is not None:
            return self._context
        ctx = get_global_context()
        if ctx is None:  # pragma: no cover - create_if_missing=True 时必然存在
            raise RuntimeError("默认 ApplicationContext 创建失败")
        return ctx

    @property
    def closed(self) -> bool:
        return self._closed

    # ------------------------------------------------------------------
    # 资源
    # ------------------------------------------------------------------

    def add_resource(self, resource: Any) -> Any:
        """登记由本 Application 负责释放的资源，返回 resource 本身便于链式使用。"""
        if resource is not None and resource not in self._resources:
            self._resources.append(resource)
        return resource

    def remove_resource(self, resource: Any) -> bool:
        if resource in self._resources:
            self._resources.remove(resource)
            return True
        return False

    async def close(self) -> None:
        """释放本 Application 持有的资源（幂等）。

        独立实例只释放 ``add_resource`` 登记的资源，不触碰进程级共享连接池
        （其他 CrawlerProcess 可能仍在使用）；默认实例另外清理默认上下文并强制关闭
        MySQL / Redis / Mongo 共享池（等价于进程退出前的收尾）。
        """
        if self._closed:
            return
        self._closed = True
        logger = get_logger(__name__)
        resources, self._resources = list(self._resources), []
        for resource in reversed(resources):
            try:
                await _close_resource(resource)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(
                    f"Application 释放资源 {type(resource).__name__} 失败: {e}",
                    exc_info=True,
                )
        if not self._is_default:
            return
        if self._context is not None:
            await self._context.cleanup()
        from crawlo.core.resource_scope import ResourceScope  # noqa: WPS433

        await ResourceScope._force_close_all_pools()  # noqa: SLF001

    def __repr__(self) -> str:
        kind = 'default' if self._is_default else 'own'
        return f'<Application {kind} closed={self._closed}>'


def _legacy_shared_settings(settings: Any) -> bool:
    """读取 LEGACY_SHARED_SETTINGS（SettingManager / dict 均可；无法读取时视为 False）。"""
    if settings is None:
        return False
    get_bool = getattr(settings, 'get_bool', None)
    if callable(get_bool):
        try:
            return bool(get_bool('LEGACY_SHARED_SETTINGS', False))
        except (TypeError, ValueError):
            return False
    if isinstance(settings, dict):
        return bool(settings.get('LEGACY_SHARED_SETTINGS', False))
    return False


# === 全局上下文访问（Application.default() 的兼容视图，DCL 线程安全） ===

_default_application: Optional[Application] = None
_context_lock = threading.Lock()

# ctx 就绪回调列表：供需要在 ctx 创建时感知的模块（如 _SpiderRegistryProxy）
# 注册同步逻辑。回调在 ctx 首次创建后被调用，接收 ctx 作为参数。
# 回调异常被吞掉并记日志，不影响 ctx 创建。
_context_ready_callbacks: List[Callable[[ApplicationContext], None]] = []


def register_context_ready_callback(
    callback: Callable[[ApplicationContext], None],
) -> None:
    """注册 ctx 创建后的就绪回调。

    供需要感知 ctx 生命周期的模块使用（如 ``_SpiderRegistryProxy`` 把 import 期
    累积的 fallback 注册项同步到 ctx）。回调在 ctx 首次创建后被调用一次。

    若回调注册时 ctx 已存在，立即调用一次（避免错过注册窗口）。
    """
    ctx = get_global_context(create_if_missing=False)
    if ctx is not None:
        # ctx 已存在，立即触发
        try:
            callback(ctx)
        except Exception as e:
            get_logger(__name__).warning(
                f"context_ready_callback {callback!r} failed: {e}", exc_info=True
            )
        return
    _context_ready_callbacks.append(callback)


def _notify_context_ready(ctx: ApplicationContext) -> None:
    """ctx 创建后调用所有注册的就绪回调（内部接口）。"""
    logger = get_logger(__name__)
    for cb in list(_context_ready_callbacks):
        try:
            cb(ctx)
        except Exception as e:
            logger.warning(f"context_ready_callback {cb!r} failed: {e}", exc_info=True)


def get_global_context(create_if_missing: bool = True) -> Optional[ApplicationContext]:
    """
    获取全局上下文 —— ``Application.default().context`` 的兼容视图（线程安全，首次惰性创建）。

    Args:
        create_if_missing: 若为 False，则当上下文尚未创建时返回 None，
            不会触发惰性创建。供 import 期需要探测 ctx 是否就绪的代码
            使用（如 `_SpiderRegistryProxy`），避免 import crawlo 触发
            ApplicationContext 自动创建。
    """
    app = _default_application
    if app is None:
        app = Application.default(create_if_missing=create_if_missing)
        if app is None:
            return None
    return app._context  # noqa: SLF001


def reset_global_context() -> None:
    """
    重置进程默认 Application 与全局上下文（线程安全，仅用于测试隔离）。

    生产环境不应调用。新 ctx 创建后会触发就绪回调，让 proxy 把 fallback
    同步到新 ctx（避免 reset 后丢失 import 期注册项）。
    """
    global _default_application
    with _context_lock:
        ctx = ApplicationContext()
        _default_application = Application._make_default(ctx)  # noqa: SLF001
    # 同时重置初始化器单例，避免 settings 缓存跨测试/跨项目泄漏
    # （否则 reset 后 CrawlerProcess() 会拿到上一个项目的 SPIDER_MODULES 等配置）。
    try:
        from crawlo.core.initialization.core import CoreInitializer

        CoreInitializer().reset()
    except Exception as exc:
        # 初始化器尚未就绪时无需重置
        get_logger(__name__).debug("CoreInitializer reset skipped: %s", exc)
    # 锁外触发回调，避免回调中再次获取锁导致死锁
    _sync_legacy_container(ctx, replace=True)
    _notify_context_ready(ctx)


def set_global_context(ctx: ApplicationContext) -> None:
    """设置指定上下文（线程安全，高级用例）：默认 Application 换成包装该上下文的新实例"""
    global _default_application
    with _context_lock:
        _default_application = Application._make_default(ctx)  # noqa: SLF001
    # 触发回调，让 proxy 同步 fallback 到新 ctx
    _sync_legacy_container(ctx, replace=True)
    _notify_context_ready(ctx)


async def _create_context() -> ApplicationContext:
    """创建新的隔离上下文（已弃用，经模块 ``__getattr__`` 以 ``create_context`` 名称访问）"""
    ctx = ApplicationContext()
    set_global_context(ctx)
    return ctx


# ===================================================================
# DI 容器模块（原 crawlo.container，合并入此处）
# ===================================================================

T = TypeVar("T")


class Scope(str, enum.Enum):
    """依赖作用域"""

    SINGLETON = "singleton"  # 每次 resolve 返回同一实例
    TRANSIENT = "transient"  # 每次 resolve 新建
    REQUEST = "request"  # 每个 CrawlerProcess run 一份；借 ctx 生命周期管理


@dataclass
class _Registration:
    """容器内部的一条注册记录"""

    scope: _Scope
    # 实例提供方式三选一：
    instance: Optional[Any] = None  # SINGLETON 直接已构造实例
    factory: Optional[Callable[[], Any]] = (
        None  # SINGLETON / TRANSIENT / REQUEST 的工厂
    )
    # SINGLETON lazy 工厂：首次 resolve 时构建一次并缓存
    _cached_instance: Any = field(default=None, repr=False, compare=False)


class ContainerResolutionError(Exception):
    """依赖解析失败。

    附带：缺什么类型、已注册了什么、调用栈（trim 过，去掉容器内部栈帧只保留业务代码）。
    """

    def __init__(self, missing: Type, registered: Iterable[Type], frame_cut: int = 3):
        self.missing = missing
        self.registered_types: List[Type] = list(registered)
        stack = traceback.format_stack()
        # 去掉 Container.resolve 内部栈帧（最后 frame_cut 条），只保留调用者
        visible_stack = (
            "".join(stack[:-frame_cut]) if len(stack) > frame_cut else "".join(stack)
        )
        registered_str = ", ".join(
            getattr(t, "__qualname__", repr(t)) for t in self.registered_types
        )
        missing_str = getattr(missing, "__qualname__", repr(missing))
        msg = (
            f"ContainerResolutionError: cannot resolve type '{missing_str}'.\n"
            f"Registered types ({len(self.registered_types)}): {registered_str or '(none)'}\n"
            f"Caller stack:\n{visible_stack}"
        )
        super().__init__(msg)


class Container:
    """最小依赖注入容器。

    无全局状态（除 ``default_container`` 这个模块级实例外）；
    ``__init__`` 不触发任何 ApplicationContext / get_global_context 副作用。
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        # key: Type, value: _Registration
        self._registrations: Dict[Type, _Registration] = {}
        # REQUEST 作用域按 scope_id（通常为 ApplicationContext.id）分开存实例
        self._request_instances: Dict[str, Dict[Type, Any]] = {}

    # ============================================================
    # 注册 API
    # ============================================================

    def register_instance(self, cls: Type[T], instance: T) -> None:
        """注册**已构造好的单例**。常用于 ApplicationContext._bind_to_container。"""
        if instance is None:
            raise ValueError(
                f"register_instance({cls.__name__}): instance must not be None"
            )
        with self._lock:
            self._registrations[cls] = _Registration(
                scope=_Scope.SINGLETON, instance=instance
            )

    def register_singleton(self, cls: Type[T], factory: Callable[[], T]) -> None:
        """注册 SINGLETON 工厂（lazy，首次 resolve 才创建并缓存）。"""
        if not callable(factory):
            raise ValueError(
                f"register_singleton({cls.__name__}): factory must be callable"
            )
        with self._lock:
            self._registrations[cls] = _Registration(
                scope=_Scope.SINGLETON, factory=factory
            )

    def register_transient(self, cls: Type[T], factory: Callable[[], T]) -> None:
        """注册 TRANSIENT 工厂（每次 resolve 新建）。"""
        if not callable(factory):
            raise ValueError(
                f"register_transient({cls.__name__}): factory must be callable"
            )
        with self._lock:
            self._registrations[cls] = _Registration(
                scope=_Scope.TRANSIENT, factory=factory
            )

    def register_request_factory(self, cls: Type[T], factory: Callable[[], T]) -> None:
        """注册 REQUEST 作用域工厂。

        需要显式指定 ``scope_id`` 才能解析（通常用 ``ApplicationContext.id`` 作为 scope_id）。
        """
        if not callable(factory):
            raise ValueError(
                f"register_request_factory({cls.__name__}): factory must be callable"
            )
        with self._lock:
            self._registrations[cls] = _Registration(
                scope=_Scope.REQUEST, factory=factory
            )

    # ============================================================
    # 解析 API
    # ============================================================

    def resolve(self, cls: Type[T], *, scope_id: Optional[str] = None) -> T:
        """解析 ``cls`` 的实例。

        Args:
            cls: 目标类型（必须曾 register_* 注册过）。
            scope_id: 当类型注册为 REQUEST 作用域时必须传（一般是 ApplicationContext.id）。
                      SINGLETON / TRANSIENT 忽略此参数。

        Raises:
            ContainerResolutionError: 未注册或 REQUEST 缺 scope_id。
        """
        with self._lock:
            reg = self._registrations.get(cls)
            if reg is None:
                raise ContainerResolutionError(
                    cls, self._registrations.keys(), frame_cut=3
                )

            if reg.scope is _Scope.SINGLETON:
                if reg.instance is not None:
                    return reg.instance  # type: ignore[return-value]
                if reg._cached_instance is None:
                    if reg.factory is None:
                        raise ContainerResolutionError(
                            cls, self._registrations.keys(), frame_cut=3
                        )
                    reg._cached_instance = reg.factory()
                return reg._cached_instance  # type: ignore[return-value]

            if reg.scope is _Scope.TRANSIENT:
                if reg.factory is None:
                    raise ContainerResolutionError(
                        cls, self._registrations.keys(), frame_cut=3
                    )
                return reg.factory()  # type: ignore[return-value]

            if reg.scope is _Scope.REQUEST:
                if scope_id is None:
                    raise ContainerResolutionError(
                        cls,
                        self._registrations.keys(),
                        frame_cut=3,
                    ) from RuntimeError(
                        f"REQUEST-scoped type {getattr(cls, '__qualname__', repr(cls))} requires scope_id"
                    )
                bucket = self._request_instances.setdefault(scope_id, {})
                if cls not in bucket:
                    if reg.factory is None:
                        raise ContainerResolutionError(
                            cls, self._registrations.keys(), frame_cut=3
                        )
                    bucket[cls] = reg.factory()
                return bucket[cls]  # type: ignore[return-value]

        raise AssertionError("unreachable: unknown scope")  # pragma: no cover

    # ============================================================
    # 生命周期 API
    # ============================================================

    def is_registered(self, cls: Type) -> bool:
        with self._lock:
            return cls in self._registrations

    def registered_types(self) -> List[Type]:
        with self._lock:
            return list(self._registrations.keys())

    def clear(self, scope_id: Optional[str] = None) -> None:
        """清空注册项或指定 scope_id 的 REQUEST 实例桶。

        Args:
            scope_id: 仅清空某个 REQUEST 作用域实例（比如单个 CrawlerProcess 结束）；
                      None 则清空所有注册（测试用 / 进程退出）。
        """
        with self._lock:
            if scope_id is None:
                # 全量 reset
                self._registrations.clear()
                self._request_instances.clear()
                return
            self._request_instances.pop(scope_id, None)

    # ============================================================
    # 诊断 API（出错时打已注册列表）
    # ============================================================

    def diagnostic_snapshot(self) -> Dict[str, Any]:
        """非侵入式状态快照（日志 / 错误报告用）。"""
        with self._lock:
            return {
                "registrations": {
                    getattr(t, "__qualname__", repr(t)): {
                        "scope": r.scope.value,
                        "has_instance": r.instance is not None
                        or r._cached_instance is not None,
                        "has_factory": r.factory is not None,
                    }
                    for t, r in self._registrations.items()
                },
                "request_buckets": sorted(self._request_instances.keys()),
            }


# -------------------------------------------------------------------
# 模块级全局容器（1.8 起弃用：框架内部不再读写；用户代码经模块 __getattr__ 访问
# ``default_container`` 时发出 DeprecationWarning，并把默认上下文同步进容器以保持旧用法可用）
# -------------------------------------------------------------------
_Scope = Scope
_Container = Container
_default_container: _Container = _Container()


# -------------------------------------------------------------------
# @inject 装饰器
# -------------------------------------------------------------------


def inject(func: Callable[..., T]) -> Callable[..., T]:
    """装饰器：按类型注解从 ``default_container`` 自动装配参数。

    典型用法：装饰类的 ``__init__`` 方法。对每一个参数，若其类型注解已在容器中注册，
    且调用方未显式传参，则调用 ``resolve()`` 注入。调用方显式传入的值优先级更高（便于测试）。

    Args:
        func: 要装饰的函数（通常是类的 ``__init__``）。

    Returns:
        包装后的函数。

    例::

        class DingTalkChannel:
            @inject
            def __init__(self, notifier: NotifierRegistry):
                self.notifier = notifier
    """
    if not inspect.isfunction(func) and not inspect.ismethod(func):
        raise TypeError("@inject can only decorate functions/methods")

    sig = inspect.signature(func)
    # 仅处理有类型注解的参数；self/cls 跳过
    hints = _safe_type_hints(func)

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> T:
        bound = sig.bind_partial(*args, **kwargs)
        bound.apply_defaults()
        for name, param in sig.parameters.items():
            if param.kind in (
                inspect.Parameter.VAR_POSITIONAL,
                inspect.Parameter.VAR_KEYWORD,
            ):
                continue
            if name in ("self", "cls"):
                continue
            if name in bound.arguments:
                # 调用方显式传过值（即使是默认值 bind.apply_defaults 打上的也算）——除非它是参数的默认哨兵
                continue
            annotation = hints.get(name, _MISSING)
            if annotation is _MISSING or not isinstance(annotation, type):
                continue
            if not _default_container.is_registered(annotation):
                # 未注册：留空，让原始 func 抛它自然的 TypeError（用户显式传参）
                continue
            kwargs[name] = _default_container.resolve(annotation)
        return func(*args, **kwargs)

    return wrapper


_inject = inject


# 用户代码是否访问过弃用的 default_container；访问过才在默认上下文创建 / 替换时同步容器
_legacy_container_used = False


def _legacy_default_container() -> _Container:
    """弃用的 ``default_container`` 兼容入口：把默认上下文同步进容器后返回。

    BOOT-03 起框架内部不再写容器；为保持用户代码中
    ``default_container.resolve(RuntimeContext)`` 等旧用法可用，在访问时（以及此后默认
    上下文创建 / 重置时）注册**默认**上下文及其已创建的常用单例——不再是"构造任何
    ``ApplicationContext()`` 都改写全局容器"（[02 BUG-4]）。访问本身不创建上下文。
    """
    global _legacy_container_used
    _legacy_container_used = True
    ctx = get_global_context(create_if_missing=False)
    if ctx is not None:
        _bind_quietly(ctx)
    return _default_container


def _sync_legacy_container(ctx: ApplicationContext, *, replace: bool) -> None:
    """默认上下文创建 / 替换后，若用户用过弃用容器则同步；替换时先清空旧注册（[02 BUG-3]）。"""
    if not _legacy_container_used:
        return
    if replace:
        _default_container.clear()
    _bind_quietly(ctx)


def _bind_quietly(ctx: ApplicationContext) -> None:
    try:
        ctx._bind_to_container()  # noqa: SLF001
    except Exception as exc:  # pragma: no cover - 防御式：绑定失败不影响容器本身
        get_logger(__name__).debug("default_container 同步默认上下文失败: %s", exc)


# 弃用名 → 对象（default_container 走 _legacy_default_container，不在此表）
_DEPRECATED_CONTAINER_OBJECTS: Dict[str, Any] = {
    "Container": _Container,
    "Scope": _Scope,
    "inject": _inject,
    "create_context": _create_context,
}

# 弃用符号只经模块 __getattr__ 暴露（访问即警告），不留在模块命名空间
del Scope, Container, inject


# -------------------------------------------------------------------
# 内部工具
# -------------------------------------------------------------------

_MISSING = object()


def _safe_type_hints(func: Callable[..., Any]) -> Dict[str, Any]:
    """``typing.get_type_hints`` 的安全版本：解析失败时退化到 ``__annotations__``，**不抛**。

    @inject 不应因为「某些注解是 string forward reference 且 TYPE_CHECKING 块里的 import 不存在」
    而在运行时崩溃。解析不出的就跳过 —— 此时该参数无法被自动注入，但用户仍可手动传值。
    """
    try:
        return get_type_hints(func, include_extras=False)
    except Exception as e:
        get_logger(__name__).debug("Suppressed exception: %s", e)
    try:
        return dict(getattr(func, "__annotations__", {}) or {})
    except Exception:
        return {}
