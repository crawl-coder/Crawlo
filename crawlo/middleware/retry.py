#!/usr/bin/python
# -*- coding:UTF-8 -*-
import asyncio
import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from typing import List, Optional, Type

from crawlo.utils.redact import redact_url
from crawlo.middleware import BaseMiddleware
from crawlo.logging import get_logger
from crawlo.stats import StatsCollector
from crawlo.http.exceptions import DownloadError
from crawlo.http._download_support import is_deterministic_error

# ---- 收集可用的库异常类型（仅导入成功时才加入重试列表） ----

_retry_exceptions: List[Type[Exception]] = [asyncio.TimeoutError, DownloadError]

try:
    from anyio import EndOfStream

    _retry_exceptions.append(EndOfStream)
except ImportError:
    pass

try:
    from httpcore import ReadError

    _retry_exceptions.append(ReadError)
except ImportError:
    pass

try:
    # DEP-02：httpx 异常按需匹配（isinstance 时 httpx 未导入则必然不匹配），不在此处导入 httpx
    from crawlo.utils.optional_deps import lazy_exception

    (
        RemoteProtocolError,
        ConnectError,
        ReadTimeout,
        ProxyError,
        TimeoutException,
        NetworkError,
    ) = (
        lazy_exception('httpx', n)
        for n in (
            'RemoteProtocolError',
            'ConnectError',
            'ReadTimeout',
            'ProxyError',
            'TimeoutException',
            'NetworkError',
        )
    )

    _retry_exceptions.extend(
        [
            ConnectError,
            ReadTimeout,
            RemoteProtocolError,
            ProxyError,
            TimeoutException,
            NetworkError,
        ]
    )
except ImportError:
    pass

try:
    from aiohttp.client_exceptions import ClientConnectionError, ClientPayloadError
    from aiohttp import (
        ClientConnectorError,
        ClientTimeout,
        ClientConnectorSSLError,
        ClientResponseError,
    )

    _retry_exceptions.extend(
        [
            ClientConnectorError,
            ClientResponseError,
            ClientTimeout,
            ClientConnectorSSLError,
            ClientPayloadError,
            ClientConnectionError,
        ]
    )
except ImportError:
    pass

# SCN-A-08：ProxyMiddleware 分配代理时在 meta 中记下所分配的代理地址。
# 只有 request.proxy 与该标记一致（即代理由中间件分配）时，重试才清空代理交由
# 代理中间件重新分配；用户在 Request(proxy=...) 显式设置的代理在重试时保留，
# 避免未配置代理中间件时重试直连目标站、暴露出口 IP。
_MW_PROXY_META_KEY = '_proxy_assigned'


def _is_mw_assigned_proxy(request) -> bool:
    """请求当前代理是否由 ProxyMiddleware 分配（而非用户显式设置）"""
    proxy = request.proxy
    return bool(proxy) and request.meta.get(_MW_PROXY_META_KEY) == proxy


# SCN-A-02：429 / 503 响应的 Retry-After（秒数或 HTTP 日期）作为重试退避的下限；
# 服务端给出的等待超过上限时按上限等待，避免一个超长的 Retry-After 把请求挂住
_RETRY_AFTER_STATUSES = (429, 503)
_RETRY_AFTER_MAX_SECONDS = 60.0


