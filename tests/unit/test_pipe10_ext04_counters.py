#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
PIPE-10 / EXT-04：item 与调度计数直接累加；LEGACY_EVENT_COUNTERS 两个取值都要验证。
"""

from unittest.mock import MagicMock

import pytest

from crawlo.event import CrawlerEvent, Subscriber
from crawlo.items.exceptions import ItemDiscard
from crawlo.pipelines.manager import PipelineManager
from crawlo.settings.setting_manager import SettingManager
from crawlo.stats.collector import StatsCollector


def _crawler(legacy):
    crawler = MagicMock()
    crawler.settings = SettingManager({'LEGACY_EVENT_COUNTERS': legacy})
    crawler.stats = StatsCollector(crawler)
    crawler.subscriber = Subscriber()
    return crawler


def _manager(crawler, *methods):
    pm = PipelineManager.__new__(PipelineManager)
    pm.crawler = crawler
    pm.methods = list(methods)
    pm.logger = MagicMock()
    return pm


def _ok(item, spider):
    return item


def _discard(item, spider):
    raise ItemDiscard("dup")


def _boom(item, spider):
    raise ValueError("bad item")


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
async def test_item_counters(legacy):
    crawler = _crawler(legacy)
    await _manager(crawler, _ok).process_item({"a": 1})
    with pytest.raises(ItemDiscard):
        await _manager(crawler, _discard).process_item({"a": 2})

    stats = crawler.stats
    expected = None if legacy else 1  # legacy：由 LogStats 订阅事件计数
    assert stats.get_value('item_successful_count') == expected
    assert stats.get_value('item_discard_count') == expected


@pytest.mark.asyncio
async def test_item_error_counted_and_emitted():
    crawler = _crawler(False)
    seen = []

    async def on_error(item, exc, spider):
        seen.append(type(exc).__name__)

    crawler.subscriber.subscribe(on_error, event=CrawlerEvent.ITEM_ERROR)
    with pytest.raises(ValueError):
        await _manager(crawler, _boom).process_item({"a": 3})
    for task in list(crawler.subscriber._pending):
        await task

    assert crawler.stats.get_value('item_error_count') == 1
    assert seen == ['ValueError']


@pytest.mark.parametrize("legacy", [False, True])
def test_log_stats_subscriptions(legacy):
    from crawlo.extensions.log_stats import LogStats

    handlers = LogStats(_crawler(legacy)).subscribed_handlers()
    if legacy:
        assert {'item_successful', 'item_discard', 'request_scheduled'} <= set(handlers)
    else:
        assert tuple(handlers) == ('spider_closed',)


def test_extension_manager_respects_declared_handlers():
    from crawlo.extensions import ExtensionManager

    class Ext:
        def subscribed_handlers(self):
            return ('spider_closed',)

        async def spider_closed(self):
            pass

        async def response_received(self, response, spider):
            pass

    crawler = _crawler(False)
    mgr = ExtensionManager.__new__(ExtensionManager)
    mgr.crawler = crawler
    mgr.extensions = [Ext()]
    mgr._subscribe_extensions()

    assert crawler.subscriber.has_subscribers(CrawlerEvent.SPIDER_CLOSED)
    assert not crawler.subscriber.has_subscribers(CrawlerEvent.RESPONSE_RECEIVED)


def test_health_check_reads_counts_from_stats():
    from crawlo.extensions.health_check import HealthCheckExtension

    crawler = _crawler(False)
    for key, n in {
        'request_scheduler_count': 10,
        'response_received_count': 9,
        'response_status_code/200': 6,
        'response_status_code/404': 2,
        'response_status_code/503': 1,
    }.items():
        crawler.stats.set_value(key, n)

    class _Probe(HealthCheckExtension):
        crawler = property(lambda self: crawler)
        settings = property(lambda self: crawler.settings)

    ext = _Probe.__new__(_Probe)
    ext.stats = {'total_requests': 0, 'total_responses': 0, 'error_responses': 0}
    ext._sync_from_crawler_stats()

    assert ext.stats == {
        'total_requests': 10,
        'total_responses': 9,
        'error_responses': 3,
    }
