#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
Dynamic Render Middleware
==========================
Sets request markers based on configuration for HybridDownloader to select appropriate downloader.

Workflow:
1. Check if user has explicitly set request markers
2. Check URL pattern configuration (user configured)
3. Check domain configuration (user configured)
4. Set request markers for downloader layer

Usage:
    # Configure domains or URL patterns requiring dynamic rendering in settings.py
    DYNAMIC_RENDER_DOMAINS = ['www.example.com']
    DYNAMIC_RENDER_URL_PATTERNS = [r'/spa/', r'/dynamic/']

    # Or explicitly specify in request
    yield Request(url, meta={'use_dynamic_loader': True})
"""

from typing import Optional, Set, Dict, Any

from crawlo.http.routing import RouteRules
from crawlo.logging import get_logger
from crawlo.middleware import BaseMiddleware


class DynamicRenderMiddleware(BaseMiddleware):
    """
    Dynamic Render Middleware - Sets request markers based on configuration

    Works with HybridDownloader in layered collaboration:
    - Middleware layer: Sets request markers based on configuration
    - Downloader layer: Reads markers, selects appropriate downloader

    与 HybridDownloader 的分工（重要）：

    - 本中间件的 meta 标记在 HybridDownloader 路由中**优先级最高**，
      因此只在拥有**显式配置知识**时才打标：
      DYNAMIC_RENDER_URL_PATTERNS / STATIC_PATTERNS / DOMAINS /
      STATIC_DOMAINS 命中（与 HybridDownloader 共用 RouteRules，MW-06；
      HYBRID_* 路由键作为别名合并）。
    - 无任何显式配置命中时不打标，交由 HybridDownloader 按
      HYBRID_DYNAMIC_URL_PATTERNS / HYBRID_DYNAMIC_DOMAINS / 默认协议
      自行路由——避免"未配置的中间件默认打 protocol 标记"短路掉
      HybridDownloader 自己的规则。
    - DYNAMIC_RENDER_DEFAULT_DYNAMIC=True 时默认回退仍视为动态
      （保持该配置项原有语义）。

    Usage:
        # Configure domains or URL patterns requiring dynamic rendering in settings.py
        DYNAMIC_RENDER_DOMAINS = ['www.example.com']
        DYNAMIC_RENDER_URL_PATTERNS = [r'/spa/', r'/dynamic/']

        # Or explicitly specify in request (highest priority)
        yield Request(url, meta={'use_dynamic_loader': True})
    """

    # Class-level flag to ensure init log is printed only once
    _logged_init = False

    def __init__(self):
        super().__init__()
        self.logger = get_logger(self.__class__.__name__)

        # 配置项（将在 create_instance 中初始化）
        self.enabled: bool = True
        self.cache_enabled: bool = True
        self.default_dynamic: bool = False

        # URL 模式配置
        self.dynamic_url_patterns: list = []
        self.static_url_patterns: list = []
        self.dynamic_domains: Set[str] = set()
        self.static_domains: Set[str] = set()

        # MW-06：不再按域名缓存 URL 模式的命中结果（此前同域其他 URL 会被带到同一通道，
        # [04 B8][05 B15]）；保留属性供旧代码读取，始终为空
        self._domain_cache: Dict[str, bool] = {}
        self._cache_max_size: int = 1000

        # 路由规则（与 HybridDownloader 共用）
        self.route_rules = RouteRules()
        self._dynamic_pattern_regex: list = []
        self._static_pattern_regex: list = []

    @classmethod
    def create_instance(cls, crawler) -> 'DynamicRenderMiddleware':
        """创建中间件实例"""
        instance = cls()

        # 从配置加载设置
        instance.enabled = crawler.settings.get_bool("DYNAMIC_RENDER_ENABLED", True)
        instance.cache_enabled = crawler.settings.get_bool(
            "DYNAMIC_RENDER_CACHE_ENABLED", True
        )
        instance.default_dynamic = crawler.settings.get_bool(
            "DYNAMIC_RENDER_DEFAULT_DYNAMIC", False
        )

        # 路由规则：DYNAMIC_RENDER_* 为准，合并 HYBRID_* 别名（MW-06）
        instance.route_rules = RouteRules.from_settings(crawler.settings)
        rules = instance.route_rules
        instance.dynamic_url_patterns = [p.pattern for p in rules.dynamic_patterns]
        instance.static_url_patterns = [p.pattern for p in rules.protocol_patterns]
        instance.dynamic_domains = set(rules.dynamic_domains)
        instance.static_domains = set(rules.protocol_domains)
        instance._dynamic_pattern_regex = rules.dynamic_patterns
        instance._static_pattern_regex = rules.protocol_patterns

        # 只打印一次初始化日志
        if not DynamicRenderMiddleware._logged_init:
            DynamicRenderMiddleware._logged_init = True
            instance.logger.debug(
                "DynamicRenderMiddleware initialized: enabled=%s, default_dynamic=%s, dynamic_domains=%s, dynamic_patterns=%s",
                instance.enabled,
                instance.default_dynamic,
                list(instance.dynamic_domains),
                instance.dynamic_url_patterns,
            )

        return instance

    def _compile_patterns(self):
        """按 ``dynamic_url_patterns`` 等属性重建路由规则（兼容直接修改属性的旧代码）"""
        self.route_rules = RouteRules(
            dynamic_patterns=self.dynamic_url_patterns,
            protocol_patterns=self.static_url_patterns,
            dynamic_domains=self.dynamic_domains,
            protocol_domains=self.static_domains,
        )
        self._dynamic_pattern_regex = self.route_rules.dynamic_patterns
        self._static_pattern_regex = self.route_rules.protocol_patterns

    async def process_request(self, request, spider) -> Optional[Any]:
        """
        处理请求：仅在拥有显式配置知识时设置下载器标记

        Returns:
            None: 继续处理流程
        """
        if not self.enabled:
            return None

        # 检查用户是否已显式指定（用户显式标记优先级最高，不覆盖）
        if (
            'use_dynamic_loader' in request.meta
            or 'use_protocol_loader' in request.meta
        ):
            return None

        channel = self._resolve_channel(request)

        # 显式命中才打标；None（无显式知识）不打标，
        # 交由 HybridDownloader 按 HYBRID_* 规则/默认协议自行路由
        if channel == "dynamic":
            request.meta['use_dynamic_loader'] = True
        elif channel == "protocol":
            request.meta['use_protocol_loader'] = True

        return None

    def _resolve_channel(self, request) -> Optional[str]:
        """
        判定请求应使用的下载通道

        1. URL 模式 / 域名配置（RouteRules，与 HybridDownloader 相同的判定）
        2. 默认：default_dynamic=True -> "dynamic"；False -> None（不打标，交由 HybridDownloader）

        Returns:
            "dynamic" / "protocol" / None
        """
        channel, reason = self.route_rules.explain(request.url)
        if channel is not None:
            self.logger.debug("%s -> %s (%s)", request.url, channel, reason)
            return channel
        if self.default_dynamic:
            return "dynamic"
        return None

    def _cache_domain(self, url: str, needs_dynamic: bool):
        """已停用（MW-06）：不再按域名缓存命中结果，保留供旧代码调用"""

    def get_stats(self) -> Dict[str, Any]:
        """获取中间件统计信息"""
        return {
            'enabled': self.enabled,
            'cache_enabled': self.cache_enabled,
            'cache_size': len(self._domain_cache),
            'dynamic_domains_configured': len(self.dynamic_domains),
            'static_domains_configured': len(self.static_domains),
        }
