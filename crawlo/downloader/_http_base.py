#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
HttpDownloaderBase — 协议下载器（aiohttp / httpx / curl_cffi）的共用能力（DL-03）
================================================================================

三个协议下载器此前各自实现超时、体积上限、响应头与异常处理，行为不一致（TEST-05 记录的
DL-B7 / B14 / B22 / B23）。这里集中实现，三者在各自的请求流程中调用：

- **按请求超时**：``request.timeout``（即 ``Request(timeout=)`` / ``meta['download_timeout']``）
  优先于 ``DOWNLOAD_TIMEOUT``（修 DL-B7）；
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
import functools
import inspect
from typing import Any, AsyncIterator, Iterable, List, Optional, Tuple

from crawlo.downloader import DownloaderBase
from crawlo.http.exceptions import DownloadError
from crawlo.http.response import Response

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


def wrap_download_error(exc: BaseException, request) -> BaseException:
    """网络库异常 → ``DownloadError``；其他异常原样返回"""
    if isinstance(exc, (DownloadError, asyncio.CancelledError, OverflowError)):
        return exc
    if not _is_network_error(exc):
        return exc
    url = getattr(request, "url", None)
    error = DownloadError(f"{type(exc).__name__}: {exc}", url=url)
    error.original = exc  # type: ignore[attr-defined]
    error.__cause__ = exc
    return error


def _wrap_download(download):
    @functools.wraps(download)
    async def wrapper(self, request, *args, **kwargs):
        try:
            return await download(self, request, *args, **kwargs)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            wrapped = wrap_download_error(exc, request)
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
