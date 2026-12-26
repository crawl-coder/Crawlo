#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
TEST-11 开关矩阵：LEGACY_EVENT_COUNTERS 新旧两种取值的行为用例（PIPE-10、EXT-04）

PipelineManager 处理 item → LogStats（经 ExtensionManager 订阅）计数，两种取值下
``item_successful_count`` / ``item_discard_count`` 都恰好为 1（不重复、不遗漏），区别在计数来源：

- False（1.8 默认）：PipelineManager 直接 ``stats.inc_value``，LogStats 不订阅逐 item 事件；
- True（旧行为）：PipelineManager 不累加，由 LogStats 订阅 ITEM_SUCCESSFUL / ITEM_DISCARD 事件计数。
"""

from unittest.mock import MagicMock

import pytest

from crawlo.event import CrawlerEvent, Subscriber
from crawlo.extensions import ExtensionManager
from crawlo.extensions.log_stats import LogStats
from crawlo.items.exceptions import ItemDiscard
from crawlo.pipelines.manager import PipelineManager
from crawlo.settings.setting_manager import SettingManager
from crawlo.stats.collector import StatsCollector


def _crawler(legacy):
    crawler = MagicMock()
    crawler.settings = SettingManager({'LEGACY_EVENT_COUNTERS': legacy})
    crawler.stats = StatsCollector(crawler)
    crawler.subscriber = Subscriber()
    crawler.spider = None
    return crawler


def _attach_log_stats(crawler):
    mgr = ExtensionManager.__new__(ExtensionManager)
    mgr.crawler = crawler
    mgr.extensions = [LogStats(crawler)]
    mgr._subscribe_extensions()


def _pipeline_manager(crawler, method):
    pm = PipelineManager.__new__(PipelineManager)
    pm.crawler = crawler
    pm.methods = [method]
    pm.logger = MagicMock()
    return pm


def _ok(item, spider):
    return item


def _discard(item, spider):
    raise ItemDiscard('dup')


async def _run(crawler):
    _attach_log_stats(crawler)
    await _pipeline_manager(crawler, _ok).process_item({'a': 1})
    with pytest.raises(ItemDiscard):
        await _pipeline_manager(crawler, _discard).process_item({'a': 2})
    for task in list(crawler.subscriber._pending):
        await task


async def test_new_false_counts_directly_without_item_events():
    crawler = _crawler(False)
    await _run(crawler)

    assert not crawler.subscriber.has_subscribers(CrawlerEvent.ITEM_SUCCESSFUL)
    assert not crawler.subscriber.has_subscribers(CrawlerEvent.ITEM_DISCARD)
    assert crawler.stats.get_value('item_successful_count') == 1
    assert crawler.stats.get_value('item_discard_count') == 1


async def test_old_true_counts_via_log_stats_events():
    crawler = _crawler(True)
    await _run(crawler)

    assert crawler.subscriber.has_subscribers(CrawlerEvent.ITEM_SUCCESSFUL)
    assert crawler.subscriber.has_subscribers(CrawlerEvent.ITEM_DISCARD)
    assert crawler.stats.get_value('item_successful_count') == 1
    assert crawler.stats.get_value('item_discard_count') == 1
