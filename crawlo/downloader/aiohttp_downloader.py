#!/usr/bin/python
# -*- coding: UTF-8 -*-
import asyncio
import inspect
import socket
import time
from typing import Optional, TYPE_CHECKING, Dict, Any
from yarl import URL
from aiohttp import (
    ClientSession,
    CookieJar,
    TCPConnector,
    ClientTimeout,
    ClientResponse,
    ClientError,
)

try:
    from aiohttp.connector import NEEDS_CLEANUP_CLOSED as _NEEDS_CLEANUP_CLOSED
except ImportError:  # 旧版 aiohttp 无此常量，沿用原行为
    _NEEDS_CLEANUP_CLOSED = True

try:
    # aiohttp >= 3.14 提供顶层 encode_basic_auth（BasicAuth 已弃用）
    from aiohttp import encode_basic_auth
except ImportError:
    try:
        from aiohttp.helpers import encode_basic_auth  # type: ignore[no-redef]
    except ImportError:
        import base64 as _base64

        def encode_basic_auth(username: str, password: str) -> str:
            """兼容旧版 aiohttp：手动构造 Basic Auth header 值。"""
            token = _base64.b64encode(f"{username}:{password}".encode("utf-8")).decode(
                "ascii"
            )
            return f"Basic {token}"


from crawlo.http.response import Response
from crawlo.logging import get_logger
from crawlo.downloader import DownloaderBase
from crawlo.utils.misc import safe_get_config
from crawlo.utils.ring_buffer import RingBuffer
from crawlo.constants import (
    ABSOLUTE_TIMEOUT_MULTIPLIER_NORMAL,
    ABSOLUTE_TIMEOUT_MULTIPLIER_EXTENDED,
)

if TYPE_CHECKING:
    from crawlo.http.request import Request
    from crawlo.crawler import Crawler


def _supports_happy_eyeballs() -> bool:
    """Check if aiohttp version supports happy_eyeballs_delay parameter"""
    try:
        sig = inspect.signature(TCPConnector.__init__)
        return 'happy_eyeballs_delay' in sig.parameters
    except Exception:
        return False


_HAPPY_EYEBALLS_SUPPORTED = _supports_happy_eyeballs()


def _connector_kwargs(verify_ssl: bool, limit: int, limit_per_host: int) -> dict:
    """TCPConnector 参数（主 session 与重试临时 session 共用）

    - ssl=False 关闭证书校验（verify_ssl 参数已被 aiohttp 弃用）；
    - enable_cleanup_closed 只在 aiohttp 判定当前 Python 仍有 SSL 连接泄漏问题时开启，
      新版 Python 上传入会触发 DeprecationWarning；
    - keepalive / DNS 缓存保持 aiohttp 默认取向，连接复用开启。
    """
    kwargs = {
        'limit': limit,
        'limit_per_host': limit_per_host,  # 0=不限制单主机连接
        'ttl_dns_cache': 300,
        'keepalive_timeout': 15.0,
        'force_close': False,
        'use_dns_cache': True,
        'family': socket.AF_UNSPEC,
    }
    if not verify_ssl:
        kwargs['ssl'] = False
    if _NEEDS_CLEANUP_CLOSED:
        kwargs['enable_cleanup_closed'] = True
    if _HAPPY_EYEBALLS_SUPPORTED:
        kwargs['happy_eyeballs_delay'] = 0.25  # RFC 8305 快速连接建立
    return kwargs


from crawlo.http.exceptions import DownloadError  # noqa: E402


