#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""
DownloadDelayMiddleware
=======================
Simple request delay control middleware.

Configuration:
    DOWNLOAD_DELAY = 2.0  # Delay between requests (seconds)
    RANDOMNESS = True     # Enable random delay
    RANDOM_RANGE = [0.5, 1.5]  # Random delay range multiplier

Domain-specific delays:
    DOWNLOAD_DELAY_OVERRIDES = {
        'example.com': 3.0,
        'api.example.com': 0.5,
        '*.example.org': 1.0,   # 匹配 example.org 及其子域名
    }

1.8（MW-05）：薄壳——延迟规则与新运行时的 Limiter 共用 ``crawlo.utils.request.delay.DelayPolicy``；
新运行时（``LEGACY_ENGINE=False``）下由 Limiter 在占槽之前处理间隔，本中间件直接放行；
现有引擎下先预约开始时间再睡眠，同一域名的并发请求依次排开（修 [05 B14]）。
"域名"取 ``meta['download_slot']``（若设置）否则 URL 主机名。
"""

import asyncio
import time
from typing import Dict, Optional

from crawlo.logging import get_logger
from crawlo.middleware import BaseMiddleware
from crawlo.utils.request.delay import DelayPolicy
from crawlo.utils.request.slot import request_slot


class DownloadDelayMiddleware(BaseMiddleware):
    """
    DownloadDelayMiddleware - Simple request delay control

    Controls the delay between requests to avoid overwhelming target servers.
    Each domain has independent delay tracking.
    """

    def __init__(
        self,
        delay: float = 1.0,
        randomness: bool = False,
        random_range: tuple = (0.5, 1.5),
        domain_overrides: Optional[Dict[str, float]] = None,
    ):
        """
        Initialize middleware

        Args:
            delay: Default delay between requests (seconds)
            randomness: Enable random delay
            random_range: (min, max) multiplier for random delay
            domain_overrides: Domain-specific delay settings
        """
        self.default_delay = delay
        self.randomness = randomness
        self.random_range = random_range
        self.domain_overrides = domain_overrides or {}

        # 延迟规则与新运行时的 Limiter 共用（MW-05）
        self._policy = DelayPolicy(
            delay=delay,
            overrides=self.domain_overrides,
            randomness=randomness,
            random_range=random_range,
        )
        # 每个域名下一个请求最早可开始的时间（单调时钟；LRU，最多跟踪 1024 个域名）。
        # 先预约再睡眠：同一域名的并发请求依次排开，不再同时醒来一起发出（[05 B14]）
        self._next_allowed: Dict[str, float] = {}
        self._max_domains = 1024

        self.logger = get_logger(self.__class__.__name__)
        # 新运行时（CORE-04）由 Limiter 在占槽之前处理域名延迟，本中间件直接放行；
        # 现有引擎（无 Limiter）保持 1.7 的占槽睡眠行为。首次处理请求时判断一次
        self._crawler = None
        self._limiter_active: Optional[bool] = None

    @classmethod
    def create_instance(cls, crawler):
        """
        Create middleware instance from crawler settings

        Args:
            crawler: Crawler instance

        Returns:
            DownloadDelayMiddleware: Configured instance
        """
        settings = crawler.settings

        delay = settings.get_float('DOWNLOAD_DELAY', 0.0)
        randomness = settings.get_bool('RANDOMNESS', False)

        # Parse random range
        random_range = settings.get_list('RANDOM_RANGE', [0.5, 1.5])
        if len(random_range) >= 2:
            try:
                random_range = (float(random_range[0]), float(random_range[1]))
            except (ValueError, TypeError):
                random_range = (0.5, 1.5)
        else:
            random_range = (0.5, 1.5)

        # Domain-specific overrides
        domain_overrides = settings.get_dict('DOWNLOAD_DELAY_OVERRIDES', {})

        instance = cls(
            delay=delay,
            randomness=randomness,
            random_range=random_range,
            domain_overrides=domain_overrides,
        )
        instance._crawler = crawler
        return instance

    def _uses_limiter(self) -> bool:
        if self._limiter_active is None:
            engine = getattr(self._crawler, 'engine', None)
            self._limiter_active = getattr(engine, 'limiter', None) is not None
        return self._limiter_active

    def _get_delay(self, domain: str) -> float:
        """域名的基础延迟（不含随机化；``*.example.com`` 匹配其自身与子域名）"""
        return self._policy.base_delay(domain)

    def _reserve(self, domain: str) -> float:
        """为本次请求预约开始时间，返回需要等待的秒数"""
        now = time.monotonic()
        start = max(now, self._next_allowed.get(domain, 0.0))
        if (
            domain not in self._next_allowed
            and len(self._next_allowed) >= self._max_domains
        ):
            self._next_allowed.pop(next(iter(self._next_allowed)))  # 淘汰最早记录的域名
        self._next_allowed[domain] = start + self._policy(domain)
        return start - now

    def _calculate_wait_time(self, domain: str) -> float:
        """当前还需等待多久（只读，不预约）"""
        return max(0.0, self._next_allowed.get(domain, 0.0) - time.monotonic())

    async def process_request(self, request, spider):
        """按域名间隔等待（新运行时由 Limiter 在占槽之前处理，这里直接放行）"""
        if self._uses_limiter():
            return None
        wait_time = self._reserve(request_slot(request))
        if wait_time > 0:
            await asyncio.sleep(wait_time)
        return None


__all__ = ['DownloadDelayMiddleware']
