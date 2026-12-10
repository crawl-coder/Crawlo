#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
回归：中间件产出新请求并重新入队时，原请求不得被当作下载失败

场景：CloudflareBypass 等中间件在 process_response 中返回新 Request，
MiddlewareManager 将其入队后 download() 返回 None。引擎此前把 None 一律
视为"下载器返回空响应"，导致假失败（errback + 失败统计）以及分布式模式下
原消息被 NACK 重投、与新请求重复抓取。
"""

from unittest.mock import AsyncMock, Mock, patch

import pytest

from crawlo.http.request import Request
from crawlo.http.response import Response
from crawlo.middleware.middleware_manager import (
    RESCHEDULED_META_KEY,
    MiddlewareManager,
    pop_rescheduled_flag,
)
from crawlo.errors import Failure
from tests.unit.test_engine_phase5_coverage import _make_minimal_engine


def _make_manager(download_func):
    crawler = Mock()
    crawler.settings = {}
    crawler.engine.enqueue_request = AsyncMock()
    crawler.subscriber.notify = AsyncMock()
    return MiddlewareManager(crawler, download_func=download_func)


def _response_for(request, status=200):
    # 用 spec Mock 而非真实 Response：真实构造会走编码探测，与本用例无关
    return Mock(spec=Response, url=request.url, status=status, request=request)


class TestMiddlewareManagerRescheduled:
    @pytest.mark.asyncio
    async def test_new_request_enqueued_marks_original(self):
        original = Request('http://example.com/a')
        new_request = Request('http://example.com/a?bypass=1')
        manager = _make_manager(AsyncMock(side_effect=_response_for))
        manager.methods['process_response'].append(
            lambda req, resp, spider: new_request
        )

        result = await manager.download(original)

        assert result is None
        manager.crawler.engine.enqueue_request.assert_awaited_once_with(new_request)
        assert original.meta.get(RESCHEDULED_META_KEY) is True
        assert RESCHEDULED_META_KEY not in new_request.meta

    @pytest.mark.asyncio
    async def test_reschedule_inside_retry_chain_marks_original(self):
        """重试（retry_times>0）后再产出新请求入队，标记应传递到最外层原请求"""
        original = Request('http://example.com/b')
        retry_request = Request('http://example.com/b', meta={'retry_times': 1})
        new_request = Request('http://example.com/b?bypass=1')
        outputs = iter([retry_request, new_request])

        manager = _make_manager(AsyncMock(side_effect=_response_for))
        manager.RETRY_BACKOFF_BASE = 0
        manager.methods['process_response'].append(
            lambda req, resp, spider: next(outputs)
        )

        result = await manager.download(original)

        assert result is None
        manager.crawler.engine.enqueue_request.assert_awaited_once_with(new_request)
        assert original.meta.get(RESCHEDULED_META_KEY) is True

    @pytest.mark.asyncio
    async def test_genuine_none_is_not_marked(self):
        original = Request('http://example.com/c')
        manager = _make_manager(AsyncMock(return_value=None))

        assert await manager.download(original) is None
        assert RESCHEDULED_META_KEY not in original.meta

    @pytest.mark.asyncio
    async def test_stale_flag_cleared_on_entry(self):
        """同一对象再次下载时，上一次残留的标记不得影响本次结果"""
        request = Request('http://example.com/d', meta={RESCHEDULED_META_KEY: True})
        manager = _make_manager(AsyncMock(return_value=None))

        assert await manager.download(request) is None
        assert pop_rescheduled_flag(request) is False


class TestEngineRescheduledResponse:
    @pytest.mark.asyncio
    async def test_fetch_returns_none_for_rescheduled_request(self):
        engine = _make_minimal_engine()
        engine.spider = Mock()
        request = Request('http://example.com/e')

        async def fetch(req):
            req.meta[RESCHEDULED_META_KEY] = True
            return None

        engine.downloader = Mock()
        engine.downloader.fetch = AsyncMock(side_effect=fetch)

        assert await engine._fetch(request) is None
        assert RESCHEDULED_META_KEY not in request.meta

    @pytest.mark.asyncio
    async def test_fetch_still_fails_for_genuine_none(self):
        engine = _make_minimal_engine()
        engine.spider = Mock()
        engine.downloader = Mock()
        engine.downloader.fetch = AsyncMock(return_value=None)
        request = Request('http://example.com/f')

        failure = await engine._fetch(request)
        assert isinstance(failure, Failure)
        assert failure.request is request

    @pytest.mark.asyncio
    async def test_crawl_acks_success_without_errback(self):
        engine = _make_minimal_engine()
        engine.spider = Mock()
        engine.crawler = Mock()
        engine.task_manager = Mock()

        async def run_inline(coro):
            return await coro

        engine.task_manager.create_task_nowait = AsyncMock(side_effect=run_inline)
        engine._handle_spider_output = AsyncMock()

        errback = AsyncMock()
        request = Request('http://example.com/g', errback=errback)

        async def fetch(req):
            req.meta[RESCHEDULED_META_KEY] = True
            return None

        engine.downloader = Mock()
        engine.downloader.fetch = AsyncMock(side_effect=fetch)

        with patch('crawlo.core.engine._ack_message', new_callable=AsyncMock) as ack:
            await engine._crawl(request)

        errback.assert_not_awaited()
        engine._handle_spider_output.assert_not_awaited()
        ack.assert_awaited_once_with(request, engine, success=True)
        engine.crawler.stats.inc_value.assert_not_called()
