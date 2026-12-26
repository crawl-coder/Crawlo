#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
Redis Streams 工具函数（已弃用，计划 2.0 删除）

这些函数只供 Redis Stream 队列后端内部使用（方案 5.5，b1 核对补警告）：实现已移到私有模块
``crawlo.utils.redis._stream``，本模块保留一个版本的转发——访问任何名字时发出
DeprecationWarning，返回同一对象。
"""

import importlib
import warnings
from typing import Any

_IMPL = 'crawlo.utils.redis._stream'


def __dir__():
    return list(importlib.import_module(_IMPL).__all__)


def __getattr__(name: str) -> Any:
    impl = importlib.import_module(_IMPL)
    if name.startswith('_') or name not in impl.__all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    warnings.warn(
        f"crawlo.utils.redis.stream_utils.{name} 已弃用（计划 2.0 删除）：它是 Redis Stream "
        "队列后端的内部工具，无公开替代；队列操作请经 QueueManager",
        DeprecationWarning,
        stacklevel=2,
    )
    return getattr(impl, name)


# 星号导入（from ... import *）也经 __getattr__ 取值并告警，保持 1.7 的可导入名字
__all__ = list(importlib.import_module(_IMPL).__all__)
