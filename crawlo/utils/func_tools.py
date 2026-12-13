# -*- coding: UTF-8 -*-
"""回调输出转换工具。

``transform`` 1.8 起弃用（方案 5.5，b1 核对补警告）：新运行时用
``crawlo.core.runtime.outputs.iter_outputs`` 统一处理回调与 errback 输出；调用公开名时发出
DeprecationWarning，计划 2.0 删除。现有引擎内部使用不告警的 ``_transform``。
"""

import asyncio
import warnings
from typing import Union, AsyncGenerator, Generator
from inspect import isgenerator, isasyncgen
from crawlo import Response, Request, Item
from crawlo.errors import TransformTypeError

T = Union[Request, Item]


def transform(
    func: Union[Generator[T, None, None], AsyncGenerator[T, None]], response: Response
) -> AsyncGenerator[Union[T, Exception], None]:
    """转换回调函数的输出为统一异步生成器（已弃用，计划 2.0 删除；行为同 ``_transform``）"""
    warnings.warn(
        "crawlo.utils.func_tools.transform 已弃用（计划 2.0 删除）：框架内部输出处理见 "
        "crawlo.core.runtime.outputs.iter_outputs；用户代码请直接迭代回调结果",
        DeprecationWarning,
        stacklevel=2,
    )
    return _transform(func, response)


async def _transform(
    func: Union[Generator[T, None, None], AsyncGenerator[T, None]], response: Response
) -> AsyncGenerator[Union[T, Exception], None]:
    """
    转换回调函数的输出为统一异步生成器

    Args:
        func: 同步或异步生成器函数
        response: 当前响应对象

    Yields:
        Union[T, Exception]: 生成请求/Item或异常对象

    Raises:
        TransformTypeError: 当输入类型不符合要求时
    """

    # 类型检查前置
    if not (isgenerator(func) or isasyncgen(func)):
        raise TransformTypeError(
            f'Callback must return generator or async generator, got {type(func).__name__}'
        )

    try:
        if isgenerator(func):
            # 同步生成器处理
            for item in func:
                yield item
        else:
            # 异步生成器处理
            async for item in func:
                yield item

    except (Exception, asyncio.CancelledError) as e:
        # 兼容 Python 3.7-3.14：
        # - 3.8 及之前：CancelledError 是 Exception 子类
        # - 3.9+：CancelledError 是 BaseException 子类，显式加入元组
        # 通过 athrow() 传入后必须重新抛出，否则违反异步生成器协议：
        #   RuntimeError: generator didn't stop after athrow()
        if isinstance(e, asyncio.CancelledError):
            raise
        yield e
