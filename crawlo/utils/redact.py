#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""连接串脱敏：日志、异常信息、统计输出中不得出现 Redis / Mongo / 代理等连接串里的密码"""

import re

__all__ = ['redact_url']

# scheme://user:password@host → scheme://user:***@host；无用户名时 scheme://:password@host → scheme://:***@host
_CREDENTIALS_RE = re.compile(
    r'(?P<prefix>[a-zA-Z][a-zA-Z0-9+.\-]*://[^:/@\s]*:)(?P<secret>[^@\s]*)@'
)


def redact_url(url) -> str:
    """把 URL 中的密码替换为 ``***``；非字符串原样转为字符串"""
    if url is None:
        return 'None'
    return _CREDENTIALS_RE.sub(lambda m: f"{m.group('prefix')}***@", str(url))
