# -*- coding: utf-8 -*-
"""
K2：代理 / 连接串凭据不得明文进入日志

- ``redact_url`` 处理查询参数中的凭据（``?password=`` / ``?token=`` …）、密码中未编码的 ``@``、
  字典形式的代理配置；
- RetryMiddleware 清除 / 继续使用代理时的 DEBUG 日志不再输出明文代理。
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from crawlo.utils.redact import redact_url


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("http://user:p@ss@proxy:8080", "http://user:***@proxy:8080"),
        ("http://user:a@b@c@proxy:8080/x?y=1", "http://user:***@proxy:8080/x?y=1"),
        ("redis://:pw@h:6379/0?password=abc", "redis://:***@h:6379/0?password=***"),
        (
            "https://api.example.com/get?token=T0K&num=1",
            "https://api.example.com/get?token=***&num=1",
        ),
        (
            "https://oapi.dingtalk.com/robot/send?access_token=xyz",
            "https://oapi.dingtalk.com/robot/send?access_token=***",
        ),
        ("http://h/p?Password=1&api_key=2#f", "http://h/p?Password=***&api_key=***#f"),
        ("http://h/p?tokens=1&mypassword=2", "http://h/p?tokens=1&mypassword=2"),
        ("http://h/p?password=", "http://h/p?password="),
        # 不误伤：无凭据 URL、端口、路径中的 @
        ("http://proxy:8080", "http://proxy:8080"),
        ("http://host:8080/path@foo", "http://host:8080/path@foo"),
        ("direct", "direct"),
        (
            "Using proxy: http://u:s3cret@1.2.3.4:80 for http://t/",
            "Using proxy: http://u:***@1.2.3.4:80 for http://t/",
        ),
    ],
)
def test_redact_url_cases(raw, expected):
    assert redact_url(raw) == expected


def test_redact_url_dict_proxy_config():
    masked = redact_url(
        {"server": "http://p:1", "username": "bob", "password": "s3cret"}
    )
    assert "s3cret" not in masked and "bob" not in masked
    assert "http://p:1" in masked
    masked = redact_url({"http": "http://u:s3cret@p:1", "https": None})
    assert "s3cret" not in masked
    assert "http://u:***@p:1" in masked


def _retry_middleware():
    from crawlo.middleware.retry import RetryMiddleware

    mw = RetryMiddleware(
        retry_http_codes=[503],
        ignore_http_codes=[],
        max_retry_times=4,
        retry_exceptions=[],
        stats=MagicMock(),
        retry_priority=-1,
    )
    mw.logger = MagicMock()
    return mw


@pytest.mark.parametrize(
    "retry_times,reason", [(0, "503"), (3, "503"), (0, "ConnectError")]
)
def test_retry_middleware_does_not_log_plain_proxy(retry_times, reason):
    from crawlo.http import Request
    from crawlo.middleware.retry import _MW_PROXY_META_KEY

    proxy = "http://user:S3cr3t@proxy.example.com:8080"
    request = Request(
        "http://example.com/",
        proxy=proxy,
        meta={_MW_PROXY_META_KEY: proxy, "retry_times": retry_times},
    )
    mw = _retry_middleware()
    assert mw._retry(request, reason, SimpleNamespace()) is not None
    logged = repr(mw.logger.mock_calls)
    assert "proxy" in logged
    assert "S3cr3t" not in logged


def test_mask_proxy_also_masks_query_credentials():
    from crawlo.middleware.proxy import mask_proxy

    assert mask_proxy("http://u:p@ss@h:1/?token=T") == "http://***:***@h:1/?token=***"
    assert mask_proxy("http://h:1/?token=T") == "http://h:1/?token=***"
