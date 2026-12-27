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

    async def redirect_to(request):
        hits.append(request.path)
        raise web.HTTPFound(request.query["to"])

    async def loop(request):
        hits.append(request.path)
        raise web.HTTPFound("/loop")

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
    app.router.add_route("*", "/redirect-to", redirect_to)
    app.router.add_get("/loop", loop)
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


def _build_sink_app(peers):
    """对任何请求（含 absolute-form 代理请求）返回 200，记录 (Host, 客户端端口)；用于连接池用例"""

    async def sink(request):
        peer = (
            request.transport.get_extra_info("peername") if request.transport else None
        )
        peers.append((request.host, peer[1] if peer else None))
        return web.Response(text="ok")

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", sink)
    return app


@pytest.fixture(scope="module")
def servers():
    hits, proxy_hits, state, peers = [], [], {}, []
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
        holder["sink"] = loop.run_until_complete(start(_build_sink_app(peers)))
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
        sink=f"http://127.0.0.1:{holder['sink']}",
        hits=hits,
        proxy_hits=proxy_hits,
        peers=peers,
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


# ====================================================================
# STAB-11：超时（SCN-A-01 / SCN-A-11）、确定性错误（SCN-A-09）、重定向守卫（SCN-A-04）
# STAB-07：空闲连接上限（SCN-C-08）
# ====================================================================


@pytest.mark.parametrize("name", _params())
async def test_fractional_download_timeout_not_truncated(
    name, servers, make_downloader
):
    """SCN-A-01：DOWNLOAD_TIMEOUT=1.5 不被 int() 截断为 1——1.1 秒才响应的页面正常返回"""
    dl = make_downloader(name, DOWNLOAD_TIMEOUT=1.5)
    resp = await dl.download(Request(f"{servers.http}/slow?delay=1.1"))
    assert resp is not None and resp.status == 200


@pytest.mark.parametrize("name", _params())
@pytest.mark.parametrize("per_request", [False, True], ids=["setting", "request"])
async def test_timeout_is_full_value(name, per_request, servers, make_downloader):
    """SCN-A-11：超时在三个下载器上含义相同——DOWNLOAD_TIMEOUT=2 / Request(timeout=2) 时，
    1.4 秒才返回响应头的页面不应失败（此前 aiohttp / httpx 的读取超时只有 50%）"""
    dl = make_downloader(name, DOWNLOAD_TIMEOUT=10 if per_request else 2)
    request = Request(
        f"{servers.http}/slow?delay=1.4", timeout=2 if per_request else None
    )
    resp = await dl.download(request)
    assert resp is not None and resp.status == 200


@pytest.mark.parametrize("name", _params())
async def test_library_timeout_error_keeps_cause(name, servers, make_downloader):
    """SCN-A-11：协议库自身的超时 → DownloadError，保留 __cause__ / .original，文案带超时秒数，
    不再误报为"绝对超时 / 代理连接死锁\""""
    from crawlo.http.exceptions import DownloadError

    dl = make_downloader(name, DOWNLOAD_TIMEOUT=1)
    with pytest.raises(DownloadError) as exc_info:
        await dl.download(Request(f"{servers.http}/slow?delay=3"))
    error = exc_info.value
    assert error.__cause__ is not None
    assert getattr(error, "original", None) is error.__cause__
    message = str(error)
    assert "absolute" not in message.lower() and "proxy" not in message.lower()
    assert "1s" in message, message


def _hang_downloader(name, dl, monkeypatch):
    """让下载在协议库内部永久挂起（协议库超时不触发），只剩绝对超时兜底"""

    async def hang(*args, **kwargs):
        await asyncio.sleep(30)

    if name == "httpx":
        import httpx

        monkeypatch.setattr(httpx.AsyncClient, "send", hang)
    else:
        monkeypatch.setattr(dl, "_download_with_timeout", hang)


