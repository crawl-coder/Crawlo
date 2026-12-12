"""
DL-12：HTTP/2 入口。
- 下载器声明 ``capabilities``；``DOWNLOAD_HTTP2=True`` / ``meta['http2']=True`` 时 HybridDownloader
  把协议请求路由到支持 HTTP/2 的下载器（默认协议下载器 aiohttp 只支持 HTTP/1.1）；
- 没有可用实现时启动报错；非 Hybrid 的下载器不支持 HTTP/2 时启动报错；
- 本地 h2 服务（TLS + ALPN，后台线程）验证请求确实经 HTTP/2 完成。
"""

import asyncio
import importlib.util
import threading
from types import SimpleNamespace

import pytest

from crawlo import Request
from crawlo.settings.setting_manager import SettingManager
from tests.downloader.test_protocol_downloaders import _self_signed_ssl_context

_H2 = importlib.util.find_spec("h2") is not None
_HTTPX = importlib.util.find_spec("httpx") is not None


def _crawler(**settings):
    s = SettingManager()
    s.set("VERIFY_SSL", False)
    for k, v in settings.items():
        s.set(k, v)
    return SimpleNamespace(settings=s, spider=None, stats=None, middleware_manager=None)


def _hybrid(**settings):
    from crawlo.downloader.hybrid_downloader import HybridDownloader

    downloader = HybridDownloader(_crawler(**settings))
    downloader.middleware = object()  # 只测下载器本身，不创建中间件管理器
    return downloader


# ---------------------------------------------------------------- 能力声明


def test_capabilities_declared():
    from crawlo.downloader.aiohttp_downloader import AioHttpDownloader
    from crawlo.downloader.cffi_downloader import CurlCffiDownloader

    assert "http2" not in AioHttpDownloader.capabilities
    assert "http2" in CurlCffiDownloader.capabilities
    if _HTTPX and _H2:
        from crawlo.downloader.httpx_downloader import HttpXDownloader

        assert "http2" in HttpXDownloader.capabilities


def test_routing_by_setting_and_meta():
    hybrid = _hybrid()
    assert not hybrid.http2_all
    assert not hybrid._wants_http2(Request("https://a.com/"))
    assert hybrid._wants_http2(Request("https://a.com/", meta={"http2": True}))
    expected = "httpx" if (_HTTPX and _H2) else "curl_cffi"
    assert hybrid._resolve_http2_type() == expected

    hybrid = _hybrid(DOWNLOAD_HTTP2=True)
    assert hybrid._wants_http2(Request("https://a.com/"))
    assert not hybrid._wants_http2(Request("https://a.com/", meta={"http2": False}))


def test_no_http2_implementation_fails_at_startup():
    hybrid = _hybrid(DOWNLOAD_HTTP2=True, HYBRID_HTTP2_DOWNLOADERS=["aiohttp"])
    with pytest.raises(RuntimeError, match="没有可用的 HTTP/2 下载器"):
        hybrid.open()


def test_non_hybrid_without_http2_fails_at_startup():
    from crawlo.downloader.aiohttp_downloader import AioHttpDownloader

    crawler = _crawler(
        DOWNLOAD_HTTP2=True, DOWNLOADER="crawlo.downloader.AioHttpDownloader"
    )
    downloader = AioHttpDownloader(crawler)
    with pytest.raises(RuntimeError, match="不支持 HTTP/2"):
        downloader.open()


# ---------------------------------------------------------------- 本地 h2 服务


