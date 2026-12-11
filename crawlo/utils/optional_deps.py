#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
可选依赖按需导入（DEP-02）
=========================
curl-cffi、aiofiles、ujson、chardet、httpx 等第三方包只在真正用到时才导入，
``import crawlo`` 与默认 aiohttp 抓取路径不加载它们；缺失时抛出带安装命令的 ImportError。

- ``lazy_module(name)``：模块代理，首次访问属性时才 import。
- ``lazy_exception(module, attr)``：异常类型占位，用于 ``isinstance`` 判断；
  目标模块未被导入时任何实例都不可能属于它，因此直接返回 False，不触发导入。
- ``require(name)``：立即导入，缺失时抛出带 pip 提示的 ImportError。
"""

import importlib
import importlib.util
import sys
from typing import Any, Callable, Dict, Optional

# 模块名 -> 安装命令
INSTALL_HINTS: Dict[str, str] = {
    'httpx': "pip install 'httpx[http2]'",
    'curl_cffi': 'pip install curl-cffi',
    'aiofiles': 'pip install aiofiles',
    'ujson': 'pip install ujson',
    'chardet': 'pip install chardet',
}


def install_hint(name: str) -> str:
    root = name.split('.')[0]
    return INSTALL_HINTS.get(root, f'pip install {root}')


def is_available(name: str) -> bool:
    """包是否已安装（不导入）"""
    if name in sys.modules:
        return sys.modules[name] is not None
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def require(name: str, feature: Optional[str] = None):
    """导入并返回模块；缺失时抛 ImportError（含安装命令）"""
    try:
        return importlib.import_module(name)
    except ImportError as e:
        what = f'{feature} 需要' if feature else '需要'
        raise ImportError(
            f'{what}可选依赖 {name}，当前未安装：{e}。安装：{install_hint(name)}',
            name=name,
        ) from e


class LazyModule:
    """模块代理：首次访问属性时才导入真实模块"""

    __slots__ = ('_lazy_name', '_lazy_feature', '_lazy_mod')

    def __init__(self, name: str, feature: Optional[str] = None):
        object.__setattr__(self, '_lazy_name', name)
        object.__setattr__(self, '_lazy_feature', feature)
        object.__setattr__(self, '_lazy_mod', None)

    def _load(self):
        mod = object.__getattribute__(self, '_lazy_mod')
        if mod is None:
            mod = require(
                object.__getattribute__(self, '_lazy_name'),
                object.__getattribute__(self, '_lazy_feature'),
            )
            object.__setattr__(self, '_lazy_mod', mod)
        return mod

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._load(), attr)

    def __setattr__(self, attr: str, value: Any) -> None:
        setattr(self._load(), attr, value)

    def __delattr__(self, attr: str) -> None:
        delattr(self._load(), attr)

    def __repr__(self) -> str:
        name = object.__getattribute__(self, '_lazy_name')
        return f'<LazyModule {name!r}>'


def lazy_module(name: str, feature: Optional[str] = None) -> Any:
    return LazyModule(name, feature)


class LazyObject:
    """对象代理：首次访问属性时才调用 factory 创建真实对象"""

    __slots__ = ('_lazy_factory', '_lazy_obj')

    def __init__(self, factory: Callable[[], Any]):
        object.__setattr__(self, '_lazy_factory', factory)
        object.__setattr__(self, '_lazy_obj', None)

    def _load(self):
        obj = object.__getattribute__(self, '_lazy_obj')
        if obj is None:
            obj = object.__getattribute__(self, '_lazy_factory')()
            object.__setattr__(self, '_lazy_obj', obj)
        return obj

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._load(), attr)

    # 属性写入/删除转发给真实对象（兼容 mock.patch('..._HTTP_CLIENT.post')）
    def __setattr__(self, attr: str, value: Any) -> None:
        setattr(self._load(), attr, value)

    def __delattr__(self, attr: str) -> None:
        delattr(self._load(), attr)


def lazy_object(factory: Callable[[], Any]) -> Any:
    return LazyObject(factory)


class _LazyExceptionMeta(type):
    def _real(cls):
        mod = sys.modules.get(cls._lazy_module)
        if mod is None:
            return None
        target = mod
        for part in cls._lazy_attr.split('.'):
            target = getattr(target, part, None)
            if target is None:
                return None
        return target

    def __instancecheck__(cls, instance) -> bool:
        real = cls._real()
        return real is not None and isinstance(instance, real)

    def __subclasscheck__(cls, subclass) -> bool:
        if subclass is cls:
            return True
        real = cls._real()
        return (
            real is not None
            and isinstance(subclass, type)
            and issubclass(subclass, real)
        )


def lazy_exception(module: str, attr: str) -> type:
    """返回可用于 isinstance 的异常类型占位（不导入 module）

    注意：仅适用于 ``isinstance``/``issubclass``，不能用于 ``except`` 子句。
    """
    return _LazyExceptionMeta(
        f'Lazy[{module}.{attr}]',
        (Exception,),
        {'_lazy_module': module, '_lazy_attr': attr, '__module__': __name__},
    )


__all__ = [
    'INSTALL_HINTS',
    'install_hint',
    'is_available',
    'require',
    'lazy_module',
    'lazy_object',
    'lazy_exception',
    'LazyModule',
    'LazyObject',
]
