#!/usr/bin/python
# -*- coding:UTF-8 -*-
import asyncio
from collections import OrderedDict
from typing import Optional, Tuple

try:
    import httpx
    from httpx import HTTPStatusError
    from httpx import AsyncClient, Timeout, Limits
except ImportError as _e:  # DEP-02：缺失时给出安装命令
    raise ImportError(
        f"HttpXDownloader 需要可选依赖 httpx，当前未安装：{_e}。"
        "安装：pip install 'httpx[http2]'",
        name='httpx',
    ) from _e

import importlib.util

from crawlo.utils.redact import redact_url
from crawlo.http.response import Response
from crawlo.downloader._http_base import HttpDownloaderBase
from crawlo.logging import get_logger
from crawlo.utils.misc import safe_get_config
from crawlo.http.exceptions import DownloadError
from crawlo.http._download_support import check_redirect, redirect_guard_active
from crawlo.constants import (
    ABSOLUTE_TIMEOUT_MULTIPLIER_NORMAL,
    ABSOLUTE_TIMEOUT_MULTIPLIER_EXTENDED,
)

# 代理 / verify / 超时 不同的请求所用 client 的 LRU 缓存上限（DL-04）；<=0 表示不缓存（每次新建）。
# 暂不开放 settings 键；如需调整可在子类 __init__ 中修改 self._client_cache_size
_DEFAULT_CLIENT_CACHE_SIZE = 16


# httpx 的 HTTP/2 依赖 h2 包；未安装时不声明 http2 能力（DL-12 据此报错或改路由）
_HTTPX_CAPABILITIES = (
    frozenset({'http2'}) if importlib.util.find_spec('h2') is not None else frozenset()
)


class _CachedClient:
    """LRU 缓存中的 client 条目：in_use 计数保证被淘汰时不会关闭仍在使用的 client"""

    __slots__ = ('client', 'in_use', 'evicted')

    def __init__(self, client):
        self.client = client
        self.in_use = 0
        self.evicted = False


def _timeout_key(timeout) -> Tuple:
    return (timeout.connect, timeout.read, timeout.write, timeout.pool)


async def _check_redirect_hook(response) -> None:
    """跟随重定向前检查目标是否在 allowed_domains 内（SCN-A-04；OffsiteMiddleware 登记的守卫）

    httpx 在每个响应（含重定向中间响应）上调用 response 钩子，之后才构造下一跳请求；
    守卫只在跟随重定向的请求上登记（``allow_redirects=False`` 时不检查）。
    """
    if not redirect_guard_active() or not response.has_redirect_location:
        return
    check_redirect(str(response.request.url.join(response.headers["Location"])))


_EVENT_HOOKS = {"response": [_check_redirect_hook]}


