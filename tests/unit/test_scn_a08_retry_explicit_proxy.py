#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
SCN-A-08 回归：重试时显式代理与中间件分配代理的区分

- 用户在 Request(proxy=...) 显式设置的代理：重试时保留（不清空、不直连）；
- ProxyMiddleware 分配的代理：网络错误重试时仍清空，交由代理中间件重新分配（轮换不被"固定"）；
- 显式代理与 ProxyMiddleware 同时存在时以显式为准（不覆盖、不降级直连）。
"""

import asyncio
from unittest.mock import Mock

from crawlo.http import Request
from crawlo.middleware.proxy import ProxyMiddleware
from crawlo.middleware.retry import RetryMiddleware
from crawlo.settings.setting_manager import SettingManager

P1 = "http://p1:8080"
P2 = "http://p2:8080"
EXPLICIT = "http://explicit:3128"


def _retry_mw(max_retry_times: int = 3) -> RetryMiddleware:
    return RetryMiddleware(
        retry_http_codes=[500, 502, 503],
        ignore_http_codes=[],
        max_retry_times=max_retry_times,
        retry_exceptions=[],
        stats=Mock(),
        retry_priority=-1,
    )


def _proxy_mw(**overrides) -> ProxyMiddleware:
    settings = SettingManager()
    for key, value in overrides.items():
        settings.set(key, value)
    return ProxyMiddleware(settings, stats=Mock())


def _spider():
    return Mock(_closing=False)


class TestExplicitProxyKept:
    def test_network_error_retry_keeps_explicit_proxy(self):
        request = Request("http://target.example/a", proxy=EXPLICIT)
        copy = _retry_mw().process_exception(request, asyncio.TimeoutError(), _spider())
        assert copy is not None
        assert copy.proxy == EXPLICIT

    def test_http_error_beyond_threshold_keeps_explicit_proxy(self):
        """超过换代理阈值的 HTTP 错误原逻辑会"切直连"；显式代理不得直连"""
        mw = _retry_mw(max_retry_times=3)
        request = Request("http://target.example/a", proxy=EXPLICIT)
        for _ in range(3):
            request = mw._retry(request, "503", _spider())
            assert request is not None
            assert request.proxy == EXPLICIT

    def test_set_proxy_after_construction_is_explicit(self):
        request = Request("http://target.example/a").set_proxy(EXPLICIT)
        copy = _retry_mw().process_exception(request, asyncio.TimeoutError(), _spider())
        assert copy.proxy == EXPLICIT


class TestMiddlewareProxyRotates:
    def test_assigned_proxy_cleared_on_network_retry(self):
        pmw = _proxy_mw(PROXY_LIST=[P1])
        request = Request("http://target.example/a")
        asyncio.run(pmw.process_request(request, None))
        assert request.proxy == P1
        copy = _retry_mw().process_exception(request, asyncio.TimeoutError(), _spider())
        assert copy.proxy is None, "中间件分配的代理在网络错误重试时应清空以便重新分配"

    def test_retry_copy_gets_new_proxy_from_pool(self):
        """p1 失败被拉黑后，重试副本由代理中间件重新分配到 p2（轮换不被固定）"""
        pmw = _proxy_mw(PROXY_LIST=[P1, P2], PROXY_MAX_FAILED_ATTEMPTS=1)
        pmw.proxies = [P1]  # 先确定性地分到 p1
        request = Request("http://target.example/a")
        asyncio.run(pmw.process_request(request, None))
        assert request.proxy == P1
        pmw.proxies = [P1, P2]
        pmw._record_failure(P1, "TimeoutError")  # p1 拉黑

        copy = _retry_mw().process_exception(request, asyncio.TimeoutError(), _spider())
        assert copy.proxy is None
        asyncio.run(pmw.process_request(copy, None))
        assert copy.proxy == P2

        # 再次重试：p2 同样是中间件分配的，仍会被清空交由中间件处理
        again = _retry_mw().process_exception(copy, asyncio.TimeoutError(), _spider())
        assert again.proxy is None

    def test_pool_downgrade_behaviour_unchanged(self):
        """中间件分配的代理被拉黑后仍按原逻辑产出直连降级副本"""
        pmw = _proxy_mw(PROXY_LIST=[P1], PROXY_MAX_FAILED_ATTEMPTS=1)
        request = Request("http://target.example/a")
        asyncio.run(pmw.process_request(request, None))
        copy = asyncio.run(pmw.process_exception(request, asyncio.TimeoutError(), None))
        assert copy is not None and copy.proxy is None
        assert copy.meta["proxy_downgraded"] is True


class TestExplicitWinsOverMiddleware:
    def test_middleware_does_not_override_explicit(self):
        pmw = _proxy_mw(PROXY_LIST=[P1])
        request = Request("http://target.example/a", proxy=EXPLICIT)
        asyncio.run(pmw.process_request(request, None))
        assert request.proxy == EXPLICIT

    def test_explicit_failure_not_downgraded_to_direct(self):
        pmw = _proxy_mw(PROXY_LIST=[P1], PROXY_MAX_FAILED_ATTEMPTS=1)
        request = Request("http://target.example/a", proxy=EXPLICIT)
        result = asyncio.run(
            pmw.process_exception(request, asyncio.TimeoutError(), None)
        )
        assert result is None, "显式代理失败不得降级为直连副本"

    def test_full_retry_cycle_keeps_explicit(self):
        """异常 → ProxyMiddleware 不降级 → Retry 保留显式代理 → 下一轮 ProxyMiddleware 不覆盖"""
        pmw = _proxy_mw(PROXY_LIST=[P1], PROXY_MAX_FAILED_ATTEMPTS=1)
        rmw = _retry_mw()
        request = Request("http://target.example/a", proxy=EXPLICIT)
        for _ in range(3):
            asyncio.run(pmw.process_request(request, None))
            assert request.proxy == EXPLICIT
            assert (
                asyncio.run(
                    pmw.process_exception(request, asyncio.TimeoutError(), None)
                )
                is None
            )
            request = rmw.process_exception(request, asyncio.TimeoutError(), _spider())
            assert request is not None and request.proxy == EXPLICIT
