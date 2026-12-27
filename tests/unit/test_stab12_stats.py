# -*- coding: utf-8 -*-
"""
STAB-12：统计口径

- EXT-API-05：``response_total_bytes`` 只在响应带 ``Content-Length`` 时累加，分块传输 / 压缩站点为 0；
- EXT-API-06（= SCN-B-02）：新运行时 ``max_concurrent_seen`` 统计请求任务数（含等槽、回调中的任务），
  超过 ``CONCURRENCY``，利用率 > 100%；
- 结束统计 ``queue_size`` / ``queue/backlog`` 停在 LogInterval 第一个 tick 的值（新运行时种子已入队，
  如 35 / 111），全部请求处理完也不归零；
- HealthCheck ``total_responses`` 含重试响应，``total_requests`` 不含重试，前者大于后者。

端到端用例不走网络：请求阶段的中间件直接构造响应。
"""

import asyncio
from types import SimpleNamespace

import pytest

from crawlo import Request, Spider
from crawlo.http.response import Response


# ---------------------------------------------------------------------------
# EXT-API-05：response_total_bytes
# ---------------------------------------------------------------------------


class _Stats:
    def __init__(self, values=None):
        self.values = dict(values or {})

    def inc_value(self, key, count=1, start=0):
        self.values[key] = self.values.get(key, start) + count

    def set_value(self, key, value):
        self.values[key] = value

    def get_value(self, key, default=None):
        return self.values.get(key, default)

    def get_stats(self):
        return dict(self.values)


def _response(body, headers):
    return Response(
        'http://example.com/',
        body=body,
        headers=headers,
        request=Request('http://example.com/'),
    )


def test_response_total_bytes_uses_body_length_without_content_length():
    from crawlo.middleware.response_code import ResponseCodeMiddleware

    stats = _Stats()
    mw = ResponseCodeMiddleware(stats)
    mw.process_response(
        None, _response(b'x' * 123, {'Content-Type': 'text/html'}), None
    )
    assert stats.values['response_total_bytes'] == 123


def test_response_total_bytes_keeps_content_length_when_present():
    from crawlo.middleware.response_code import ResponseCodeMiddleware

    stats = _Stats()
    mw = ResponseCodeMiddleware(stats)
    # 压缩站点：Content-Length 是传输字节数（与解压后的 body 长度不同），有该头时口径不变
    mw.process_response(None, _response(b'x' * 500, {'Content-Length': '200'}), None)
    mw.process_response(None, _response(b'', {}), None)
    assert stats.values['response_total_bytes'] == 200


def test_response_total_bytes_invalid_content_length_falls_back_to_body():
    from crawlo.middleware.response_code import ResponseCodeMiddleware

    stats = _Stats()
    mw = ResponseCodeMiddleware(stats)
    mw.process_response(None, _response(b'abcd', {'Content-Length': 'oops'}), None)
    assert stats.values['response_total_bytes'] == 4


# ---------------------------------------------------------------------------
# EXT-API-06：新运行时峰值并发按 Limiter 下载槽位统计
# ---------------------------------------------------------------------------


def test_limiter_tracks_peak_slots():
    from crawlo.core.runtime.limiter import Limiter

    async def main():
        limiter = Limiter(4)
        slots = [await limiter.acquire(Request(f'http://a{i}.com/')) for i in range(3)]
        for s in slots:
            limiter.release(s)
        slot = await limiter.acquire(Request('http://b.com/'))
        limiter.release(slot)
        return limiter

    limiter = asyncio.run(main())
    assert limiter.in_use == 0
    assert limiter.max_in_use == 3


def _collector(engine):
    from crawlo.settings.setting_manager import SettingManager
    from crawlo.stats.collector import StatsCollector

    crawler = SimpleNamespace(
        settings=SettingManager({'STATS_DUMP': False}), _engine=engine
    )
    return StatsCollector(crawler)


def _task_manager(seen, limit):
    return SimpleNamespace(
        get_stats=lambda: {
            'concurrency_limit': limit,
            'max_concurrent_seen': seen,
            'concurrency_utilization': round(seen / limit * 100, 2),
        }
    )


def test_runtime_max_concurrent_seen_uses_limiter_peak():
    limiter = SimpleNamespace(max_in_use=8, capacity=8)
    engine = SimpleNamespace(
        is_runtime_engine=True, limiter=limiter, task_manager=_task_manager(10, 8)
    )
    collector = _collector(engine)
    collector._collect_task_manager_stats()
    assert collector.get_value('max_concurrent_seen') == 8
    assert collector.get_value('concurrency_limit') == 8
    assert collector.get_value('concurrency_utilization') == 100.0


