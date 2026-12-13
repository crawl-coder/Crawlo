# -*- coding: utf-8 -*-
"""
共享资源作用域（已弃用，计划 2.0 删除）
========================================

``ResourceScope`` / ``WeakBound`` / ``shared_resource_scope`` 等在 1.8 起弃用（方案 5.1，
b1 核对补警告）：连接池的进程级释放由 ``Application.close()`` 统一负责，周期性检查改用
``crawlo.extensions.base.PeriodicExtension``，资源登记用 crawler 持有的
``crawlo.utils.resource_manager.ResourceManager``。

本模块只做转发：从这里访问任何公开名时发出 DeprecationWarning，返回与实现模块同一对象。
框架内部直接使用私有实现模块 ``crawlo.core._resource_scope``，不触发警告。
"""

import importlib
import warnings
from typing import Any

_IMPL = 'crawlo.core._resource_scope'

_PUBLIC = (
    'ObjectCounter',
    'PoolSnapshot',
    'capture_pool_snapshot',
    'rss_mb',
    'ResourceScope',
    'WeakBound',
    'shared_resource_scope',
    'get_scheduler_resource_scope',
)
# 星号导入（from ... import *）也经 __getattr__ 取值并告警，保持 1.7 的可导入名字
__all__ = list(_PUBLIC)


def __getattr__(name: str) -> Any:
    if name not in _PUBLIC:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    warnings.warn(
        f"crawlo.core.resource_scope.{name} 已弃用（计划 2.0 删除）：连接池由 "
        "Application.close() 统一释放，周期检查请改用 PeriodicExtension，"
        "资源登记请用 crawler 持有的 ResourceManager",
        DeprecationWarning,
        stacklevel=2,
    )
    return getattr(importlib.import_module(_IMPL), name)
