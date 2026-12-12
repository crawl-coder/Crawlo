"""
CORE-13：LEGACY_ENGINE 选择现有引擎或新运行时；新运行时对外接口与现有引擎相同
"""

import asyncio
import threading

import os

import pytest
from aiohttp import web

from crawlo import Request, Spider
from crawlo.core.engine import Engine
from crawlo.core.runtime import RuntimeEngine, build_engine, use_legacy_engine
from crawlo.settings.setting_manager import SettingManager


@pytest.mark.skipif(
    os.environ.get("CRAWLO_TEST_LEGACY_ENGINE", "").lower() in ("1", "true", "yes"),
    reason="旧引擎测试轮（CRAWLO_TEST_LEGACY_ENGINE=1）改写了默认值",
)
def test_default_is_runtime_engine():
    """1.8.0b1 起默认运行新运行时"""
    assert SettingManager().get_bool("LEGACY_ENGINE") is False
    assert use_legacy_engine(SettingManager()) is False
    assert use_legacy_engine(None) is False
    assert use_legacy_engine({"LEGACY_ENGINE": "true"}) is True
    assert use_legacy_engine({"LEGACY_ENGINE": "false"}) is False
    assert use_legacy_engine({"LEGACY_ENGINE": "garbage"}) is False


class _Crawler:
    def __init__(self, legacy):
        self.settings = SettingManager()
        self.settings.set("LEGACY_ENGINE", legacy)


@pytest.mark.parametrize("legacy,cls", [(True, Engine), (False, RuntimeEngine)])
def test_build_engine_selects_class(legacy, cls, monkeypatch):
    built = []
    monkeypatch.setattr(
        Engine, "__init__", lambda self, crawler, **kw: built.append(crawler)
    )
    engine = build_engine(_Crawler(legacy))
    assert type(engine) is cls
    assert isinstance(engine, Engine)  # 对外接口相同，isinstance 判断不受影响


def test_runtime_engine_exposes_engine_public_api():
    public = {n for n in dir(Engine) if not n.startswith("_")}
    assert public <= set(dir(RuntimeEngine))


@pytest.fixture(scope="module")
def site():
    async def page(request):
        i = int(request.match_info["i"])
        links = "".join(
            f'<a href="/p/{i * 2 + k}">x</a>' for k in (1, 2) if i * 2 + k < 15
        )
        return web.Response(
            text=f"<html><body>{links}</body></html>", content_type="text/html"
        )

    loop = asyncio.new_event_loop()
    app = web.Application()
    app.router.add_get("/p/{i}", page)
    runner = web.AppRunner(app)
    loop.run_until_complete(runner.setup())
    srv = web.TCPSite(runner, "127.0.0.1", 0)
    loop.run_until_complete(srv.start())
    port = srv._server.sockets[0].getsockname()[1]
    t = threading.Thread(target=loop.run_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{port}"
    loop.call_soon_threadsafe(loop.stop)
    t.join(5)


@pytest.mark.parametrize("legacy", [True, False], ids=["legacy", "runtime"])
def test_same_crawl_result_under_both_engines(site, legacy):
    from crawlo.crawler import CrawlerProcess

    seen = []
    engines = []

    class TreeSpider(Spider):
        name = f"core13_tree_{legacy}"

        def start_requests(self):
            yield Request(f"{site}/p/0")

        def parse(self, response):
            seen.append(response.url)
            engines.append(type(self.crawler.engine))
            for href in response.xpath("//a/@href").getall():
                yield Request(response.urljoin(href))

    settings = {
        "LEGACY_ENGINE": legacy,
        "LOG_LEVEL": "ERROR",
        "LOG_FILE": None,
        "DOWNLOAD_DELAY": 0,
        "QUEUE_TYPE": "memory",
        "FILTER_CLASS": "crawlo.filters.memory_filter.MemoryFilter",
    }
    asyncio.run(CrawlerProcess(SettingManager()).crawl(TreeSpider, settings=settings))
    assert len(set(seen)) == 15
    assert set(engines) == {Engine if legacy else RuntimeEngine}
