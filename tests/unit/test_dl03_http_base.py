"""
DL-03：HttpDownloaderBase 共用能力——异常包装、按请求超时、分块体积上限、多值响应头、
由 Limiter 管理并发时不建信号量
"""

import asyncio
from unittest.mock import MagicMock

import pytest

from crawlo import Request
from crawlo.downloader._http_base import HttpDownloaderBase, wrap_download_error
from crawlo.http.exceptions import DownloadError
from crawlo.http.response import Response
from crawlo.settings.setting_manager import SettingManager


def _req(**kw):
    return Request("http://a.com/x", **kw)


def test_network_errors_wrapped_with_original():
    aiohttp = pytest.importorskip("aiohttp")
    original = aiohttp.ClientConnectionError("refused")
    wrapped = wrap_download_error(original, _req())
    assert isinstance(wrapped, DownloadError)
    assert wrapped.original is original and wrapped.__cause__ is original
    assert wrapped.url == "http://a.com/x"
    timeout = wrap_download_error(asyncio.TimeoutError(), _req())
    assert isinstance(timeout, DownloadError)


@pytest.mark.parametrize(
    "exc", [ValueError("bad proxy"), OverflowError("too big"), DownloadError("x")]
)
def test_framework_errors_not_wrapped(exc):
    assert wrap_download_error(exc, _req()) is exc


class _Dummy(HttpDownloaderBase):
    def __init__(self, crawler, exc=None):
        super().__init__(crawler)
        self.exc = exc

    async def download(self, request):
        raise self.exc


def _crawler():
    crawler = MagicMock()
    crawler.settings = SettingManager()
    return crawler


def test_download_is_wrapped_automatically():
    dl = _Dummy(_crawler(), ConnectionResetError("reset"))
    with pytest.raises(DownloadError) as info:
        asyncio.run(dl.download(_req()))
    assert isinstance(info.value.__cause__, ConnectionResetError)
    dl = _Dummy(_crawler(), KeyError("bug"))
    with pytest.raises(KeyError):  # 程序错误不包装
        asyncio.run(dl.download(_req()))


def test_request_timeout_resolution():
    dl = _Dummy(_crawler())
    assert dl.request_timeout(_req(), 30) == 30
    assert dl.request_timeout(_req(timeout=0.5), 30) == 0.5
    assert dl.request_timeout(_req(meta={"download_timeout": 2}), 30) == 2
    assert dl.has_request_timeout(_req(timeout=1)) and not dl.has_request_timeout(
        _req()
    )


def test_read_limited_rejects_oversized_chunked_body():
    async def chunks():
        for _ in range(10):
            yield b"x" * 100

    assert len(asyncio.run(HttpDownloaderBase.read_limited(chunks(), 0))) == 1000
    with pytest.raises(OverflowError):
        asyncio.run(HttpDownloaderBase.read_limited(chunks(), 500))


def test_semaphore_skipped_when_concurrency_managed():
    dl = _Dummy(_crawler())
    assert dl.make_semaphore(4) is not None
    dl.concurrency_managed = True
    assert dl.make_semaphore(4) is None


def test_multi_value_headers_and_cookies():
    response = HttpDownloaderBase.build_response(
        _req(),
        url="http://a.com/x",
        status=200,
        headers={"Set-Cookie": "a=1; Expires=Wed, 21 Oct 2026 07:28:00 GMT"},
        header_items=[
            ("Set-Cookie", "a=1; Expires=Wed, 21 Oct 2026 07:28:00 GMT"),
            ("set-cookie", "b=2"),
            ("Content-Type", "text/html"),
        ],
        body=b"",
    )
    assert response.get_header_list("SET-COOKIE")[1] == "b=2"
    assert response.get_cookies() == {"a": "1", "b": "2"}
    # 下载器未提供完整响应头时回退到 headers 字典（旧行为）
    legacy = Response("http://a.com/x", headers={"Set-Cookie": "c=3"})
    assert legacy.get_header_list("set-cookie") == ["c=3"]
    assert legacy.get_cookies() == {"c": "3"}
