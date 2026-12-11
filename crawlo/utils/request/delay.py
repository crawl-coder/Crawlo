#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
按域名计算抓取间隔（CORE-04 / MW-05）
=====================================

``DOWNLOAD_DELAY`` + ``DOWNLOAD_DELAY_OVERRIDES``（含 ``*.example.com`` 通配）+
``RANDOMNESS`` / ``RANDOM_RANGE`` 的唯一实现：新运行时的 Limiter 与现有引擎的
``DownloadDelayMiddleware`` 共用，规则不再各写一份。
"""

from random import uniform
from typing import Dict, Mapping, Optional, Tuple


class DelayPolicy:
    """按域名计算延迟：``DOWNLOAD_DELAY`` + ``DOWNLOAD_DELAY_OVERRIDES`` + ``RANDOMNESS``

    与 1.7 ``DownloadDelayMiddleware`` 相同的规则，另修通配误匹配（[05 B13]）：
    ``*.example.com`` 匹配 ``example.com`` 本身与其子域名，不再匹配 ``badexample.com``。
    """

    def __init__(
        self,
        delay: float = 0.0,
        overrides: Optional[Mapping[str, float]] = None,
        randomness: bool = False,
        random_range: Tuple[float, float] = (0.5, 1.5),
    ):
        self.delay = max(0.0, float(delay or 0.0))
        self.exact: Dict[str, float] = {}
        self.wildcards: list = []
        for pattern, value in (overrides or {}).items():
            pattern = str(pattern).lower()
            if pattern.startswith("*."):
                self.wildcards.append((pattern[2:], float(value)))
            else:
                self.exact[pattern] = float(value)
        # 更长（更具体）的通配优先
        self.wildcards.sort(key=lambda item: len(item[0]), reverse=True)
        self.randomness = bool(randomness)
        self.random_range = random_range

    @classmethod
    def from_settings(cls, settings) -> "DelayPolicy":
        random_range = settings.get_list("RANDOM_RANGE", [0.5, 1.5])
        try:
            low, high = float(random_range[0]), float(random_range[1])
        except (IndexError, TypeError, ValueError):
            low, high = 0.5, 1.5
        return cls(
            delay=settings.get_float("DOWNLOAD_DELAY", 0.0),
            overrides=settings.get_dict("DOWNLOAD_DELAY_OVERRIDES", {}) or {},
            randomness=settings.get_bool("RANDOMNESS", False),
            random_range=(low, high),
        )

    def base_delay(self, domain: str) -> float:
        if domain in self.exact:
            return self.exact[domain]
        for suffix, value in self.wildcards:
            if domain == suffix or domain.endswith("." + suffix):
                return value
        return self.delay

    def __call__(self, domain: str) -> float:
        delay = self.base_delay(domain)
        if delay > 0 and self.randomness:
            low, high = self.random_range
            delay = uniform(delay * low, delay * high)  # nosec B311 - 抓取间隔抖动，非安全用途
        return delay

    @property
    def has_delay(self) -> bool:
        return (
            self.delay > 0
            or any(v > 0 for v in self.exact.values())
            or any(v > 0 for _, v in self.wildcards)
        )


__all__ = ["DelayPolicy"]
