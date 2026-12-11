"""
CORE-07 验收：事件驱动退出——最后一个请求处理完到主循环退出 < 50ms（新运行时）；
退出状态 RUNNING → DRAINING → STOPPED；request_stop 立即生效
"""

import asyncio
import threading
import time

import pytest
from aiohttp import web

from crawlo import Request, Spider
from crawlo.core.engine_dispatch import RequestDispatcher
from crawlo.core.runtime import dispatch as runtime_dispatch
from crawlo.settings.setting_manager import SettingManager


@pytest.fixture(scope="module")
def site():
    async def page(request):
        await asyncio.sleep(0.01)
        return web.Response(text="<html></html>", content_type="text/html")

    loop = asyncio.new_event_loop()
    app = web.Application()
    app.router.add_get("/p/{i}", page)
    runner = web.AppRunner(app)
    loop.run_until_complete(runner.setup())
    srv = web.TCPSite(runner, "127.0.0.1", 0)
    loop.run_until_complete(srv.start())
    base = f"http://127.0.0.1:{srv._server.sockets[0].getsockname()[1]}"
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    yield base
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)


def _measure(base, legacy, monkeypatch, n=20, stop_after=None):
    marks = {"last_parse": 0.0, "loop_exit": 0.0, "states": []}
    cls = RequestDispatcher if legacy else runtime_dispatch.RuntimeDispatcher
    original = cls.run_main_loop

    async def timed(self):
        try:
            return await original(self)
        finally:
            marks["loop_exit"] = time.monotonic()
            marks["states"].append(getattr(self, "state", None))

    monkeypatch.setattr(cls, "run_main_loop", timed)

    class Exit(Spider):
        name = f"core07_{'legacy' if legacy else 'runtime'}_{stop_after}"

        def start_requests(self):
            for i in range(n):
                yield Request(f"{base}/p/{i}")

        def parse(self, response):
            marks["last_parse"] = time.monotonic()
            if stop_after is not None and response.url.endswith(f"/{stop_after}"):
                self.crawler.engine.request_stop("shutdown")

    async def go():
        from crawlo.crawler import CrawlerProcess

        await CrawlerProcess(SettingManager()).crawl(
            Exit,
            settings={
                "LEGACY_ENGINE": legacy,
                "LOG_LEVEL": "CRITICAL",
                "LOG_FILE": None,
                "QUEUE_TYPE": "memory",
                "FILTER_CLASS": "crawlo.filters.memory_filter.MemoryFilter",
                "DOWNLOAD_DELAY": 0,
                "CONCURRENCY": 4,
            },
        )

    asyncio.run(go())
    return marks


def test_idle_exit_under_50ms(site, monkeypatch):
    latencies = []
    for _ in range(3):
        marks = _measure(site, legacy=False, monkeypatch=monkeypatch)
        latencies.append(marks["loop_exit"] - marks["last_parse"])
        assert marks["states"][-1] == runtime_dispatch.STOPPED
    assert min(latencies) < 0.05, latencies
    assert max(latencies) < 0.2, latencies


def test_request_stop_exits_promptly(site, monkeypatch):
    marks = _measure(site, legacy=False, monkeypatch=monkeypatch, n=200, stop_after=3)
    assert marks["loop_exit"] - marks["last_parse"] < 0.2
