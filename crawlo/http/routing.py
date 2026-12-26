#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
RouteRules — 协议 / 动态下载通道的路由规则（MW-06）
=====================================================

HybridDownloader 与 DynamicRenderMiddleware 此前各自读一套配置（``HYBRID_*`` 与
``DYNAMIC_RENDER_*``）、各自实现匹配，同一 URL 可能被两边判成不同通道。两者现在共用本模块
（放在 http 层：downloader 与 middleware 是互不依赖的兄弟层，共享代码只能在下层）。

匹配顺序：动态 URL 模式 → 协议 URL 模式 → 动态域名 → 协议域名；都不命中返回 None（由调用方
决定默认通道）。结果只取决于 URL 本身——不再把"URL 模式命中"按域名缓存（此前同域其他 URL
会被缓存带到同一通道，[04 B8][05 B15]）。

配置以 ``DYNAMIC_RENDER_*`` 为准；``HYBRID_*`` 路由键作为别名合并进来，设置时警告一次：

==================================  ==================================
旧键（别名）                          新键
==================================  ==================================
``HYBRID_DYNAMIC_URL_PATTERNS``      ``DYNAMIC_RENDER_URL_PATTERNS``
``HYBRID_PROTOCOL_URL_PATTERNS``     ``DYNAMIC_RENDER_STATIC_PATTERNS``
``HYBRID_DYNAMIC_DOMAINS``           ``DYNAMIC_RENDER_DOMAINS``
``HYBRID_PROTOCOL_DOMAINS``          ``DYNAMIC_RENDER_STATIC_DOMAINS``
==================================  ==================================
"""

from __future__ import annotations

import re
import warnings
from typing import Iterable, List, Optional, Pattern, Set, Tuple
from urllib.parse import urlparse

from crawlo.logging import get_logger

DYNAMIC = "dynamic"
PROTOCOL = "protocol"

#: 旧键 → 新键
HYBRID_ALIASES = {
    "HYBRID_DYNAMIC_URL_PATTERNS": "DYNAMIC_RENDER_URL_PATTERNS",
    "HYBRID_PROTOCOL_URL_PATTERNS": "DYNAMIC_RENDER_STATIC_PATTERNS",
    "HYBRID_DYNAMIC_DOMAINS": "DYNAMIC_RENDER_DOMAINS",
    "HYBRID_PROTOCOL_DOMAINS": "DYNAMIC_RENDER_STATIC_DOMAINS",
}

_warned_aliases: Set[str] = set()


def _get_list(settings, key: str) -> List[str]:
    if settings is None:
        return []
    try:
        value = settings.get_list(key, [])
    except Exception:
        return []
    return list(value or [])


class RouteRules:
    """按 URL 判定下载通道：``"dynamic"`` / ``"protocol"`` / None（未配置命中）"""

    def __init__(
        self,
        dynamic_patterns: Iterable[str] = (),
        protocol_patterns: Iterable[str] = (),
        dynamic_domains: Iterable[str] = (),
        protocol_domains: Iterable[str] = (),
    ):
        self.dynamic_patterns: List[Pattern[str]] = [
            re.compile(p) for p in _unique(dynamic_patterns)
        ]
        self.protocol_patterns: List[Pattern[str]] = [
            re.compile(p) for p in _unique(protocol_patterns)
        ]
        self.dynamic_domains: Set[str] = {d.lower() for d in dynamic_domains}
        self.protocol_domains: Set[str] = {d.lower() for d in protocol_domains}

    @classmethod
    def from_settings(cls, settings) -> "RouteRules":
        """读取 ``DYNAMIC_RENDER_*``，并合并 ``HYBRID_*`` 别名（设置时警告一次）"""
        values = {new: _get_list(settings, new) for new in set(HYBRID_ALIASES.values())}
        for old, new in HYBRID_ALIASES.items():
            legacy = _get_list(settings, old)
            if not legacy:
                continue
            values[new] = values[new] + legacy
            if old not in _warned_aliases:
                _warned_aliases.add(old)
                message = (
                    f"{old} 已弃用，请改用 {new}（HybridDownloader 与 DynamicRenderMiddleware "
                    "共用同一套路由配置，MW-06）；旧键仍生效，计划 2.0 删除"
                )
                warnings.warn(message, DeprecationWarning, stacklevel=3)
                get_logger(__name__).warning(message)
        return cls(
            dynamic_patterns=values["DYNAMIC_RENDER_URL_PATTERNS"],
            protocol_patterns=values["DYNAMIC_RENDER_STATIC_PATTERNS"],
            dynamic_domains=values["DYNAMIC_RENDER_DOMAINS"],
            protocol_domains=values["DYNAMIC_RENDER_STATIC_DOMAINS"],
        )

    def __bool__(self) -> bool:
        return bool(
            self.dynamic_patterns
            or self.protocol_patterns
            or self.dynamic_domains
            or self.protocol_domains
        )

    def match(self, url: str) -> Optional[str]:
        return self.explain(url)[0]

    def explain(self, url: str) -> Tuple[Optional[str], str]:
        """返回 ``(通道, 命中原因)``；未命中时为 ``(None, "")``"""
        for pattern in self.dynamic_patterns:
            if pattern.search(url):
                return DYNAMIC, f"url_pattern:dynamic:{pattern.pattern}"
        for pattern in self.protocol_patterns:
            if pattern.search(url):
                return PROTOCOL, f"url_pattern:protocol:{pattern.pattern}"
        if self.dynamic_domains or self.protocol_domains:
            domain = urlparse(url).netloc.lower()
            if domain in self.dynamic_domains:
                return DYNAMIC, f"domain_config:dynamic:{domain}"
            if domain in self.protocol_domains:
                return PROTOCOL, f"domain_config:protocol:{domain}"
        return None, ""


def _unique(items: Iterable[str]) -> List[str]:
    seen: Set[str] = set()
    result = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


__all__ = ["DYNAMIC", "HYBRID_ALIASES", "PROTOCOL", "RouteRules"]
