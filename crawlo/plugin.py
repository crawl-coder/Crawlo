#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
Crawlo 插件注册表（P1-B1）
=========================

统一扩展点：middleware / pipeline / extension 三类插件。

双通道：
1. 注册表 API：``register_middleware('my_mw', MyMiddleware)`` 后，
   配置里可直接写短名称 ``MIDDLEWARES = ['my_mw']``；
2. 字符串路径：``MIDDLEWARES = ['my_pkg.middleware.MyMiddleware']``
   （保持与内置组件一致的加载方式，注册表未命中时回退到 import）。

解析顺序（load_object）：类型前缀（``middleware:my_mw``）→ 路径 import（含 ``.`` 或 ``:``）
→ 裸名查注册表。

实现见 :mod:`crawlo.utils.plugins`（BOOT-06 统一注册表），本模块保留原有公开函数并转发。
"""

from typing import Any, Dict, Optional

from crawlo.utils import plugins as _plugins
from crawlo.utils.plugins import PREFIX_EXTENSION, PREFIX_MIDDLEWARE, PREFIX_PIPELINE


def register_middleware(name: str, cls: type) -> None:
    """注册自定义中间件类，配置中可用短名称引用。"""
    _plugins.register("middleware", name, cls)


def unregister_middleware(name: str) -> bool:
    """注销中间件注册项。"""
    return _plugins.unregister("middleware", name)


def register_pipeline(name: str, cls: type) -> None:
    """注册自定义管道类，配置中可用短名称引用。"""
    _plugins.register("pipeline", name, cls)


def unregister_pipeline(name: str) -> bool:
    """注销管道注册项。"""
    return _plugins.unregister("pipeline", name)


def register_extension(name: str, cls: type) -> None:
    """注册自定义扩展类，配置中可用短名称引用。"""
    _plugins.register("extension", name, cls)


def unregister_extension(name: str) -> bool:
    """注销扩展注册项。"""
    return _plugins.unregister("extension", name)


def resolve_plugin(name: str) -> Optional[Any]:
    """按名称解析已注册插件；未命中返回 None（见 crawlo.utils.plugins.resolve）。"""
    return _plugins.resolve(name)


def get_registered_names() -> Dict[str, list]:
    """返回 middleware / pipeline / extension 三类已注册插件名。"""
    return {
        kind: _plugins.names(kind)[kind]
        for kind in (PREFIX_MIDDLEWARE, PREFIX_PIPELINE, PREFIX_EXTENSION)
    }


__all__ = [
    "register_middleware",
    "unregister_middleware",
    "register_pipeline",
    "unregister_pipeline",
    "register_extension",
    "unregister_extension",
    "resolve_plugin",
    "get_registered_names",
    "PREFIX_MIDDLEWARE",
    "PREFIX_PIPELINE",
    "PREFIX_EXTENSION",
]
