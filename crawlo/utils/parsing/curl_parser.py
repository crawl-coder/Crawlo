#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
兼容路径：``CurlParser`` 实现已迁至 :mod:`crawlo.http.curl`（1.8，UTIL-12）。

按名称懒转发，utils 层不在导入期依赖 http 层；旧写法继续可用。
"""

import importlib


def __getattr__(name):
    if name == 'CurlParser':
        return importlib.import_module('crawlo.http.curl').CurlParser
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
