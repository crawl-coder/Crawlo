#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""兼容路径：实现已迁至 :mod:`crawlo.commands._redis_url`（1.8，UTIL-11），计划 2.0 删除。"""

import importlib
import warnings

warnings.warn(
    "crawlo.utils.redis_cli 已迁至 crawlo.commands._redis_url（计划 2.0 删除旧路径）",
    DeprecationWarning,
    stacklevel=2,
)

_impl = importlib.import_module("crawlo.commands._redis_url")
DEFAULT_REDIS_URL = _impl.DEFAULT_REDIS_URL
resolve_redis_url = _impl.resolve_redis_url

__all__ = ["DEFAULT_REDIS_URL", "resolve_redis_url"]
