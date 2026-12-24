# -*- coding: UTF-8 -*-
"""
SCN-C 场景测试用的本地 mock 站点（aiohttp，可多进程 SO_REUSEPORT）
================================================================

记录每个 URL 被请求的次数（按进程写入 ``<state-dir>/counts.<pid>.json``，周期性 + 退出时落盘），
由测试侧合并后判断"不重不漏"。

路由（任意路由都支持 ``?d=<毫秒>`` 延迟响应）：

- ``/t/<i>?n=<总数>&f=<扇出>``：树形页面，链接到子页 ``i*f+1 .. i*f+f``（< n）；
- ``/s/<i>``：叶子页面（无链接）；
- ``/fail/<i>``：总是 500；
- ``/flaky/<i>?k=<次数>``：前 k 次 500，之后 200；
- ``/sw/<i>``：``/__switch?on=1`` 时 500、``on=0`` 时 200（默认 500，仅单进程）；
- ``/rl/<i>``：叶子页面，另记录请求时间戳（测速率）；
- ``/big?mb=<大小>``：超大 HTML（内容缓存，按大小生成一次）；
- ``/links?n=<个数>&p=<前缀>``：一页 n 个链接，链接为 ``<前缀><序号>``；
- 代理形式（absolute-form）请求：计数键带上目标主机名，用于"大量不同域名"场景。

用法::

    python mock_site.py --port 19310 --state-dir /tmp/x [--procs 4]
"""

import argparse
import asyncio
import json
import multiprocessing as mp
import os
import signal
import socket
import sys
import time
from collections import Counter

_BIG_CACHE: dict = {}
_LINKS_CACHE: dict = {}


def _page(title: str, links=()) -> bytes:
    parts = [f"<html><head><title>{title}</title></head><body><h1>{title}</h1>"]
    parts.append("<p>" + ("lorem ipsum " * 20) + "</p><div class='item'>")
    for href in links:
        parts.append(f"<a href='{href}'>{href}</a>")
    parts.append("</div></body></html>")
    return "".join(parts).encode()


def _big_page(mb: float) -> bytes:
    key = round(mb, 3)
    if key not in _BIG_CACHE:
        chunk = (
            "<div class='row'><span>" + "x" * 80 + "</span><a href='/s/0'>s</a></div>\n"
        )
        n = int(mb * 1024 * 1024 / len(chunk)) + 1
        body = "<html><head><title>big</title></head><body>" + chunk * n
        _BIG_CACHE[key] = (body + "</body></html>").encode()
    return _BIG_CACHE[key]


def _links_page(n: int, prefix: str) -> bytes:
    key = (n, prefix)
    if key not in _LINKS_CACHE:
        links = (f"<a href='{prefix}{i}'>l{i}</a>" for i in range(n))
        body = "<html><head><title>links</title></head><body>" + "".join(links)
        _LINKS_CACHE[key] = (body + "</body></html>").encode()
    return _LINKS_CACHE[key]


class State:
    def __init__(self, state_dir: str, port: int):
        self.state_dir = state_dir
        self.port = port
        self.counts: Counter = Counter()
        self.flaky: Counter = Counter()
        self.rl_times: list = []
        self.hosts: set = set()
        self.dirty = False
        self.inflight = 0
        self.max_inflight = 0
        self.switch_fail = True

    def dump(self) -> None:
        path = os.path.join(self.state_dir, f"counts.{os.getpid()}.json")
        tmp = path + ".tmp"
        data = {
            "counts": self.counts,
            "rl_times": self.rl_times,
            "max_inflight": self.max_inflight,
            "hosts": len(self.hosts),
        }
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
        self.dirty = False


