#!/usr/bin/python
# -*- coding: UTF-8 -*-
import time
from typing import Optional, Dict, Any
from urllib.parse import urljoin

try:
    from curl_cffi.requests import AsyncSession
except ImportError as _e:  # DEP-02：缺失时给出安装命令
    raise ImportError(
        f"CurlCffiDownloader 需要可选依赖 curl_cffi，当前未安装：{_e}。"
        "安装：pip install curl-cffi",
        name='curl_cffi',
    ) from _e

from crawlo.utils.redact import redact_url
from crawlo.http.response import Response
from crawlo.downloader._http_base import (
    AbsoluteTimeoutError,
    HttpDownloaderBase,
    run_with_absolute_timeout,
)
from crawlo.http._download_support import check_redirect, redirect_guard_active
from crawlo.logging import get_logger
from crawlo.utils.misc import safe_get_config
from crawlo.constants import (
    ABSOLUTE_TIMEOUT_MULTIPLIER_NORMAL,
    ABSOLUTE_TIMEOUT_MULTIPLIER_EXTENDED,
)


class CurlCffiDownloader(HttpDownloaderBase):
    """
    基于 curl-cffi 的高性能异步下载器
    - 支持真实浏览器指纹模拟，绕过 Cloudflare 等反爬虫检测
    - 高性能的异步 HTTP 客户端，基于 libcurl
    - 内存安全的响应处理
    - 自动代理和 Cookie 管理
    - 代理由 ProxyMiddleware 统一管理
    """

    #: 下载器能力（DL-12）：libcurl 经 ALPN 协商 HTTP/2，并模拟浏览器 TLS 指纹
    capabilities = frozenset({'http2', 'tls_fingerprint'})

    def __init__(self, crawler):
        super().__init__(crawler)
        self.logger = get_logger(self.__class__.__name__)
        self.session: Optional[AsyncSession] = None
        self._timeout_secs: float = 15.0  # 总超时配置（DOWNLOAD_TIMEOUT，浮点秒数）
        self.max_download_size: int = 0

    def open(self) -> None:
        """
        打开下载器，创建 AsyncSession
        """
        if self.session is not None:
            self.logger.warning("CurlCffiDownloader already initialized, skipping")
            return

        super().open()

        # 读取配置
        # 浮点秒数（SCN-A-01：此前按 int() 读取，0.5 被截断为 0）
        timeout_secs = self._read_download_timeout(self.crawler.settings, 15.0)
        verify_ssl = safe_get_config(self.crawler.settings, "VERIFY_SSL", True, bool)
        pool_size = safe_get_config(
            self.crawler.settings, "CONNECTION_POOL_LIMIT", 100, int
        )
        self.max_download_size = safe_get_config(
            self.crawler.settings, "DOWNLOAD_MAXSIZE", 10 * 1024 * 1024, int
        )

        # 保存为实例变量
        self._timeout_secs = timeout_secs
        self._download_timeout = timeout_secs

        # 浏览器指纹模拟配置
        user_browser_map = (
            safe_get_config(
                self.crawler.settings, "CURL_BROWSER_VERSION_MAP", value_type=dict
            )
            or {}
        )
        default_browser_map = self._get_default_browser_map()
        effective_browser_map = {**default_browser_map, **user_browser_map}

        raw_browser_type_str = safe_get_config(
            self.crawler.settings, "CURL_BROWSER_TYPE", "chrome", str
        )
        self.browser_type_str = effective_browser_map.get(
            raw_browser_type_str.lower(), raw_browser_type_str
        )

        # 基于 curl_cffi 源码分析创建持久化 session：
        # AsyncSession 参数说明：
        # - timeout: 总超时（秒），可以是 float 或 tuple(connect, read)
        # - verify: SSL 证书验证
        # - max_clients: 最大并发连接数（对应连接池大小）
        # - impersonate: 浏览器指纹模拟（chrome136, edge101, 等）
        #
        # 连接池管理：
        # - 使用 asyncio.LifoQueue 管理连接（后进先出）
        # - 连接会被复用和回收，提高性能
        # - 池满时会阻塞等待可用连接
        self.session = AsyncSession(
            timeout=timeout_secs,
            verify=verify_ssl,
            max_clients=pool_size,
            impersonate=self.browser_type_str,
        )

        self.logger.info(
            f"CurlCffiDownloader initialized with timeout {timeout_secs}s "
            f"(browser={self.browser_type_str}, max_clients={pool_size})"
        )

    @staticmethod
    def _get_default_browser_map() -> Dict[str, str]:
        """获取代码中硬编码的默认浏览器映射"""
        return {
            "chrome": "chrome136",
            "edge": "edge101",
            "safari": "safari184",
            "firefox": "firefox135",
        }

    async def download(self, request) -> Optional[Response]:
        """
        下载请求并返回响应

        Args:
            request: 请求对象

        Returns:
            Response: 响应对象
        """
        if not self.session:
            self.logger.error("CurlCffiDownloader session is not open.")
            return None

        start_time = None
        if self.crawler.settings.get_bool("DOWNLOAD_STATS", True):
            start_time = time.time()

        try:
            # 检查是否为重试请求
            is_retry = request.meta.get("retry_times", 0) > 0

            # 检查是否为代理请求
            is_proxy_request = bool(getattr(request, 'proxy', None))

            # 基于 curl_cffi 源码分析优化：
            # curl_cffi 的超时在 libcurl 层应用，但代理连接可能在更底层阻塞
            # 因此需要两层保护：
            # 1. curl_cffi timeout（HTTP 层超时）
            # 2. asyncio.wait_for（外层绝对超时）

            # 所有请求都使用绝对超时保护，从 DOWNLOAD_TIMEOUT 配置派生
            # 代理请求使用 EXTENDED 系数，正常/重试请求使用 NORMAL 系数
            # 本次请求的总超时：Request(timeout=) / meta['download_timeout'] 优先（DL-B7）
            timeout_secs = self.request_timeout(request, self._timeout_secs)
            absolute_timeout = (
                timeout_secs * ABSOLUTE_TIMEOUT_MULTIPLIER_EXTENDED
                if is_proxy_request
                else timeout_secs * ABSOLUTE_TIMEOUT_MULTIPLIER_NORMAL
            )
            # 重试请求使用更严格的超时；按请求超时直接传给主 session（不再为重试新建临时 session）
            request_timeout = None
            if self.has_request_timeout(request):
                request_timeout = timeout_secs
            elif is_retry:
                request_timeout = min(10.1, timeout_secs * 0.67)
            try:
                response = await run_with_absolute_timeout(
                    self._download_with_timeout(request, request_timeout),
                    absolute_timeout,
                )
            except AbsoluteTimeoutError as exc:
                # 只有绝对超时兜底触发才到这里；libcurl 自身的超时原样抛出，由基类包装（SCN-A-11）
                raise self._absolute_timeout_error(
                    request,
                    absolute_timeout,
                    proxy=getattr(request, "proxy", None),
                    cause=exc,
                ) from exc

            # 记录下载统计
            if start_time:
                download_time = time.time() - start_time
                self.logger.debug("Downloaded %s in %.3fs", request.url, download_time)

            return response

        except Exception as e:
            # 网络异常：重新抛出，交由 RetryMiddleware 处理
            # 使用 DEBUG 级别，不打印堆栈
            self.logger.debug(
                "Download error for %s: %s: %s", request.url, type(e).__name__, e
            )
            raise

    async def _download_with_timeout(
        self, request, timeout: Optional[float] = None
    ) -> Response:
        """
        执行下载操作，支持自定义超时

        基于 curl_cffi 源码分析优化：
        - curl_cffi 使用 asyncio.LifoQueue 管理连接池
        - max_clients 控制并发连接数
        - timeout 可以是 float（总超时）或 tuple（connect, read 超时）
        - 代理连接可能在 libcurl 层阻塞，需要外层 asyncio.wait_for 保护

        Args:
            request: 请求对象
            timeout: 自定义超时配置（可选，秒）

        Returns:
            Response: 响应对象
        """
        # 按请求的超时作为请求参数传给主 session（curl_cffi 支持请求级 timeout），共用连接池
        return await self._execute_download(self.session, request, timeout=timeout)

    async def _execute_download(self, session, request, timeout=None) -> Response:
        """
        执行实际的下载操作

        Args:
            session: AsyncSession 实例
            request: 请求对象

        Returns:
            Response: 响应对象
        """
        kwargs = self._build_request_kwargs(request)
        if timeout is not None:
            kwargs["timeout"] = timeout
        method = request.method.lower()

        if not hasattr(session, method):
            raise ValueError(f"不支持的 HTTP 方法: {request.method}")

        method_func = getattr(session, method)
        if kwargs.get("allow_redirects", True) and redirect_guard_active():
            # libcurl 在内部跟随重定向、没有逐跳回调：需要检查重定向目标时改为逐跳跟随（SCN-A-04）
            response = await self._request_following_redirects(
                session, request.method, request.url, kwargs
            )
        else:
            response = await method_func(request.url, **kwargs)

        # 检查 Content-Length
        content_length = response.headers.get("Content-Length")
        if content_length:
            try:
                cl = int(content_length)
                if cl > self.max_download_size:
                    raise OverflowError(
                        f"响应过大 (Content-Length): {cl} > {self.max_download_size}"
                    )
            except ValueError:
                self.logger.warning(f"无效的 Content-Length 头部: {content_length}")

        body = response.content
        actual_size = len(body)

        if actual_size > self.max_download_size:
            raise OverflowError(f"响应体过大: {actual_size} > {self.max_download_size}")

        return self._structure_response(request, response, body)

    async def _request_following_redirects(
        self, session, method: str, url: str, kwargs: Dict[str, Any]
    ):
        """逐跳跟随重定向，每一跳前检查目标（OffsiteMiddleware 登记的守卫，SCN-A-04）

        方法改写与 libcurl / 浏览器一致：303 改 GET（HEAD 除外），301 / 302 的 POST 改 GET 并丢弃请求体，
        307 / 308 保持方法与请求体；跳数上限沿用 session 的 ``max_redirects``（curl_cffi 默认 30）。
        """
        from curl_cffi.requests.exceptions import TooManyRedirects

        max_hops = getattr(session, "max_redirects", 30)
        if not isinstance(max_hops, int) or max_hops < 0:
            max_hops = 30
        kwargs = dict(kwargs, allow_redirects=False)
        method = method.upper()
        hops = 0
        while True:
            response = await session.request(method, url, **kwargs)
            location = response.headers.get("Location")
            if response.status_code not in (301, 302, 303, 307, 308) or not location:
                return response
            if hops >= max_hops:
                raise TooManyRedirects(f"Maximum ({max_hops}) redirects followed")
            url = urljoin(str(response.url), location)
            check_redirect(url)
            hops += 1
            status = response.status_code
            if (status == 303 and method != "HEAD") or (
                status in (301, 302) and method == "POST"
            ):
                method = "GET"
                for key in ("data", "json", "content", "files"):
                    kwargs.pop(key, None)

    def _build_request_kwargs(self, request) -> Dict[str, Any]:
        """
        构造 curl-cffi 请求参数（支持 str 和 dict 格式 proxy）

        Args:
            request: 请求对象

        Returns:
            Dict[str, Any]: 请求参数字典
        """
        request_headers = getattr(request, 'headers', {}) or {}
        headers = (
            {**self.default_headers, **request_headers}
            if hasattr(self, 'default_headers')
            else request_headers
        )

        kwargs: Dict[str, Any] = {
            "headers": headers,
            "cookies": getattr(request, 'cookies', {}) or {},
            "allow_redirects": getattr(request, 'allow_redirects', True),
        }

        # Per-request auth: HTTP Basic Auth (username, password)
        auth = getattr(request, 'auth', None)
        if auth:
            kwargs["auth"] = tuple(auth) if isinstance(auth, list) else auth

        # Per-request SSL verification override
        if not getattr(request, 'verify', True):
            kwargs["verify"] = False

        # 处理代理（由 ProxyMiddleware 分配）
        proxy = getattr(request, 'proxy', None)
        if proxy is not None:
            if isinstance(proxy, str):
                if proxy.startswith(('http://', 'https://', 'socks5://', 'socks4://')):
                    kwargs["proxies"] = {"http": proxy, "https": proxy}
                else:
                    self.logger.warning(
                        f"代理协议未知，尝试直接使用: {redact_url(proxy)}"
                    )
                    kwargs["proxies"] = {"http": proxy, "https": proxy}
            elif isinstance(proxy, dict):
                kwargs["proxies"] = proxy
            else:
                self.logger.error(
                    f"不支持的 proxy 类型: {type(proxy)}，值: {redact_url(proxy)}"
                )

        # 处理通过 meta 传递的代理认证信息
        proxy_auth_header = request.headers.get(
            "Proxy-Authorization"
        ) or request.meta.get("proxy_auth_header")
        if proxy_auth_header:
            kwargs["headers"]["Proxy-Authorization"] = proxy_auth_header

        # 请求体处理
        if hasattr(request, "_json_body") and request._json_body is not None:
            kwargs["json"] = request._json_body
        elif isinstance(getattr(request, 'body', None), (dict, list)):
            kwargs["json"] = request.body
        elif getattr(request, 'body', None) is not None:
            kwargs["data"] = request.body

        return kwargs

    @staticmethod
    def _structure_response(request, response, body: bytes) -> Response:
        """构造框架 Response；保留全部响应头（多个 Set-Cookie 不再以 ', ' 拼接，DL-B14）"""
        headers = response.headers
        items = (
            headers.multi_items()
            if hasattr(headers, "multi_items")
            else headers.items()
        )
        return HttpDownloaderBase.build_response(
            request,
            url=str(response.url),
            status=response.status_code,
            headers=dict(headers),
            header_items=items,
            body=body,
        )

    async def close(self) -> None:
        """关闭会话资源"""
        if self.session:
            self.logger.debug("Closing CurlCffiDownloader session...")
            try:
                await self.session.close()
            except Exception as e:
                self.logger.warning(f"Error during session close: {e}")
            finally:
                self.session = None

        self.logger.debug("CurlCffiDownloader closed.")
