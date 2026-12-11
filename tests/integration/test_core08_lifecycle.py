"""
CORE-08 / MW-02 验收（新运行时）：
- 关闭顺序固定：中间件 → 管道 → 下载器 → 集群 → 调度器；
- 唯一的 MiddlewareManager：crawler.middleware_manager 与下载器（含 Hybrid 子下载器）共用同一个实例；
- 中间件的 open / close 钩子都被调用（[04 B21]）。
"""

import asyncio
import threading

import pytest
from aiohttp import web

from crawlo import Request, Spider
from crawlo.core.runtime.lifecycle import LifecycleStack
from crawlo.middleware.middleware_manager import MiddlewareManager
from crawlo.settings.setting_manager import SettingManager

EVENTS = []


class HookMiddleware:
    @classmethod
    def create_instance(cls, crawler):
        return cls()

    def open(self):
        EVENTS.append("mw.open")

    async def close(self):
        EVENTS.append("mw.close")

    async def process_request(self, request, spider):
        return None


@pytest.fixture(scope="module")
def site():
    async def page(request):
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


def _crawl(base, monkeypatch, legacy=False):
    EVENTS.clear()
    seen = {}
    created = []
    original_init = MiddlewareManager.__init__

    def counting_init(self, *a, **k):
        created.append(self)
        original_init(self, *a, **k)

    monkeypatch.setattr(MiddlewareManager, "__init__", counting_init)
    close_orders = []
    original_aclose = LifecycleStack.aclose

    async def spy_aclose(self):
        close_orders.append(self.close_order)
        return await original_aclose(self)

    monkeypatch.setattr(LifecycleStack, "aclose", spy_aclose)

    class One(Spider):
        name = f"core08_{legacy}"

        def start_requests(self):
            yield Request(f"{base}/p/1")

        def parse(self, response):
            engine = self.crawler.engine
            downloader = engine.downloader
            seen["shared"] = self.crawler.middleware_manager is downloader.middleware
            subs = getattr(downloader, "_downloaders", {})
            seen["subs_shared"] = all(
                d.middleware is downloader.middleware for d in subs.values()
            )
            seen["has_subs"] = bool(subs)

    async def go():
        from crawlo.crawler import CrawlerProcess

        await CrawlerProcess(SettingManager()).crawl(
            One,
            settings={
                "LEGACY_ENGINE": legacy,
                "LOG_LEVEL": "CRITICAL",
                "LOG_FILE": None,
                "QUEUE_TYPE": "memory",
                "FILTER_CLASS": "crawlo.filters.memory_filter.MemoryFilter",
                "DOWNLOAD_DELAY": 0,
                "DOWNLOADER": "crawlo.downloader.HybridDownloader",
                "MIDDLEWARES": [f"{__name__}.HookMiddleware"],
            },
        )

    asyncio.run(go())
    return seen, created, close_orders


def test_runtime_single_middleware_manager_and_close_order(site, monkeypatch):
    seen, created, close_orders = _crawl(site, monkeypatch)
    assert len(created) == 1  # Hybrid 及其子下载器共用唯一实例
    assert seen == {"shared": True, "subs_shared": True, "has_subs": True}
    assert EVENTS == ["mw.open", "mw.close"]  # open / close 钩子都被调用
    assert close_orders == [
        [
            "middleware_manager",
            "pipelines",
            "downloader.HybridDownloader",
            "cluster",
            "scheduler",
        ]
    ]


def test_legacy_engine_hybrid_no_longer_creates_extra_managers(site, monkeypatch):
    """MW-02 对现有引擎同样生效：Hybrid 子下载器不再各自创建 MiddlewareManager"""
    seen, created, _ = _crawl(site, monkeypatch, legacy=True)
    assert len(created) == 1
    assert seen["shared"] and seen["subs_shared"] and seen["has_subs"]
