#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
编码检测（兼容路径）
==================
实现位于 ``crawlo.http._encoding``（HTTP-02）。本包惰性再导出原有名称：utils 层不导入上层，
也避免 ``import crawlo.utils`` 时连带导入 http 包。
"""

import importlib

__all__ = [
    'EncodingDetector',
    'detect_encoding',
    'decode_body',
]


def __getattr__(name):
    if name in __all__:
        return getattr(importlib.import_module('crawlo.http._encoding'), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
