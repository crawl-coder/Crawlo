"""可配置的本地故障注入 mock 站点（SCN-A，网络与 HTTP 层场景测试用）。

一个 aiohttp 应用按路径 / 查询参数注入各种网络与 HTTP 故障；另有一个最小 HTTP 代理
（支持绝对 URI 转发与 CONNECT 隧道）。全部服务运行在后台线程自己的事件循环里，
供 ``CrawlerProcess`` 在测试主线程中真实抓取。

主要路径（``k=`` 查询参数是命中记录的键，测试据此统计服务端看到的请求次数与时间）：

==========================  ==========================================================
``/page``                   普通 HTML（``title=`` 指定标题）
``/delay?s=1``              延迟 s 秒后返回；记录同一键下的在途峰值
``/hang_headers?s=10``      响应头之前挂起
``/hang_body?s=10``         已发送头和部分 body 后挂起（Content-Length 大于已发送字节）
``/reset``                  以 RST 断开连接（SO_LINGER=0）
``/close``                  读完请求后立刻关闭连接、不发送任何字节
``/garbage``                返回非 HTTP 字节后关闭
``/status/{code}``          返回指定状态码；``ra=秒数`` / ``ra_date=秒数`` 加 Retry-After
``/flaky/{code}?fail=N``    同一键前 N 次返回 code，之后 200
``/redirect/{code}?to=``    指定码重定向到 ``to``（可为相对地址）
``/chain/{n}``              n 跳链式重定向后到 /page
``/loop/{a|b}``             a ↔ b 重定向环
``/big?size=N&chunked=1``   N 字节 body；chunked=1 时不带 Content-Length
``/empty``                  200 空 body
``/chunked?parts=5``        分块传输 HTML（无 Content-Length）
``/gzip`` ``/deflate`` ``/br``  对应 Content-Encoding 的 HTML
``/badgzip``                声明 gzip 但 body 是明文
``/gzipbomb?size=N``        压缩后很小、解压后 N 字节
``/binary``                 二进制内容（含 NUL）
``/truncated``              Content-Length 5000，只发 1000 字节后断开
``/halfhtml`` ``/badjson`` ``/json``  半截 HTML / 畸形 JSON / 正常 JSON
``/enc/{codec}/{mode}``     编码页面；mode = header / meta / none / bom / wrong
``/echo``                   以 JSON 回显 method / path / query / headers / body / cookies
``/setcookies``             多个 Set-Cookie（含过期、Max-Age=0、子路径）
``/cookies/show``           回显收到的 Cookie；``/cookies/sub/show`` 同上（子路径）
``/login`` ``/private``     表单登录下发会话 Cookie；带 Cookie 才能访问 /private
==========================  ==========================================================
"""

from __future__ import annotations

import asyncio
import base64
import gzip
import json
import logging
import os
import socket
import ssl
import struct
import subprocess
import threading
import time
import zlib
from email.utils import formatdate
from typing import Dict, List, Optional
from urllib.parse import urlsplit

from aiohttp import web

ENC_TEXT = {
    "gbk": "爬虫框架编码测试：简体中文页面",
    "gb18030": "爬虫框架编码测试：扩展字符𠮷与䶮",
    "big5": "爬蟲框架編碼測試：繁體中文頁面",
    "shift_jis": "クローラーの文字コードテスト：日本語ページ",
    "utf-8": "爬虫框架编码测试：UTF-8 页面",
}


def brotli_uncompressed(data: bytes) -> bytes:
    """不依赖 brotli 库构造合法的 brotli 流（仅含"未压缩"元块，RFC 7932 9.2）"""
    out = bytearray()
    acc = 0
    nbits = 0

    def put(value: int, width: int) -> None:
        nonlocal acc, nbits
        acc |= value << nbits
        nbits += width
        while nbits >= 8:
            out.append(acc & 0xFF)
            acc >>= 8
            nbits -= 8

    def align() -> None:
        nonlocal acc, nbits
        if nbits:
            out.append(acc & 0xFF)
            acc = 0
            nbits = 0

    put(0, 1)  # WBITS = 16
    for i in range(0, len(data), 65536):
        block = data[i : i + 65536]
        put(0, 1)  # ISLAST = 0
        put(0, 2)  # MNIBBLES = 4
        put(len(block) - 1, 16)  # MLEN - 1
        put(1, 1)  # ISUNCOMPRESSED
        align()
        out.extend(block)
    put(1, 1)  # ISLAST
    put(1, 1)  # ISLASTEMPTY
    align()
    return bytes(out)


