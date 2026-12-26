#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""
Log Statistics Extension
Provides detailed crawler runtime statistics
"""

import time
from datetime import datetime
from typing import Any

from crawlo.logging import get_logger

# 1.8（UTIL-09，[10 UB-8]）：耗时改用 time.monotonic()，不再把时间格式化成字符串后
# 交给 time_utils.time_diff（dateparser）解析回来；关闭路径不再加载 dateparser。
# start_time / end_time 的字符串格式与 cost_time(s) 的类型（int 秒）保持不变。
_TIME_FMT = '%Y-%m-%d %H:%M:%S'


class LogStats:
    """
    Log statistics extension, records and outputs various statistics during crawler runtime
    """

    def __init__(self, crawler):
        self.crawler = crawler
        self.logger = get_logger(self.__class__.__name__)
        self._stats = crawler.stats
        self._start_monotonic = time.monotonic()
        self._stats['start_time'] = datetime.now().strftime(_TIME_FMT)

    def subscribed_handlers(self):
        """1.8 起 item / 调度计数由 PipelineManager / Scheduler 直接累加，
        默认只订阅 spider_closed；LEGACY_EVENT_COUNTERS=True 时恢复经事件计数"""
        if self.crawler.settings.get_bool('LEGACY_EVENT_COUNTERS', False):
            return (
                'spider_closed',
                'item_successful',
                'item_discard',
                'request_scheduled',
            )
        return ('spider_closed',)

    @classmethod
    def create_instance(cls, crawler):
        """Factory method compatible with ExtensionManager"""
        instance = cls(crawler)
        return instance

    async def spider_closed(self, reason: str = 'finished') -> None:
        try:
            self._stats['end_time'] = datetime.now().strftime(_TIME_FMT)
            self._stats['cost_time(s)'] = int(time.monotonic() - self._start_monotonic)
            self._stats['reason'] = reason
        except Exception as e:
            # Log for debugging, silently handle to avoid affecting crawler
            self.logger.error(f"Error in spider_closed: {e}")

    async def item_successful(self, _item: Any, _spider: Any) -> None:
        try:
            self._stats.inc_value('item_successful_count')
        except Exception as e:
            self.logger.debug("Suppressed exception: %s", e)

    async def item_discard(self, _item: Any, exc: Any, _spider: Any) -> None:
        try:
            # Only increment total discard count, don't record details for each discarded item
            self._stats.inc_value('item_discard_count')
        except Exception as e:
            self.logger.debug("Suppressed exception: %s", e)

    async def request_scheduled(self, _request: Any, _spider: Any) -> None:
        try:
            # Check if it's a retry request, if so don't count it
            if not _request.meta.get('is_retry', False):
                self._stats.inc_value('request_scheduler_count')
        except Exception as e:
            self.logger.debug("Suppressed exception: %s", e)
