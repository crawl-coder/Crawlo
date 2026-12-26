#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
Spider 注册表模块（P2-6 拆分）
=============================
从 spider.py 拆分：全局爬虫注册表（ctx 单一数据源 + import 期 fallback）、
名称冲突追踪与注册辅助函数。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Type, TYPE_CHECKING

if TYPE_CHECKING:
    from crawlo.spider import Spider

from crawlo.spider.exceptions import AmbiguousSpiderError
from crawlo.utils.app_state import current_state, peek_state

# 冲突追踪表：name -> [候选类完整路径列表]
# SpiderMeta 不再在 import 阶段 raise，而是后注册覆盖先注册 + warning，
# 冲突的候选类记入此表，get_spider_by_name 解析时抛 AmbiguousSpiderError。
_SPIDER_CONFLICTS: Dict[str, List[str]] = {}


class _SpiderRegistryProxy:
    """``_DEFAULT_SPIDER_REGISTRY`` 的代理对象。

    设计目标
    --------
    1. **ctx 为唯一数据源**：所有运行期读写最终落到默认上下文的
       ``registries.spider_registry``（经 ``crawlo.utils.app_state`` 定位，BOOT-05 起
       不再反向导入 ``crawlo.core.application``）。
    2. **import 期零副作用**：SpiderMeta 在类定义时即写入注册表，此时
       ``ApplicationContext`` 可能尚未创建。proxy 用 ``app_state.peek_state()``，
       不触发默认上下文创建（满足约束："import crawlo 不触发 ctx 自动创建"）；
       此时写入 app_state 的待接管状态。
    3. **ctx 就绪时自动并入**：默认上下文创建 / ``reset_global_context()`` /
       ``set_global_context()`` 时，待接管状态中的注册项并入新 ctx
       （不覆盖已有项），之后所有访问直接转发到 ctx。

    对外暴露 dict 兼容接口（``__getitem__`` / ``__setitem__`` / ``__contains__``
    / ``get`` / ``keys`` / ``values`` / ``items`` / ``clear`` / ``update`` /
    ``copy`` / ``__iter__`` / ``__len__``），使旧代码无感知地继续工作。
    """

    __slots__ = ()

    def _target(self) -> Dict[str, Type["Spider"]]:
        """返回当前应当读写的真实 dict：默认上下文已就绪时为其 ``spider_registry``，
        否则为待接管状态中的注册表。"""
        return peek_state().registries.spider_registry

    # === dict 兼容接口 ===

    def __getitem__(self, key: str) -> Type["Spider"]:
        return self._target()[key]

    def __setitem__(self, key: str, value: Type["Spider"]) -> None:
        self._target()[key] = value

    def __delitem__(self, key: str) -> None:
        del self._target()[key]

    def __contains__(self, key: object) -> bool:
        return key in self._target()

    def __iter__(self):
        return iter(self._target())

    def __len__(self) -> int:
        return len(self._target())

    def __eq__(self, other: object) -> bool:
        return self._target() == other

    def __ne__(self, other: object) -> bool:
        return self._target() != other

    def __repr__(self) -> str:
        return f"_SpiderRegistryProxy({self._target()!r})"

    def get(self, name: str, default: Any = None) -> Optional[Type["Spider"]]:
        return self._target().get(name, default)

    def keys(self):
        return self._target().keys()

    def values(self):
        return self._target().values()

    def items(self):
        return self._target().items()

    def setdefault(self, key: str, default: Any = None) -> Type["Spider"]:
        return self._target().setdefault(key, default)

    def pop(self, key: str, *args) -> Optional[Type["Spider"]]:
        return self._target().pop(key, *args)

    def clear(self) -> None:
        self._target().clear()

    def update(self, *args, **kwargs) -> None:
        self._target().update(*args, **kwargs)

    def copy(self) -> Dict[str, Type["Spider"]]:
        return self._target().copy()


# 全局爬虫注册表（proxy 转发到 ctx.registries.spider_registry，
# import 期写入 app_state 的待接管状态，避免触发 ctx 创建）
_DEFAULT_SPIDER_REGISTRY: _SpiderRegistryProxy = _SpiderRegistryProxy()


def get_global_spider_registry() -> Dict[str, Type[Spider]]:
    """
    获取全局爬虫注册表（返回副本）。

    ctx 为唯一数据源，``_DEFAULT_SPIDER_REGISTRY`` 为
    proxy 转发到 ``ctx.registries.spider_registry``。本函数首次调用会触发
    ctx 创建（与旧行为一致），import 期的注册项在 ctx 创建时自动并入。

    返回副本以保持向后兼容（调用方修改副本不影响注册表）。
    """
    return current_state().registries.spider_registry.copy()


def get_spider_by_name(name: str) -> Optional[Type[Spider]]:
    """
    根据名称获取爬虫类

    如果该 name 存在多个候选类（注册冲突），抛出 AmbiguousSpiderError，
    错误信息列出所有候选类的完整模块路径。

    Args:
        name: 爬虫名称

    Returns:
        Optional[Type[Spider]]: 爬虫类或None

    Raises:
        AmbiguousSpiderError: 当该 name 有多个候选类时
    """
    if name in _SPIDER_CONFLICTS:
        raise AmbiguousSpiderError(name, _SPIDER_CONFLICTS[name])
    return _DEFAULT_SPIDER_REGISTRY.get(name)


def get_all_spider_classes() -> List[Type[Spider]]:
    """
    获取所有注册的爬虫类

    Returns:
        List[Type[Spider]]: 爬虫类列表
    """
    return list(set(_DEFAULT_SPIDER_REGISTRY.values()))


def get_spider_names() -> List[str]:
    """
    获取所有爬虫名称

    Returns:
        List[str]: 爬虫名称列表
    """
    return list(_DEFAULT_SPIDER_REGISTRY.keys())


def is_spider_registered(name: str) -> bool:
    """
    检查爬虫是否已注册

    Args:
        name: 爬虫名称

    Returns:
        bool: 是否已注册
    """
    return name in _DEFAULT_SPIDER_REGISTRY


def unregister_spider(name: str) -> bool:
    """
    取消注册爬虫（仅用于测试）

    Args:
        name: 爬虫名称

    Returns:
        bool: 是否成功取消注册
    """
    existed = name in _DEFAULT_SPIDER_REGISTRY
    if existed:
        del _DEFAULT_SPIDER_REGISTRY[name]
    _SPIDER_CONFLICTS.pop(name, None)
    return existed


def register_spider(name: str, cls: Type[Spider], override: bool = True) -> None:
    """
    显式注册爬虫，用于消除名称歧义。

    当多个爬虫类注册了相同 name 导致 AmbiguousSpiderError 时，
    使用此函数显式指定要使用的爬虫类，清除冲突记录。

    Args:
        name: 爬虫名称
        cls: 爬虫类
        override: 是否覆盖已注册的同名爬虫（默认 True）
    """
    if not override and name in _DEFAULT_SPIDER_REGISTRY:
        raise ValueError(f"爬虫名称 '{name}' 已注册，设置 override=True 以覆盖。")
    _DEFAULT_SPIDER_REGISTRY[name] = cls
    # 清除冲突记录——用户已显式指定
    _SPIDER_CONFLICTS.pop(name, None)


def reset_spider_registry():
    """
    重置爬虫注册表（用于测试隔离）

    警告：此函数会清空所有已注册的爬虫，仅在测试中使用
    """
    _DEFAULT_SPIDER_REGISTRY.clear()
    _SPIDER_CONFLICTS.clear()
