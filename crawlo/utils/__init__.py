# -*- coding:UTF-8 -*-
"""
# @Time    :    2025-02-05 13:57
# @Author  :   oscar
# @Desc    :   Crawlo 框架核心工具模块

此模块包含框架内部使用的核心工具，也包含原 helpers 包的通用工具。
"""

from .request.response_helper import (
    parse_cookies,
    regex_search,
    regex_findall,
    regex_findone,
    get_header_value,
)

from .request.fingerprint import FingerprintGenerator

# 中间件优先级常量
from crawlo.middleware.priority import (
    MiddlewarePriority,
    MiddlewarePriorityGroup,
    BUILTIN_MIDDLEWARE_PRIORITIES,
    get_default_middleware_priority,
)


def __getattr__(name):
    """延迟导入 request_serializer 和 batch，避免循环导入。

    这两个模块间接依赖 crawlo.logging（通过 crawlo.network → response），
    此前 logging/manager.py 经 crawlo.core.singleton 间接触发本包导入，会形成循环
    （1.8 起 LogManager 自带单例，已不再依赖）；保持延迟导入以降低导入开销。
    """
    if name in ('EncodingDetector', 'detect_encoding', 'decode_body'):
        # 编码检测在 crawlo.http._encoding（HTTP-02）；惰性再导出，utils 不导入上层
        import importlib

        return getattr(importlib.import_module('crawlo.http._encoding'), name)
    if name == 'RequestSerializer':
        from .request.request_serializer import RequestSerializer

        return RequestSerializer
    elif name in (
        'BatchProcessor',
        'RedisBatchProcessor',
        'batch_process',
        'process_in_batches',
    ):
        # 1.8（UTIL-05）：batch 已弃用。`import crawlo.utils` 不告警，
        # 只有真正取用这些符号时才告警（stacklevel 指向调用方）
        import warnings

        with warnings.catch_warnings():
            # 子包导入时自身也会告警，这里屏蔽，避免重复且指向 importlib 内部
            warnings.simplefilter('ignore', DeprecationWarning)
            from . import batch as _batch

        warnings.warn(
            _batch.BATCH_DEPRECATION_MESSAGE, DeprecationWarning, stacklevel=2
        )
        return getattr(_batch, name)
    raise AttributeError(f"module 'crawlo.utils' has no attribute '{name}'")


__all__ = [
    # response_helper
    "parse_cookies",
    "regex_search",
    "regex_findall",
    "regex_findone",
    "get_header_value",
    # fingerprint
    "FingerprintGenerator",
    # request_serializer (lazy)
    "RequestSerializer",
    # encoding_detector
    "EncodingDetector",
    "detect_encoding",
    "decode_body",
    # batch (lazy)
    "BatchProcessor",
    "RedisBatchProcessor",
    "batch_process",
    "process_in_batches",
    # priority
    "MiddlewarePriority",
    "MiddlewarePriorityGroup",
    "BUILTIN_MIDDLEWARE_PRIORITIES",
    "get_default_middleware_priority",
]