class AioHttpDownloader(DownloaderBase):
    """
    高性能异步下载器
    - 基于持久化 ClientSession
    - 智能识别 Request 的高层语义（json_body/form_data）
    - 支持 GET/POST/PUT/DELETE 等方法
    - 支持中间件设置的 IP 代理（HTTP/HTTPS）
    - 内存安全防护
    - 代理由 ProxyMiddleware 统一管理
    """

    def __init__(self, crawler: 'Crawler') -> None:
        """
        初始化 AioHttp 下载器

        Args:
            crawler: 爬虫实例
        """
        super().__init__(crawler)
        self.session: Optional[ClientSession] = None
        self._timeout_secs: int = 30  # 总超时配置，用于重试时动态计算（增加到30秒）
        self.max_download_size: int = 0
        self.logger = get_logger(self.__class__.__name__)

        # 并发控制
        self._concurrency = 12  # 默认并发数
        self._semaphore: Optional[asyncio.Semaphore] = None
        self._active_requests = 0  # 当前活跃请求数

        # 响应时间 RingBuffer + p99 属性
        # 容量 1000 = 约数分钟高并发的滑动窗口，足够稳定计算 p99
        self._rt_ringbuf: "RingBuffer | None" = None

    def open(self) -> None:
        """
        打开下载器，创建 ClientSession
        """
        if self.session is not None:
            self.logger.warning("AioHttpDownloader already initialized, skipping")
            return

        super().open()

        # 读取配置
        timeout_secs = safe_get_config(
            self.crawler.settings, "DOWNLOAD_TIMEOUT", 15, int
        )
        verify_ssl = safe_get_config(self.crawler.settings, "VERIFY_SSL", True, bool)
        pool_limit = safe_get_config(
            self.crawler.settings, "CONNECTION_POOL_LIMIT", 100, int
        )
        pool_per_host = safe_get_config(
            self.crawler.settings, "CONNECTION_POOL_LIMIT_PER_HOST", 20, int
        )
        self.max_download_size = safe_get_config(
            self.crawler.settings, "DOWNLOAD_MAXSIZE", 10 * 1024 * 1024, int
        )
        auto_decompress = safe_get_config(
            self.crawler.settings, "AIOHTTP_AUTO_DECOMPRESS", True, bool
        )

        # 保存为实例变量
        self._timeout_secs = timeout_secs

        # Initialize concurrency control
        self._concurrency = safe_get_config(
            self.crawler.settings, "CONCURRENCY", 12, int
        )
        self._semaphore = asyncio.Semaphore(self._concurrency)
        self.logger.debug(
            f"Concurrency control initialized: CONCURRENCY={self._concurrency}"
        )

        # 实例化 RingBuffer（延迟到 open，避免 unpickle 时副作用）
        self._rt_ringbuf = RingBuffer(1000)

        # 创建连接器（优化配置，防止连接泄漏和死锁）
        # 关键优化说明：
        # 1. limit_per_host=0: 不限制单主机连接数（由全局 limit 控制）
        # 2. keepalive_timeout=15: 使用 aiohttp 默认值（15秒）
        # 3. enable_cleanup_closed=True: 防止 SSL 连接泄漏（重要！）
        # 4. happy_eyeballs_delay=0.25: RFC 8305 快速连接建立（如果支持）
        connector = TCPConnector(
            **_connector_kwargs(verify_ssl, pool_limit, pool_per_host)
        )

        # 基于 DOWNLOAD_TIMEOUT 动态计算分层超时
        # 优化分配比例: connect=33%, sock_read=50%, sock_connect=33%, total=100%
        # 默认 timeout_secs=30: total=30s, connect=10s, sock_read=15s, sock_connect=10s
        timeout = ClientTimeout(
            total=timeout_secs,  # 总超时：30秒（覆盖99%场景）
            connect=min(
                10.0, timeout_secs * 0.33
            ),  # 连接超时：33%（上限10秒，给足连接时间）
            sock_read=timeout_secs * 0.50,  # 读取超时：50%（主要等待时间）
            sock_connect=min(10.0, timeout_secs * 0.33),  # 连接超时：33%（上限10秒）
        )

        # 创建持久化 session
        # unsafe=True：aiohttp 默认的 CookieJar 会丢弃 IP 地址站点设置的 Cookie，
        # 与 httpx / curl-cffi 行为不一致（按 IP 访问的内网接口、测试站登录态丢失）
        self.session = ClientSession(
            connector=connector,
            timeout=timeout,
            auto_decompress=auto_decompress,
            cookie_jar=CookieJar(unsafe=True),
        )

        self.logger.info(
            f"AioHttpDownloader initialized with timeout {timeout_secs}s "
            f"(total={timeout_secs}s, connect={min(10.0, timeout_secs * 0.33):.1f}s, "
            f"sock_read={timeout_secs * 0.50:.1f}s, sock_connect={min(10.0, timeout_secs * 0.33):.1f}s)"
        )

    async def download(self, request: 'Request') -> Optional[Response]:
        """
        下载请求并返回响应

        Args:
            request: 请求对象

        Returns:
            Response: 响应对象
        """
        if not self.session or self.session.closed:
            self.logger.error("AioHttpDownloader session is not open.")
            return None

        # 并发控制：等待信号量
        if self._semaphore:
            await self._semaphore.acquire()
            self._active_requests += 1

        start_time = None
        if self.crawler.settings.get_bool("DOWNLOAD_STATS", True):
            start_time = time.time()

        try:
            # 检查是否为重试请求
            is_retry = request.meta.get("retry_times", 0) > 0

            # 所有请求都使用绝对超时保护（防止代理连接永久阻塞）
            # 从 DOWNLOAD_TIMEOUT 配置派生，乘以超时系数作为安全防线
            absolute_timeout = (
                self._timeout_secs * ABSOLUTE_TIMEOUT_MULTIPLIER_EXTENDED
                if is_retry
                else self._timeout_secs * ABSOLUTE_TIMEOUT_MULTIPLIER_NORMAL
            )

            if is_retry:
                # 重试时使用正常超时，因为已经切换了代理或等待了一段时间
                retry_timeout = ClientTimeout(
                    total=self._timeout_secs,  # 100%（30秒）
                    connect=min(10.0, self._timeout_secs * 0.33),  # 33%（10秒）
                    sock_read=self._timeout_secs * 0.50,  # 50%（15秒）
                    sock_connect=min(10.0, self._timeout_secs * 0.33),  # 33%（10秒）
                )
                # 使用 asyncio.wait_for 强制超时保护，超时后取消下载防止连接泄漏
                try:
                    download_task = asyncio.ensure_future(
                        self._download_with_timeout(request, retry_timeout)
                    )
                    response = await asyncio.wait_for(
                        download_task, timeout=absolute_timeout
                    )
                except asyncio.TimeoutError:
                    download_task.cancel()
                    try:
                        await download_task
                    except asyncio.CancelledError:
                        pass
                    self.logger.error(
                        f"重试请求绝对超时（{absolute_timeout:.0f}s），代理连接可能死锁: {request.url} "
                        f"(retry_times={request.meta.get('retry_times', 0)})"
                    )
                    raise DownloadError(
                        f"Connection timeout to host {request.url} (absolute timeout {absolute_timeout:.0f}s)",
                        url=request.url,
                    )
            else:
                # 正常请求也添加绝对超时保护，超时后取消下载防止连接泄漏
                try:
                    download_task = asyncio.ensure_future(
                        self._download_with_timeout(request)
                    )
                    response = await asyncio.wait_for(
                        download_task, timeout=absolute_timeout
                    )
                except asyncio.TimeoutError:
                    download_task.cancel()
                    try:
                        await download_task
                    except asyncio.CancelledError:
                        pass
                    self.logger.error(
                        f"请求绝对超时（{absolute_timeout:.0f}s），代理连接可能死锁: {request.url}"
                    )
                    raise DownloadError(
                        f"Connection timeout to host {request.url} (absolute timeout {absolute_timeout:.0f}s)",
                        url=request.url,
                    )

            return response

        except Exception as e:
            # 网络异常：重新抛出，交由 RetryMiddleware 处理
            # 使用 DEBUG 级别，不打印堆栈
            self.logger.debug(
                f"Download error for {request.url}: {type(e).__name__}: {e}"
            )
            raise
        finally:
            # 记录响应时间（成功/超时/ClientError 都算一次"完成事件"）
            if start_time is not None and self._rt_ringbuf is not None:
                try:
                    elapsed_ms = (time.time() - start_time) * 1000.0
                    self._rt_ringbuf.append(elapsed_ms)
                except Exception as e:
                    self.logger.debug("Suppressed exception: %s", e)
            # 释放并发槽位
            if self._semaphore:
                self._active_requests -= 1
                self._semaphore.release()

    # ------------------------------------------------------------------
    # p99 响应时间属性（O(1) 查询）
    # ------------------------------------------------------------------

    @property
    def p99_response_ms(self) -> float | None:
        if self._rt_ringbuf is None or len(self._rt_ringbuf) == 0:
            return None
        try:
            return self._rt_ringbuf.percentile(99)
        except Exception:
            return None

    async def _download_with_timeout(
        self, request: 'Request', timeout: Optional[ClientTimeout] = None
    ) -> Response:
        """
        执行下载操作，支持自定义超时

        Args:
            request: 请求对象
            timeout: 自定义超时配置（可选）

        Returns:
            Response: 响应对象
        """
        # 如果有自定义超时，需要创建临时 session
        if timeout is not None:
            # 优化连接池配置，防止连接泄漏和死锁
            # 与主连接器保持一致的配置，确保行为一致
            connector = TCPConnector(
                **_connector_kwargs(
                    safe_get_config(self.crawler.settings, "VERIFY_SSL", True, bool),
                    safe_get_config(
                        self.crawler.settings, "CONNECTION_POOL_LIMIT", 100, int
                    ),
                    0,
                )
            )
            # 重试用的临时 session 共享主 session 的 CookieJar，避免重试请求丢失登录态
            cookie_jar = (
                self.session.cookie_jar
                if self.session is not None
                else CookieJar(unsafe=True)
            )
            async with ClientSession(
                connector=connector, timeout=timeout, cookie_jar=cookie_jar
            ) as temp_session:
                async with await self._send_request(temp_session, request) as resp:
                    return await self._process_response(request, resp)
        else:
            # 使用默认 session
            async with await self._send_request(self.session, request) as resp:
                return await self._process_response(request, resp)

    async def _process_response(
        self, request: 'Request', resp: ClientResponse
    ) -> Response:
        """
        处理响应数据

        Args:
            request: 请求对象
            resp: aiohttp 响应对象

        Returns:
            Response: 框架响应对象
        """
        # 安全检查：防止大响应体导致 OOM
        content_length = resp.headers.get("Content-Length")
        if content_length and int(content_length) > self.max_download_size:
            raise OverflowError(
                f"Response too large: {content_length} > {self.max_download_size}"
            )

        body = await resp.read()
        response = self._structure_response(request, resp, body)

        # HTTP 级别下载结果（状态码 + 大小）
        self.logger.debug(f"[HTTP] {request.url} {resp.status} ({len(body)}B)")

        return response

    @staticmethod
    async def _send_request(
        session: ClientSession, request: 'Request'
    ) -> ClientResponse:
        """
        根据请求方法和高层语义智能发送请求

        Args:
            session: ClientSession 实例
            request: 请求对象

        Returns:
            ClientResponse: 响应对象
        """
        method = request.method.lower()
        if not hasattr(session, method):
            raise ValueError(f"Unsupported HTTP method: {request.method}")

        method_func = getattr(session, method)

        # 构造参数
        kwargs: Dict[str, Any] = {
            "headers": request.headers,
            "cookies": request.cookies,
            "allow_redirects": request.allow_redirects,
        }

        # Per-request auth: HTTP Basic Auth
        if request.auth:
            if isinstance(request.auth, (list, tuple)) and len(request.auth) == 2:
                # aiohttp 3.14+ 弃用 BasicAuth：直接构造 Authorization header
                headers = dict(kwargs.get("headers") or {})
                headers["Authorization"] = encode_basic_auth(*request.auth)
                kwargs["headers"] = headers
            else:
                kwargs["auth"] = request.auth

        # Per-request SSL verification override
        if not request.verify:
            kwargs["ssl"] = False

        # 处理代理（由 ProxyMiddleware 分配）
        proxy = getattr(request, "proxy", None)

        if proxy:
            # 兼容字典格式：{"http": "...", "https": "..."}
            if isinstance(proxy, dict):
                proxy = proxy.get("https") or proxy.get("http")

            if not isinstance(proxy, (str, URL)):
                raise ValueError(f"proxy must be str or URL, got {type(proxy)}")

            try:
                proxy_url = URL(proxy)
                if proxy_url.scheme not in ("http", "https"):
                    raise ValueError(
                        f"Unsupported proxy scheme: {proxy_url.scheme}, only HTTP/HTTPS supported."
                    )

                # 提取认证信息
                if proxy_url.user and proxy_url.password:
                    proxy = str(proxy_url.with_user(None))
                    headers = dict(kwargs.get("headers") or {})
                    headers["Proxy-Authorization"] = encode_basic_auth(
                        proxy_url.user, proxy_url.password
                    )
                    kwargs["headers"] = headers
                else:
                    proxy = str(proxy_url)

                kwargs["proxy"] = proxy

            except Exception as e:
                raise ValueError(f"Invalid proxy URL: {proxy}") from e

        # 处理通过 meta 传递的代理认证信息
        meta_proxy_auth = request.meta.get("proxy_auth")
        if meta_proxy_auth and isinstance(meta_proxy_auth, dict):
            username = meta_proxy_auth.get("username")
            password = meta_proxy_auth.get("password")
            if username and password:
                headers = dict(kwargs.get("headers") or {})
                headers["Proxy-Authorization"] = encode_basic_auth(username, password)
                kwargs["headers"] = headers

        # 处理请求体
        if hasattr(request, "_json_body") and request._json_body is not None:
            kwargs["json"] = request._json_body
        elif isinstance(request.body, (dict, list)):
            kwargs["json"] = request.body
        else:
            if request.body is not None:
                kwargs["data"] = request.body

        return await method_func(request.url, **kwargs)

    @staticmethod
    def _structure_response(
        request: 'Request', resp: ClientResponse, body: bytes
    ) -> Response:
        """
        构造框架所需的 Response 对象

        Args:
            request: 请求对象
            resp: aiohttp 响应对象
            body: 响应体

        Returns:
            Response: 框架响应对象
        """
        return Response(
            url=str(resp.url),
            headers=dict(resp.headers),
            status=resp.status,
            body=body,
            request=request,
        )

    async def _handle_download_error(
        self, request: 'Request', error: Exception
    ) -> None:
        """
        处理下载错误，不在此处重试，交由框架的 RetryMiddleware 处理

        Args:
            request: 请求对象
            error: 错误信息
        """
        # 不在此处重试，避免与中间件重试逻辑冲突
        # 框架的 RetryMiddleware 会处理重试
        if isinstance(error, ClientError):
            self.logger.error(f"Client error for {request.url}: {error}")
        elif isinstance(error, asyncio.TimeoutError):
            self.logger.error(f"Timeout error for {request.url}: {error}")
        elif isinstance(error, OverflowError):
            self.logger.error(f"Response size error for {request.url}: {error}")
        else:
            self.logger.error(
                f"Unexpected error for {request.url}: {error}", exc_info=True
            )

    async def close(self) -> None:
        """关闭会话资源 + 破环"""
        if self.session and not self.session.closed:
            self.logger.debug("Closing AioHttpDownloader session...")
            try:
                await self.session.close()
                await asyncio.sleep(0.25)
            except Exception as e:
                self.logger.warning(f"Error during session close: {e}")
            finally:
                self.session = None
            self.logger.debug("AioHttpDownloader session closed.")

        # 破环：断开 crawler / settings / middleware_manager / stats 引用链
        self._active_requests = 0
        try:
            self._semaphore = None
            self._tcp_connector = None
        except Exception as e:
            self.logger.debug("Suppressed exception: %s", e)
        for attr in (
            'crawler',
            '_crawler',
            'settings',
            '_settings',
            'middleware_manager',
            '_stats',
            'stats',
        ):
            try:
                object.__setattr__(self, attr, None)
            except Exception as e:
                self.logger.debug("Suppressed exception: %s", e)
        self.logger = None  # type: ignore[assignment]
        self._log_interval_ext = None  # 兼容引用

    def idle(self) -> bool:
        """检查下载器是否空闲（无活跃请求）"""
        is_idle = self._active_requests == 0
        if not is_idle:
            self.logger.debug(
                f"下载器忙碌: active_requests={self._active_requests}/{self._concurrency}"
            )
        return is_idle
