#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
编码检测（兼容路径）：实现已移至 ``crawlo.http._encoding``（HTTP-02），这里惰性再导出公开名称。
"""

import importlib

_PUBLIC = (
    'EncodingDetector',
    'detect_encoding',
    'decode_body',
    'read_bom',
    'resolve_encoding',
    'http_content_type_encoding',
    'html_body_declared_encoding',
)


def __getattr__(name):
    if name in _PUBLIC:
        return getattr(importlib.import_module('crawlo.http._encoding'), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
