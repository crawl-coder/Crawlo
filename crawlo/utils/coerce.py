#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
配置值类型转换的唯一规则（SET-03）
=================================

``SettingManager.get_*``、``safe_get_config``、``ConfigUtils``、环境变量读取与配置校验
共用这里的布尔词表和数值转换，避免"校验认为合法、读取却报错"（如 ``'yes'``）。

各调用方遇到无法识别的值时仍保留各自原有的回退方式（报错 / 视为真 / 视为假），
因此旧输入的结果不变，只是放宽了可接受的写法。
"""

from typing import Any, Optional

TRUE_STRINGS = frozenset({'1', 'true', 'yes', 'on'})
FALSE_STRINGS = frozenset({'0', 'false', 'no', 'off'})
BOOL_STRINGS = TRUE_STRINGS | FALSE_STRINGS


def parse_bool(value: Any) -> Optional[bool]:
    """布尔解析：bool / 数字直接转换；字符串按词表（大小写、首尾空白不敏感）；无法识别返回 None"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, (str, bytes)):
        text = (value.decode() if isinstance(value, bytes) else value).strip().lower()
        if text in TRUE_STRINGS:
            return True
        if text in FALSE_STRINGS:
            return False
    return None


def to_int(value: Any, default: Any = 0) -> Any:
    """整数转换；None 回退 default，其余无法转换时抛 ValueError / TypeError（与 int() 一致）"""
    if value is None:
        return default
    if isinstance(value, str) and not value.strip():
        return default
    return int(value)


def to_float(value: Any, default: Any = 0.0) -> Any:
    """浮点转换；None 回退 default，其余无法转换时抛 ValueError / TypeError（与 float() 一致）"""
    if value is None:
        return default
    if isinstance(value, str) and not value.strip():
        return default
    return float(value)


__all__ = [
    'TRUE_STRINGS',
    'FALSE_STRINGS',
    'BOOL_STRINGS',
    'parse_bool',
    'to_int',
    'to_float',
]
