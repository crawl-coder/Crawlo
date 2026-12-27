#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
STAB-11 回归：RetryMiddleware 与 OffsiteMiddleware

- SCN-A-02：429 / 503 的 ``Retry-After``（秒数 / HTTP 日期）作为重试退避下限，超长值按上限截断；
- SCN-A-09：确定性下载错误（证书校验失败、重定向环 / 超过最大跳数、URL 无主机）不重试；
- SCN-A-04：OffsiteMiddleware 为跟随重定向的请求登记重定向守卫，域外跳转被拦截并计数。
"""

import asyncio
import ssl
import time
from email.utils import formatdate
from unittest.mock import Mock

import pytest

from crawlo.http import Request, Response
from crawlo.http._download_support import (
    _redirect_guard,
    check_redirect,
    is_deterministic_error,
    set_redirect_guard,
)
from crawlo.http.exceptions import DownloadError, IgnoreRequestError
from crawlo.middleware.offsite import OffsiteMiddleware
from crawlo.middleware.retry import RetryMiddleware, _RETRY_AFTER_MAX_SECONDS


def _retry_mw(max_retry_times: int = 3) -> RetryMiddleware:
    return RetryMiddleware(
        retry_http_codes=[500, 503, 429],
        ignore_http_codes=[],
        max_retry_times=max_retry_times,
        retry_exceptions=[],
        stats=Mock(),
        retry_priority=-1,
    )


def _spider():
    return Mock(_closing=False)


def _response(request, status, headers=None):
    response = Response(
        url=request.url, status=status, headers=headers or {}, request=request
    )
    response.set_header_items((headers or {}).items())
    return response


# ---------------------------------------------------------------------------
# SCN-A-02：Retry-After
# ---------------------------------------------------------------------------


class TestRetryAfter:
    @pytest.mark.parametrize("status", [429, 503])
    def test_seconds(self, status):
        request = Request("http://a.example/x")
        result = _retry_mw().process_response(
            request, _response(request, status, {"Retry-After": "3"}), _spider()
        )
        assert isinstance(result, Request)
        assert result.meta["retry_backoff"] == 3

    def test_header_name_case_insensitive(self):
        request = Request("http://a.example/x")
        result = _retry_mw().process_response(
            request, _response(request, 429, {"retry-after": "5"}), _spider()
        )
        assert result.meta["retry_backoff"] == 5

    def test_http_date(self):
        request = Request("http://a.example/x")
        when = formatdate(time.time() + 4, usegmt=True)
        result = _retry_mw().process_response(
            request, _response(request, 429, {"Retry-After": when}), _spider()
        )
        assert 2.5 <= result.meta["retry_backoff"] <= 4.5

    def test_capped(self):
        request = Request("http://a.example/x")
        result = _retry_mw().process_response(
            request, _response(request, 503, {"Retry-After": "86400"}), _spider()
        )
        assert result.meta["retry_backoff"] == _RETRY_AFTER_MAX_SECONDS

    @pytest.mark.parametrize("value", ["soon", "", "-5"])
    def test_invalid_or_past_falls_back_to_backoff(self, value):
        request = Request("http://a.example/x")
        result = _retry_mw().process_response(
            request, _response(request, 429, {"Retry-After": value}), _spider()
        )
        assert result.meta["retry_backoff"] == 1  # 第 1 次重试的指数退避

    def test_shorter_than_backoff_keeps_backoff(self):
        """Retry-After 只作为下限：比指数退避短时仍按指数退避"""
        request = Request("http://a.example/x", meta={"retry_times": 2})
        result = _retry_mw().process_response(
            request, _response(request, 429, {"Retry-After": "1"}), _spider()
        )
        assert result.meta["retry_backoff"] == 4

    def test_other_status_ignores_retry_after(self):
        request = Request("http://a.example/x")
        result = _retry_mw().process_response(
            request, _response(request, 500, {"Retry-After": "20"}), _spider()
        )
        assert result.meta["retry_backoff"] == 1

    def test_plain_headers_without_header_items(self):
        """第三方下载器构造的 Response（无完整响应头列表）同样可读"""
        request = Request("http://a.example/x")
        response = Response(
            url=request.url, status=429, headers={"Retry-After": "7"}, request=request
        )
        result = _retry_mw().process_response(request, response, _spider())
        assert result.meta["retry_backoff"] == 7


# ---------------------------------------------------------------------------
# SCN-A-09：确定性错误不重试
# ---------------------------------------------------------------------------


class TooManyRedirects(Exception):
    """模拟协议库的同名异常（按类名判定）"""


def _wrapped(original):
    error = DownloadError(f"{type(original).__name__}: {original}")
    error.original = original
    error.__cause__ = original
    return error


class TestDeterministicErrors:
    @pytest.mark.parametrize(
        "original",
        [
            TooManyRedirects("loop"),
            ssl.SSLCertVerificationError(1, "certificate verify failed"),
        ],
        ids=["redirects", "cert"],
    )
    def test_not_retried(self, original):
        request = Request("http://a.example/x")
        mw = _retry_mw()
        assert is_deterministic_error(_wrapped(original))
        assert mw.process_exception(request, _wrapped(original), _spider()) is None
        mw.stats.inc_value.assert_not_called()

    def test_nested_cause(self):
        """httpx：ConnectError ← httpcore.ConnectError ← ssl.SSLCertVerificationError"""
        inner = ssl.SSLCertVerificationError(1, "certificate verify failed")
        middle = ConnectionError("connect failed")
        middle.__cause__ = inner
        assert is_deterministic_error(_wrapped(middle))

    @pytest.mark.parametrize(
        "original",
        [asyncio.TimeoutError(), ConnectionResetError("reset"), OSError("dns")],
        ids=["timeout", "reset", "dns"],
    )
    def test_transient_still_retried(self, original):
        request = Request("http://a.example/x")
        assert not is_deterministic_error(_wrapped(original))
        result = _retry_mw().process_exception(request, _wrapped(original), _spider())
        assert isinstance(result, Request)
        assert result.meta["retry_times"] == 1


# ---------------------------------------------------------------------------
# SCN-A-04：重定向守卫
# ---------------------------------------------------------------------------


def _offsite_mw(stats=None):
    mw = OffsiteMiddleware(stats=stats or Mock(), allowed_domains=["example.com"])
    mw._compile_domains()
    return mw


@pytest.fixture(autouse=True)
def _reset_guard():
    token = _redirect_guard.set(None)
    yield
    _redirect_guard.reset(token)


class TestRedirectGuard:
    async def test_onsite_request_registers_guard(self):
        stats = Mock()
        mw = _offsite_mw(stats)
        await mw.process_request(Request("http://www.example.com/a"), _spider())
        check_redirect("http://sub.example.com/b")  # 站内：放行
        with pytest.raises(IgnoreRequestError):
            check_redirect("http://evil.test/c")
        stats.inc_value.assert_any_call("offsite_request_count")
        stats.inc_value.assert_any_call("offsite_request_count/evil.test")

    async def test_no_guard_when_redirects_disabled(self):
        mw = _offsite_mw()
        set_redirect_guard(lambda url: False)
        await mw.process_request(
            Request("http://www.example.com/a", allow_redirects=False), _spider()
        )
        check_redirect("http://evil.test/c")  # 不跟随重定向：不检查

    async def test_guard_replaced_per_request(self):
        """每个请求重新登记：前一个请求的守卫不会残留到不跟随重定向的请求"""
        mw = _offsite_mw()
        await mw.process_request(Request("http://example.com/a"), _spider())
        await mw.process_request(
            Request("http://example.com/b", allow_redirects=False), _spider()
        )
        check_redirect("http://evil.test/c")

    async def test_offsite_redirect_error_handled_like_offsite_request(self):
        """守卫抛出的 IgnoreRequestError 与直接请求外域相同：process_exception 识别为 Offsite"""
        mw = _offsite_mw()
        await mw.process_request(Request("http://example.com/a"), _spider())
        with pytest.raises(IgnoreRequestError) as exc_info:
            check_redirect("http://evil.test/c")
        assert (
            mw.process_exception(
                Request("http://example.com/a"), exc_info.value, _spider()
            )
            is None
        )
        assert "Offsite request filtered" in str(exc_info.value)


async def test_aiohttp_trace_config_only_for_guarded_requests():
    """1.8.2 性能：重定向守卫的 TraceConfig 不挂在主 session 上（每请求 6～7 个信号的开销），
    登记了守卫的请求改用挂 TraceConfig 的 session，与主 session 共用连接池与 CookieJar"""
    from unittest.mock import patch

    from crawlo.downloader import DownloaderBase
    from crawlo.downloader.aiohttp_downloader import AioHttpDownloader
    from crawlo.settings.setting_manager import SettingManager

    crawler = Mock()
    crawler.settings = SettingManager()
    downloader = AioHttpDownloader(crawler)
    with patch.object(DownloaderBase, "open", lambda self: None):
        downloader.open()
    session = downloader.session
    try:
        assert session.trace_configs == []
        assert downloader._session_for_request() is session  # 未登记守卫
        set_redirect_guard(lambda url: True)
        guarded = downloader._session_for_request()
        assert guarded is not session and len(guarded.trace_configs) == 1
        assert guarded.connector is session.connector
        assert guarded.cookie_jar is session.cookie_jar
        assert downloader._session_for_request() is guarded  # 复用
    finally:
        await downloader.close()
    assert guarded.closed and session.closed


def test_curl_http09_reply_is_retryable():
    """libcurl 对非 HTTP 响应报 1（UNSUPPORTED_PROTOCOL，"Received HTTP/0.9"）：服务端临时故障，仍重试；
    URL 格式错误（3）、重定向过多（47）、证书校验失败（60）为确定性错误"""
    exceptions = pytest.importorskip("curl_cffi.requests.exceptions")
    assert not is_deterministic_error(
        _wrapped(exceptions.InvalidSchema("Received HTTP/0.9 when not allowed", code=1))
    )
    for code in (3, 47, 60):
        assert is_deterministic_error(
            _wrapped(exceptions.RequestException("curl error", code=code))
        )
