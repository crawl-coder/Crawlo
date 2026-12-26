#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""
网络层异常定义
=============
请求/响应/下载相关异常。
"""

from typing import Optional

from crawlo.errors import CrawloException


# ============= 请求/响应异常 =============
class RequestException(CrawloException):
    """请求异常基类"""


class RequestMethodError(RequestException):
    """请求方法错误。当使用不支持的HTTP方法时抛出"""


class IgnoreRequestError(RequestException):
    """
    请求被忽略异常

    用于流程控制，表示请求应该被跳过处理。

    Attributes:
        msg: 忽略原因
        status: 因响应状态码被过滤时的状态码（结构化统计用，STAT-04），否则为 None
    """

    def __init__(self, msg: str = "", status: Optional[int] = None) -> None:
        self.msg = msg
        self.status = status
        super().__init__(msg)

    def __str__(self) -> str:
        return f"IgnoreRequest: {self.msg}"


class HttpError(IgnoreRequestError):
    """响应状态码不在处理范围内（MW-03）

    由 ``ResponseFilterMiddleware`` 抛出：状态码不是 2xx，且不在 ``ALLOWED_RESPONSE_CODES``、
    ``Spider.handle_httpstatus_list``、``meta['handle_httpstatus_list']`` 中，也没有设置
    ``meta['handle_httpstatus_all']``。是 ``IgnoreRequestError`` 的子类（旧的捕获写法照常生效）。

    ``LEGACY_RESPONSE_PASSTHROUGH=True``（1.8 默认）时响应仍交给 callback（每个状态码告警一次）；
    False（2.0 默认）时交给 errback（``failure.value`` 即本异常，``.response`` 为原响应）。
    """

    def __init__(self, response, msg: str = "") -> None:
        self.response = response
        status = getattr(response, "status", None)
        super().__init__(msg or f"response filtered: HTTP {status}", status=status)


class DecodeError(RequestException):
    """响应解码错误。当无法解码响应内容时抛出"""


class DownloadError(RequestException):
    """下载错误。当请求下载失败时抛出"""

    def __init__(
        self,
        message: str = "",
        url: Optional[str] = None,
        status_code: Optional[int] = None,
    ) -> None:
        super().__init__(message)
        self.url = url
        self.status_code = status_code


class RetryError(RequestException):
    """重试错误。当重试次数用尽时抛出"""

    def __init__(
        self, message: str = "", retry_times: int = 0, max_retries: int = 0
    ) -> None:
        super().__init__(message)
        self.retry_times = retry_times
        self.max_retries = max_retries


# ============= 导出 =============
__all__ = [
    'RequestException',
    'RequestMethodError',
    'IgnoreRequestError',
    'HttpError',
    'DecodeError',
    'DownloadError',
    'RetryError',
]
