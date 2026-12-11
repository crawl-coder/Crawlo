"""
a2 性能剖析后的三处修复：
- Response.css() 使用 parsel 带缓存的 css2xpath（此前每次调用新建翻译器重新翻译）；
- AioHttpDownloader 只有发起过 HTTPS 请求时关闭才等待 0.25 秒（此前无条件等待）；
- SeedFeeder 成批产出种子（每 64 个让出一次事件循环；此前每个种子都让出，
  队列几乎一直为空，并发 32 时平均只有约 4 个请求在下载）。
"""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from crawlo import Request
from crawlo.http.response import Response


def test_css_translation_is_cached(monkeypatch):
    """走 parsel 共享翻译器（带实例级 lru_cache）；不再每次新建 HTMLTranslator"""
    import parsel.csstranslator as csstranslator

    created = []
    original_init = csstranslator.HTMLTranslator.__init__

    def counting_init(self, *a, **k):
        created.append(self)
        original_init(self, *a, **k)

    monkeypatch.setattr(csstranslator.HTMLTranslator, "__init__", counting_init)
    response = Response(
        "http://a.com/", body=b"<html><div class='x'><a href='/1'>1</a></div></html>"
    )
    for _ in range(5):
        assert response.css("div.x a::attr(href)").getall() == ["/1"]
    assert created == []


@pytest.mark.asyncio
async def test_aiohttp_close_does_not_wait_without_https():
    from crawlo.downloader.aiohttp_downloader import AioHttpDownloader
    from crawlo.settings.setting_manager import SettingManager

    crawler = MagicMock()
    crawler.settings = SettingManager()
    downloader = AioHttpDownloader(crawler)
    downloader.open()
    started = time.monotonic()
    await downloader.close()
    assert time.monotonic() - started < 0.1

    downloader = AioHttpDownloader(crawler)
    downloader.open()
    downloader._used_ssl = True
    started = time.monotonic()
    await downloader.close()
    assert time.monotonic() - started >= 0.2  # HTTPS 仍等待传输优雅关闭


@pytest.mark.asyncio
async def test_seed_feeder_yields_in_batches(monkeypatch):
    from crawlo.core.runtime import seeds

    enqueued = []

    class Sink:
        async def enqueue(self, request, *, origin="seed", delay=0.0):
            enqueued.append(request)
            return True

    engine = SimpleNamespace(
        running=True,
        scheduler=None,
        request_sink=Sink(),
        _start_requests_source=iter(Request(f"http://a.com/{i}") for i in range(200)),
        _start_requests_is_async=False,
        _request_available=asyncio.Event(),
        logger=MagicMock(),
        _mark_seed_error=lambda: None,
    )
    yields = []
    real_sleep = asyncio.sleep

    async def counting_sleep(delay, *args):
        yields.append(delay)
        await real_sleep(delay)

    monkeypatch.setattr(seeds.asyncio, "sleep", counting_sleep)
    await seeds.SeedFeeder(engine, 0.5).run()
    assert len(enqueued) == 200
    assert len(yields) <= 4  # 每 64 个种子让出一次（此前 200 次）
