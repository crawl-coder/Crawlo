#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""EXT-04：filter/duplicate_rps 由 LogInterval 的 tick 写入；HealthCheck 不再有每秒循环"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from crawlo.extensions.health_check import HealthCheckExtension
from crawlo.extensions.log_interval import LogIntervalExtension
from crawlo.settings.setting_manager import SettingManager
from crawlo.stats.collector import StatsCollector


def _ext(start_time):
    crawler = MagicMock()
    crawler.settings = SettingManager({'LOG_INTERVAL': 60})
    crawler.stats = StatsCollector(crawler)
    ext = LogIntervalExtension(crawler)
    ext._dup_prev = (start_time, 0)
    return ext


def test_rate_from_delta_between_ticks(monkeypatch):
    import crawlo.extensions.log_interval as mod

    ext = _ext(100.0)
    ext.stats.set_value('MemoryFilter/filtered_count', 120)
    monkeypatch.setattr(mod.time, 'monotonic', lambda: 160.0)
    ext._write_duplicate_rps()
    assert ext.stats.get_value('filter/duplicate_rps') == 2.0

    ext.stats.set_value('MemoryFilter/filtered_count', 150)
    monkeypatch.setattr(mod.time, 'monotonic', lambda: 220.0)
    ext._write_duplicate_rps()
    assert ext.stats.get_value('filter/duplicate_rps') == 0.5


def test_first_tick_right_after_start_is_skipped(monkeypatch):
    import crawlo.extensions.log_interval as mod

    ext = _ext(100.0)
    ext.stats.set_value('MemoryFilter/filtered_count', 5)
    monkeypatch.setattr(mod.time, 'monotonic', lambda: 100.2)
    ext._write_duplicate_rps()
    assert ext.stats.get_value('filter/duplicate_rps') is None


@pytest.mark.asyncio
async def test_health_check_starts_no_extra_task():
    """spider_opened 只记录起始时间，不再启动每秒采样任务"""
    from crawlo.extensions.monitor.base import BaseMonitorExtension

    crawler = MagicMock()
    crawler.settings = SettingManager({})
    crawler.stats = StatsCollector(crawler)
    ext = HealthCheckExtension(crawler)
    ext.enabled = True
    with patch.object(BaseMonitorExtension, 'spider_opened', AsyncMock()):
        await ext.spider_opened()

    assert ext._extra_tasks == []
    assert ext.stats['start_time'] is not None
