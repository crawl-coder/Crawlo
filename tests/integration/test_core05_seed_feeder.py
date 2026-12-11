"""
CORE-05 验收（新运行时）：SeedFeeder 单一水位、子请求入队不阻塞
- SCHEDULER_MAX_QUEUE_SIZE=20 + 每页 50 个子请求：不丢、不卡（现有引擎在此场景会阻塞入队 / 丢请求，[01 B6]）；
- 只有种子时，队列长度不超过 上限 × SEED_QUEUE_WATERMARK；
- 种子按域名成片排列时，水位足够大，按域名出队（QUE-16）生效；
- 现有引擎的生成设置在新运行时下告警。
"""

import asyncio
import threading
import time
import warnings
from collections import defaultdict

import pytest
from aiohttp import web

from crawlo import Request, Spider
from crawlo.settings.setting_manager import SettingManager


class _Site:
    def __init__(self, handle_seconds=0.005):
        self.handle_seconds = handle_seconds
        self.starts = defaultdict(list)

    async def page(self, request):
        self.starts[request.query.get("slot", "default")].append(time.monotonic())
        await asyncio.sleep(self.handle_seconds)
        return web.Response(text="<html></html>", content_type="text/html")


def _serve(state):
    loop = asyncio.new_event_loop()
    app = web.Application()
    app.router.add_get("/p/{i}", state.page)
    runner = web.AppRunner(app)
    loop.run_until_complete(runner.setup())
    srv = web.TCPSite(runner, "127.0.0.1", 0)
    loop.run_until_complete(srv.start())
    state.base = f"http://127.0.0.1:{srv._server.sockets[0].getsockname()[1]}"
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    return loop, thread


@pytest.fixture
def site():
    state = _Site()
    loop, thread = _serve(state)
    yield state
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)


BASE = {
    "LEGACY_ENGINE": False,
    "LOG_LEVEL": "ERROR",
    "LOG_FILE": None,
    "QUEUE_TYPE": "memory",
    "FILTER_CLASS": "crawlo.filters.memory_filter.MemoryFilter",
    "DOWNLOAD_DELAY": 0,
    "RANDOMNESS": False,
}


def _run(spider_cls, timeout=60, **settings):
    from crawlo.crawler import CrawlerProcess

    stats = {}

    # 爬取结束后 crawler.stats 已被清理：在 spider_closed 钩子里取统计
    def spider_closed(self):
        stats.update(self.crawler.stats.get_stats())
        stats["_captured"] = True

    spider_cls.spider_closed = spider_closed

    async def go():
        process = CrawlerProcess(SettingManager())
        await process.crawl(spider_cls, settings={**BASE, **settings})

    asyncio.run(asyncio.wait_for(go(), timeout))
    return stats


def test_small_queue_many_children_no_loss_no_stall(site):
    leaves = []

    class FanOut(Spider):
        name = "core05_fanout"

        def start_requests(self):
            for p in range(10):
                yield Request(f"{site.base}/p/list{p}", callback=self.parse_list)

        def parse_list(self, response):
            for i in range(50):
                yield Request(f"{response.url}-{i}", callback=self.parse_leaf)

        def parse_leaf(self, response):
            leaves.append(response.url)

    started = time.monotonic()
    stats = _run(
        FanOut,
        SCHEDULER_MAX_QUEUE_SIZE=20,
        MEMORY_SCHEDULER_MAX_QUEUE_SIZE=20,
        CONCURRENCY=8,
    )
    assert len(leaves) == 500
    assert len(set(leaves)) == 500
    assert stats.get("_captured")
    assert not stats.get("scheduler/enqueue_dropped_count")
    assert time.monotonic() - started < 30


def test_seeds_respect_watermark(site, monkeypatch):
    from crawlo.queue.queue_manager import QueueManager

    peak = {"size": 0}
    original_put = QueueManager.put

    async def spy_put(self, request, *args, **kwargs):
        ok = await original_put(self, request, *args, **kwargs)
        peak["size"] = max(peak["size"], await self.size())
        return ok

    monkeypatch.setattr(QueueManager, "put", spy_put)

    class Seeds(Spider):
        name = "core05_seeds"

        def start_requests(self):
            for i in range(200):
                yield Request(f"{site.base}/p/{i}")

        def parse(self, response):
            pass

    site.handle_seconds = 0.02
    _run(
        Seeds,
        SCHEDULER_MAX_QUEUE_SIZE=40,
        MEMORY_SCHEDULER_MAX_QUEUE_SIZE=40,
        SEED_QUEUE_WATERMARK=0.5,
        CONCURRENCY=4,
    )
    assert sum(len(v) for v in site.starts.values()) == 200
    assert 10 <= peak["size"] <= 21  # 水位 40 × 0.5 = 20（含刚入队的那一个）


def test_block_ordered_seeds_use_domain_aware_dequeue(site):
    """种子按域名成片排列（20 域名 × 10），延迟 0.5、每域名并发 1：水位足够大时队列里有各域名的种子"""
    site.handle_seconds = 0.05

    class Block(Spider):
        name = "core05_block"

        def start_requests(self):
            for s in range(20):
                for i in range(10):
                    yield Request(
                        f"{site.base}/p/{s * 10 + i}?slot=s{s}",
                        meta={"download_slot": f"s{s}"},
                        dont_filter=True,
                    )

        def parse(self, response):
            pass

    _run(
        Block,
        CONCURRENCY=8,
        CONCURRENCY_PER_DOMAIN=1,
        DOWNLOAD_DELAY=0.5,
        LIMITER_MAX_WAITING=40,
    )
    starts = sorted(t for v in site.starts.values() for t in v)
    assert len(starts) == 200
    rate = (len(starts) - 1) / (starts[-1] - starts[0])
    assert rate >= 30, f"{rate:.1f} req/s"


def test_legacy_generation_settings_warn_in_runtime(site):
    class One(Spider):
        name = "core05_warn"

        def start_requests(self):
            yield Request(f"{site.base}/p/1")

        def parse(self, response):
            pass

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        _run(
            One,
            ENABLE_CONTROLLED_REQUEST_GENERATION=True,
            REQUEST_GENERATION_BATCH_SIZE=5,
        )
    messages = [
        str(w.message) for w in caught if issubclass(w.category, DeprecationWarning)
    ]
    assert any(
        "ENABLE_CONTROLLED_REQUEST_GENERATION" in m
        and "REQUEST_GENERATION_BATCH_SIZE" in m
        for m in messages
    )
