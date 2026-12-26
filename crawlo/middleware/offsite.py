#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""
OffsiteMiddleware
Filters out requests that are outside the allowed domains
"""

import re
from urllib.parse import urlparse

from crawlo.logging import get_logger
from crawlo.http.exceptions import IgnoreRequestError
from crawlo.http._download_support import OFFSITE_REASON, set_redirect_guard


class OffsiteMiddleware:
    """
    OffsiteMiddleware
    Filters out requests outside the allowed domains to prevent crawling unrelated sites
    """

    def __init__(self, stats, allowed_domains=None):
        self.logger = get_logger(self.__class__.__name__)
        self.stats = stats
        self.allowed_domains = allowed_domains or []

    @classmethod
    def create_instance(cls, crawler):
        """
        Create middleware instance
        Retrieves allowed domains list from crawler settings
        """
        # Priority: Spider's allowed_domains > Global ALLOWED_DOMAINS setting
        allowed_domains = []

        # Check if spider instance has allowed_domains attribute
        if (
            hasattr(crawler, 'spider')
            and crawler.spider
            and hasattr(crawler.spider, 'allowed_domains')
        ):
            allowed_domains = getattr(crawler.spider, 'allowed_domains', [])

        # Fallback to global settings if spider doesn't have allowed_domains
        if not allowed_domains:
            allowed_domains = crawler.settings.get_list('ALLOWED_DOMAINS')

        # Disable middleware if no allowed domains configured
        if not allowed_domains:
            from crawlo.errors import NotConfiguredError

            raise NotConfiguredError(
                "ALLOWED_DOMAINS not configured, OffsiteMiddleware disabled"
            )

        o = cls(stats=crawler.stats, allowed_domains=allowed_domains)

        # Compile domain regex patterns for better performance
        o._compile_domains()

        # Use middleware's own logger instead of crawler.logger
        o.logger.debug(
            "OffsiteMiddleware enabled, allowed domains: %s", allowed_domains
        )
        return o

    def _compile_domains(self):
        """
        Compile domain regex patterns for efficient matching
        """
        self._domain_regexes = []
        for domain in self.allowed_domains:
            # Escape special characters in domain
            escaped_domain = re.escape(domain)
            # Create regex pattern matching domain and subdomains
            regex = re.compile(r'(^|.*\.)' + escaped_domain + '$', re.IGNORECASE)
            self._domain_regexes.append(regex)

    def _is_offsite_request(self, request):
        """
        Check if request is offsite (outside allowed domains)
        """
        return self._is_offsite_url(request.url)

    def _is_offsite_url(self, url):
        """URL 是否在 allowed_domains 之外（无主机或无法解析也视为域外）"""
        try:
            parsed_url = urlparse(url)
            hostname = parsed_url.hostname

            if not hostname:
                return True  # Invalid URL

            # Check if hostname matches any allowed domain
            for regex in self._domain_regexes:
                if regex.match(hostname):
                    return False  # Matches allowed domain

            return True  # No match found
        except Exception:
            # URL parsing failed, treat as offsite
            return True

    def _record_offsite(self, url):
        """记录被过滤的域外地址（总数 + 按域名）"""
        self.stats.inc_value('offsite_request_count')
        try:
            hostname = urlparse(url).hostname or "unknown"
            self.stats.inc_value(f'offsite_request_count/{hostname}')
        except Exception:
            self.stats.inc_value('offsite_request_count/invalid_url')

    def _redirect_allowed(self, url):
        """重定向守卫（SCN-A-04）：下载器跟随每一跳前调用，目标在域外时记录并返回 False"""
        if not self._is_offsite_url(url):
            return True
        self._record_offsite(url)
        self.logger.debug("Filtered offsite redirect: %s", url)
        return False

    async def process_request(self, request, spider):
        """
        Process request, filter offsite requests
        """
        if self._is_offsite_request(request):
            self._record_offsite(request.url)
            self.logger.debug("Filtered offsite request: %s", request.url)

            # Raise exception to ignore this request
            # Optimization: only include reason to avoid generating separate stats per URL
            raise IgnoreRequestError(OFFSITE_REASON)

        # 重定向在下载器内部跟随：登记守卫，下载器逐跳检查目标是否仍在 allowed_domains 内（SCN-A-04）
        set_redirect_guard(
            self._redirect_allowed
            if getattr(request, 'allow_redirects', True)
            else None
        )
        return None

    def process_exception(self, request, exception, spider):
        """
        Handle exception
        """
        # If this is IgnoreRequestError that we raised, handle it
        if isinstance(exception, IgnoreRequestError) and OFFSITE_REASON in str(
            exception
        ):
            self.logger.debug("Filtered offsite request: %s", request.url)
            return None  # Exception has been handled
        return None