def build_app(state: State):
    from aiohttp import web

    local_hosts = {"127.0.0.1", "localhost", None, ""}

    @web.middleware
    async def track(request, handler):
        host = request.url.host
        if host not in local_hosts:
            key = f"{host}{request.path_qs}"
            state.hosts.add(host)
        else:
            key = request.path_qs
        state.counts[key] += 1
        state.dirty = True
        state.inflight += 1
        state.max_inflight = max(state.max_inflight, state.inflight)
        try:
            delay = request.query.get("d")
            if delay:
                await asyncio.sleep(float(delay) / 1000.0)
            return await handler(request)
        finally:
            state.inflight -= 1
            state.dirty = True  # 处理器里追加的数据（如 rl_times）也要落盘

    def html(body: bytes, status: int = 200):
        return web.Response(body=body, status=status, content_type="text/html")

    async def tree(request):
        i = int(request.match_info["i"])
        n = int(request.query.get("n", "0"))
        f = int(request.query.get("f", "0"))
        extra = {k: v for k, v in request.query.items() if k not in ("n", "f")}
        suffix = "".join(f"&{k}={v}" for k, v in extra.items())
        links = [
            f"/t/{c}?n={n}&f={f}{suffix}"
            for c in range(i * f + 1, i * f + f + 1)
            if c < n
        ]
        return html(_page(f"t{i}", links))

    async def leaf(request):
        return html(_page(f"s{request.match_info['i']}"))

    async def fail(request):
        return html(b"<html>boom</html>", status=500)

    async def flaky(request):
        key = request.path
        k = int(request.query.get("k", "1"))
        state.flaky[key] += 1
        if state.flaky[key] <= k:
            return html(b"<html>flaky</html>", status=500)
        return html(_page(f"flaky{request.match_info['i']}"))

    async def switch(request):
        # /sw/<i>：开关打开时 500（死信场景：先失败进死信，关掉开关后重放成功）
        if state.switch_fail:
            return html(b"<html>switch</html>", status=500)
        return html(_page(f"sw{request.match_info['i']}"))

    async def set_switch(request):
        state.switch_fail = request.query.get("on", "1") == "1"
        return web.Response(text=str(state.switch_fail))

    async def rl(request):
        state.rl_times.append(time.time())
        return html(_page(f"rl{request.match_info['i']}"))

    async def big(request):
        mb = float(request.query.get("mb", "1"))
        return html(_big_page(mb))

    async def links(request):
        n = int(request.query.get("n", "10"))
        prefix = request.query.get("p", "/s/")
        return html(_links_page(n, prefix))

    async def health(request):
        return web.Response(text="ok")

    async def fallback(request):
        # 代理形式请求的 path 也走这里之外的具体路由；未知路径返回叶子页
        return html(_page("fallback"))

    app = web.Application(middlewares=[track], client_max_size=1024**2)
    app.router.add_get("/t/{i}", tree)
    app.router.add_get("/s/{i}", leaf)
    app.router.add_get("/fail/{i}", fail)
    app.router.add_get("/flaky/{i}", flaky)
    app.router.add_get("/rl/{i}", rl)
    app.router.add_get("/sw/{i}", switch)
    app.router.add_get("/__switch", set_switch)
    app.router.add_get("/big", big)
    app.router.add_get("/links", links)
    app.router.add_get("/__health", health)
    app.router.add_get("/{tail:.*}", fallback)
    return app


def _serve(port: int, state_dir: str, sock_fd=None) -> None:
    from aiohttp import web

    try:
        import uvloop  # pragma: no cover

        uvloop.install()
    except Exception:  # nosec B110
        pass

    state = State(state_dir, port)
    app = build_app(state)

    async def main():
        runner = web.AppRunner(app, access_log=None, handle_signals=False)
        await runner.setup()
        if sock_fd is not None:
            sock = socket.socket(fileno=sock_fd)
            site = web.SockSite(runner, sock, backlog=4096)
        else:
            site = web.TCPSite(runner, "127.0.0.1", port, backlog=4096, reuse_port=True)
        await site.start()
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        state.dump()
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                pass
            if state.dirty:
                state.dump()
        state.dump()
        await runner.cleanup()

    asyncio.run(main())


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--procs", type=int, default=1)
    args = parser.parse_args(argv)
    os.makedirs(args.state_dir, exist_ok=True)
    if args.procs <= 1:
        _serve(args.port, args.state_dir)
        return 0
    # 多进程：父进程绑定监听 socket，子进程共享（macOS 的 SO_REUSEPORT 不做负载均衡，
    # 共享同一个 listen socket 由内核在 accept 上分发）
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", args.port))
    sock.listen(4096)
    sock.set_inheritable(True)
    ctx = mp.get_context("fork")
    procs = [
        ctx.Process(target=_serve, args=(args.port, args.state_dir, sock.fileno()))
        for _ in range(args.procs)
    ]
    for p in procs:
        p.start()

    def _stop(*_):
        for p in procs:
            if p.is_alive():
                os.kill(p.pid, signal.SIGTERM)

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    for p in procs:
        p.join()
    return 0


if __name__ == "__main__":
    sys.exit(main())