def _html(title: str, extra: str = "") -> str:
    return f"<html><head><title>{title}</title></head><body><h1>{title}</h1>{extra}</body></html>"


class FaultSite:
    """mock 站点状态：命中记录、在途计数、Cookie 会话"""

    def __init__(self) -> None:
        self.hits: Dict[str, List[dict]] = {}
        self.inflight: Dict[str, int] = {}
        self.max_inflight: Dict[str, int] = {}
        self.counters: Dict[str, int] = {}
        self._lock = threading.Lock()

    # ---- 记录 ----

    def record(self, request: web.Request) -> str:
        key = request.query.get("k") or request.path
        entry = {
            "t": time.monotonic(),
            "method": request.method,
            "path": request.path,
            "raw_path": request.raw_path,
            "host": request.headers.get("Host"),
            "headers": dict(request.headers),
        }
        with self._lock:
            self.hits.setdefault(key, []).append(entry)
        return key

    def count(self, key: str) -> int:
        with self._lock:
            return len(self.hits.get(key, []))

    def times(self, key: str) -> List[float]:
        with self._lock:
            return [h["t"] for h in self.hits.get(key, [])]

    def bump(self, key: str) -> int:
        with self._lock:
            self.counters[key] = self.counters.get(key, 0) + 1
            return self.counters[key]

    # ---- 应用 ----

    def make_app(self) -> web.Application:
        app = web.Application(client_max_size=64 * 1024 * 1024)
        r = app.router
        r.add_get("/page", self.page)
        r.add_get("/delay", self.delay)
        r.add_get("/hang_headers", self.hang_headers)
        r.add_get("/hang_body", self.hang_body)
        r.add_get("/reset", self.reset)
        r.add_get("/close", self.close)
        r.add_get("/garbage", self.garbage)
        r.add_get("/status/{code}", self.status)
        r.add_get("/flaky/{code}", self.flaky)
        r.add_route("*", "/redirect/{code}", self.redirect)
        r.add_get("/chain/{n}", self.chain)
        r.add_get("/loop/{which}", self.loop)
        r.add_get("/big", self.big)
        r.add_get("/empty", self.empty)
        r.add_get("/chunked", self.chunked)
        r.add_get("/gzip", self.gzip)
        r.add_get("/deflate", self.deflate)
        r.add_get("/br", self.br)
        r.add_get("/badgzip", self.badgzip)
        r.add_get("/gzipbomb", self.gzipbomb)
        r.add_get("/binary", self.binary)
        r.add_get("/truncated", self.truncated)
        r.add_get("/halfhtml", self.halfhtml)
        r.add_get("/badjson", self.badjson)
        r.add_get("/json", self.json_ok)
        r.add_get("/enc/{codec}/{mode}", self.enc)
        r.add_route("*", "/echo", self.echo)
        r.add_route("*", "/echo/{tail:.*}", self.echo)
        r.add_get("/setcookies", self.setcookies)
        r.add_get("/cookies/show", self.show_cookies)
        r.add_get("/cookies/sub/show", self.show_cookies)
        r.add_post("/login", self.login)
        r.add_get("/private", self.private)
        return app

    # ---- 基础 ----

    async def page(self, request):
        self.record(request)
        title = request.query.get("title", "ok")
        return web.Response(text=_html(title), content_type="text/html")

    async def delay(self, request):
        key = self.record(request)
        seconds = float(request.query.get("s", "1"))
        with self._lock:
            self.inflight[key] = self.inflight.get(key, 0) + 1
            self.max_inflight[key] = max(
                self.max_inflight.get(key, 0), self.inflight[key]
            )
        try:
            await asyncio.sleep(seconds)
        finally:
            with self._lock:
                self.inflight[key] -= 1
        return web.Response(text=_html("delayed"), content_type="text/html")

    # ---- 超时 / 连接故障 ----

    async def hang_headers(self, request):
        self.record(request)
        await asyncio.sleep(float(request.query.get("s", "10")))
        return web.Response(text=_html("late"), content_type="text/html")

    async def hang_body(self, request):
        self.record(request)
        resp = web.StreamResponse(headers={"Content-Type": "text/html"})
        resp.content_length = 2000
        await resp.prepare(request)
        await resp.write(b"<html><body>" + b"x" * 88)
        await asyncio.sleep(float(request.query.get("s", "10")))
        return resp

    async def reset(self, request):
        self.record(request)
        sock = request.transport.get_extra_info("socket")
        if sock is not None:
            sock.setsockopt(
                socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
            )
        request.transport.abort()
        await asyncio.sleep(0.05)
        raise ConnectionResetError("reset by mock")

    async def close(self, request):
        self.record(request)
        request.transport.close()
        await asyncio.sleep(0.05)
        raise ConnectionResetError("closed by mock")

    async def garbage(self, request):
        self.record(request)
        request.transport.write(b"THIS IS NOT HTTP\r\n\r\n\x00\x01\x02")
        request.transport.close()
        await asyncio.sleep(0.05)
        raise ConnectionResetError("garbage by mock")

    # ---- 状态码 ----

    async def status(self, request):
        self.record(request)
        code = int(request.match_info["code"])
        headers = {}
        if "ra" in request.query:
            headers["Retry-After"] = request.query["ra"]
        if "ra_date" in request.query:
            headers["Retry-After"] = formatdate(
                time.time() + float(request.query["ra_date"]), usegmt=True
            )
        body = _html(f"status {code}")
        return web.Response(
            status=code, text=body, content_type="text/html", headers=headers
        )

    async def flaky(self, request):
        key = self.record(request)
        n = self.bump("flaky:" + key)
        if n <= int(request.query.get("fail", "1")):
            code = int(request.match_info["code"])
            return web.Response(status=code, text=_html(f"fail {n}"))
        return web.Response(text=_html(f"recovered {n}"), content_type="text/html")

    # ---- 重定向 ----

    async def redirect(self, request):
        self.record(request)
        code = int(request.match_info["code"])
        to = request.query.get("to", "/page?title=redirected")
        return web.Response(status=code, headers={"Location": to})

    async def chain(self, request):
        self.record(request)
        n = int(request.match_info["n"])
        k = request.query.get("k", "")
        if n <= 0:
            return web.Response(text=_html("chain-end"), content_type="text/html")
        return web.Response(status=302, headers={"Location": f"/chain/{n - 1}?k={k}"})

    async def loop(self, request):
        self.record(request)
        nxt = "b" if request.match_info["which"] == "a" else "a"
        k = request.query.get("k", "")
        return web.Response(status=302, headers={"Location": f"/loop/{nxt}?k={k}"})

    # ---- 响应体 ----

    async def big(self, request):
        self.record(request)
        size = int(request.query.get("size", "1024"))
        if request.query.get("chunked") == "1":
            resp = web.StreamResponse(headers={"Content-Type": "text/plain"})
            resp.enable_chunked_encoding()
            await resp.prepare(request)
            block = b"a" * 65536
            sent = 0
            try:
                while sent < size:
                    part = block[: min(65536, size - sent)]
                    await resp.write(part)
                    sent += len(part)
                await resp.write_eof()
            except (ConnectionResetError, RuntimeError):
                pass
            return resp
        return web.Response(body=b"a" * size, content_type="text/plain")

    async def empty(self, request):
        self.record(request)
        return web.Response(body=b"", content_type="text/html")

    async def chunked(self, request):
        self.record(request)
        parts = int(request.query.get("parts", "5"))
        resp = web.StreamResponse(headers={"Content-Type": "text/html; charset=utf-8"})
        resp.enable_chunked_encoding()
        await resp.prepare(request)
        await resp.write(b"<html><head><title>chunked</title></head><body>")
        for i in range(parts):
            await resp.write(f"<p class='c'>part{i}</p>".encode())
            await asyncio.sleep(0.01)
        await resp.write(b"</body></html>")
        await resp.write_eof()
        return resp

    def _compressed(self, title: str, encoder, encoding: str) -> web.Response:
        raw = _html(title, "<p class='z'>" + "压缩内容" * 50 + "</p>").encode("utf-8")
        return web.Response(
            body=encoder(raw),
            headers={
                "Content-Type": "text/html; charset=utf-8",
                "Content-Encoding": encoding,
            },
        )

    async def gzip(self, request):
        self.record(request)
        return self._compressed("gzip", gzip.compress, "gzip")

    async def deflate(self, request):
        self.record(request)
        return self._compressed("deflate", zlib.compress, "deflate")

    async def br(self, request):
        self.record(request)
        return self._compressed("br", brotli_uncompressed, "br")

    async def badgzip(self, request):
        self.record(request)
        return self._compressed("badgzip", lambda b: b, "gzip")

    async def gzipbomb(self, request):
        self.record(request)
        size = int(request.query.get("size", str(4 * 1024 * 1024)))
        body = gzip.compress(b"0" * size, compresslevel=9)
        return web.Response(
            body=body,
            headers={"Content-Type": "text/plain", "Content-Encoding": "gzip"},
        )

    async def binary(self, request):
        self.record(request)
        body = bytes(range(256)) * 16
        return web.Response(body=body, content_type="application/octet-stream")

    async def truncated(self, request):
        self.record(request)
        resp = web.StreamResponse(headers={"Content-Type": "text/html"})
        resp.content_length = 5000
        await resp.prepare(request)
        await resp.write(b"<html><body>" + b"t" * 988)
        await asyncio.sleep(0.05)
        request.transport.close()
        return resp

    async def halfhtml(self, request):
        self.record(request)
        body = "<html><head><title>半截</title></head><body><div id='d'><p>未闭合 <a href='/page?x=1'>链接"
        return web.Response(text=body, content_type="text/html")

    async def badjson(self, request):
        self.record(request)
        return web.Response(text='{"a": 1, "b": [1, 2', content_type="application/json")

    async def json_ok(self, request):
        self.record(request)
        return web.json_response({"ok": True, "中文": "值", "n": [1, 2, 3]})

    # ---- 编码 ----

    async def enc(self, request):
        self.record(request)
        codec = request.match_info["codec"]
        mode = request.match_info["mode"]
        text = ENC_TEXT[codec]
        meta = f'<meta charset="{codec}">' if mode == "meta" else ""
        html = (
            f"<html><head>{meta}<title>{text}</title></head>"
            f"<body><p id='t'>{text}</p>" + f"<p>{text}</p>" * 20 + "</body></html>"
        )
        body = html.encode(codec)
        if mode == "bom":
            body = b"\xef\xbb\xbf" + html.encode("utf-8")
        ctype = "text/html"
        if mode == "header":
            ctype = f"text/html; charset={codec}"
        elif mode == "wrong":
            # 声明 ISO-8859-1，实际是 codec（常见于配置错误的老站）
            ctype = "text/html; charset=iso-8859-1"
        return web.Response(body=body, headers={"Content-Type": ctype})

    # ---- 回显 / 请求方法 ----

    async def echo(self, request):
        self.record(request)
        body = await request.read()
        payload = {
            "method": request.method,
            "path": request.path,
            "raw_path": request.raw_path,
            "query": request.query_string,
            "headers": dict(request.headers),
            "cookies": dict(request.cookies),
            "body_len": len(body),
            "body_b64": base64.b64encode(body[:4096]).decode(),
            "body_sha": __import__("hashlib").sha256(body).hexdigest(),
        }
        resp = web.json_response(payload)
        resp.headers["X-Echo-Method"] = request.method
        return resp

    # ---- Cookie / 会话 ----

    async def setcookies(self, request):
        self.record(request)
        resp = web.Response(text=_html("cookies"), content_type="text/html")
        resp.set_cookie("a", "1", path="/")
        resp.set_cookie("b", "2", path="/cookies/sub")
        resp.set_cookie("c", "3", path="/", expires="Thu, 01 Jan 1970 00:00:00 GMT")
        resp.set_cookie("d", "4", path="/", max_age=0)
        resp.set_cookie("e", "5", path="/", httponly=True)
        resp.set_cookie("f", "6", path="/", expires="Sat, 01 Jan 2000 00:00:00 GMT")
        return resp

    async def show_cookies(self, request):
        self.record(request)
        return web.json_response({"cookies": dict(request.cookies)})

    async def login(self, request):
        self.record(request)
        form = await request.post()
        if form.get("user") == "alice" and form.get("password") == "secret":
            resp = web.json_response({"login": "ok"})
            resp.set_cookie("session", "tok-alice", path="/", httponly=True)
            return resp
        return web.json_response({"login": "denied"}, status=403)

    async def private(self, request):
        self.record(request)
        if request.cookies.get("session") == "tok-alice":
            return web.Response(text=_html("welcome alice"), content_type="text/html")
        return web.Response(status=401, text=_html("login required"))


