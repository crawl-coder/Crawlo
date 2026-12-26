#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
Python 版本兼容工具子包（1.8 起弃用，UTIL-11）
==============================================
框架内只用到 ``get_task_info``，已内联到 ``crawlo.core.scheduling.task_manager``。
本包保留一个版本的兼容转发，计划 2.0 删除。
"""

import warnings

warnings.warn(
    "crawlo.utils._compat 已弃用（内部模块，计划 2.0 删除）",
    DeprecationWarning,
    stacklevel=2,
)

from .py314_compat import *  # noqa: F401,F403,E402
from .py314_compat import __all__ as _py314_all  # noqa: F401,E402

__all__ = list(_py314_all)
