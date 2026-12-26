#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""连接串脱敏：日志、异常信息、统计输出中不得出现 Redis / Mongo / 代理等连接串里的密码"""

import re
from collections.abc import Mapping

__all__ = ['redact_url']

# scheme://user:password@host → scheme://user:***@host；无用户名时 scheme://:password@host → scheme://:***@host
# userinfo 贪婪匹配到 authority 内最后一个 '@'：密码含未编码的 '@' 时整段打掉，而不是只打掉第一个 '@' 之前的部分
_CREDENTIALS_RE = re.compile(
    r'(?P<prefix>[a-zA-Z][a-zA-Z0-9+.\-]*://[^:/@\s]*:)(?P<secret>[^/?#\s]*)@'
)

# 查询参数中的凭据：?password=xxx / &token=xxx / ?access_token=xxx ……
_SENSITIVE_PARAMS = (
    'password',
    'passwd',
    'pwd',
    'pass',
    'token',
    'access_token',
    'refresh_token',
    'auth_token',
    'secret',
    'client_secret',
    'api_key',
    'apikey',
    'auth',
    'authorization',
)
_QUERY_RE = re.compile(
    r'(?P<prefix>[?&;](?:' + '|'.join(_SENSITIVE_PARAMS) + r')=)(?P<secret>[^&#\s]*)',
    re.IGNORECASE,
)

# 字典形式的代理配置（如 Playwright 的 {"server": ..., "username": ..., "password": ...}）中按键名打码
_SENSITIVE_KEYS = frozenset(_SENSITIVE_PARAMS) | {'username', 'user'}


def _redact_text(text: str) -> str:
    text = _CREDENTIALS_RE.sub(lambda m: f"{m.group('prefix')}***@", text)
    return _QUERY_RE.sub(
        lambda m: f"{m.group('prefix')}***" if m.group('secret') else m.group(0), text
    )


def redact_url(url) -> str:
    """把 URL 中的密码与查询参数里的凭据替换为 ``***``

    字典（如 ``{"http": url}`` 或 Playwright 代理配置）逐值脱敏，凭据键整体打码；
    其他非字符串原样转为字符串。
    """
    if url is None:
        return 'None'
    if isinstance(url, Mapping):
        redacted = {
            key: (
                '***'
                if str(key).lower() in _SENSITIVE_KEYS and value
                else redact_url(value)
            )
            for key, value in url.items()
        }
        return str(redacted)
    return _redact_text(str(url))