# ---------------------------------------------------------------------------
# 最小 HTTP 代理：绝对 URI 转发 + CONNECT 隧道；非本机主机名当作"虚拟主机"直接应答
# ---------------------------------------------------------------------------


class MiniProxy:
    LOCAL_HOSTS = ("127.0.0.1", "localhost")

    def __init__(self) -> None:
        self.requests: List[dict] = []
        self._lock = threading.Lock()

    def log(self, **entry) -> None:
        with self._lock:
            self.requests.append(entry)

    def snapshot(self) -> List[dict]:
        with self._lock:
            return list(self.requests)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            head = await reader.readuntil(b"\r\n\r\n")
        except (
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
            ConnectionError,
        ):
            writer.close()
            return
        lines = head.decode("latin-1").split("\r\n")
        method, target, _version = lines[0].split(" ", 2)
        headers = []
        for line in lines[1:]:
            if line:
                name, _, value = line.partition(":")
                headers.append((name.strip(), value.strip()))
        hmap = {k.lower(): v for k, v in headers}
        self.log(
            method=method,
            target=target,
            host=hmap.get("host"),
            proxy_auth=hmap.get("proxy-authorization"),
        )
        try:
            if method == "CONNECT":
                await self._tunnel(target, reader, writer)
            else:
                await self._forward(method, target, headers, hmap, reader, writer)
        except (ConnectionError, OSError, asyncio.IncompleteReadError):
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _tunnel(self, target, reader, writer):
        host, _, port = target.rpartition(":")
        up_reader, up_writer = await asyncio.open_connection(
            host.strip("[]"), int(port)
        )
        writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        await writer.drain()

        async def pipe(src, dst):
            try:
                while True:
                    data = await src.read(65536)
                    if not data:
                        break
                    dst.write(data)
                    await dst.drain()
            except (ConnectionError, OSError):
                pass
            finally:
                try:
                    dst.close()
                except Exception:
                    pass

        await asyncio.gather(pipe(reader, up_writer), pipe(up_reader, writer))

    async def _forward(self, method, target, headers, hmap, reader, writer):
        parts = urlsplit(target)
        body = b""
        if "content-length" in hmap:
            body = await reader.readexactly(int(hmap["content-length"]))
        host = parts.hostname or ""
        if host not in self.LOCAL_HOSTS:
            # 虚拟主机：IDN 等无法解析的域名由代理直接应答，回显代理看到的请求目标
            payload = json.dumps(
                {"via": "mini-proxy", "target": target, "host": hmap.get("host")}
            ).encode()
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                + f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode()
                + payload
            )
            await writer.drain()
            return
        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        up_reader, up_writer = await asyncio.open_connection(host, parts.port or 80)
        out = [f"{method} {path} HTTP/1.1"]
        for name, value in headers:
            lname = name.lower()
            if lname.startswith("proxy-") or lname == "connection":
                continue
            out.append(f"{name}: {value}")
        out.append("Via: 1.1 mini-proxy")
        out.append("Connection: close")
        up_writer.write(("\r\n".join(out) + "\r\n\r\n").encode("latin-1") + body)
        await up_writer.drain()
        while True:
            data = await up_reader.read(65536)
            if not data:
                break
            writer.write(data)
            await writer.drain()
        up_writer.close()


