"""
CORE-06 验收：同一个混合输出的爬虫，两种引擎处理的 Item 集合一致；
新运行时不经 Processor 队列（Processor 计数为 0，输出由 OutputHandler 当场处理）
"""

import asyncio
import threading

import pytest
from aiohttp import web

from crawlo import Item, Request, Spider
from crawlo.items.exceptions import ItemDiscard
from crawlo.settings.setting_manager import SettingManager

COLLECTED = {}
PROCESSORS = {}


class CollectPipeline:
    @classmethod
    def from_crawler(cls, crawler):
        return cls()

    async def process_item(self, item, spider):
        if item.get("drop"):
            raise ItemDiscard("drop")
        COLLECTED.setdefault(spider.name, []).append(dict(item))
        PROCESSORS[spider.name] = spider.crawler.engine.processor
        return item


@pytest.fixture(scope="module")
def site():
    async def page(request):
        if request.match_info["i"] == "missing":
            return web.Response(status=404)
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


def _spider(base, spider_name):
    class Mixed(Spider):
        name = spider_name

        def start_requests(self):
            yield Request(f"{base}/p/root")

        def parse(self, response):
            yield {"kind": "sync-dict"}
            yield Item(kind="sync-item")
            yield {"kind": "dropped", "drop": True}
            yield Request(f"{base}/p/a", callback=self.parse_async_gen)
            yield Request(f"{base}/p/b", callback=self.parse_coro_list)
            yield Request(f"{base}/p/c", callback=self.parse_return_dict)
            yield Request(
                "http://127.0.0.1:9/refused",
                callback=self.parse_never,
                errback=self.on_error,
            )

        async def parse_async_gen(self, response):
            for i in range(3):
                yield {"kind": "async", "i": i, "depth": response.meta.get("depth")}

        async def parse_coro_list(self, response):
            return [
                {"kind": "coro-list", "i": 0},
                "ignored",
                Item(kind="coro-list", i=1),
            ]

        def parse_return_dict(self, response):
            return {"kind": "return-dict"}

        def parse_never(self, response):
            yield {"kind": "never"}

        def on_error(self, failure):
            return [{"kind": "errback"}]

    return Mixed


def _crawl(base, legacy):
    name = f"core06_{'legacy' if legacy else 'runtime'}"
    COLLECTED.pop(name, None)
    holder = {}

    async def go():
        await SettingManager_process().crawl(
            _spider(base, name),
            settings={
                "LEGACY_ENGINE": legacy,
                "LOG_LEVEL": "CRITICAL",
                "LOG_FILE": None,
                "QUEUE_TYPE": "memory",
                "FILTER_CLASS": "crawlo.filters.memory_filter.MemoryFilter",
                "DOWNLOAD_DELAY": 0,
                "MAX_RETRY_TIMES": 0,
                "ALLOWED_RESPONSE_CODES": [],
                "PIPELINES": [f"{__name__}.CollectPipeline"],
            },
        )
        holder["processor"] = PROCESSORS.get(name)

    asyncio.run(go())
    return sorted(COLLECTED.get(name, []), key=lambda d: sorted(d.items())), holder


def SettingManager_process():
    from crawlo.crawler import CrawlerProcess

    return CrawlerProcess(SettingManager())


def test_same_items_under_both_engines(site):
    legacy_items, legacy_holder = _crawl(site, legacy=True)
    runtime_items, holder = _crawl(site, legacy=False)
    assert legacy_holder["processor"]._processed_count > 0
    assert holder["processor"]._processed_count == 0  # 新运行时不经 Processor 队列
    kinds = sorted(d["kind"] for d in runtime_items)
    assert "sync-dict" in kinds and "errback" in kinds and "dropped" not in kinds
    assert kinds.count("async") == 3
    assert runtime_items == legacy_items
