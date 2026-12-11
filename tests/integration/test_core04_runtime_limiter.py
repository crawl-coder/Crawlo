"""
CORE-04 验收（新运行时，LEGACY_ENGINE=False）：
- 任意时刻在途 ≤ CONCURRENCY；
- 同域名两次请求开始的间隔 ≥ DOWNLOAD_DELAY；
- 20 个域名、DOWNLOAD_DELAY=0.5、CONCURRENCY=8：吞吐 ≥ 36 req/s（理论上限 40；
  现有引擎因延迟占槽约 16 req/s）；
- 每请求一个任务。
"""

import asyncio
import threading
import time
from collections import defaultdict

import pytest
from aiohttp import web

from crawlo import Request, Spider
from crawlo.settings.setting_manager import SettingManager


class _Site:
    def __init__(self, handle_seconds=0.05):
        self.handle_seconds = handle_seconds
        self.inflight = 0
        self.peak = 0
        self.starts = defaultdict(list)  # slot -> [start times]
        self.lock = threading.Lock()

    async def page(self, request):
        slot = request.query.get("slot", "default")
        with self.lock:
            self.inflight += 1
            self.peak = max(self.peak, self.inflight)
            self.starts[slot].append(time.monotonic())
        try:
            await asyncio.sleep(self.handle_seconds)
            return web.Response(
                text="<html><title>t</title></html>", content_type="text/html"
            )
        finally:
            with self.lock:
                self.inflight -= 1


@pytest.fixture
def site():
    state = _Site()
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
    yield state
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)


def _crawl(site, urls_and_slots, **settings):
    class LimiterSpider(Spider):
        name = "core04_limiter"

        def start_requests(self):
            for i, slot in urls_and_slots:
                meta = {"download_slot": slot} if slot else {}
                q = f"?slot={slot}" if slot else ""
                yield Request(f"{site.base}/p/{i}{q}", meta=meta, dont_filter=True)

        def parse(self, response):
            pass

    base = {
        "LEGACY_ENGINE": False,
        "LOG_LEVEL": "ERROR",
        "LOG_FILE": None,
        "QUEUE_TYPE": "memory",
        "FILTER_CLASS": "crawlo.filters.memory_filter.MemoryFilter",
        "DOWNLOAD_DELAY": 0,
        "RANDOMNESS": False,  # 间隔断言需要确定的延迟（默认 0.5–1.5 倍随机，与 1.7 相同）
    }
    base.update(settings)
    started = time.monotonic()
    asyncio.run(CrawlerProcess_crawl(LimiterSpider, base))
    return time.monotonic() - started


async def CrawlerProcess_crawl(spider_cls, settings):
    from crawlo.crawler import CrawlerProcess

    await CrawlerProcess(SettingManager()).crawl(spider_cls, settings=settings)


def test_inflight_never_exceeds_concurrency(site):
    _crawl(site, [(i, None) for i in range(60)], CONCURRENCY=4)
    assert sum(len(v) for v in site.starts.values()) == 60
    assert 3 <= site.peak <= 4


def test_same_domain_interval_at_least_delay(site):
    _crawl(site, [(i, "one") for i in range(6)], CONCURRENCY=8, DOWNLOAD_DELAY=0.2)
    times = sorted(site.starts["one"])
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert len(times) == 6
    assert min(gaps) >= 0.18


def test_many_domains_with_delay_reach_throughput(site):
    """20 个域名、延迟 0.5s、并发 8：等待延迟不占槽，吞吐接近理论上限 40 req/s"""
    per_slot = 8
    work = [(i * 20 + s, f"s{s}") for i in range(per_slot) for s in range(20)]
    elapsed = _crawl(site, work, CONCURRENCY=8, DOWNLOAD_DELAY=0.5)
    total = sum(len(v) for v in site.starts.values())
    assert total == len(work)
    # 用服务端首尾请求时间计算速率（排除启动与关闭开销）
    all_starts = sorted(t for v in site.starts.values() for t in v)
    rate = (total - 1) / (all_starts[-1] - all_starts[0])
    assert rate >= 36, f"{rate:.1f} req/s（总耗时 {elapsed:.1f}s）"
    for times in site.starts.values():
        times.sort()
        assert min(b - a for a, b in zip(times, times[1:])) >= 0.45


def _block_rate(site, **settings):
    """一个列表页的回调按域名成片产出 20 个域名 × 10 个子请求；返回服务端观测的子请求速率。

    用回调产出（而不是 start_requests）：子请求直接入队；种子生成在 CORE-05 之前
    仍沿用现有引擎的生成水位（队列只保持约 20 个），无法形成成片排列的队列。
    """
    work = [(s * 10 + i, f"s{s}") for s in range(20) for i in range(10)]

    class BlockSpider(Spider):
        name = "core11_block"

        def start_requests(self):
            yield Request(f"{site.base}/p/0?slot=seed", meta={"download_slot": "seed"})

        def parse(self, response):
            if "seed" in response.url:
                for i, slot in work:
                    yield Request(
                        f"{site.base}/p/{i}?slot={slot}",
                        meta={"download_slot": slot},
                        dont_filter=True,
                        callback=self.parse_leaf,
                    )

        def parse_leaf(self, response):
            pass

    base = {
        "LEGACY_ENGINE": False,
        "LOG_LEVEL": "ERROR",
        "LOG_FILE": None,
        "QUEUE_TYPE": "memory",
        "FILTER_CLASS": "crawlo.filters.memory_filter.MemoryFilter",
        "RANDOMNESS": False,
        "CONCURRENCY": 8,
        "DOWNLOAD_DELAY": 0.5,
    }
    base.update(settings)
    asyncio.run(CrawlerProcess_crawl(BlockSpider, base))
    starts = sorted(t for slot, v in site.starts.items() if slot != "seed" for t in v)
    assert len(starts) == len(work)
    return (len(starts) - 1) / (starts[-1] - starts[0])


def test_block_ordered_domains_not_blocked_by_window(site):
    """成片排列（CORE-11 / QUE-16）：同域名请求连在一起时，内存队列跳过已饱和的域名，
    预取窗口不被一个域名占满。等待总量上限压到 40 以复现队头阻塞（不跳过时约 8 req/s）"""
    rate = _block_rate(site, CONCURRENCY_PER_DOMAIN=1, LIMITER_MAX_WAITING=40)
    assert rate >= 30, f"{rate:.1f} req/s"