# ---------------------------------------------------------------------------
# 自签证书（openssl 生成：测试 CA + 由它签发的 localhost / 127.0.0.1 证书）
# ---------------------------------------------------------------------------


def make_test_certs(directory: str) -> Optional[dict]:
    """用 openssl 命令行生成测试 CA 与服务端证书；openssl 不可用时返回 None"""
    ca_cnf = os.path.join(directory, "ca.cnf")
    srv_ext = os.path.join(directory, "srv.ext")
    with open(ca_cnf, "w") as f:
        f.write(
            "[req]\ndistinguished_name=dn\nprompt=no\n[dn]\nCN=Crawlo Scenario Test CA\n"
            "[v3_ca]\nbasicConstraints=critical,CA:TRUE\n"
            "keyUsage=critical,keyCertSign,cRLSign\nsubjectKeyIdentifier=hash\n"
        )
    with open(srv_ext, "w") as f:
        f.write(
            "basicConstraints=CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n"
            "extendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost,IP:127.0.0.1\n"
            "authorityKeyIdentifier=keyid\nsubjectKeyIdentifier=hash\n"
        )
    p = lambda name: os.path.join(directory, name)  # noqa: E731
    cmds = [
        [
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-sha256",
            "-keyout", p("ca.key"), "-out", p("ca.pem"), "-days", "3",
            "-config", ca_cnf, "-extensions", "v3_ca",
        ],
        [
            "openssl", "req", "-newkey", "rsa:2048", "-nodes", "-sha256",
            "-keyout", p("srv.key"), "-out", p("srv.csr"), "-subj", "/CN=localhost",
        ],
        [
            "openssl", "x509", "-req", "-sha256", "-in", p("srv.csr"),
            "-CA", p("ca.pem"), "-CAkey", p("ca.key"), "-CAcreateserial",
            "-out", p("srv.pem"), "-days", "3", "-extfile", srv_ext,
        ],
    ]  # fmt: skip
    try:
        for cmd in cmds:
            subprocess.run(cmd, check=True, capture_output=True, timeout=60)
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None
    return {"ca": p("ca.pem"), "cert": p("srv.pem"), "key": p("srv.key")}


