#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""STAT-04：收尾速率唯一计算；忽略统计使用结构化状态码键；IStatsCollector 弃用"""

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from crawlo.http.exceptions import IgnoreRequestError
from crawlo.stats.collector import StatsCollector


def _collector():
    crawler = MagicMock()
    crawler.settings.get_bool.return_value = False
    return StatsCollector(crawler)


def test_rates_computed_once_in_finalize():
    stats = _collector()
    start = datetime.now() - timedelta(seconds=60)
    stats.set_value('start_time', start.strftime('%Y-%m-%d %H:%M:%S'))
    stats.set_value('item_successful_count', 30)
    stats.set_value('response_received_count', 60)

    with patch.object(StatsCollector, '_finalize', wraps=stats._finalize) as fin:
        stats.close_spider(MagicMock(name='s'), reason='finished')
        stats.close()
    assert fin.call_count == 1
    assert 29 <= stats.get_value('items_per_minute') <= 31
    assert 59 <= stats.get_value('pages_per_minute') <= 61


def test_close_without_close_spider_still_computes_rates():
    stats = _collector()
    start = datetime.now() - timedelta(seconds=30)
    stats.set_value('start_time', start.strftime('%Y-%m-%d %H:%M:%S'))
    stats.set_value('response_received_count', 30)
    stats.close()
    assert stats.get_value('pages_per_minute') is not None


@pytest.mark.asyncio
async def test_ignore_by_status_writes_structured_key():
    from crawlo.middleware.request_ignore import RequestIgnoreMiddleware

    stats = _collector()
    mw = RequestIgnoreMiddleware(stats=stats)
    request = MagicMock(url='http://example.com/a')
    await mw.request_ignore(
        IgnoreRequestError('response filtered: x - 404', status=404), request, None
    )
    await mw.request_ignore(
        IgnoreRequestError('Offsite request filtered'), request, None
    )

    assert stats.get_value('request_ignore_count/status_code/404') == 1
    assert stats.get_value('request_ignore_count') == 2
    aggregated = stats._aggregate_similar_stats(stats.get_stats())
    assert aggregated['request_ignore_count/status_code/404'] == 1


def test_response_filter_attaches_status():
    from crawlo.middleware.response_filter import ResponseFilterMiddleware

    mw = ResponseFilterMiddleware.__new__(ResponseFilterMiddleware)
    mw._is_response_allowed = MagicMock(return_value=False)
    mw._get_filter_reason = MagicMock(return_value='not allowed')
    mw.logger = MagicMock()
    with pytest.raises(IgnoreRequestError) as exc:
        mw.process_response(MagicMock(), MagicMock(status=503, url='u'), None)
    assert exc.value.status == 503


def test_istatscollector_deprecated():
    import crawlo.stats.interfaces as interfaces

    with pytest.warns(DeprecationWarning, match='StatsBackend'):
        assert interfaces.IStatsCollector is interfaces._IStatsCollector
