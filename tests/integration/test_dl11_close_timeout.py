"""
DL-11 端到端：新运行时 await 下载器的 aopen()；DOWNLOADER_CLOSE_TIMEOUT 对两种引擎生效
（此前现有引擎写死 5 秒）
"""

import asyncio
import time

import pytest

from crawlo import Request, Spider
from crawlo.downloader.aiohttp_downloader import AioHttpDownloader
from crawlo.settings.setting_manager import SettingManager
from tests.integration.test_core07_exit import site  # noqa: F401

EVENTS = []


class SlowCloseDownloader(AioHttpDownloader):
    async def aopen(self):
        await asyncio.sleep(0)
        EVENTS.append("aopen")
        self.open()

    async def close(self):
        EVENTS.append("close-start")
        await asyncio.sleep(3)
        EVENTS.append("close-done")
        await super().close()


@pytest.mark.parametrize("legacy", [True, False], ids=["legacy", "runtime"])
def test_close_timeout_and_aopen(site, legacy):  # noqa: F811
    EVENTS.clear()

    class One(Spider):
        name = f"dl11_{legacy}"

        def start_requests(self):
            yield Request(f"{site}/p/1")

        def parse(self, response):
            pass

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
                "DOWNLOADER": f"{__name__}.SlowCloseDownloader",
                "DOWNLOADER_CLOSE_TIMEOUT": 0.3,
            },
        )

    started = time.monotonic()
    asyncio.run(go())
    elapsed = time.monotonic() - started
    assert "close-start" in EVENTS and "close-done" not in EVENTS
    assert elapsed < 2.5, elapsed  # 没有等满 3 秒（也不是旧的写死 5 秒）
    if not legacy:
        assert EVENTS[0] == "aopen"  # 新运行时 await aopen()
