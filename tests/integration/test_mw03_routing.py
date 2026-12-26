"""
MW-03 路由矩阵（方案 3.3 表）：404 / 503 / handle_httpstatus_* / 其他中间件忽略请求 /
callback 异常 / process_exception 吞掉异常，在 LEGACY_RESPONSE_PASSTHROUGH 两种取值下的去向
"""

import asyncio
import threading

import pytest
from aiohttp import web

from crawlo import Request, Spider
from crawlo.http.exceptions import HttpError, IgnoreRequestError
from crawlo.settings.setting_manager import SettingManager

RESULTS = {}


class IgnoreInResponseMiddleware:
    """在 process_response 中忽略 /ignore 的响应"""

    @classmethod
    def create_instance(cls, crawler):
        return cls()

    def process_response(self, request, response, spider):
        if response.url.endswith("/ignore"):
            raise IgnoreRequestError("ignored by test middleware")
        return response


class SwallowMiddleware:
    """对 /refused 的下载异常返回 True：中间件自行处理，请求静默结束"""

    @classmethod
    def create_instance(cls, crawler):
        return cls()

    def process_exception(self, request, exc, spider):
        if "swallow" in request.url:
            return True
        return None


@pytest.fixture(scope="module")
def site():
    async def page(request):
        code = request.match_info["code"]
        status = int(code) if code.isdigit() else 200
        return web.Response(
            status=status, text="<html></html>", content_type="text/html"
        )

    loop = asyncio.new_event_loop()
    app = web.Application()
    app.router.add_get("/s/{code}", page)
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


def _run(base, *, legacy, passthrough, spider_codes=None):
    routes = {}
    stats = {}

    class Matrix(Spider):
        name = f"mw03_{legacy}_{passthrough}_{bool(spider_codes)}"
        if spider_codes is not None:
            handle_httpstatus_list = spider_codes

        def start_requests(self):
            for key, url, meta in [
                ("ok", f"{base}/s/200", {}),
                ("404", f"{base}/s/404", {}),
                ("503", f"{base}/s/503", {}),
                ("404_meta_all", f"{base}/s/404?all", {"handle_httpstatus_all": True}),
                (
                    "404_meta_list",
                    f"{base}/s/404?list",
                    {"handle_httpstatus_list": [404]},
                ),
                ("ignore", f"{base}/s/ignore", {}),
                ("cb_error", f"{base}/s/200?cb_error", {}),
                ("swallow", "http://127.0.0.1:9/swallow", {}),
            ]:
                meta = {**meta, "key": key}
                yield Request(url, meta=meta, errback=self.on_error, dont_filter=True)

        def parse(self, response):
            routes[response.meta["key"]] = "callback"
            if response.meta["key"] == "cb_error":
                raise ValueError("callback boom")

        def spider_closed(self):
            stats.update(self.crawler.stats.get_stats())

        def on_error(self, failure):
            key = failure.request.meta["key"]
            if key == "cb_error":
                routes[key] = "callback+errback"
            else:
                routes[key] = f"errback:{type(failure.value).__name__}"

    async def go():
        from crawlo.crawler import CrawlerProcess

        await CrawlerProcess(SettingManager()).crawl(
            Matrix,
            settings={
                "LEGACY_ENGINE": legacy,
                "LEGACY_RESPONSE_PASSTHROUGH": passthrough,
                "LOG_LEVEL": "CRITICAL",
                "LOG_FILE": None,
                "QUEUE_TYPE": "memory",
                "FILTER_CLASS": "crawlo.filters.memory_filter.MemoryFilter",
                "DOWNLOAD_DELAY": 0,
                "MAX_RETRY_TIMES": 0,
                "MIDDLEWARES": {
                    f"{__name__}.IgnoreInResponseMiddleware": 690,
                    f"{__name__}.SwallowMiddleware": 50,
                },
            },
        )

    asyncio.run(go())
    return routes, stats


@pytest.mark.parametrize("legacy", [True, False], ids=["legacy", "runtime"])
def test_default_passthrough(site, legacy):
    routes, _ = _run(site, legacy=legacy, passthrough=True)
    assert routes["ok"] == "callback"
    assert routes["404"] == "callback"  # 1.7 行为保留（另有每状态码一次 WARNING）
    assert routes["503"] == "callback"
    assert routes["404_meta_all"] == "callback"
    assert routes["404_meta_list"] == "callback"
    # 其他中间件在 process_response 忽略请求：errback（此前被吞掉、照样进 callback）
    assert routes["ignore"] == "errback:IgnoreRequestError"
    assert routes["cb_error"] == "callback+errback"
    assert (
        "swallow" not in routes
    )  # process_exception 吞掉异常：callback / errback 都不调


@pytest.mark.parametrize("legacy", [True, False], ids=["legacy", "runtime"])
def test_strict_routing_to_errback(site, legacy):
    routes, stats = _run(site, legacy=legacy, passthrough=False)
    assert routes["ok"] == "callback"
    assert routes["404"] == "errback:HttpError"
    assert routes["503"] == "errback:HttpError"
    assert routes["404_meta_all"] == "callback"
    assert routes["404_meta_list"] == "callback"
    assert routes["ignore"] == "errback:IgnoreRequestError"
    assert "swallow" not in routes
    if not legacy:
        assert stats.get("response_filtered/404") == 1
        assert stats.get("response_filtered/503") == 1
        assert stats.get("spider_exceptions/ValueError") == 1
        # 忽略 / 过滤 / 回调异常都不计为下载异常
        assert not stats.get("downloader/exception_count")


def test_strict_mode_retries_before_routing_to_errback(site):
    """严格模式下 503 先按 RETRY_HTTP_CODES 重试，重试耗尽后才交给 errback"""
    from collections import Counter

    hits = Counter()

    class Retry503(Spider):
        name = "mw03_retry503"

        def start_requests(self):
            yield Request(f"{site}/s/503", errback=self.on_error, dont_filter=True)

        def parse(self, response):
            hits["callback"] += 1

        def on_error(self, failure):
            hits[type(failure.value).__name__] += 1

        def spider_closed(self):
            hits["received"] = self.crawler.stats.get_value("response_received_count")

    async def go():
        from crawlo.crawler import CrawlerProcess

        await CrawlerProcess(SettingManager()).crawl(
            Retry503,
            settings={
                "LEGACY_ENGINE": False,
                "LEGACY_RESPONSE_PASSTHROUGH": False,
                "LOG_LEVEL": "CRITICAL",
                "LOG_FILE": None,
                "QUEUE_TYPE": "memory",
                "FILTER_CLASS": "crawlo.filters.memory_filter.MemoryFilter",
                "DOWNLOAD_DELAY": 0,
                "MAX_RETRY_TIMES": 1,
            },
        )

    asyncio.run(go())
    assert hits["received"] == 2  # 原请求 + 1 次重试
    assert hits["HttpError"] == 1 and hits["callback"] == 0


def test_spider_handle_httpstatus_list(site):
    routes, _ = _run(site, legacy=False, passthrough=False, spider_codes=[404])
    assert routes["404"] == "callback"
    assert routes["503"] == "errback:HttpError"


def test_http_error_is_ignore_request_subclass():
    error = HttpError(type("R", (), {"status": 418})())
    assert isinstance(error, IgnoreRequestError)
    assert error.status == 418 and error.response.status == 418
