#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
错误处理工具子包
=================
提供统一的错误处理和日志记录机制。

``ErrorHandler`` / ``_get_global_error_handler`` 1.8 起弃用（方案 5.5，b1 核对补警告；
``handle_exception`` 自 1.8.0 起调用时告警）：从本包访问时发出 DeprecationWarning，计划 2.0 删除，
请直接 ``try/except`` + logger，错误类型见 ``crawlo.errors``。框架内部从实现子模块
``crawlo.utils.errors.error_handler`` 导入，不触发警告。
"""

import warnings
from typing import Any

from .error_handler import handle_exception

# ErrorContext / DetailedException 从 crawlo.exceptions 间接导入，
# 保留导出以兼容旧路径 from crawlo.utils.error_handler import ErrorContext
from crawlo.errors import ErrorContext, DetailedException  # noqa: F401

__all__ = [
    'handle_exception',
    'ErrorContext',
    'DetailedException',
    # ErrorHandler / _get_global_error_handler 已弃用：不再列入 __all__，仍可经 __getattr__ 访问
]

_DEPRECATED = ('ErrorHandler', '_get_global_error_handler')


def __getattr__(name: str) -> Any:
    if name in _DEPRECATED:
        warnings.warn(
            f"crawlo.utils.errors.{name} 已弃用（计划 2.0 删除）：请直接 try/except 并用 logger "
            "记录，错误类型见 crawlo.errors",
            DeprecationWarning,
            stacklevel=2,
        )
        from . import error_handler

        return getattr(error_handler, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