@pytest.mark.parametrize("name", _params())
@pytest.mark.parametrize("via_proxy", [False, True], ids=["direct", "proxy"])
async def test_absolute_timeout_message(
    name, via_proxy, servers, make_downloader, monkeypatch
):
    """SCN-A-11：绝对超时兜底触发时，文案按直连 / 经代理区分，DownloadError 保留 __cause__ / .original"""
    from crawlo.http.exceptions import DownloadError

    dl = make_downloader(name, DOWNLOAD_TIMEOUT=0.3)
    _hang_downloader(name, dl, monkeypatch)
    request = Request(
        f"{servers.http}/final", proxy=servers.proxy if via_proxy else None
    )
    started = time.monotonic()
    with pytest.raises(DownloadError) as exc_info:
        await dl.download(request)
    assert time.monotonic() - started < 3
    error = exc_info.value
    assert isinstance(error.__cause__, asyncio.TimeoutError)
    assert getattr(error, "original", None) is error.__cause__
    message = str(error)
    assert "Absolute timeout" in message
    if via_proxy:
        assert "via proxy" in message and "direct" not in message
    else:
        assert "direct connection" in message and "proxy" not in message


@pytest.mark.parametrize("name", _params())
@pytest.mark.parametrize("case", ["loop", "nohost", "cert"])
async def test_deterministic_errors_classified(name, case, servers, make_downloader):
    """SCN-A-09：重定向环 / URL 无主机 / 证书校验失败 → DownloadError（保留原异常），
    判定为确定性错误，RetryMiddleware 不重试"""
    from unittest.mock import Mock

    from crawlo.http._download_support import is_deterministic_error
    from crawlo.http.exceptions import DownloadError
    from crawlo.middleware.retry import RetryMiddleware

    if case == "cert" and servers.https is None:
        pytest.skip("cryptography 不可用，无自签名 HTTPS 站点")
    url = {
        "loop": f"{servers.http}/loop",
        "nohost": "http://",
        "cert": f"{servers.https}/final" if servers.https else "",
    }[case]
    dl = make_downloader(name)
    request = Request(url)
    with pytest.raises(DownloadError) as exc_info:
        await dl.download(request)
    error = exc_info.value
    assert getattr(error, "original", None) is not None
    assert is_deterministic_error(error), repr(error.original)
    mw = RetryMiddleware(
        retry_http_codes=[],
        ignore_http_codes=[],
        max_retry_times=3,
        retry_exceptions=[],
        stats=Mock(),
        retry_priority=-1,
    )
    assert mw.process_exception(request, error, Mock(_closing=False)) is None


@pytest.mark.parametrize("name", _params())
async def test_timeout_not_classified_deterministic(name, servers, make_downloader):
    """超时仍按可重试处理（只有确定性错误跳过重试）"""
    from crawlo.http._download_support import is_deterministic_error
    from crawlo.http.exceptions import DownloadError

    dl = make_downloader(name, DOWNLOAD_TIMEOUT=0.5)
    with pytest.raises(DownloadError) as exc_info:
        await dl.download(Request(f"{servers.http}/slow?delay=2"))
    assert not is_deterministic_error(exc_info.value)


@pytest.fixture
def redirect_guard():
    """登记重定向守卫（只允许 127.0.0.1），用例结束时清除"""
    from urllib.parse import urlparse

    from crawlo.http._download_support import set_redirect_guard

    checked = []

    def guard(url):
        checked.append(url)
        return urlparse(url).hostname == "127.0.0.1"

    set_redirect_guard(guard)
    yield checked
    set_redirect_guard(None)


@pytest.mark.parametrize("name", _params())
async def test_redirect_guard_blocks_offsite_hop(
    name, servers, make_downloader, redirect_guard
):
    """SCN-A-04：跟随重定向前检查目标，跳到域外时抛 IgnoreRequestError，目标站不被请求"""
    from crawlo.http.exceptions import IgnoreRequestError

    port = servers.http.rsplit(":", 1)[1]
    target = f"http://localhost:{port}/final"
    dl = make_downloader(name)
    before = servers.hits.count("/final")
    with pytest.raises(IgnoreRequestError):
        await dl.download(Request(f"{servers.http}/redirect-to?to={target}"))
    assert servers.hits.count("/final") == before
    assert redirect_guard == [target]


