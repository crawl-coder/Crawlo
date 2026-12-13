#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
回归：CloudflareBypassMiddleware 绕过次数 / 降级链用尽时 process_response 不得返回 None

此前 _handle_bypass_retry / _handle_escalation 用尽时返回 None，process_response 直接透传，
MiddlewareManager 把 None 判为 InvalidOutputError（"must return Request or Response"）。
现在用尽时放行原响应，交给后续中间件 / callback 处理。
"""

from unittest.mock import Mock

import pytest

from crawlo.http.request import Request
from crawlo.http.response import Response
from crawlo.middleware.cloudflare_bypass import CloudflareBypassMiddleware


def _make_middleware(chain=('cloakbrowser',), max_retries=2):
    crawler = Mock()
    values = {'CLOUDFLARE_BYPASS_DOWNLOADER_CHAIN': list(chain)}
    crawler.settings.get.side_effect = lambda key, default=None: values.get(
        key, default
    )
    crawler.settings.get_int.return_value = max_retries
    crawler.settings.get_bool.return_value = False  # 关闭 cookie 缓存
    return CloudflareBypassMiddleware(crawler)


def _challenge(request):
    return Response(
        request.url,
        headers={'cf-ray': 'abc'},
        body=b'<title>Just a moment...</title>',
        status=403,
        request=request,
    )


class TestCloudflareBypassExhausted:
    @pytest.mark.asyncio
    async def test_retry_exhausted_returns_original_response(self):
        mw = _make_middleware(max_retries=2)
        request = Request('https://example.com/a', meta={'cloudflare_bypass_count': 2})
        response = _challenge(request)

        result = await mw.process_response(request, response, None)

        assert result is response

    @pytest.mark.asyncio
    async def test_escalation_exhausted_returns_original_response(self):
        mw = _make_middleware(chain=('cloakbrowser',))
        request = Request(
            'https://example.com/b',
            meta={
                'cloudflare_bypass_attempted': True,
                'cloudflare_bypass_chain_index': 0,
            },
        )
        response = _challenge(request)
        response.status = 200  # 隐身浏览器拿到 200 但页面仍是挑战页 → 走降级分支
        mw._is_cloudflare_challenge = lambda resp: True

        result = await mw.process_response(request, response, None)

        assert result is response

    @pytest.mark.asyncio
    async def test_retry_available_still_returns_request(self):
        mw = _make_middleware(max_retries=2)
        request = Request('https://example.com/c')
        response = _challenge(request)

        result = await mw.process_response(request, response, None)

        assert isinstance(result, Request)
        assert result.meta.get('cloudflare_bypass_count') == 1
