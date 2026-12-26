#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""配置值类型转换规则（SET-03）。实现位于 :mod:`crawlo.utils.coerce`（settings 层位于 utils 之上）。"""

from crawlo.utils.coerce import (  # noqa: F401
    BOOL_STRINGS,
    FALSE_STRINGS,
    TRUE_STRINGS,
    parse_bool,
    to_float,
    to_int,
)

__all__ = [
    'TRUE_STRINGS',
    'FALSE_STRINGS',
    'BOOL_STRINGS',
    'parse_bool',
    'to_int',
    'to_float',
]
