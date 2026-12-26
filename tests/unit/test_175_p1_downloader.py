# -*- coding: utf-8 -*-
"""1.7.5 P1 regression tests — downloader group (DL-B2/B3/B4/B5/B9/B21)."""

import asyncio
import logging
from types import SimpleNamespace

import httpx
import pytest

from crawlo import Request
import crawlo.downloader as downloader_pkg
from crawlo.downloader import DownloaderBase
from crawlo.settings.setting_manager import SettingManager


class _FakeManager:
    def __init__(self):
        self.opened = 0
        self.closed = 0

    async def open(self):
        self.opened += 1

    async def close(self):
        self.closed += 1


@pytest.fixture
def fake_mw(monkeypatch):
    """Avoid building real middlewares: every downloader gets its own fake manager."""
    created = []

    def _create(crawler):
        m = _FakeManager()
        created.append(m)
        return m

    monkeypatch.setattr(
        downloader_pkg.MiddlewareManager, "create_instance", staticmethod(_create)
    )
    return created


def _crawler(**settings):
    s = SettingManager()
    for k, v in settings.items():
        s.set(k, v)
    return SimpleNamespace(settings=s, spider=None)


# ---------------------------------------------------------------- httpx (DL-B2 / DL-B3)


def _patch_httpx_transport(monkeypatch, handler):
    import crawlo.downloader.httpx_downloader as mod

    created = []
    real_client = httpx.AsyncClient

    def _factory(**kwargs):
        created.append(kwargs)
        kwargs.pop("http2", None)
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(mod, "AsyncClient", _factory)
    return created


async def test_httpx_verify_false_does_not_raise_type_error(monkeypatch, fake_mw):
    """DL-B2: Request(verify=False) used to pass verify= to AsyncClient.request() -> TypeError."""
    from crawlo.downloader.httpx_downloader import HttpXDownloader

    created = _patch_httpx_transport(
        monkeypatch, lambda req: httpx.Response(200, content=b"ok")
    )
    dl = HttpXDownloader(_crawler())
    dl.open()
    try:
        resp = await dl.download(
            Request(url="https://self-signed.example.com/", verify=False)
        )
        assert resp.status == 200
        assert resp.body == b"ok"
        # the request went through a client built with verify=False
        assert created[-1]["verify"] is False
        assert created[0]["verify"] is True  # main client unchanged
    finally:
        await dl._client.aclose()


async def test_httpx_cancel_propagates_cancelled_error(monkeypatch, fake_mw):
    """DL-B3: cancelling a download must raise CancelledError, not DownloadError."""
    from crawlo.downloader.httpx_downloader import HttpXDownloader

    started = asyncio.Event()

    async def _hang(req):
        started.set()
        await asyncio.Event().wait()

    _patch_httpx_transport(monkeypatch, _hang)
    dl = HttpXDownloader(_crawler())
    dl.open()
    try:
        task = asyncio.create_task(
            dl.download(Request(url="https://slow.example.com/"))
        )
        await asyncio.wait_for(started.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # semaphore slot released
        assert dl._active_requests == 0
    finally:
        await dl._client.aclose()


# ---------------------------------------------------------------- curl_cffi (DL-B4)


def test_cffi_kwargs_include_auth_and_verify():
    from crawlo.downloader.cffi_downloader import CurlCffiDownloader

    dl = CurlCffiDownloader.__new__(CurlCffiDownloader)
    dl.logger = logging.getLogger("test")

    kwargs = dl._build_request_kwargs(
        Request(url="https://api.example.com/", auth=("user", "secret"), verify=False)
    )
    assert kwargs["auth"] == ("user", "secret")
    assert kwargs["verify"] is False

    plain = dl._build_request_kwargs(Request(url="https://api.example.com/"))
    assert "auth" not in plain
    assert "verify" not in plain  # session-level VERIFY_SSL applies


# ---------------------------------------------------------------- hybrid (DL-B5)


def test_hybrid_resolves_aliases_and_registered_names():
    from crawlo.downloader import (
        CurlCffiDownloader,
        register_downloader,
        unregister_downloader,
    )
    from crawlo.downloader.hybrid_downloader import HybridDownloader

    hy = HybridDownloader.__new__(HybridDownloader)
    hy.logger = logging.getLogger("test")

    assert hy._get_downloader_class("cffi") is CurlCffiDownloader

    class MyDownloader(DownloaderBase):
        async def download(self, request):
            return None

    register_downloader("my_custom_dl", MyDownloader)
    try:
        assert hy._get_downloader_class("my_custom_dl") is MyDownloader
    finally:
        unregister_downloader("my_custom_dl")

    assert hy._get_downloader_class("no_such_downloader") is None


# ---------------------------------------------------------------- browser charset (DL-B9)


def test_utf8_content_type_helper():
    from crawlo.downloader import _utf8_content_type_headers

    out = _utf8_content_type_headers(
        {"content-type": "text/html; charset=gbk", "x-a": "1"}
    )
    assert out == {"content-type": "text/html; charset=utf-8", "x-a": "1"}
    assert _utf8_content_type_headers({}) == {
        "Content-Type": "text/html; charset=utf-8"
    }


def test_camoufox_gbk_page_not_garbled():
    from crawlo.downloader.camoufox_downloader import CamoufoxDownloader

    html = "<html><head><meta charset='gbk'></head><body>中文内容</body></html>"

    class _Resp:
        status = 200
        headers = {"content-type": "text/html; charset=gbk"}

    class _Page:
        url = "https://gbk.example.com/"

        def goto(self, url, wait_until=None):
            return _Resp()

        def content(self):
            return html

    dl = CamoufoxDownloader.__new__(CamoufoxDownloader)
    dl._page = _Page()
    dl.logger = logging.getLogger("test")

    resp = dl._sync_download(Request(url="https://gbk.example.com/"))
    assert "中文内容" in resp.text


# ---------------------------------------------------------------- middleware lifecycle (DL-B21)


class _DummyDownloader(DownloaderBase):
    async def download(self, request):
        return None


async def test_downloader_open_exposes_middleware_manager(fake_mw):
    crawler = _crawler()
    first = _DummyDownloader(crawler)
    first.open()
    assert crawler.middleware_manager is first.middleware

    # a second downloader (e.g. a Hybrid sub-downloader) does not overwrite it
    second = _DummyDownloader(crawler)
    second.open()
    assert crawler.middleware_manager is first.middleware

    # Processor runs the open/close hooks through crawler.middleware_manager
    from crawlo.core.processor import Processor

    proc = Processor.__new__(Processor)
    proc.crawler = crawler
    proc.logger = logging.getLogger("test")
    await proc.close()
    assert first.middleware.closed == 1
