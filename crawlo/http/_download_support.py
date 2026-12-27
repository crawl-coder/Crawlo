#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
下载器与下载相关中间件之间共用的内部工具（STAB-11，非公开 API）
=================================================================

协议下载器（``crawlo.downloader``）与中间件（``crawlo.middleware``）处于同一层、不能互相导入，
二者共同需要的判定放在这里：

- :func:`is_deterministic_error`：确定性下载错误（证书校验失败、重定向环 / 超过最大跳数、
  URL 无主机或协议不支持），重试也必然失败，RetryMiddleware 不再重试（SCN-A-09）；
- 重定向守卫（SCN-A-04）：重定向由各协议库在下载器内部跟随，OffsiteMiddleware 只能检查原始请求。
  OffsiteMiddleware 在 ``process_request`` 中通过 :func:`set_redirect_guard` 登记本次下载的判定函数，
  下载器在跟随每一跳之前调用 :func:`check_redirect`，跳到 ``allowed_domains`` 之外时抛
  ``IgnoreRequestError``（与直接请求外域相同，进 errback），目标站不会被请求。

  判定函数存放在 ``ContextVar`` 中：中间件的 ``process_request`` 与下载器的 ``download()`` 在同一个
  任务里依次执行（下载器内部新建的任务会继承上下文），每个请求在 ``process_request`` 时重新登记，
  不会串到其他请求。
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Callable, Iterator, List, Optional

from crawlo.http.exceptions import IgnoreRequestError

#: OffsiteMiddleware 用于识别"由自己拦截"的异常文案（与直接请求外域时一致）
OFFSITE_REASON = "Offsite request filtered"

# ---------------------------------------------------------------------------
# 确定性错误（SCN-A-09）
# ---------------------------------------------------------------------------

# 按类名判定（各库版本间类名稳定，模块路径常有变化）；在异常链（__cause__ / __context__ /
# DownloadError.original）上任一环匹配即视为确定性错误
_DETERMINISTIC_NAMES = frozenset(
    {
        # 证书校验失败（ssl / aiohttp / curl_cffi；httpx 的 ConnectError 链上有 ssl.SSLCertVerificationError）
        "SSLCertVerificationError",
        "ClientConnectorCertificateError",
        "CertificateVerifyError",
        # 重定向环 / 超过最大跳数（aiohttp / httpx / curl_cffi 同名）
        "TooManyRedirects",
        # URL 无主机 / 协议不支持
        "InvalidURL",
        "InvalidUrlClientError",
        "InvalidUrlRedirectClientError",
        "NonHttpUrlClientError",
        "NonHttpUrlRedirectClientError",
        "UnsupportedProtocol",
    }
)

# libcurl 错误码：3 URL 格式错误、47 重定向过多、51 / 60 证书校验失败（1 UNSUPPORTED_PROTOCOL 不算：
# 服务端返回非 HTTP 字节时 libcurl 也报 1 "Received HTTP/0.9"，属于服务端临时故障）
_DETERMINISTIC_CURL_CODES = frozenset({3, 47, 51, 60})


def _exception_chain(exc: BaseException) -> Iterator[BaseException]:
    seen = set()
    stack: List[Optional[BaseException]] = [exc]
    while stack:
        current = stack.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        stack.append(getattr(current, "original", None))
        stack.append(current.__cause__)
        stack.append(current.__context__)


def _curl_code(exc: BaseException) -> Optional[int]:
    module = type(exc).__module__ or ""
    if not module.startswith("curl_cffi"):
        return None
    code = getattr(exc, "code", None)
    try:
        return int(code) if code is not None else None
    except (TypeError, ValueError):
        return None


def is_deterministic_error(exc: BaseException) -> bool:
    """下载异常是否为确定性错误（重试也必然失败）：证书校验失败、重定向环 / 超过最大跳数、
    URL 无主机或协议不支持。超时、连接被拒 / 重置、DNS 失败等仍视为可重试。"""
    for item in _exception_chain(exc):
        if type(item).__name__ in _DETERMINISTIC_NAMES:
            return True
        if _curl_code(item) in _DETERMINISTIC_CURL_CODES:
            return True
    return False


# ---------------------------------------------------------------------------
# 重定向守卫（SCN-A-04）
# ---------------------------------------------------------------------------

RedirectGuard = Callable[[str], bool]

_redirect_guard: ContextVar[Optional[RedirectGuard]] = ContextVar(
    "crawlo_redirect_guard", default=None
)


def set_redirect_guard(guard: Optional[RedirectGuard]) -> None:
    """登记本次下载的重定向判定函数（返回 False 表示目标地址不允许）；None 表示不检查"""
    _redirect_guard.set(guard)


def redirect_guard_active() -> bool:
    """本次下载是否需要逐跳检查重定向目标"""
    return _redirect_guard.get() is not None


def check_redirect(url: str) -> None:
    """跟随重定向前检查目标地址；不允许时抛 ``IgnoreRequestError``（进 errback，目标站不会被请求）"""
    guard = _redirect_guard.get()
    if guard is not None and not guard(str(url)):
        raise IgnoreRequestError(OFFSITE_REASON)


__all__: list = []
