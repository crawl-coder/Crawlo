#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
异步调用辅助
============
"""

import inspect
from typing import Any, Callable


async def common_call(func: Callable, *args, **kwargs) -> Any:
    """调用同步或异步可调用对象，返回最终结果。

    以返回值是否 awaitable 判断，而不是 ``iscoroutinefunction``：
    这样 ``functools.partial``、带 ``async __call__`` 的对象、
    返回协程的普通函数，以及用户把钩子改写成同步方法的情况都能正确处理。
    """
    result = func(*args, **kwargs)
    if inspect.isawaitable(result):
        return await result
    return result


__all__ = ['common_call']
