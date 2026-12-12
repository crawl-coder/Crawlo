#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
Crawlo 组件注册表（从 factories.py 迁出）

职责：
1. 管理 ComponentSpec 的注册（同步 + 异步锁安全双模式）
2. 按 component_type 路由到合适的 ComponentFactory
3. 创建组件实例（含 singleton 缓存复用）
4. 解析"全局注册表实例"——存于 RegistryContext.component_registry
   （BOOT-03 起不再经 DI 容器 default_container）。
"""

from __future__ import annotations
from crawlo.core._module_deprecation import warn_module_deprecated


from typing import Any, Dict, List, Optional, Type

from crawlo.core.component_base import (
    ComponentSpec,
    ComponentFactory,
    DefaultComponentFactory,
)
from crawlo.utils.concurrency import AsyncRLock


__all__ = [
    "ComponentRegistry",
    "get_component_registry",
]


class ComponentRegistry:
    """
    Component Registry

    Responsibilities:
    1. Manage component specification registration
    2. Find appropriate factory by type
    3. Handle dependencies
    4. Create component instances
    """

    def __init__(self):
        self._specs: Dict[str, ComponentSpec] = {}
        self._factories: List[ComponentFactory] = []
        self._default_factory = DefaultComponentFactory()
        self._lock = AsyncRLock()

    async def register_async(self, spec: ComponentSpec):
        """Async-safe registration method"""
        async with self._lock:
            self._specs[spec.name] = spec

    async def register_factory_async(self, factory: ComponentFactory):
        """Async-safe factory registration method"""
        async with self._lock:
            self._factories.append(factory)

    async def get_spec_async(self, name: str) -> Optional[ComponentSpec]:
        """Async-safe spec retrieval method"""
        async with self._lock:
            return self._specs.get(name)

    async def get_factory_async(self, component_type: Type) -> ComponentFactory:
        """Async-safe factory retrieval method"""
        async with self._lock:
            for factory in self._factories:
                if factory.supports(component_type):
                    return factory
            return self._default_factory

    async def list_components_async(self) -> List[str]:
        """Async-safe component listing method"""
        async with self._lock:
            return list(self._specs.keys())

    def register(self, spec: ComponentSpec):
        """
        Register component spec (synchronous version, for initialization phase)
        Use register_async() in async environments for lock protection
        """
        self._specs[spec.name] = spec

    def register_factory(self, factory: ComponentFactory):
        """
        Register component factory (synchronous method, for backward compatibility only)
        :deprecated: Use register_factory_async instead
        """
        self._factories.append(factory)

    def get_spec(self, name: str) -> Optional[ComponentSpec]:
        """
        Get component spec (synchronous method, for backward compatibility only)
        :deprecated: Use get_spec_async instead
        """
        return self._specs.get(name)

    def get_factory(self, component_type: Type) -> ComponentFactory:
        """
        Get factory that supports the specified type (synchronous method)
        """
        for factory in self._factories:
            if factory.supports(component_type):
                return factory
        return self._default_factory

    def create(self, component_name: str, **kwargs) -> Any:
        """Create component instance.

        The first parameter is intentionally named ``component_name`` (rather
        than ``name``) to avoid clashing with the very common component
        constructor kwarg ``name`` — otherwise callers such as
        ``registry.create("foo", name="my_name", value=1)`` would fail with
        ``got multiple values for argument 'name'``.
        """
        spec = self.get_spec(component_name)
        if not spec:
            raise ValueError(f"Component spec '{component_name}' not found")

        factory = self.get_factory(spec.component_type)
        return factory.create(spec, **kwargs)

    def get(self, component_name: str, **kwargs) -> Any:
        """Get component instance (alias for create)"""
        return self.create(component_name, **kwargs)

    def list_components(self) -> List[str]:
        """List all registered components (synchronous method)"""
        return list(self._specs.keys())

    def clear(self):
        """Clear the registry"""
        self._specs.clear()
        self._factories.clear()
        self._default_factory.clear_singletons()


def _resolve_registry_context():
    """取 Application.default() 兼容上下文中的 RegistryContext（BOOT-03 起不再经 DI 容器）。"""
    from crawlo.core.application import get_global_context

    return get_global_context().registries


def get_component_registry() -> ComponentRegistry:
    """Get the global component registry（实例存于 RegistryContext）。

    首次调用懒创建并存进 ``RegistryContext.component_registry``；BOOT-03 起
    不再读写 DI 容器 ``default_container``。
    """
    rctx = _resolve_registry_context()
    if rctx.component_registry is None:
        inst = ComponentRegistry()
        rctx.component_registry = inst
    return rctx.component_registry


# 模块加载完成后再提示，避免夹在导入之间（BOOT-04）
warn_module_deprecated(__name__, 'Crawler 直接构造各组件，无需注册')