class HttpXDownloader(HttpDownloaderBase):
    """
    基于 httpx 的高性能异步下载器
    - 使用持久化 AsyncClient（推荐做法）
    - 支持连接池、HTTP/2、透明代理
    - 智能处理 Request 的 json_body 和 form_data
    - 支持代理失败后自动降级为直连
    """

    #: 下载器能力（DL-12）：HTTP/2 需要安装 h2（pip install 'httpx[http2]'）
    capabilities = _HTTPX_CAPABILITIES

    def __init__(self, crawler):
        super().__init__(crawler)
        self._client: Optional[AsyncClient] = None
        self._client_timeout: Optional[Timeout] = None
        self._client_limits: Optional[Limits] = None
        self._client_verify: bool = True
        self._client_http2: bool = False
        self._timeout_total: float = 15.0  # 总超时配置（DOWNLOAD_TIMEOUT，浮点秒数）
        self.max_download_size: int = 0
        self.logger = get_logger(self.__class__.__name__)

        # 并发控制（下载器级流控，与 TaskManager 全局并发互补）
        # TaskManager 控制引擎级并发槽位数，此处 Semaphore 为下载器级补充限流，
        # 防止单个下载器（如 httpx 连接池）被瞬时大量请求冲垮。
        self._concurrency = 12
        self._semaphore: Optional[asyncio.Semaphore] = None
        self._active_requests = 0

        # 非默认配置 client 的 LRU 缓存：key=(proxy, verify, timeout)（DL-04）
        self._client_cache: "OrderedDict[Tuple, _CachedClient]" = OrderedDict()
        self._client_cache_size = _DEFAULT_CLIENT_CACHE_SIZE
        self._client_cache_hits = 0
        self._client_cache_misses = 0

    def open(self) -> None:
        """初始化下载器，创建持久化 AsyncClient"""
        super().open()

        # 读取配置
        # 浮点秒数（SCN-A-01：此前按 int() 读取，0.5 被截断为 0）
        timeout_total = self._read_download_timeout(self.crawler.settings, 15.0)
        pool_limit = safe_get_config(
            self.crawler.settings, "CONNECTION_POOL_LIMIT", 100, int
        )
        pool_per_host = safe_get_config(
            self.crawler.settings, "CONNECTION_POOL_LIMIT_PER_HOST", 20, int
        )
        max_download_size = safe_get_config(
            self.crawler.settings, "DOWNLOAD_MAXSIZE", 10 * 1024 * 1024, int
        )
        verify_ssl = safe_get_config(self.crawler.settings, "VERIFY_SSL", True, bool)

        self.max_download_size = max_download_size
        self._timeout_total = timeout_total  # 保存为实例变量
        self._download_timeout = timeout_total

        # Initialize downloader-level concurrency control (complements TaskManager)
        self._concurrency = safe_get_config(
            self.crawler.settings, "CONCURRENCY", 8, int
        )
        # 由 Limiter 统一限流时不再创建（DL-03）
        self._semaphore = self.make_semaphore(self._concurrency)
        self.logger.debug("Downloader concurrency: CONCURRENCY=%s", self._concurrency)

        # 基于 DOWNLOAD_TIMEOUT 配置动态计算分层超时
        # 采用分层超时策略，平衡性能与兼容性
        # 基于 httpx 源码分析：Timeout(connect, read, write, pool)
        # - connect: TCP 连接建立（三次握手 + TLS 协商）
        # - read: 等待并读取响应数据（主要等待时间）
        # - write: 发送请求数据（通常很快）
        # - pool: 从连接池获取可用连接
        #
        # 分配比例: connect=17%, read=100%, write=17%, pool=固定1s
        # 默认 timeout_total=15: connect=2.6s, read=15s, write=2.6s, pool=1s
        # （SCN-A-11：read 此前为 50%，响应头前挂起时在一半时间就失败，与 aiohttp / curl_cffi 不一致）
        self._client_timeout = Timeout(
            connect=min(
                5.0, timeout_total * 0.17
            ),  # 连接超时：17%（上限5秒，网络异常快速失败）
            read=timeout_total,  # 读取超时：完整超时（主要等待时间）
            write=min(5.0, timeout_total * 0.17),  # 写入超时：17%（上限5秒）
            pool=1.0,  # 连接池超时：固定1秒
        )
        # 基于 httpx 源码分析优化连接池配置：
        # httpx 使用 Limits(max_connections, max_keepalive_connections, keepalive_expiry)
        # - max_connections: 最大并发连接数（对应 CONNECTION_POOL_LIMIT）
        # - max_keepalive_connections: 保活连接数（对应 CONNECTION_POOL_LIMIT_PER_HOST）
        # - keepalive_expiry: 空闲连接保活时间（默认5秒，超时后关闭）
        #
        # 优化策略：
        # 1. keepalive_expiry=5.0：使用 httpx 默认值，平衡性能与资源占用
        # 2. 过短（<3s）：连接复用率低，频繁重建连接
        # 3. 过长（>10s）：占用过多文件描述符，可能遇到服务器关闭连接
        self._client_limits = Limits(
            max_connections=pool_limit,  # 最大连接数
            max_keepalive_connections=pool_per_host,  # 最大保活连接数
            keepalive_expiry=5.0,  # 保活连接过期时间（5秒，httpx 默认值）
        )
        self._client_verify = verify_ssl
        self._client_http2 = 'http2' in self.capabilities  # 安装了 h2 时启用 HTTP/2

        # 创建持久化客户端（不设置代理；代理/verify=False/重试严格超时的请求走 LRU 缓存的 client）
        self._client = AsyncClient(
            timeout=self._client_timeout,
            limits=self._client_limits,
            verify=self._client_verify,
            http2=self._client_http2,
            follow_redirects=True,  # 自动跟随重定向
            event_hooks=_EVENT_HOOKS,  # 逐跳检查重定向目标（SCN-A-04）
        )

        self.logger.debug("HttpXDownloader initialized.")

    async def download(self, request) -> Optional[Response]:
        """
        执行下载请求，支持代理失败自动降级为直连

        流程：
        1. 代理 / verify=False / 重试请求从 LRU 缓存借用对应配置的 client（DL-04）
        2. 发送请求，网络异常时降级为直连
        3. 安全检查、读取响应、返回结果
        """
        # Concurrency control: wait for semaphore
        if self._semaphore:
            await self._semaphore.acquire()
            self._active_requests += 1

        if not self._client:
            self.logger.error("HttpXDownloader client is not available.")
            if self._semaphore:
                self._active_requests -= 1
                self._semaphore.release()
            return None

        # 初始化客户端变量
        effective_client = self._client  # 默认使用主客户端（直连）
        cached_entry: Optional[_CachedClient] = (
            None  # 非默认配置时从 LRU 缓存借出的 client
        )

        try:
            # 构造请求参数
            kwargs = {
                "method": request.method,
                "url": request.url,
                "headers": request.headers,
                "follow_redirects": request.allow_redirects,
            }

            # httpx 0.28+ 废弃 per-request cookies kwarg（DeprecationWarning）。
            # 把 request 级 cookies 合并进 Cookie header，行为等价且无警告。
            if request.cookies:
                cookie_header = "; ".join(
                    f"{k}={v}" for k, v in request.cookies.items()
                )
                existing = request.headers.get("Cookie")
                if existing:
                    cookie_header = f"{existing}; {cookie_header}"
                kwargs["headers"] = {
                    **(request.headers or {}),
                    "Cookie": cookie_header,
                }

            # Per-request auth: HTTP Basic Auth / Bearer token
            if request.auth:
                kwargs["auth"] = request.auth

            # Per-request SSL verification override.
            # httpx 的 verify 是 client 级参数，AsyncClient.request() 不接受它，
            # 因此 verify=False 的请求改用一个 verify=False 的 client。
            request_verify = bool(self._client_verify and request.verify)

            # 处理请求体
            if hasattr(request, "_json_body") and request._json_body is not None:
                kwargs["json"] = request._json_body  # JSON 格式
            elif isinstance(request.body, (dict, list)):
                kwargs["json"] = request.body  # 字典/列表转 JSON
            else:
                kwargs["content"] = request.body  # 原始字节数据

            # 处理代理配置
            httpx_proxy_config = None
            if request.proxy:
                if isinstance(request.proxy, str):
                    # 字符串格式：直接使用
                    httpx_proxy_config = request.proxy
                elif isinstance(request.proxy, dict):
                    # 字典格式：根据协议选择
                    from urllib.parse import urlparse

                    request_scheme = urlparse(request.url).scheme
                    if request_scheme == "https" and request.proxy.get("https"):
                        httpx_proxy_config = request.proxy["https"]
                    elif request.proxy.get("http"):
                        httpx_proxy_config = request.proxy["http"]
                    else:
                        # 兜底：使用任意可用代理
                        httpx_proxy_config = next(iter(request.proxy.values()), None)
                        if httpx_proxy_config:
                            self.logger.warning(
                                f"No specific proxy for scheme '{request_scheme}', using '{redact_url(httpx_proxy_config)}'"
                            )

            # 选择本次请求的 client 配置：(proxy, verify, timeout) 与主 client 不同时
            # 从 LRU 缓存借用（同配置的请求复用连接池，DL-04），否则使用主 client
            client_timeout = None
            if httpx_proxy_config:
                # 代理客户端使用更严格的超时（快速失败）；重试请求更严格（已经失败过一次）
                is_retry = request.meta.get("retry_times", 0) > 0
                if is_retry:
                    client_timeout = Timeout(connect=3.0, read=5.0, write=3.0, pool=0.5)
                else:
                    # connect 5s（代理服务器响应慢）/ read 8s / write 5s / pool 1s
                    client_timeout = Timeout(connect=5.0, read=8.0, write=5.0, pool=1.0)
            elif request.meta.get('retry_times', 0) > 0 and not request.proxy:
                # 直连重试请求，使用严格超时防止长时间阻塞
                # 分配比例: connect=17%, read=33%, write=10%, pool=固定1s
                # 默认 timeout_total=15: connect=2.6s, read=5.0s, write=1.5s, pool=1s → 10.1s
                client_timeout = Timeout(
                    connect=min(5.0, self._timeout_total * 0.17),
                    read=self._timeout_total * 0.33,
                    write=min(3.0, self._timeout_total * 0.10),
                    pool=1.0,
                )
                self.logger.info(
                    f"Retry direct request (retry_times={request.meta.get('retry_times')}) "
                    f"with strict timeout (connect={client_timeout.connect:.1f}s, "
                    f"read={client_timeout.read:.1f}s, write={client_timeout.write:.1f}s): "
                    f"{request.url}"
                )
            elif request_verify != self._client_verify:
                # verify=False：使用主 client 的超时配置
                client_timeout = self._client_timeout

            if client_timeout is not None:
                try:
                    cached_entry = await self._acquire_client(
                        httpx_proxy_config, request_verify, client_timeout
                    )
                except Exception as e:
                    if not httpx_proxy_config:
                        raise
                    # 代理客户端创建失败，快速失败；重试和降级由 RetryMiddleware 处理
                    self.logger.error(
                        f"Failed to create proxy client {redact_url(httpx_proxy_config)} for {request.url}: {e}"
                    )
                    return None
                effective_client = cached_entry.client
                if httpx_proxy_config:
                    self.logger.info(
                        f"Using proxy: {redact_url(httpx_proxy_config)} for {request.url}"
                    )

            # 发送请求（使用绝对超时保护，防止代理连接永久阻塞）
            # 判断是否为代理请求（有代理配置即为代理请求）
            is_proxy_request = bool(httpx_proxy_config)

            # 所有请求都使用绝对超时保护，从 DOWNLOAD_TIMEOUT 配置派生
            # 代理请求使用 EXTENDED 系数，正常/重试请求使用 NORMAL 系数
            # 本次请求的总超时：Request(timeout=) / meta['download_timeout'] 优先（DL-B7）
            timeout_total = self.request_timeout(request, self._timeout_total)
            absolute_timeout = (
                timeout_total * ABSOLUTE_TIMEOUT_MULTIPLIER_EXTENDED
                if is_proxy_request
                else timeout_total * ABSOLUTE_TIMEOUT_MULTIPLIER_NORMAL
            )

            # 基于 httpx 源码分析优化：
            # httpx 的 Timeout 在 httpcore 层应用，但代理连接可能在更底层阻塞
            # asyncio.wait_for 可能无法中断 httpcore 的底层 socket 操作
            # 因此使用 asyncio.create_task + task.cancel() 强制取消
            kwargs["timeout"] = (
                Timeout(timeout_total)
                if self.has_request_timeout(request)
                else effective_client.timeout
            )  # 显式传递超时配置
            # 流式发送：响应体按块读取并累计大小（chunked 响应同样受 DOWNLOAD_MAXSIZE 限制，DL-B22）
            send_kwargs = {
                key: kwargs.pop(key)
                for key in ("follow_redirects", "auth")
                if key in kwargs
            }
            httpx_request = effective_client.build_request(**kwargs)

            request_task = None
            try:
                # 创建请求任务
                request_task = asyncio.create_task(
                    effective_client.send(httpx_request, stream=True, **send_kwargs)
                )

                # 等待任务完成或超时
                done, pending = await asyncio.wait(
                    [request_task], timeout=absolute_timeout
                )

                if done:
                    # 请求成功
                    httpx_response = done.pop().result()
                else:
                    # 绝对超时兜底触发（httpx 自身的超时异常走 done 分支原样抛出）：取消任务
                    request_task.cancel()
                    try:
                        await request_task
                    except asyncio.CancelledError:
                        pass

                    raise self._absolute_timeout_error(
                        request, absolute_timeout, proxy=httpx_proxy_config
                    )
            except DownloadError:
                raise
            except asyncio.CancelledError:
                # 任务被取消（关停/上层超时）：取消内部请求任务并继续向上传播，
                # 不能转成 DownloadError，否则会被 RetryMiddleware 当作网络错误重试
                if request_task is not None and not request_task.done():
                    request_task.cancel()
                # 只在第一次取消时打印日志，避免重复
                if not getattr(self, '_cancel_logged', False):
                    self.logger.warning(f"请求被取消: {request.url}")
                    self._cancel_logged = True
                raise
            except TypeError as e:
                # httpx HTTP/2 连接池弱引用竞态：
                # "cannot create weak reference to 'NoneType' object"
                # 转为 DownloadError 由 RetryMiddleware 统一重试，
                # 不在此处修改 client 状态（避免影响并发中的其他请求）
                if "weak reference" in str(e).lower() or "NoneType" in str(e):
                    self.logger.warning(
                        f"HTTP/2 连接弱引用异常（将自动重试）: {request.url}"
                    )
                    raise DownloadError(
                        f"HTTP/2 connection weakref error for {request.url}",
                        url=request.url,
                    ) from e
                raise
            except Exception as e:
                # 网络异常由基类包装为 DownloadError、交给 RetryMiddleware / errback；此处只记 DEBUG
                self.logger.debug(f"请求异常: {type(e).__name__}: {e}")
                raise

            # 安全检查：防止大响应体导致 OOM
            try:
                self.check_content_length(
                    httpx_response.headers.get("Content-Length"), self.max_download_size
                )
                body = await self.read_limited(
                    httpx_response.aiter_bytes(), self.max_download_size
                )
            finally:
                await httpx_response.aclose()

            # HTTP 级别下载结果（状态码 + 大小）
            self.logger.debug(
                "[HTTP] %s %s (%sB)", request.url, httpx_response.status_code, len(body)
            )

            # 构造并返回 Response
            return self.structure_response(
                request=request, response=httpx_response, body=body
            )

        except HTTPStatusError as e:
            # HTTP 状态码错误（4xx/5xx）：返回 Response 由上层处理
            self.logger.warning(f"HTTP {e.response.status_code} for {request.url}: {e}")
            try:
                error_body = await e.response.aread()
            except Exception:
                error_body = b""
            return self.structure_response(
                request=request, response=e.response, body=error_body
            )
        except Exception as e:
            # 网络异常（超时、连接错误等）：重新抛出，交由 RetryMiddleware 处理
            # 使用 DEBUG 级别，不打印堆栈，因为异常会被重试中间件统一处理
            self.logger.debug(
                "Download error for %s: %s: %s", request.url, type(e).__name__, e
            )
            raise  # 重新抛出异常

        finally:
            # 归还从缓存借出的 client（已被淘汰且无人使用时才真正关闭）
            if cached_entry is not None:
                await self._release_client(cached_entry)

            # 释放并发槽位
            if self._semaphore:
                self._active_requests -= 1
                self._semaphore.release()

    @staticmethod
    def structure_response(request, response: httpx.Response, body: bytes) -> Response:
        """构造框架 Response；保留全部响应头（多个 Set-Cookie 不再以 ', ' 拼接，DL-B14）"""
        return HttpDownloaderBase.build_response(
            request,
            url=str(response.url),
            status=response.status_code,
            headers=dict(response.headers),
            header_items=response.headers.multi_items(),
            body=body,
        )

    async def _acquire_client(self, proxy, verify: bool, timeout) -> _CachedClient:
        """按 (proxy, verify, timeout) 借出 client；不存在时新建并放入 LRU 缓存"""
        key = (proxy, bool(verify), _timeout_key(timeout))
        entry = self._client_cache.get(key)
        to_close = []
        if entry is not None:
            self._client_cache.move_to_end(key)
            self._client_cache_hits += 1
        else:
            self._client_cache_misses += 1
            client_kwargs = {
                "timeout": timeout,
                "limits": self._client_limits,  # 复用主客户端的连接池配置
                "verify": verify,
                "http2": self._client_http2,
                "follow_redirects": True,
                "event_hooks": _EVENT_HOOKS,
            }
            if proxy:
                client_kwargs["proxy"] = proxy
            entry = _CachedClient(AsyncClient(**client_kwargs))
            if self._client_cache_size > 0:
                self._client_cache[key] = entry
                while len(self._client_cache) > self._client_cache_size:
                    _, old = self._client_cache.popitem(last=False)
                    old.evicted = True
                    if old.in_use == 0:
                        to_close.append(old.client)
            else:
                # 缓存关闭：用完即关（等价于旧的临时 client 行为）
                entry.evicted = True
        # 先占用再 await，避免并发淘汰把刚借出的 client 关掉
        entry.in_use += 1
        for client in to_close:
            await self._close_client(client)
        return entry

    async def _release_client(self, entry: _CachedClient) -> None:
        entry.in_use -= 1
        if entry.evicted and entry.in_use <= 0:
            await self._close_client(entry.client)

    async def _close_client(self, client) -> None:
        try:
            await client.aclose()
        except Exception as e:
            self.logger.warning(f"Error closing cached client: {e}")

    def _client_cache_stats(self) -> dict:
        return {
            "size": len(self._client_cache),
            "max_size": self._client_cache_size,
            "hits": self._client_cache_hits,
            "misses": self._client_cache_misses,
        }

    async def close(self) -> None:
        """关闭下载器，释放主客户端与缓存的所有 client"""
        cached = list(self._client_cache.values())
        self._client_cache.clear()
        for entry in cached:
            entry.evicted = True
            await self._close_client(entry.client)

        if self._client:
            self.logger.debug("Closing HttpXDownloader client...")
            try:
                await self._client.aclose()
            except Exception as e:
                self.logger.warning(f"Error during client close: {e}")
            finally:
                self._client = None

        self.logger.debug("HttpXDownloader closed.")

    # idle()：沿用基类（按整个 fetch() 含中间件阶段统计在途请求，DL-11 / [04 X6]）
