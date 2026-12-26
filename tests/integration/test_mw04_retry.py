"""
MW-04 重试：
- inline（1.8 默认）+ 新运行时：退避期间释放并发槽，其他请求照常下载（此前在槽内 sleep）；
- requeue + 新运行时：副本带 _not_before 重新入队，RETRY_PRIORITY 决定它相对其他请求的先后；
- requeue + 现有引擎：告警并按 inline 执行（重试照常发生）；
- MAX_RETRY_TIMES > 5 时不再在第 6 次重试处失败（[05 B3]）。
"""

import asyncio
import threading
import time
from collections import defaultdict
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web

from crawlo import Request, Spider
from crawlo.settings.setting_manager import SettingManager


class _Site:
    def __init__(self):
        self.hits = defaultdict(int)
        self.log = []  # (path, time)

    async def page(self, request):
        key = request.match_info["key"]
        self.hits[key] += 1
        self.log.append((key, time.monotonic()))
        await asyncio.sleep(0.05)
        if key.startswith("flaky") and self.hits[key] == 1:
            return web.Response(status=503)
        return web.Response(text="<html></html>", content_type="text/html")


@pytest.fixture
def site():
    state = _Site()
    loop = asyncio.new_event_loop()
    app = web.Application()
    app.router.add_get("/p/{key}", state.page)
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


def _crawl(site, n_other, **settings):
    class Retry(Spider):
        name = "mw04_retry"

        def start_requests(self):
            yield Request(f"{site.base}/p/flaky", priority=10)  # 先出队
            for i in range(n_other):
                yield Request(f"{site.base}/p/other{i}")

        def parse(self, response):
            pass

    async def go():
        from crawlo.crawler import CrawlerProcess

        await CrawlerProcess(SettingManager()).crawl(
            Retry,
            settings={
                "LOG_LEVEL": "CRITICAL",
                "LOG_FILE": None,
                "QUEUE_TYPE": "memory",
                "FILTER_CLASS": "crawlo.filters.memory_filter.MemoryFilter",
                "DOWNLOAD_DELAY": 0,
                "CONCURRENCY": 1,
                "MAX_RETRY_TIMES": 2,
                **settings,
            },
        )

    asyncio.run(go())
    return [key for key, _ in site.log]


def test_inline_backoff_releases_slot(site):
    order = _crawl(site, 5, LEGACY_ENGINE=False, RETRY_QUEUE_MODE="inline")
    assert order.count("flaky") == 2
    first, second = [i for i, k in enumerate(order) if k == "flaky"]
    # 并发 1：flaky 退避 1 秒期间，其他 5 个请求用掉了这个槽
    assert second - first == 6, order


def test_inline_backoff_holds_slot_in_legacy_engine(site):
    order = _crawl(site, 5, LEGACY_ENGINE=True, RETRY_QUEUE_MODE="inline")
    first, second = [i for i, k in enumerate(order) if k == "flaky"]
    assert second - first == 1, order  # 现有引擎：槽内 sleep，其他请求等着（行为不变）


@pytest.mark.parametrize("retry_priority,expect_last", [(-100, True), (100, False)])
def test_requeue_respects_retry_priority(site, retry_priority, expect_last):
    # 40 个其他请求 × 50ms ≈ 2 秒，长于 1 秒的退避：重试副本的位置只取决于 RETRY_PRIORITY
    order = _crawl(
        site,
        40,
        LEGACY_ENGINE=False,
        RETRY_QUEUE_MODE="requeue",
        RETRY_PRIORITY=retry_priority,
    )
    assert order.count("flaky") == 2
    second = len(order) - 1 - order[::-1].index("flaky")
    if expect_last:
        assert second == len(order) - 1, order
    else:
        assert second < len(order) - 5, order


def test_requeue_falls_back_to_inline_in_legacy_engine(site, caplog):
    order = _crawl(site, 3, LEGACY_ENGINE=True, RETRY_QUEUE_MODE="requeue")
    assert order.count("flaky") == 2


@pytest.mark.asyncio
async def test_retry_depth_limit_covers_max_retry_times():
    """MAX_RETRY_TIMES=7：第 6 次及以后的重试不再因固定深度上限 5 失败（[05 B3]）"""
    from crawlo.middleware.middleware_manager import MiddlewareManager

    crawler = MagicMock()
    crawler.settings = SettingManager()
    crawler.settings.set("MAX_RETRY_TIMES", 7)
    crawler.settings.set("MIDDLEWARES", [])
    manager = MiddlewareManager(crawler)
    manager.backoff_hook = AsyncMock()
    manager._download = AsyncMock(return_value="response")
    request = Request(
        "http://a.com/x",
        meta={"retry_times": 6, "_retry_depth": 5, "retry_backoff": 0.5},
    )
    assert await manager._handle_request_result(request) == "response"
    manager.backoff_hook.assert_awaited_once_with(request, 0.5)
    request.meta["_retry_depth"] = 8
    with pytest.raises(RuntimeError, match="Maximum retry depth"):
        await manager._handle_request_result(request)