def _parse_retry_after(value) -> Optional[float]:
    """解析 Retry-After：``"120"``（秒）或 HTTP 日期；无法解析时返回 None"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
        if when is None:
            return None
        if when.tzinfo is None:  # "-0000" 等无时区写法：HTTP 日期一律为 UTC
            when = when.replace(tzinfo=timezone.utc)
        seconds = when.timestamp() - time.time()
    if seconds != seconds:  # NaN
        return None
    return max(0.0, seconds)


def _retry_after_seconds(response) -> Optional[float]:
    """429 / 503 响应的 Retry-After 秒数（已按上限截断）；没有或无法解析时返回 None"""
    if getattr(response, 'status', None) not in _RETRY_AFTER_STATUSES:
        return None
    values: List[str] = []
    get_list = getattr(response, 'get_header_list', None)
    if callable(get_list):
        values = get_list('Retry-After')
    else:
        for key, value in (getattr(response, 'headers', None) or {}).items():
            if isinstance(key, str) and key.lower() == 'retry-after':
                values = [value]
    for value in values:
        seconds = _parse_retry_after(value)
        if seconds is not None:
            return min(seconds, _RETRY_AFTER_MAX_SECONDS)
    return None


class RetryMiddleware(BaseMiddleware):
    def __init__(
        self,
        *,
        retry_http_codes: List,
        ignore_http_codes: List,
        max_retry_times: int,
        retry_exceptions: List,
        stats: StatsCollector,
        retry_priority: int,
    ):
        self.retry_http_codes = retry_http_codes
        self.ignore_http_codes = ignore_http_codes
        self.max_retry_times = max_retry_times
        self.retry_exceptions = tuple(retry_exceptions + _retry_exceptions)
        self.retry_priority = retry_priority
        self.stats = stats
        self.logger = get_logger(self.__class__.__name__)
        # Add proxy switch threshold, usually half of max retries, at least 1
        self.proxy_switch_threshold = max(1, (max_retry_times + 1) // 2)

    @classmethod
    def create_instance(cls, crawler):
        # 获取配置中的 RETRY_EXCEPTIONS（可能是字符串列表）
        retry_exceptions_config = crawler.settings.get_list('RETRY_EXCEPTIONS')

        # 将字符串转换为实际的异常类型
        retry_exceptions = []
        for exc_str in retry_exceptions_config:
            if isinstance(exc_str, str):
                # 字符串格式：'httpx.ReadTimeout' 或 'httpx.TimeoutException'
                try:
                    from crawlo.utils.misc import load_object

                    exc_type = load_object(exc_str)
                    retry_exceptions.append(exc_type)
                except Exception as e:
                    get_logger(cls.__name__).warning(
                        f"无法加载异常类型 '{exc_str}': {e}"
                    )
            else:
                # 已经是异常类型
                retry_exceptions.append(exc_str)

        o = cls(
            retry_http_codes=crawler.settings.get_list('RETRY_HTTP_CODES'),
            ignore_http_codes=crawler.settings.get_list('IGNORE_HTTP_CODES'),
            max_retry_times=crawler.settings.get_int('MAX_RETRY_TIMES'),
            retry_exceptions=retry_exceptions,
            stats=crawler.stats,
            retry_priority=crawler.settings.get_int('RETRY_PRIORITY'),
        )
        return o

    def process_response(self, request, response, spider):
        if request.meta.get('dont_retry', False):
            return response
        if response.status in self.ignore_http_codes:
            return response
        if response.status in self.retry_http_codes:
            # Retry logic
            reason = f"response code {response.status}"
            # 429 / 503 带 Retry-After 时，退避不短于服务端要求的等待（上限 _RETRY_AFTER_MAX_SECONDS）
            retry_after = _retry_after_seconds(response)
            return (
                self._retry(request, reason, spider, min_backoff=retry_after)
                or response
            )

        # Check if this is a successful retry
        if request.meta.get('retry_times', 0) > 0:
            self.logger.debug(
                f"[Retry Success] {request.url} succeeded with status {response.status} (attempt {request.meta.get('retry_times')})"
            )

        return response

    def process_exception(self, request, exc, spider):
        self.logger.debug("dont_retry: %s", request.meta.get('dont_retry', False))
        if isinstance(exc, self.retry_exceptions) and not request.meta.get(
            'dont_retry', False
        ):
            # SCN-A-09：证书校验失败、重定向环 / 超过最大跳数、URL 无主机等确定性错误重试也必然失败，
            # 不重试，原异常直接交给 errback
            if is_deterministic_error(exc):
                self.logger.info(
                    "%s %s: %s，确定性错误，不重试",
                    redact_url(request.url),
                    type(exc).__name__,
                    exc,
                )
                return None
            return self._retry(
                request=request, reason=type(exc).__name__, spider=spider
            )

    def _retry(self, request, reason, spider, min_backoff: Optional[float] = None):
        # 检查爬虫是否正在关闭，如果是则不重试
        if getattr(spider, '_closing', False):
            self.logger.debug("爬虫正在关闭，跳过重试: %s", request.url)
            return None

        # Retry logic: create a new request copy with incremented retry count

        retry_times = request.meta.get('retry_times', 0)
        if retry_times < self.max_retry_times:
            retry_times += 1
            request_copy = request.copy()
            request_copy.meta['retry_times'] = retry_times

            # Proxy retry logic: 网络错误时清除代理，让代理中间件重新分配
            # 这样可以从代理API获取新代理，而不是继续使用故障代理
            # SCN-A-08：仅对 ProxyMiddleware 分配的代理生效；显式代理原样保留
            if request_copy.proxy and not _is_mw_assigned_proxy(request_copy):
                self.logger.debug(
                    f"[Retry {retry_times}/{self.max_retry_times}] ({reason}), keeping explicit proxy, URL: {request.url}"
                )
            elif request_copy.proxy:
                # 判断是否为 HTTP 状态码错误（如 404, 500, 502 等）
                # HTTP 错误通常是目标服务器问题，不是代理问题，可以继续使用当前代理
                # 其他错误（超时、连接错误等）清除代理，获取新代理
                is_http_error = reason.isdigit() or reason.startswith('HTTP')

                if is_http_error and retry_times <= self.proxy_switch_threshold:
                    # HTTP error, continue using current proxy
                    self.logger.debug(
                        f"[Retry {retry_times}/{self.max_retry_times}] ({reason}), using proxy: {redact_url(request_copy.proxy)}, URL: {request.url}"
                    )
                else:
                    # Network error (non-HTTP) or exceeded threshold, clear proxy
                    old_proxy = request_copy.proxy
                    if is_http_error:
                        # HTTP error but exceeded threshold, switch to direct connection
                        self.logger.debug(
                            f"[Retry {retry_times}/{self.max_retry_times}] ({reason}), removing proxy: {redact_url(old_proxy)}, switching to direct connection, URL: {request.url}"
                        )
                    else:
                        # Network error, clear proxy to get new one
                        self.logger.debug(
                            f"[Retry {retry_times}/{self.max_retry_times}] ({reason}), clearing proxy: {redact_url(old_proxy)}, will get new proxy, URL: {request.url}"
                        )
                    request_copy.proxy = (
                        None  # Clear proxy, let proxy middleware reassign
                    )
                    request_copy.meta.pop(_MW_PROXY_META_KEY, None)
            else:
                self.logger.debug(
                    f"[Retry {retry_times}/{self.max_retry_times}] ({reason}), direct connection, URL: {request.url}"
                )

            # Exponential backoff retry: avoid rapid consecutive retries wasting resources
            # 1st retry: wait 1s
            # 2nd retry: wait 2s
            # 3rd retry: wait 4s
            # 退避只在这里计算（MW-04）：MiddlewareManager 按它等待（inline）或写入 _not_before（requeue）
            backoff_time = min(2 ** (retry_times - 1), 30)
            if min_backoff is not None and min_backoff > backoff_time:
                # Retry-After（SCN-A-02）：按服务端要求的等待重试
                self.logger.debug(
                    "Retry-After %.1fs for %s", min_backoff, redact_url(request.url)
                )
                backoff_time = min_backoff
            request_copy.meta['retry_backoff'] = backoff_time

            # 优先级调整：作用于"用户优先级"标度（正值更高；内部存储已取反，
            # 故此处对内部值做减法 = 对用户值加 retry_priority）。
            # 负数 = 降低重试优先级（与配置注释一致）。
            # 注意：当前架构下重试请求由 MiddlewareManager 内存递归重新下载、
            # 不重新入队，该值仅在副本被再次调度时（如第三方中间件入队、
            # 检查点恢复）才会被队列消费。
            request_copy.priority = request.priority - self.retry_priority
            self.stats.inc_value("retry_count")
            # Add retry flag for statistics identification
            request_copy.meta['is_retry'] = True

            return request_copy
        else:
            self.logger.warning(
                f"{request.url} {reason} retry max {self.max_retry_times} times, give up."
            )
            return None