class _H2Server:
    """最小 HTTP/2 服务：ALPN 协商 h2 时以 HTTP/2 返回 ``h2``；否则以 HTTP/1.1 返回 ``http/1.1``"""

    def __init__(self, ssl_ctx):
        self.ssl_ctx = ssl_ctx
        self.loop = asyncio.new_event_loop()
        self.port = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        asyncio.set_event_loop(self.loop)
        server = self.loop.run_until_complete(
            asyncio.start_server(self._handle, "127.0.0.1", 0, ssl=self.ssl_ctx)
        )
        self.port = server.sockets[0].getsockname()[1]
        self._ready.set()
        self.loop.run_forever()

    def start(self):
        self._thread.start()
        self._ready.wait(5)
        return self

    def stop(self):
        self.loop.call_soon_threadsafe(self.loop.stop)

    async def _handle(self, reader, writer):
        ssl_obj = writer.get_extra_info("ssl_object")
        try:
            if ssl_obj is not None and ssl_obj.selected_alpn_protocol() == "h2":
                await self._serve_h2(reader, writer)
            else:
                await reader.readuntil(b"\r\n\r\n")
                body = b"http/1.1"
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n%s"
                    % (len(body), body)
                )
                await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()

    async def _serve_h2(self, reader, writer):
        import h2.config
        import h2.connection
        import h2.events

        conn = h2.connection.H2Connection(
            config=h2.config.H2Configuration(client_side=False)
        )
        conn.initiate_connection()
        writer.write(conn.data_to_send())
        while True:
            data = await reader.read(65535)
            if not data:
                return
            for event in conn.receive_data(data):
                if isinstance(event, h2.events.RequestReceived):
                    body = b"h2"
                    conn.send_headers(
                        event.stream_id,
                        [
                            (":status", "200"),
                            ("content-length", str(len(body))),
                            ("content-type", "text/plain"),
                        ],
                    )
                    conn.send_data(event.stream_id, body, end_stream=True)
            writer.write(conn.data_to_send())
            await writer.drain()


@pytest.fixture(scope="module")
def h2_site():
    if not _H2:
        pytest.skip("h2 未安装")
    ctx = _self_signed_ssl_context()
    if ctx is None:
        pytest.skip("cryptography 未安装")
    ctx.set_alpn_protocols(["h2", "http/1.1"])
    server = _H2Server(ctx).start()
    yield f"https://127.0.0.1:{server.port}/"
    server.stop()


async def _fetch(hybrid, request):
    hybrid.open()
    try:
        return await hybrid.download(request)
    finally:
        await hybrid.close()


@pytest.mark.skipif(not (_HTTPX and _H2), reason="需要 httpx[http2]")
async def test_download_http2_goes_over_h2(h2_site):
    response = await _fetch(_hybrid(DOWNLOAD_HTTP2=True), Request(h2_site))
    assert response.status == 200
    assert response.body == b"h2"


@pytest.mark.skipif(not (_HTTPX and _H2), reason="需要 httpx[http2]")
async def test_meta_http2_routes_single_request(h2_site):
    response = await _fetch(_hybrid(), Request(h2_site, meta={"http2": True}))
    assert response.body == b"h2"
    # 未开启时仍由 aiohttp 以 HTTP/1.1 下载（不改变现有行为）
    response = await _fetch(_hybrid(), Request(h2_site))
    assert response.body == b"http/1.1"


async def test_dynamic_downloader_type_meta_is_honored(monkeypatch):
    """CloudflareBypassMiddleware 按降级链设置 meta['dynamic_downloader_type']：Hybrid 按名称选用
    对应的动态下载器（此前该 meta 无人读取，降级链始终使用默认动态下载器）；不可用时回退默认"""
    from crawlo.downloader import DownloaderBase

    used = []

    def make(name):
        class Fake(DownloaderBase):
            async def download(self, request):
                used.append(name)

        return Fake

    hybrid = _hybrid()
    classes = {"playwright": make("playwright"), "camoufox": make("camoufox")}
    monkeypatch.setattr(hybrid, "_get_downloader_class", lambda n: classes.get(n))
    monkeypatch.setattr(DownloaderBase, "open", lambda self: None)

    await hybrid.download(Request("http://a.com/", meta={"use_dynamic_loader": True}))
    await hybrid.download(
        Request(
            "http://a.com/",
            meta={"use_dynamic_loader": True, "dynamic_downloader_type": "camoufox"},
        )
    )
    await hybrid.download(
        Request(
            "http://a.com/",
            meta={"use_dynamic_loader": True, "dynamic_downloader_type": "missing"},
        )
    )
    assert used == ["playwright", "camoufox", "playwright"]
