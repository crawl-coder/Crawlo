#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
应用级状态（BOOT-05）
=====================

扩展 / 通知 / 监控 / MCP / Redis 池 / 爬虫注册表等模块的私有状态，原先各自写一份
``_resolve_*_context()`` 反查 ``crawlo.core.application.get_global_context()``，
导致下层模块反向依赖 core（import-linter 17 条例外）。1.8 起状态的**类型与访问入口**
归本模块（utils 最底层，谁都可以导入）：

- ``RegistryContext`` / ``NotificationContext`` / ``RuntimeContext``：三个子状态；
- ``AppState``：三者的组合，``ApplicationContext`` 即其子类（字段名不变）；
- ``registry_state()`` / ``notification_state()`` / ``runtime_state()``：取**当前**
  默认 Application 的子状态，替代原 22 份 ``_resolve_*_context``。

状态仍由 ``Application`` 持有（``Application.default().context``）：``crawlo.core.application``
导入时经 ``bind_state_provider`` 登记取值函数，本模块按需调用，不导入 core。
需要状态而 core 尚未导入时，先导入 core 再取（等价于原先首次访问即创建默认上下文）。
只有 ``peek_state()``（爬虫注册表在 import 期写入，不得触发默认上下文创建）会在默认
Application 尚未创建时落到一份"待接管"状态；默认上下文创建或被替换时，其中登记的
爬虫并入新上下文（与原 ``_SpiderRegistryProxy`` 的 fallback 同步语义一致）。
"""

from __future__ import annotations

import importlib
import threading
import uuid
import warnings
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Set

__all__ = [
    "RegistryContext",
    "NotificationContext",
    "RuntimeContext",
    "AppState",
    "bind_state_provider",
    "bind_settings_provider",
    "current_state",
    "peek_state",
    "merge_pending_spiders",
    "registry_state",
    "notification_state",
    "runtime_state",
    "framework_settings",
]

# 字段类型以注释标注：utils 是最底层，不导入上层类型（含 TYPE_CHECKING），以免新增越层引用。


@dataclass
class RegistryContext:
    """核心注册表子状态。"""

    spider_registry: Dict[str, Any] = field(default_factory=dict)  # name -> Spider 类
    component_registry: Optional[Any] = None  # ComponentRegistry（1.8 弃用）
    initializer_registry: Optional[Any] = None  # InitializerRegistry
    # 1.8 起不再使用（CLI-09：定时任务注册表由 crawlo.commands.registry 自管），保留字段兼容；
    # 读写时发 DeprecationWarning（b1 核对补警告，见类定义后的 _DeprecatedField）
    job_registry: Optional[Any] = field(default=None, repr=False, compare=False)
    framework: Optional[Any] = None  # CrawloFramework
    components_registered: bool = False


class _DeprecatedField:
    """dataclass 字段的弃用描述符：读写照常（值存实例 ``__dict__`` 的私有键），并发 DeprecationWarning。

    在 ``@dataclass`` 生成 ``__init__`` 之后再挂到类上，构造签名与默认值不变；字段须声明
    ``repr=False, compare=False``，避免 ``repr`` / ``==`` 触发警告。
    """

    def __init__(self, name: str, message: str) -> None:
        self._name = name
        self._slot = f'_deprecated_{name}'
        self._message = message

    def __get__(self, obj: Any, owner: Any = None) -> Any:
        if obj is None:
            return None  # 类属性访问返回字段默认值（dataclass 默认值为 None）
        warnings.warn(self._message, DeprecationWarning, stacklevel=2)
        return obj.__dict__.get(self._slot)

    def __set__(self, obj: Any, value: Any) -> None:
        # dataclass __init__ 写入默认值 None 时不告警；用户显式写入非 None 值才告警
        if value is not None:
            warnings.warn(self._message, DeprecationWarning, stacklevel=2)
        obj.__dict__[self._slot] = value


RegistryContext.job_registry = _DeprecatedField(  # type: ignore[assignment]
    'job_registry',
    'RegistryContext.job_registry 已弃用（计划 2.0 删除）：框架不再读写该字段，'
    '定时任务注册表请用 crawlo.commands.registry.default_job_registry()',
)


@dataclass
class NotificationContext:
    """Bot 通知子状态。"""

    notifier: Optional[Any] = None  # NotificationDispatcher
    notifier_lock: Any = field(default_factory=threading.Lock)
    notification_handler: Optional[Any] = None  # CrawlerNotificationHandler
    notification_handler_lock: Any = field(default_factory=threading.Lock)
    template_manager: Optional[Any] = None  # MessageTemplateManager
    resource_monitor_manager: Optional[Any] = None  # ResourceMonitorTemplateManager
    deduplicator: Optional[Any] = None  # MessageDeduplicator
    deduplicator_lock: Any = field(default_factory=threading.Lock)
    bot_config_loaded: bool = False
    dingtalk_channel: Optional[Any] = None
    feishu_channel: Optional[Any] = None
    wecom_channel: Optional[Any] = None
    email_channel: Optional[Any] = None
    sms_channel: Optional[Any] = None


@dataclass
class RuntimeContext:
    """框架管理器 + MCP/工具 + 通用子状态。"""

    error_handler_instance: Optional[Any] = (
        None  # 1.8 起不再使用（UTIL-04），保留字段兼容
    )
    performance_monitor: Optional[Any] = None  # PerformanceMonitor
    resource_managers: Dict[str, Any] = field(default_factory=dict)
    _monitor_manager: Optional[Any] = None  # MonitorManager（1.8 弃用）
    quick_fetcher: Optional[Any] = None  # QuickFetcher
    mcp_fetcher: Optional[Any] = None  # QuickFetcher（与 quick_fetcher 共用实例）
    mcp_fetcher_lock: Any = field(default_factory=threading.Lock)
    redis_manager: Optional[Any] = None  # GlobalRedisManager
    connection_pools: Dict[str, Any] = field(default_factory=dict)
    queue_error_handler: Optional[Any] = None
    resources: Set[Any] = field(default_factory=set)
    crawlers: Dict[str, Any] = field(default_factory=dict)
    # CoreInitializer 实例挂 ctx（facade 走 ctx，SingletonMeta 兜底）
    initializer: Optional[Any] = None


@dataclass
class AppState:
    """一次运行的应用级状态：三个子状态的组合（``ApplicationContext`` 的数据部分）。"""

    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    registries: RegistryContext = field(default_factory=RegistryContext)
    notifications: NotificationContext = field(default_factory=NotificationContext)
    runtime: RuntimeContext = field(default_factory=RuntimeContext)


# ------------------------------------------------------------------
# 当前状态的定位
# ------------------------------------------------------------------

# core 登记的取值函数：provider(create) -> 默认 Application 的状态；create=False 且默认
# Application 尚未创建时返回 None
_state_provider: Optional[Callable[[bool], Optional[AppState]]] = None
# 默认 Application 尚未创建时 peek_state() 使用的待接管状态（只会写入 import 期登记的爬虫）
_pending: Optional[AppState] = None
_pending_lock = threading.Lock()

# 默认取值函数所在模块：core 尚未导入时按路径加载（运行期查找，core 在上层，不构成静态依赖）
_PROVIDER_MODULE = "crawlo.core.application"


def bind_state_provider(
    provider: Optional[Callable[[bool], Optional[AppState]]],
) -> None:
    """登记当前状态的取值函数（由 ``crawlo.core.application`` 在导入时调用）。"""
    global _state_provider
    _state_provider = provider


def _pending_state() -> AppState:
    global _pending
    st = _pending
    if st is None:
        with _pending_lock:
            if _pending is None:
                _pending = AppState()
            st = _pending
    return st


def _take_pending_state() -> Optional[AppState]:
    global _pending
    with _pending_lock:
        st, _pending = _pending, None
    return st


def merge_pending_spiders(target: AppState) -> None:
    """把待接管状态中登记的爬虫并入 ``target``，并丢弃待接管状态。

    默认上下文创建或被替换（``Application.default()`` 首次创建 / ``reset_global_context()`` /
    ``set_global_context()``）时调用：与原 ``_SpiderRegistryProxy`` 的 fallback 同步一致——
    不覆盖已有注册项（运行期显式注册优先于 import 期自动注册）。
    """
    st = _take_pending_state()
    if st is None or st is target:
        return
    registry = target.registries.spider_registry
    for name, cls in st.registries.spider_registry.items():
        registry.setdefault(name, cls)


def _resolve(create: bool) -> AppState:
    provider = _state_provider
    if provider is None and create:
        # core 尚未导入：加载后它会登记取值函数（等价于原先首次访问即创建默认上下文）
        importlib.import_module(_PROVIDER_MODULE)
        provider = _state_provider
    if provider is not None:
        st = provider(create)
        if st is not None:
            if _pending is not None:
                # 兜底：默认上下文被直接替换（未经 reset/set）时，补并 import 期登记的爬虫
                merge_pending_spiders(st)
            return st
    return _pending_state()


def current_state() -> AppState:
    """当前默认 Application 的状态（默认 Application 尚未创建时创建，与原 ``get_global_context()`` 一致）。"""
    return _resolve(True)


def peek_state() -> AppState:
    """当前状态，但不触发默认 Application 创建（import 期使用，如爬虫注册表）。"""
    return _resolve(False)


def registry_state() -> RegistryContext:
    """当前默认 Application 的注册表子状态。"""
    return current_state().registries


def notification_state() -> NotificationContext:
    """当前默认 Application 的通知子状态。"""
    return current_state().notifications


def runtime_state() -> RuntimeContext:
    """当前默认 Application 的运行期子状态（管理器 / MCP / Redis 池等）。"""
    return current_state().runtime


# ------------------------------------------------------------------
# 框架配置（crawlo.project.get_settings 等的来源）
# ------------------------------------------------------------------

_settings_provider: Optional[Callable[[Optional[dict]], Any]] = None


def bind_settings_provider(provider: Optional[Callable[[Optional[dict]], Any]]) -> None:
    """登记框架配置的取值函数（由 ``crawlo.core.application`` 在导入时调用）。"""
    global _settings_provider
    _settings_provider = provider


def framework_settings(custom_settings: Optional[dict] = None) -> Any:
    """框架全局配置（即 ``initialize_framework(custom_settings)`` 的结果）。"""
    provider = _settings_provider
    if provider is None:
        importlib.import_module(_PROVIDER_MODULE)
        provider = _settings_provider
    if provider is None:  # pragma: no cover - core 导入时必然登记
        raise RuntimeError("框架配置取值函数未登记")
    return provider(custom_settings)
