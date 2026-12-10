#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
解析工具子包
=============
提供 curl 命令解析、页面操作处理、时间格式化等解析工具。

``CurlParser`` 实现位于 :mod:`crawlo.http.curl`，此处按名称懒转发（UTIL-12）。
"""

import importlib

from .page_utils import SelectorConverter, PageActionHandler
from .time_format import (
    format_datetime,
    format_duration,
    get_time_until_next,
)

__all__ = [
    # curl_parser
    'CurlParser',
    # page_utils
    'SelectorConverter',
    'PageActionHandler',
    # time_format
    'format_datetime',
    'format_duration',
    'get_time_until_next',
]


def __getattr__(name):
    if name == 'CurlParser':
        return importlib.import_module('crawlo.http.curl').CurlParser
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