@pytest.mark.parametrize("name", _params())
async def test_redirect_guard_allows_onsite_hop(
    name, servers, make_downloader, redirect_guard
):
    """守卫放行站内跳转：行为与未登记守卫时相同（Response.url 为最终地址）"""
    dl = make_downloader(name)
    resp = await dl.download(Request(f"{servers.http}/redirect"))
    assert resp.status == 200 and resp.body == b"final"
    assert resp.url == f"{servers.http}/final"
    assert redirect_guard == [f"{servers.http}/final"]


@pytest.mark.parametrize("name", _params())
async def test_redirect_guard_post_302_becomes_get(
    name, servers, make_downloader, redirect_guard
):
    """逐跳跟随时（curl_cffi）保持库的方法改写：POST 经 302 改为 GET（/echo 只接受 GET）"""
    dl = make_downloader(name)
    resp = await dl.download(
        Request(
            f"{servers.http}/redirect-to?to=/echo", method="POST", body=b"payload=1"
        )
    )
    assert resp.status == 200


async def test_aiohttp_idle_connections_bounded(servers, make_downloader, monkeypatch):
    """STAB-07 / SCN-C-08：大量不同域名时空闲 keep-alive 连接总数有上限（按 FD 上限计算）
    （此前每个域名各保留一个空闲连接，FD 随域名数增长）"""
    import crawlo.downloader.aiohttp_downloader as mod

    monkeypatch.setattr(mod, "_idle_connection_cap", lambda pool_limit, concurrency: 5)
    dl = make_downloader("aiohttp", CONNECTION_POOL_LIMIT=5, CONCURRENCY=5)
    for i in range(30):
        resp = await dl.download(
            Request(f"http://d{i}.stab07.test/x", proxy=servers.sink)
        )
        assert resp.status == 200
    connector = dl.session.connector
    idle = sum(len(queue) for queue in connector._conns.values())
    assert idle <= 5, idle


async def test_aiohttp_single_host_connection_reused(
    servers, make_downloader, monkeypatch
):
    """空闲连接上限不影响单域名的连接复用：顺序请求同一主机只用一条连接"""
    import crawlo.downloader.aiohttp_downloader as mod

    monkeypatch.setattr(mod, "_idle_connection_cap", lambda pool_limit, concurrency: 5)
    dl = make_downloader("aiohttp", CONNECTION_POOL_LIMIT=5, CONCURRENCY=5)
    start = len(servers.peers)
    for _ in range(20):
        resp = await dl.download(Request(f"{servers.sink}/same"))
        assert resp.status == 200
    ports = {port for _host, port in servers.peers[start:]}
    assert len(ports) == 1, ports


@pytest.mark.parametrize(
    "soft, pool_limit, concurrency, expected",
    [
        (1024, 100, 128, 412),  # FD 1024：在用 100 + 空闲 412 ≈ 一半
        (256, 100, 8, 100),  # FD 很小：至少保留与在用连接数相同的空闲连接
        (1024, 0, 128, 384),  # 连接池不限：按并发数估算在用连接
    ],
)
def test_idle_connection_cap_from_fd_limit(
    soft, pool_limit, concurrency, expected, monkeypatch
):
    """空闲连接上限按 FD 软上限计算（STAB-07）"""
    resource = pytest.importorskip("resource")
    from crawlo.downloader.aiohttp_downloader import _idle_connection_cap

    monkeypatch.setattr(resource, "getrlimit", lambda which: (soft, soft))
    assert _idle_connection_cap(pool_limit, concurrency) == expected


def test_idle_connection_cap_unlimited_fd(monkeypatch):
    resource = pytest.importorskip("resource")
    from crawlo.downloader.aiohttp_downloader import _idle_connection_cap

    monkeypatch.setattr(
        resource,
        "getrlimit",
        lambda which: (resource.RLIM_INFINITY, resource.RLIM_INFINITY),
    )
    assert _idle_connection_cap(100, 8) == 0