def test_legacy_max_concurrent_seen_unchanged():
    engine = SimpleNamespace(task_manager=_task_manager(4, 8))
    collector = _collector(engine)
    collector._collect_task_manager_stats()
    assert collector.get_value('max_concurrent_seen') == 4
    assert collector.get_value('concurrency_utilization') == 50.0


# ---------------------------------------------------------------------------
# 端到端：结束统计 queue/backlog 归零、峰值不超过 CONCURRENCY、HealthCheck 口径
# ---------------------------------------------------------------------------


class _FakeDownloadMiddleware:
    """请求阶段直接返回响应（不走网络）；``?status=503`` 的请求前两次返回 503"""

    attempts: dict = {}

    @classmethod
    def create_instance(cls, crawler):
        return cls()

    async def process_request(self, request, spider):
        await asyncio.sleep(0.01)
        status = 200
        if 'status=503' in request.url:
            n = self.attempts.get(request.url, 0)
            self.attempts[request.url] = n + 1
            if n < 2:
                status = 503
        return Response(
            request.url,
            body=b'<html>ok</html>',
            status=status,
            request=request,
            headers={'Content-Type': 'text/html'},
        )


def _run(legacy, n_seeds=40, retry_every=0):
    from crawlo.crawler import CrawlerProcess
    from crawlo.settings.setting_manager import SettingManager

    _FakeDownloadMiddleware.attempts = {}

    class S(Spider):
        name = f'stab12_{int(legacy)}_{retry_every}'

        def start_requests(self):
            for i in range(n_seeds):
                q = 'status=503' if retry_every and i % retry_every == 0 else 'ok'
                yield Request(f'http://stab12.test/p{i}?{q}', dont_filter=True)

        def parse(self, response):
            pass

    settings = {
        'LEGACY_ENGINE': legacy,
        'LOG_LEVEL': 'CRITICAL',
        'LOG_FILE': None,
        'STATS_DUMP': False,
        'CONCURRENCY': 4,
        'DOWNLOAD_DELAY': 0,
        'RANDOMNESS': False,
        'LOG_INTERVAL': 60,
        'QUEUE_TYPE': 'memory',
        'FILTER_CLASS': 'crawlo.filters.memory_filter.MemoryFilter',
        'MAX_RETRY_TIMES': 2,
        'RETRY_HTTP_CODES': [503],
        'MIDDLEWARES': {f'{__name__}._FakeDownloadMiddleware': 50},
    }

    async def go():
        return await asyncio.wait_for(
            CrawlerProcess(SettingManager()).crawl(S, settings=settings), 60
        )

    crawler = asyncio.run(go())
    return crawler, dict(crawler.final_stats or {})


@pytest.mark.parametrize('legacy', [False, True], ids=['runtime', 'legacy'])
@pytest.mark.parametrize('retry_every', [0, 5], ids=['seeds', 'retry'])
def test_final_backlog_is_zero_and_peak_within_limit(legacy, retry_every):
    crawler, stats = _run(legacy, retry_every=retry_every)
    assert crawler.close_reason == 'finished'
    assert stats.get('response_received_count', 0) >= 40
    assert stats.get('queue_size') == 0, stats.get('queue_size')
    assert stats.get('queue/backlog') == 0, stats.get('queue/backlog')
    assert stats.get('max_concurrent_seen', 0) <= 4, stats.get('max_concurrent_seen')
    assert stats.get('concurrency_utilization', 0) <= 100


def test_health_check_responses_not_more_than_requests():
    """total_requests 计入重试（request_scheduler_count + retry_count）"""
    from crawlo.extensions.health_check import HealthCheckExtension

    ext = HealthCheckExtension.__new__(HealthCheckExtension)
    ext.settings = SimpleNamespace(get_bool=lambda key, default=False: default)
    ext.stats = {'total_requests': 0, 'total_responses': 0, 'error_responses': 0}
    ext.crawler = SimpleNamespace(
        stats=_Stats(
            {
                'request_scheduler_count': 40,
                'retry_count': 16,
                'response_received_count': 56,
                'response_status_code/503': 16,
                'response_status_code/200': 40,
            }
        )
    )
    ext._sync_from_crawler_stats()
    assert ext.stats['total_requests'] == 56
    assert ext.stats['total_responses'] == 56
    assert ext.stats['error_responses'] == 16
