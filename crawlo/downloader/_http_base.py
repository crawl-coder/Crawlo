#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
HttpDownloaderBase — 协议下载器（aiohttp / httpx / curl_cffi）的共用能力（DL-03）
================================================================================

三个协议下载器此前各自实现超时、体积上限、响应头与异常处理，行为不一致（TEST-05 记录的
DL-B7 / B14 / B22 / B23）。这里集中实现，三者在各自的请求流程中调用：

- **按请求超时**：``request.timeout``（即 ``Request(timeout=)`` / ``meta['download_timeout']``）
  优先于 ``DOWNLOAD_TIMEOUT``（修 DL-B7）；``DOWNLOAD_TIMEOUT`` 按浮点数读取（SCN-A-01，此前按
  ``int()`` 截断，0.5 变 0）；
- **绝对超时**：协议库自身的超时之外再加一层"绝对超时"兜底（``DOWNLOAD_TIMEOUT`` × 系数）。
  只有兜底真正触发时才报"绝对超时"，并按是否经代理给出不同文案；协议库自身的超时按原异常类型
  报告（SCN-A-11）；两种情况的 ``DownloadError`` 都保留 ``__cause__`` / ``.original``；
- **体积上限**：先看 ``Content-Length``，再在分块读取过程中累计（chunked 响应同样受
  ``DOWNLOAD_MAXSIZE`` 限制，修 DL-B22），超限抛 ``OverflowError``；
- **多值响应头**：保留全部 ``(name, value)``，``Response.get_header_list()`` /
  ``get_cookies()`` 可读到每一个 ``Set-Cookie``（修 DL-B14）；
- **异常统一包装**：网络库抛出的异常（aiohttp / httpx / httpcore / anyio / curl_cffi、
  ``OSError``、超时）包装为 ``DownloadError``（原异常在 ``__cause__`` / ``.original``），
  RetryMiddleware 不必认识各个库的异常类型（修 DL-B23）；取消、体积超限与框架自身异常原样抛出；
- **并发**：由新运行时的 Limiter 统一限流时（组合根设置 ``concurrency_managed``），
  不再创建下载器自己的 ``Semaphore(CONCURRENCY)``。
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
from typing import Any, AsyncIterator, Iterable, List, Optional, Tuple

from crawlo.downloader import DownloaderBase
from crawlo.http.exceptions import DownloadError
from crawlo.http.response import Response
from crawlo.utils.misc import safe_get_config
from crawlo.utils.redact import redact_url

# 视为"网络异常"、需要包装为 DownloadError 的异常所在的库
_NETWORK_MODULES = (
    "aiohttp",
    "httpx",
    "httpcore",
    "anyio",
    "curl_cffi",
    "h11",
    "h2",
    "ssl",
)


def _is_network_error(exc: BaseException) -> bool:
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError, ConnectionError)):
        return True
    for cls in type(exc).__mro__:
        module = getattr(cls, "__module__", "") or ""
        if module.split(".", 1)[0] in _NETWORK_MODULES:
            return True
    # 其余 OSError（DNS 失败等）也是网络问题；框架自身抛出的 OverflowError 等不在此列
    return isinstance(exc, OSError)


def _is_timeout_error(exc: BaseException) -> bool:
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return True
    return any("Timeout" in cls.__name__ for cls in type(exc).__mro__[:-1])


def wrap_download_error(
    exc: BaseException, request, timeout: Optional[float] = None
) -> BaseException:
    """网络库异常 → ``DownloadError``；其他异常原样返回

    超时类异常在文案中附上本次请求的超时秒数（``timeout``），异常类型名（ConnectTimeout /
    ReadTimeout / SocketTimeoutError 等）保留在文案开头，便于区分是哪一阶段超时（SCN-A-11）。
    """
    if isinstance(exc, (DownloadError, asyncio.CancelledError, OverflowError)):
        return exc
    if not _is_network_error(exc):
        return exc
    url = getattr(request, "url", None)
    detail = str(exc)
    if _is_timeout_error(exc):
        detail = detail or "timed out"
        if timeout:
            detail = f"{detail} (download timeout {timeout:g}s)"
    error = DownloadError(f"{type(exc).__name__}: {detail}", url=url)
    error.original = exc  # type: ignore[attr-defined]
    error.__cause__ = exc
    return error


class AbsoluteTimeoutError(asyncio.TimeoutError):
    """绝对超时兜底触发（区别于协议库自身抛出的超时异常）"""


async def run_with_absolute_timeout(coro, seconds: float):
    """绝对超时保护：超时即取消下载（防止连接泄漏）并抛 :class:`AbsoluteTimeoutError`。

    协议库自身抛出的超时异常（aiohttp 的 ServerTimeoutError、curl_cffi 的 Timeout 等，多为
    ``TimeoutError`` 的子类）原样抛出，不再被误报为"绝对超时"（SCN-A-11）。

    Python 3.11+ 用 asyncio.timeout 在当前任务内限时，不再为每个请求额外创建任务
    （每请求任务数优化，a1 退出标准）；3.10 回退到 asyncio.wait（超时时取消并等待内部任务）。
    """
    timeout_cm = getattr(asyncio, "timeout", None)
    if timeout_cm is not None:
        cm = timeout_cm(seconds)
        try:
            async with cm:
                return await coro
        except TimeoutError as exc:
            if cm.expired():
                raise AbsoluteTimeoutError(
                    f"absolute timeout {seconds:g}s exceeded"
                ) from exc
            raise
    task = asyncio.ensure_future(coro)
    try:
        done, _ = await asyncio.wait({task}, timeout=seconds)
    except asyncio.CancelledError:
        task.cancel()
        raise
    if done:
        return task.result()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    raise AbsoluteTimeoutError(f"absolute timeout {seconds:g}s exceeded")


