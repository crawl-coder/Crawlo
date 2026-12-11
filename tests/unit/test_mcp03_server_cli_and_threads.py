# -*- coding: utf-8 -*-
"""MCP-03：同步浏览器调用走 asyncio.to_thread；crawlo-mcp 的 --transport/--host/--port。"""

import asyncio
import threading
import time
from unittest.mock import patch

import pytest

pytest.importorskip("mcp")
pytest.importorskip("aiohttp")

from crawlo.mcp import server  # noqa: E402
from crawlo.mcp.quick_fetcher import QuickFetcher  # noqa: E402


# ── CLI ────────────────────────────────────────────────────


@pytest.fixture
def restore_settings():
    host, port = server.mcp.settings.host, server.mcp.settings.port
    yield
    server.mcp.settings.host, server.mcp.settings.port = host, port


def test_main_defaults_to_stdio(restore_settings):
    with patch.object(server.mcp, "run") as run:
        server.main([])
    run.assert_called_once_with(transport="stdio")


@pytest.mark.parametrize("transport", ["sse", "streamable-http"])
def test_main_http_transports_apply_host_port(restore_settings, transport):
    with patch.object(server.mcp, "run") as run:
        server.main(["--transport", transport, "--host", "0.0.0.0", "--port", "9123"])
    run.assert_called_once_with(transport=transport)
    assert server.mcp.settings.host == "0.0.0.0"
    assert server.mcp.settings.port == 9123


def test_main_stdio_ignores_host_port(restore_settings):
    host, port = server.mcp.settings.host, server.mcp.settings.port
    with patch.object(server.mcp, "run") as run:
        server.main(["--host", "0.0.0.0", "--port", "9123"])
    run.assert_called_once_with(transport="stdio")
    assert (server.mcp.settings.host, server.mcp.settings.port) == (host, port)


def test_main_rejects_unknown_transport():
    with patch.object(server.mcp, "run") as run, pytest.raises(SystemExit):
        server.main(["--transport", "websocket"])
    run.assert_not_called()


# ── 同步浏览器调用不阻塞事件循环 ─────────────────────────────


class _FakeSetter:
    def __init__(self, page):
        self._page = page

    def cookie(self, name, value, url):
        self._page.cookies_set[name] = value


class _FakeWait:
    def doc_loaded(self):
        pass


class _FakePage:
    """模拟 DrissionPage：每个同步调用都阻塞一段时间并记录线程与并发度。"""

    BLOCK = 0.2

    def __init__(self):
        self.threads = set()
        self.active = 0
        self.max_active = 0
        self.cookies_set = {}
        self._lock = threading.Lock()
        self.set = _FakeSetter(self)
        self.wait = _FakeWait()
        self.url = "about:blank"
        self.html = ""
        self.quit_called = False

    def _block(self):
        self.threads.add(threading.get_ident())
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        time.sleep(self.BLOCK)
        with self._lock:
            self.active -= 1

    def get(self, url, timeout=None):
        self._block()
        self.url = url
        self.html = "<html><body>" + "x" * 100 + "</body></html>"

    def cookies(self):
        return [{"name": "sid", "value": "1"}]

    def run_js(self, script):
        self._block()
        return 42

    def get_screenshot(self, as_bytes="png"):
        self._block()
        return b"\x89PNG"

    def quit(self):
        self.quit_called = True


@pytest.fixture
def fetcher():
    with (
        patch.object(QuickFetcher, "_load_cookies"),
        patch.object(QuickFetcher, "_save_cookies"),
    ):
        f = QuickFetcher()
        page = _FakePage()
        with patch.object(QuickFetcher, "_new_stealth_page_sync", return_value=page):
            yield f, page


async def _ticks_during(coro):
    """运行 coro，同时统计事件循环里 ticker 的推进次数。"""
    ticks = 0
    done = False

    async def ticker():
        nonlocal ticks
        while not done:
            ticks += 1
            await asyncio.sleep(0.01)

    t = asyncio.create_task(ticker())
    try:
        result = await coro
    finally:
        done = True
        await t
    return result, ticks


def test_stealth_fetch_runs_off_loop(fetcher):
    f, page = fetcher

    async def go():
        return await _ticks_during(f.fetch("https://example.com/", mode="stealth"))

    result, ticks = asyncio.run(go())
    assert result.success, result.error
    assert result.cookies == {"sid": "1"}
    # 页面阻塞 0.2s，期间事件循环仍在推进（直接在循环里调用时 ticks≈1）
    assert ticks >= 5
    assert threading.get_ident() not in page.threads


def test_evaluate_and_screenshot_off_loop_and_serialized(fetcher):
    f, page = fetcher

    async def go():
        return await _ticks_during(
            asyncio.gather(
                f.evaluate("https://example.com/", "1+1", cookies={"a": "b"}),
                f.screenshot("https://example.com/"),
                f.fetch("https://example.com/", mode="stealth"),
            )
        )

    (js, png, res), ticks = asyncio.run(go())
    assert js == "42"
    assert png == b"\x89PNG"
    assert res.success
    assert page.cookies_set == {"a": "b"}
    assert ticks >= 10
    # 共享单个 Page：并发工具调用必须串行驱动它
    assert page.max_active == 1


def test_stealth_error_quits_browser(fetcher):
    f, page = fetcher

    def boom(*a, **kw):
        raise RuntimeError("browser crashed")

    page.run_js = boom

    async def go():
        return await f.evaluate("https://example.com/", "x")

    out = asyncio.run(go())
    assert out.startswith("Error: browser crashed")
    assert page.quit_called
    assert f._stealth_page is None