# ---------------------------------------------------------------------------
# 后台线程运行全部服务
# ---------------------------------------------------------------------------


class ServerThread:
    """在后台线程的事件循环中运行 mock 站点（HTTP / HTTPS）与代理"""

    def __init__(self, host: str = "127.0.0.1") -> None:
        # 故障注入路径会主动断开连接，服务端的"Error handling request"日志属预期，静音
        logging.getLogger("aiohttp.server").setLevel(logging.CRITICAL)
        logging.getLogger("aiohttp.access").setLevel(logging.CRITICAL)
        self.host = host
        self.site = FaultSite()
        self.proxy = MiniProxy()
        self.loop = asyncio.new_event_loop()
        self._runners: list = []
        self._servers: list = []
        self._thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self._thread.start()

    def _run(self, coro, timeout: float = 30):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def start_http(self, port: int, ssl_context: Optional[ssl.SSLContext] = None):
        async def go():
            runner = web.AppRunner(
                self.site.make_app(),
                handler_args={"max_line_size": 65536, "max_field_size": 65536},
                access_log=None,
                shutdown_timeout=0.5,
            )
            await runner.setup()
            site = web.TCPSite(
                runner, self.host, port, ssl_context=ssl_context, reuse_address=True
            )
            await site.start()
            self._runners.append(runner)

        self._run(go())

    def start_proxy(self, port: int):
        async def go():
            server = await asyncio.start_server(
                self.proxy.handle, self.host, port, reuse_address=True
            )
            self._servers.append(server)

        self._run(go())

    def stop(self):
        async def go():
            for server in self._servers:
                server.close()
            for runner in self._runners:
                try:
                    await asyncio.wait_for(runner.cleanup(), 3)
                except Exception:
                    pass

        try:
            self._run(go(), timeout=10)
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            self._thread.join(5)
