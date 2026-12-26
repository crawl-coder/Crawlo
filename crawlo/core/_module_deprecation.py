#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""模块级弃用提示：只在从 crawlo.core 以外导入时发出（模块之间互相导入不重复告警）"""

import sys
import warnings
from types import FrameType
from typing import Optional

_INTERNAL_PREFIXES = ('crawlo.core.', 'importlib')


def warn_module_deprecated(module_name: str, replacement: str, remove_in: str = '2.0'):
    frame: Optional[FrameType] = sys._getframe(1)
    while frame is not None:
        caller = frame.f_globals.get('__name__', '')
        filename = frame.f_code.co_filename
        if caller != module_name and not filename.startswith('<frozen'):
            break
        frame = frame.f_back
    caller = frame.f_globals.get('__name__', '') if frame is not None else ''
    if caller.startswith(_INTERNAL_PREFIXES):
        return
    warnings.warn(
        f"{module_name} 已弃用（组件注册表已移除，BOOT-04），计划 {remove_in} 删除；{replacement}",
        DeprecationWarning,
        stacklevel=3,
    )
