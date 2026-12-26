#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
TEST-05：协议下载器参数化行为基线（aiohttp / httpx / curl_cffi 同一套用例）

1.8 引入共享 HttpDownloaderBase 之前，固定三个协议下载器在以下方面的可观察行为：
Basic Auth、verify、请求 Cookie、多值 Set-Cookie、代理、重定向、最大响应体、
超时（全局 DOWNLOAD_TIMEOUT 与 Request(timeout=)）、取消在途下载。

- 本地 aiohttp 站点（HTTP + 自签名 HTTPS）与本地明文 HTTP 转发代理运行在后台线程，不访问外网；
- 按框架方式驱动下载器：open() → download(request) → close()；中间件管理器替换为空壳，
  只测下载器本身；
- 可选依赖未安装时跳过对应下载器；
- 当前行为错误或三者不一致的用例保留断言，以 ``xfail(strict=True, raises=AssertionError)``
  标注到具体下载器；修复后会意外通过而报错，提醒去掉标注。
"""

import asyncio
import base64
import datetime
import importlib
import ipaddress
import ssl
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import ClientSession, web

from crawlo import Request
from crawlo.settings.setting_manager import SettingManager

# 下载器名 → (可选依赖, 模块, 类名)
_DOWNLOADERS = {
    "aiohttp": ("aiohttp", "crawlo.downloader.aiohttp_downloader", "AioHttpDownloader"),
    "httpx": ("httpx", "crawlo.downloader.httpx_downloader", "HttpXDownloader"),
    "curl_cffi": (
        "curl_cffi",
        "crawlo.downloader.cffi_downloader",
        "CurlCffiDownloader",
    ),
}

_SET_COOKIES = [
    "a=1; Path=/",
    "b=2; Path=/; Expires=Wed, 21 Oct 2037 07:28:00 GMT",
    "c=3; Path=/",
]
_SIZE_LIMIT = 1024
_BIG_BODY = b"x" * (_SIZE_LIMIT * 4)


def _params(**xfails):
    """生成 3 个下载器的参数；xfails: 下载器名 → 原因（strict xfail，只接受断言失败）"""
    unknown = set(xfails) - set(_DOWNLOADERS)
    assert not unknown, f"未知下载器: {unknown}"
    result = []
    for name in _DOWNLOADERS:
        marks = []
        if name in xfails:
            marks.append(
                pytest.mark.xfail(
                    strict=True, raises=AssertionError, reason=xfails[name]
                )
            )
        result.append(pytest.param(name, id=name, marks=marks))
    return result


# ====================================================================
# 本地站点 / HTTPS / 代理（后台线程，独立事件循环）
# ====================================================================


def _self_signed_ssl_context():
    """为 127.0.0.1 生成自签名证书；cryptography 不可用时返回 None（相关用例跳过）"""
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID
    except ImportError:
        return None

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    with tempfile.TemporaryDirectory() as tmp:
        cert_path, key_path = Path(tmp, "cert.pem"), Path(tmp, "key.pem")
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ctx.load_cert_chain(str(cert_path), str(key_path))
    return ctx


def _build_site_app(hits):
    async def echo(request):
        hits.append(request.path)
        return web.json_response(
            {
                "authorization": request.headers.get("Authorization"),
                "cookie": request.headers.get("Cookie"),
                "proxy_authorization": request.headers.get("Proxy-Authorization"),
            }
        )

    async def set_cookies(request):
        hits.append(request.path)
        resp = web.Response(text="ok")
        for value in _SET_COOKIES:
            resp.headers.add("Set-Cookie", value)
        return resp

    async def redirect(request):
        hits.append(request.path)
        raise web.HTTPFound("/final")

    async def final(request):
        hits.append(request.path)
        return web.Response(text="final")

    async def big(request):
        hits.append(request.path)
        return web.Response(body=_BIG_BODY)  # 带 Content-Length

    async def big_chunked(request):
        hits.append(request.path)
        resp = web.StreamResponse()
        resp.enable_chunked_encoding()  # 无 Content-Length
        await resp.prepare(request)
        for i in range(0, len(_BIG_BODY), 512):
            await resp.write(_BIG_BODY[i : i + 512])
        await resp.write_eof()
        return resp

    async def slow(request):
        hits.append(request.path)
        await asyncio.sleep(float(request.query.get("delay", "3")))
        return web.Response(text="slow")

    app = web.Application()
    app.router.add_get("/echo", echo)
    app.router.add_get("/set-cookies", set_cookies)
    app.router.add_get("/redirect", redirect)
    app.router.add_get("/final", final)
    app.router.add_get("/big", big)
    app.router.add_get("/big-chunked", big_chunked)
    app.router.add_get("/slow", slow)
    return app


def _build_proxy_app(proxy_hits, state):
    """明文 HTTP 转发代理：记录请求行目标（absolute-form），转发到上游并加 X-Via-Proxy 头"""
    hop_by_hop = {
        "host",
        "connection",
        "proxy-connection",
        "proxy-authorization",
        "keep-alive",
        "transfer-encoding",
        "te",
        "upgrade",
        "content-length",
    }

    async def forward(request):
        target = request.raw_path
        proxy_hits.append(target)
        if not target.startswith("http"):
            return web.Response(status=400, text="not a proxy request")
        if state.get("session") is None:
            state["session"] = ClientSession(auto_decompress=False)
        headers = {
            k: v for k, v in request.headers.items() if k.lower() not in hop_by_hop
        }
        async with state["session"].request(
            request.method,
            target,
            headers=headers,
            data=await request.read(),
            allow_redirects=False,
        ) as upstream:
            body = await upstream.read()
            resp_headers = {
                k: v for k, v in upstream.headers.items() if k.lower() not in hop_by_hop
            }
            resp_headers["X-Via-Proxy"] = "1"
            return web.Response(status=upstream.status, headers=resp_headers, body=body)

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", forward)
    return app


@pytest.fixture(scope="module")
def servers():
    hits, proxy_hits, state = [], [], {}
    holder, ready = {}, threading.Event()
    ssl_ctx = _self_signed_ssl_context()

    def run():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        runners = []

        async def start(app, ssl_context=None):
            runner = web.AppRunner(app, shutdown_timeout=0.5)
            await runner.setup()
            runners.append(runner)
            site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=ssl_context)
            await site.start()
            return site._server.sockets[0].getsockname()[1]

        holder["http"] = loop.run_until_complete(start(_build_site_app(hits)))
        if ssl_ctx is not None:
            holder["https"] = loop.run_until_complete(
                start(_build_site_app(hits), ssl_ctx)
            )
        holder["proxy"] = loop.run_until_complete(
            start(_build_proxy_app(proxy_hits, state))
        )
        holder["loop"] = loop
        ready.set()
        loop.run_forever()
        if state.get("session") is not None:
            loop.run_until_complete(state["session"].close())
        for runner in runners:
            loop.run_until_complete(runner.cleanup())
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(10), "本地站点启动超时"
    yield SimpleNamespace(
        http=f"http://127.0.0.1:{holder['http']}",
        https=f"https://127.0.0.1:{holder['https']}" if "https" in holder else None,
        proxy=f"http://127.0.0.1:{holder['proxy']}",
        hits=hits,
        proxy_hits=proxy_hits,
    )
    holder["loop"].call_soon_threadsafe(holder["loop"].stop)
    thread.join(timeout=10)


# ====================================================================
# 下载器构造（open / close）
# ====================================================================


@pytest.fixture(autouse=True)
def _no_env_proxy(monkeypatch):
    """环境代理变量（尤其 libcurl 读取的 NO_PROXY）会改变代理用例结果，统一清除"""
    for var in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    ):
        monkeypatch.delenv(var, raising=False)


class _FakeMiddlewareManager:
    """空壳中间件管理器：只测下载器本身，不实例化真实中间件"""

    async def open(self):
        pass

    async def close(self):
        pass


@pytest.fixture
async def make_downloader(monkeypatch):
    """工厂：按名称构造并 open 下载器；测试结束时在同一事件循环里 close"""
    import crawlo.downloader as downloader_pkg

    monkeypatch.setattr(
        downloader_pkg.MiddlewareManager,
        "create_instance",
        staticmethod(lambda crawler: _FakeMiddlewareManager()),
    )
    opened = []

    def _make(name, **settings):
        dependency, module, cls_name = _DOWNLOADERS[name]
        pytest.importorskip(dependency, reason=f"可选依赖 {dependency} 未安装")
        cls = getattr(importlib.import_module(module), cls_name)
        manager = SettingManager()
        manager.set("DOWNLOAD_TIMEOUT", 5)
        for key, value in settings.items():
            manager.set(key, value)
        downloader = cls(SimpleNamespace(settings=manager, spider=None))
        downloader.open()
        opened.append(downloader)
        return downloader

    yield _make
    for downloader in opened:
        await downloader.close()


def _header(response, name):
    """大小写无关地读取 Response 头（各库 dict(headers) 的键大小写不同）"""
    for key, value in response.headers.items():
        if key.lower() == name.lower():
            return value
    return None


async def _wait_hit(servers, path, timeout=5.0):
    """等待服务端收到指定路径的请求（用于确认请求已在途）"""
    deadline = time.monotonic() + timeout
    while path not in servers.hits:
        assert time.monotonic() < deadline, f"服务端未收到 {path}"
        await asyncio.sleep(0.01)


# ====================================================================
# 用例
# ====================================================================


@pytest.mark.parametrize("name", _params())
async def test_basic_auth_sent(name, servers, make_downloader):
    """Request(auth=(user, pwd)) 以 Basic Auth 头发出"""
    dl = make_downloader(name)
    resp = await dl.download(Request(f"{servers.http}/echo", auth=("user", "pa:ss")))
    assert resp.status == 200
    expected = "Basic " + base64.b64encode(b"user:pa:ss").decode()
    assert resp.json()["authorization"] == expected


@pytest.mark.parametrize("name", _params())
async def test_verify_false_accepts_self_signed(name, servers, make_downloader):
    """Request(verify=False) 访问自签名 HTTPS 站点成功"""
    if servers.https is None:
        pytest.skip("cryptography 不可用，无法生成自签名证书")
    dl = make_downloader(name)
    resp = await dl.download(Request(f"{servers.https}/echo", verify=False))
    assert resp.status == 200


@pytest.mark.parametrize("name", _params())
async def test_verify_default_rejects_self_signed(name, servers, make_downloader):
    """默认 verify=True 访问自签名 HTTPS 站点抛异常（不静默放行）"""
    if servers.https is None:
        pytest.skip("cryptography 不可用，无法生成自签名证书")
    dl = make_downloader(name)
    with pytest.raises(Exception) as exc_info:
        await dl.download(Request(f"{servers.https}/echo"))
    assert not isinstance(exc_info.value, AssertionError)


@pytest.mark.parametrize("name", _params())
async def test_request_cookies_sent(name, servers, make_downloader):
    """Request(cookies=...) 全部出现在 Cookie 请求头中"""
    dl = make_downloader(name)
    resp = await dl.download(
        Request(f"{servers.http}/echo", cookies={"sid": "abc", "lang": "zh"})
    )
    cookie_header = resp.json()["cookie"] or ""
    sent = dict(part.strip().split("=", 1) for part in cookie_header.split(";") if part)
    assert sent == {"sid": "abc", "lang": "zh"}


_DL_B14 = "DL-B14：多个 Set-Cookie 经 dict(headers) 折叠"


@pytest.mark.parametrize("name", _params())  # DL-B14 已修（DL-03）
async def test_multiple_set_cookie_all_visible(name, servers, make_downloader):
    """一个响应里的多个 Set-Cookie 全部可经 Response.get_cookies() 读到"""
    dl = make_downloader(name)
    resp = await dl.download(Request(f"{servers.http}/set-cookies"))
    assert resp.status == 200
    assert resp.get_cookies() == {"a": "1", "b": "2", "c": "3"}


@pytest.mark.parametrize("name", _params())
@pytest.mark.parametrize("form", ["str", "dict"])
async def test_proxy_used(name, form, servers, make_downloader):
    """Request(proxy=...)（字符串或 {'http': ...}）经本地代理转发"""
    dl = make_downloader(name)
    proxy = servers.proxy if form == "str" else {"http": servers.proxy}
    before = len(servers.proxy_hits)
    url = f"{servers.http}/echo"
    resp = await dl.download(Request(url, proxy=proxy))
    assert resp.status == 200
    assert servers.proxy_hits[before:] == [url]
    assert _header(resp, "X-Via-Proxy") == "1"


@pytest.mark.parametrize("name", _params())
@pytest.mark.parametrize("form", ["str", "dict"])
async def test_proxy_credentials_not_logged(name, form, servers, make_downloader):
    """K2：带凭据的代理经下载器转发时，日志中不得出现明文密码（httpx 曾以 INFO 输出）"""
    from unittest.mock import MagicMock

    dl = make_downloader(name)
    dl.logger = MagicMock()
    secret = "S3cr3t-pw"
    proxy_url = servers.proxy.replace("http://", f"http://user:{secret}@")
    proxy = proxy_url if form == "str" else {"http": proxy_url}
    resp = await dl.download(Request(f"{servers.http}/echo", proxy=proxy))
    assert resp.status == 200
    logged = repr(dl.logger.mock_calls)
    assert secret not in logged


@pytest.mark.parametrize("name", _params())
async def test_redirect_followed_by_default(name, servers, make_downloader):
    """默认跟随重定向，Response.url 为最终地址"""
    dl = make_downloader(name)
    resp = await dl.download(Request(f"{servers.http}/redirect"))
    assert resp.status == 200
    assert resp.url == f"{servers.http}/final"
    assert resp.body == b"final"


@pytest.mark.parametrize("name", _params())
async def test_redirect_not_followed_when_disabled(name, servers, make_downloader):
    """allow_redirects=False 时返回 3xx 本身，url 不变，带 Location"""
    dl = make_downloader(name)
    before = servers.hits.count("/final")
    resp = await dl.download(Request(f"{servers.http}/redirect", allow_redirects=False))
    assert resp.status == 302
    assert resp.url == f"{servers.http}/redirect"
    assert _header(resp, "Location") == "/final"
    assert servers.hits.count("/final") == before


async def _assert_size_rejected(dl, url):
    try:
        resp = await dl.download(Request(url))
    except OverflowError:
        resp = None
    assert resp is None, (
        f"超过 DOWNLOAD_MAXSIZE={_SIZE_LIMIT} 的响应被完整读取（{len(resp.body)}B）"
    )


@pytest.mark.parametrize("name", _params())
async def test_max_download_size_content_length(name, servers, make_downloader):
    """Content-Length 超过 DOWNLOAD_MAXSIZE 的响应被拒绝（OverflowError）"""
    dl = make_downloader(name, DOWNLOAD_MAXSIZE=_SIZE_LIMIT)
    await _assert_size_rejected(dl, f"{servers.http}/big")


_CHUNKED_SIZE = (
    "DL-B22：只按 Content-Length 头检查大小，chunked（无 Content-Length）响应"
    "被完整读入内存，DOWNLOAD_MAXSIZE 失效"
)


@pytest.mark.parametrize("name", _params())  # DL-B22 已修（DL-03）
async def test_max_download_size_chunked(name, servers, make_downloader):
    """无 Content-Length（chunked）且实际超过 DOWNLOAD_MAXSIZE 的响应同样被拒绝"""
    dl = make_downloader(name, DOWNLOAD_MAXSIZE=_SIZE_LIMIT)
    await _assert_size_rejected(dl, f"{servers.http}/big-chunked")


@pytest.mark.parametrize("name", _params())  # DL-B23 已修（DL-03）
async def test_download_timeout_setting(name, servers, make_downloader):
    """DOWNLOAD_TIMEOUT=1、服务端 3 秒才响应：约 1 秒内抛出可被 RetryMiddleware 重试的异常"""
    from crawlo.middleware.retry import _retry_exceptions

    dl = make_downloader(name, DOWNLOAD_TIMEOUT=1)
    started = time.monotonic()
    with pytest.raises(Exception) as exc_info:
        await dl.download(Request(f"{servers.http}/slow?delay=3"))
    elapsed = time.monotonic() - started
    assert elapsed < 2.5, f"超时未及时触发: {elapsed:.2f}s"
    assert isinstance(exc_info.value, tuple(_retry_exceptions)), (
        f"超时异常 {type(exc_info.value).__module__}.{type(exc_info.value).__name__}"
        " 不在 RetryMiddleware 可重试异常中"
    )


_DL_B7 = (
    "DL-B7：Request(timeout=) / meta['download_timeout'] 被忽略，只用 DOWNLOAD_TIMEOUT"
)


@pytest.mark.parametrize("name", _params())  # DL-B7 已修（DL-03）
async def test_request_timeout_honoured(name, servers, make_downloader):
    """Request(timeout=0.5) 优先于 DOWNLOAD_TIMEOUT=10：服务端 2 秒才响应时应提前超时"""
    dl = make_downloader(name, DOWNLOAD_TIMEOUT=10)
    started = time.monotonic()
    try:
        resp = await dl.download(Request(f"{servers.http}/slow?delay=2", timeout=0.5))
    except Exception:
        resp = None
    elapsed = time.monotonic() - started
    assert resp is None, f"Request(timeout=0.5) 被忽略，{elapsed:.2f}s 后正常返回"
    assert elapsed < 1.5, f"Request(timeout=0.5) 未及时生效: {elapsed:.2f}s"


@pytest.mark.parametrize("name", _params())
async def test_cancel_inflight_download(name, servers, make_downloader):
    """取消在途下载：迅速以 CancelledError 结束，下载器空闲且仍可继续下载"""
    dl = make_downloader(name)
    task = asyncio.create_task(dl.download(Request(f"{servers.http}/slow?delay=3")))
    await _wait_hit(servers, "/slow")
    servers.hits.remove("/slow")
    started = time.monotonic()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(asyncio.shield(task), 2)
    assert time.monotonic() - started < 1.0
    assert dl.idle()
    resp = await dl.download(Request(f"{servers.http}/final"))
    assert resp.status == 200 and resp.body == b"final"
