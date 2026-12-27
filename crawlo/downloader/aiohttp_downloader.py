#!/usr/bin/python
# -*- coding: UTF-8 -*-
import asyncio
import inspect
import socket
import time
from typing import Optional, TYPE_CHECKING, Dict, Any
from yarl import URL
from urllib.parse import urljoin

from aiohttp import (
    ClientSession,
    CookieJar,
    TCPConnector,
    ClientTimeout,
    ClientResponse,
    TraceConfig,
    hdrs,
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


from crawlo.utils.redact import redact_url
from crawlo.http.response import Response
from crawlo.logging import get_logger
from crawlo.downloader._http_base import (
    AbsoluteTimeoutError,
    HttpDownloaderBase,
    run_with_absolute_timeout,
)
from crawlo.http._download_support import check_redirect, redirect_guard_active
from crawlo.utils.misc import safe_get_config
from crawlo.utils.ring_buffer import RingBuffer
from crawlo.constants import (
    ABSOLUTE_TIMEOUT_MULTIPLIER_NORMAL,
    ABSOLUTE_TIMEOUT_MULTIPLIER_EXTENDED,
)

from crawlo.downloader.interfaces import (
    Crawler,
)  # 下层协议（DL-10：不再导入 crawlo.crawler）

if TYPE_CHECKING:
    from crawlo.http.request import Request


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


class _BoundedIdleConnector(TCPConnector):
    """限制空闲 keep-alive 连接总数的 TCPConnector（STAB-07 / SCN-C-08）

    aiohttp 的 ``limit`` 只限制在用连接；归还的连接按 (主机, 端口, 代理...) 分别保留
    ``keepalive_timeout`` 秒。访问大量不同域名时每个域名都留下空闲连接，文件描述符随域名数增长
    （并发 128、1 万域名时约 1 万个 FD，FD 上限 1024 时大量 "Too many open files"）。

    这里在每次归还连接后检查空闲连接总数，超过 ``max_idle``（见 :func:`_idle_connection_cap`，
    按进程 FD 上限计算）时关闭最久未用的空闲连接，使 FD 数不超过"在用连接 + max_idle"。
    单域名（或少量域名）时空闲连接数本就不超过连接池上限，不会触发裁剪，连接复用不受影响。

    统计空闲连接数要遍历所有连接键：每次归还最多新增一个空闲连接，因此上次统计为 ``n`` 时，
    再归还 ``max_idle - n`` 次之前不可能超限，期间跳过统计（空闲连接远低于上限时几乎没有开销）。
    依赖 aiohttp 内部结构（``_conns``），结构不符时自动停用，退回 aiohttp 原行为。
    """

    def __init__(self, *args, max_idle: int = 0, **kwargs):
        super().__init__(*args, **kwargs)
        self._crawlo_max_idle = max(0, int(max_idle or 0))
        self._crawlo_idle_headroom = 0  # 距下次统计还可归还的次数

    def _release(self, key, protocol, *args, **kwargs):  # type: ignore[override]
        super()._release(key, protocol, *args, **kwargs)
        if self._crawlo_max_idle:
            self._crawlo_idle_headroom -= 1
            if self._crawlo_idle_headroom <= 0:
                self._trim_idle()

    def _trim_idle(self) -> None:
        conns = getattr(self, "_conns", None)
        if not conns:
            self._crawlo_idle_headroom = self._crawlo_max_idle
            return
        try:
            idle = sum(len(queue) for queue in conns.values())
            excess = idle - self._crawlo_max_idle
            self._crawlo_idle_headroom = max(1, -excess)
            while excess > 0:
                # 每个连接键的队列按归还时间排列（队首最旧）：关闭全局最旧的一个
                candidates = [(k, q) for k, q in conns.items() if q]
                if not candidates:
                    break
                key, queue = min(candidates, key=lambda kv: kv[1][0][1])
                proto, _ = queue[0]
                del queue[0]
                if not queue:
                    del conns[key]
                transport = proto.transport
                proto.close()
                if getattr(key, "is_ssl", False) and not getattr(
                    self, "_cleanup_closed_disabled", True
                ):
                    self._cleanup_closed_transports.append(transport)
                excess -= 1
        except (AttributeError, TypeError, IndexError, KeyError, ValueError) as exc:
            # aiohttp 内部结构与预期不符（版本差异）：停用裁剪，退回原行为
            self._crawlo_max_idle = 0
            get_logger(AioHttpDownloader.__name__).debug(
                "Idle connection trimming disabled: %s: %s", type(exc).__name__, exc
            )


#: 无法读取 FD 上限（Windows 等）时的空闲连接上限
_DEFAULT_IDLE_CAP = 512


def _idle_connection_cap(pool_limit: int, concurrency: int) -> int:
    """空闲 keep-alive 连接总数上限（STAB-07）：进程 FD 软上限的一半减去在用连接数，至少等于在用连接数。

    - FD 上限 1024、连接池 100：空闲最多 412 个，在用 + 空闲约 512，给文件、日志、Redis 等留出余量；
    - FD 上限很大（或不限）时上限相应放大，与此前（不限空闲连接）基本一致，仍能复用各域名的连接；
    - 读不到 FD 上限（Windows）时取 ``max(在用连接数, 512)``。
    """
    in_use = pool_limit if pool_limit > 0 else max(concurrency, 1)
    try:
        import resource

        soft, _hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    except (ImportError, OSError, ValueError):
        return max(in_use, _DEFAULT_IDLE_CAP)
    if soft == resource.RLIM_INFINITY or soft <= 0:
        return 0  # 不限 FD：不裁剪
    return max(in_use, soft // 2 - in_use)


def _client_timeout(timeout_secs: float) -> ClientTimeout:
    """由 DOWNLOAD_TIMEOUT / Request(timeout=) 计算分层超时

    total = 超时（单次尝试的总时长上限）；读取超时同为完整超时（SCN-A-11：此前 sock_read 为 50%，
    响应头前挂起时在一半时间就失败，与 httpx / curl_cffi 不一致）；建连超时为 33%（上限 10 秒）。
    """
    connect = min(10.0, timeout_secs * 0.33)
    return ClientTimeout(
        total=timeout_secs,
        connect=connect,
        sock_read=timeout_secs,
        sock_connect=connect,
    )


async def _on_request_redirect(session, trace_config_ctx, params) -> None:
    """跟随重定向前检查目标是否在 allowed_domains 内（SCN-A-04；OffsiteMiddleware 登记的守卫）"""
    if not redirect_guard_active():
        return
    response = params.response
    location = response.headers.get(hdrs.LOCATION) or response.headers.get(hdrs.URI)
    if not location:
        return
    check_redirect(urljoin(str(response.url), location))


def _redirect_trace_config() -> TraceConfig:
    trace = TraceConfig()
    trace.on_request_redirect.append(_on_request_redirect)
    return trace


class AioHttpDownloader(HttpDownloaderBase):
    """
    高性能异步下载器
    - 基于持久化 ClientSession
    - 智能识别 Request 的高层语义（json_body/form_data）
    - 支持 GET/POST/PUT/DELETE 等方法
    - 支持中间件设置的 IP 代理（HTTP/HTTPS）
    - 内存安全防护
    - 代理由 ProxyMiddleware 统一管理
    """

    #: 下载器能力（DL-12）：aiohttp 只支持 HTTP/1.1
    capabilities = frozenset()

    def __init__(self, crawler: 'Crawler') -> None:
        """
        初始化 AioHttp 下载器

        Args:
            crawler: 爬虫实例
        """
        super().__init__(crawler)
        self.session: Optional[ClientSession] = None
        # 逐跳检查重定向目标用的 session（与 self.session 共用连接池与 CookieJar，首次需要时创建）
        self._guarded_session: Optional[ClientSession] = None
        self._session_options: Dict[str, Any] = {}
        # DOWNLOAD_STATS（open() 时读取一次，不再每个请求查配置）
        self._download_stats = True
        # 是否发起过 HTTPS 请求：关闭时只有 SSL 连接需要等待底层传输优雅关闭
        self._used_ssl = False
        self._timeout_secs: float = 30.0  # 总超时配置（DOWNLOAD_TIMEOUT，浮点秒数）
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
        # 浮点秒数（SCN-A-01：此前按 int() 读取，0.5 被截断为 0）
        timeout_secs = self._read_download_timeout(self.crawler.settings, 15.0)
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
        self._download_timeout = timeout_secs

        # Initialize concurrency control
        self._concurrency = safe_get_config(
            self.crawler.settings, "CONCURRENCY", 8, int
        )
        # 由 Limiter 统一限流时不再创建（DL-03）
        self._semaphore = self.make_semaphore(self._concurrency)
        self.logger.debug(
            "Concurrency control initialized: CONCURRENCY=%s", self._concurrency
        )

        # 实例化 RingBuffer（延迟到 open，避免 unpickle 时副作用）
        self._rt_ringbuf = RingBuffer(1000)

        # 创建连接器（优化配置，防止连接泄漏和死锁）
        # 关键优化说明：
        # 1. limit_per_host=0: 不限制单主机连接数（由全局 limit 控制）
        # 2. keepalive_timeout=15: 使用 aiohttp 默认值（15秒）
        # 3. enable_cleanup_closed=True: 防止 SSL 连接泄漏（重要！）
        # 4. happy_eyeballs_delay=0.25: RFC 8305 快速连接建立（如果支持）
        # 5. 空闲 keep-alive 连接总数按进程 FD 上限封顶（STAB-07：大量域名时 FD 有界）
        connector = _BoundedIdleConnector(
            **_connector_kwargs(verify_ssl, pool_limit, pool_per_host),
            max_idle=_idle_connection_cap(pool_limit, self._concurrency),
        )

        # 基于 DOWNLOAD_TIMEOUT 计算分层超时：total=100%、sock_read=100%、connect=33%（上限 10 秒）
        timeout = _client_timeout(timeout_secs)

        self._download_stats = self.crawler.settings.get_bool("DOWNLOAD_STATS", True)

        # 创建持久化 session
        # unsafe=True：aiohttp 默认的 CookieJar 会丢弃 IP 地址站点设置的 Cookie，
        # 与 httpx / curl-cffi 行为不一致（按 IP 访问的内网接口、测试站登录态丢失）
        # 重定向守卫的 TraceConfig 不挂在主 session 上：aiohttp 对挂了 TraceConfig 的 session
        # 每个请求都创建 Trace 并发送 6～7 个信号（即使只订阅了重定向），单机吞吐约降 1%～2%。
        # 只有登记了守卫的请求（OffsiteMiddleware 启用且跟随重定向）才走 _guarded_session（SCN-A-04）
        self._session_options = {
            "timeout": timeout,
            "auto_decompress": auto_decompress,
        }
        self.session = ClientSession(
            connector=connector,
            cookie_jar=CookieJar(unsafe=True),
            **self._session_options,
        )

        self.logger.info(
            f"AioHttpDownloader initialized with timeout {timeout_secs:g}s "
            f"(total={timeout.total:g}s, connect={timeout.connect:.1f}s, "
            f"sock_read={timeout.sock_read:g}s, sock_connect={timeout.sock_connect:.1f}s)"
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

        start_time = time.time() if self._download_stats else None

        try:
            # 检查是否为重试请求
            is_retry = request.meta.get("retry_times", 0) > 0
            # 本次请求的总超时：Request(timeout=) / meta['download_timeout'] 优先（DL-B7）
            timeout_secs = self.request_timeout(request, self._timeout_secs)

            # 所有请求都使用绝对超时保护（防止代理连接永久阻塞）
            absolute_timeout = (
                timeout_secs * ABSOLUTE_TIMEOUT_MULTIPLIER_EXTENDED
                if is_retry
                else timeout_secs * ABSOLUTE_TIMEOUT_MULTIPLIER_NORMAL
            )
            # 重试请求或指定了按请求超时时，在主 session 上传入本次的 ClientTimeout
            # （此前重试请求每次新建临时 session，连接无法复用）
            request_timeout = None
            if is_retry or self.has_request_timeout(request):
                request_timeout = _client_timeout(timeout_secs)
            try:
                response = await run_with_absolute_timeout(
                    self._download_with_timeout(request, request_timeout),
                    absolute_timeout,
                )
            except AbsoluteTimeoutError as exc:
                # 只有绝对超时兜底触发才到这里；aiohttp 自身的超时（ServerTimeoutError 等）原样抛出，
                # 由基类包装为 DownloadError（SCN-A-11）
                raise self._absolute_timeout_error(
                    request,
                    absolute_timeout,
                    proxy=getattr(request, "proxy", None),
                    cause=exc,
                ) from exc

            return response

        except Exception as e:
            # 网络异常：重新抛出，交由 RetryMiddleware 处理
            # 使用 DEBUG 级别，不打印堆栈
            self.logger.debug(
                "Download error for %s: %s: %s", request.url, type(e).__name__, e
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

    #: 绝对超时保护：超时即取消下载并抛 ``AbsoluteTimeoutError``（asyncio.TimeoutError 子类）；
    #: aiohttp 自身的超时异常原样抛出。实现见 ``_http_base.run_with_absolute_timeout``
    #: （download() 直接调用该函数，少一层协程）
    _run_with_absolute_timeout = staticmethod(run_with_absolute_timeout)

    def _session_for_request(self) -> ClientSession:
        """本次请求使用的 session：登记了重定向守卫时用挂 TraceConfig 的 session 逐跳检查（SCN-A-04）"""
        session = self.session
        if session is None or not redirect_guard_active():
            return session  # type: ignore[return-value]
        guarded = self._guarded_session
        if guarded is None or guarded.closed:
            # 共用主 session 的连接池（不拥有、不负责关闭）与 CookieJar：连接复用与 Cookie 与主 session 一致
            guarded = self._guarded_session = ClientSession(
                connector=session.connector,
                connector_owner=False,
                cookie_jar=session.cookie_jar,
                trace_configs=[_redirect_trace_config()],
                **self._session_options,
            )
        return guarded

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
        # 按请求的超时直接传给主 session（aiohttp 支持请求级 timeout），共用连接池与 CookieJar
        if not self._used_ssl and (
            str(request.url).startswith("https")
            or str(getattr(request, "proxy", "") or "").startswith("https")
        ):
            self._used_ssl = True
        async with await self._send_request(
            self._session_for_request(), request, timeout=timeout
        ) as resp:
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
        self.check_content_length(
            resp.headers.get("Content-Length"), self.max_download_size
        )
        # 分块读取并累计大小：chunked（无 Content-Length）响应同样受 DOWNLOAD_MAXSIZE 限制（DL-B22）
        body = await self.read_limited(
            resp.content.iter_chunked(64 * 1024), self.max_download_size
        )
        response = self._structure_response(request, resp, body)

        # HTTP 级别下载结果（状态码 + 大小）
        self.logger.debug("[HTTP] %s %s (%sB)", request.url, resp.status, len(body))

        return response

    @staticmethod
    async def _send_request(
        session: ClientSession,
        request: 'Request',
        timeout: Optional[ClientTimeout] = None,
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
        if timeout is not None:
            kwargs["timeout"] = timeout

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
                raise ValueError(f"Invalid proxy URL: {redact_url(proxy)}") from e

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
        """构造框架 Response；保留全部响应头（多个 Set-Cookie 不再被折叠，DL-B14）"""
        return HttpDownloaderBase.build_response(
            request,
            url=str(resp.url),
            status=resp.status,
            headers=dict(resp.headers),
            header_items=resp.headers.items(),
            body=body,
        )

    async def close(self) -> None:
        """关闭会话资源 + 破环"""
        guarded, self._guarded_session = self._guarded_session, None
        if guarded is not None and not guarded.closed:
            try:
                # 不拥有连接池：只关闭 session 本身，连接池随主 session 关闭
                await guarded.close()
            except Exception as e:
                self.logger.debug("Suppressed exception: %s", e)
        if self.session and not self.session.closed:
            self.logger.debug("Closing AioHttpDownloader session...")
            try:
                await self.session.close()
                # aiohttp 建议关闭后等待 250ms 让 SSL 传输优雅关闭；纯 HTTP 不需要
                # （此前无条件等待，短任务的总耗时里有 0.25 秒固定空等）
                if self._used_ssl:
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

    # idle()：沿用基类（按整个 fetch() 含中间件阶段统计在途请求，DL-11 / [04 X6]）