def _wrap_download(download):
    @functools.wraps(download)
    async def wrapper(self, request, *args, **kwargs):
        try:
            return await download(self, request, *args, **kwargs)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            wrapped = wrap_download_error(
                exc, request, timeout=self._effective_timeout(request)
            )
            if wrapped is exc:
                raise
            raise wrapped from exc

    wrapper.__crawlo_wrapped_download__ = True  # type: ignore[attr-defined]
    return wrapper


class HttpDownloaderBase(DownloaderBase):
    """协议下载器基类：子类实现 ``download()``，并在流程中使用下列共用方法"""

    #: 由新运行时的组合根设置：并发已由 Limiter 统一控制，下载器不再创建信号量
    concurrency_managed: bool = False

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        download = cls.__dict__.get("download")
        if (
            download is not None
            and inspect.iscoroutinefunction(download)
            and not getattr(download, "__crawlo_wrapped_download__", False)
        ):
            cls.download = _wrap_download(download)  # type: ignore[method-assign]

    # ---- 超时 ----

    @staticmethod
    def _read_download_timeout(settings, default: float = 15.0) -> float:
        """读取 ``DOWNLOAD_TIMEOUT``（浮点秒数；SCN-A-01：此前按 int() 截断）；非正数或无法解析时用默认值"""
        try:
            value = float(safe_get_config(settings, "DOWNLOAD_TIMEOUT", default))
        except (TypeError, ValueError):
            return float(default)
        return value if value > 0 else float(default)

    #: 本下载器的 DOWNLOAD_TIMEOUT（open() 时设置），用于异常文案
    _download_timeout: Optional[float] = None

    def _effective_timeout(self, request) -> Optional[float]:
        """本次请求实际使用的超时秒数（用于报错文案）；未知时返回 None"""
        if self._download_timeout is None and not self.has_request_timeout(request):
            return None
        return self.request_timeout(request, self._download_timeout or 0)

    def _absolute_timeout_error(
        self, request, seconds: float, *, proxy=None, cause=None
    ) -> DownloadError:
        """绝对超时兜底触发时的 ``DownloadError``：按是否经代理给出文案，保留 ``__cause__`` / ``.original``"""
        url = getattr(request, "url", None)
        if proxy:
            if isinstance(proxy, dict):
                proxy = (
                    proxy.get("https")
                    or proxy.get("http")
                    or next(iter(proxy.values()), "")
                )
            shown = redact_url(str(proxy))
            message = (
                f"Absolute timeout ({seconds:g}s) exceeded for {url} via proxy {shown}; "
                "the proxy connection may be stuck"
            )
            log = f"请求超过绝对超时（{seconds:g}s）仍未结束，已取消（经代理 {shown}，代理连接可能卡死）: {url}"
        else:
            message = f"Absolute timeout ({seconds:g}s) exceeded for {url} (direct connection)"
            log = f"请求超过绝对超时（{seconds:g}s）仍未结束，已取消（直连）: {url}"
        logger = getattr(self, "logger", None)
        if logger is not None:
            logger.warning(log)
        error = DownloadError(message, url=url)
        original = cause if cause is not None else asyncio.TimeoutError(message)
        error.original = original  # type: ignore[attr-defined]
        error.__cause__ = original
        return error

    def request_timeout(self, request, default: float) -> float:
        """本次请求的总超时：``Request(timeout=)`` / ``meta['download_timeout']`` 优先"""
        value = getattr(request, "timeout", None)
        try:
            value = float(value) if value is not None else None
        except (TypeError, ValueError):
            value = None
        return value if value and value > 0 else float(default)

    @staticmethod
    def has_request_timeout(request) -> bool:
        value = getattr(request, "timeout", None)
        try:
            return value is not None and float(value) > 0
        except (TypeError, ValueError):
            return False

    # ---- 并发 ----

    def make_semaphore(self, concurrency: int) -> Optional[asyncio.Semaphore]:
        """协议下载器自己的并发信号量；由 Limiter 统一限流时返回 None"""
        if self.concurrency_managed:
            return None
        return asyncio.Semaphore(concurrency)

    # ---- 体积上限 ----

    def check_content_length(self, value: Any, limit: int) -> None:
        if not value or not limit:
            return
        try:
            length = int(value)
        except (TypeError, ValueError):
            return
        if length > limit:
            raise OverflowError(f"Response too large: {length} > {limit}")

    @staticmethod
    async def read_limited(chunks: AsyncIterator[bytes], limit: int) -> bytes:
        """分块读取并累计大小；超过 ``limit``（>0）时抛 OverflowError（chunked 响应同样受限）"""
        parts: List[bytes] = []
        size = 0
        async for chunk in chunks:
            if not chunk:
                continue
            size += len(chunk)
            if limit and size > limit:
                raise OverflowError(f"Response too large: >{limit} bytes (chunked)")
            parts.append(chunk)
        return b"".join(parts)

    # ---- 响应 ----

    @staticmethod
    def build_response(
        request,
        *,
        url: str,
        status: int,
        headers: dict,
        header_items: Iterable[Tuple[str, str]],
        body: bytes,
    ) -> Response:
        """构造 Response，并保留全部响应头（含多个同名头）"""
        response = Response(
            url=url, headers=headers, status=status, body=body, request=request
        )
        response.set_header_items(header_items)
        return response


__all__ = ["HttpDownloaderBase", "wrap_download_error"]
