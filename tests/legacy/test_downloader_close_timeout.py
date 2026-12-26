"""
TEST-11 开关矩阵：DOWNLOADER_CLOSE_TIMEOUT 两种取值的行为用例

此前关闭下载器的超时写死 5 秒（浏览器下载器来不及关闭会留下孤儿进程）；1.8 起由本配置决定
（默认 30 秒，DL-11）。超时只记录告警，不影响其他组件关闭。
为保持用例快速，用"小于 / 大于下载器关闭耗时"的两个取值验证该配置真正决定等待时长。
"""

import asyncio
import time
from unittest.mock import MagicMock

from crawlo.core.engine import Engine
from crawlo.settings.setting_manager import SettingManager


class _SlowCloseDownloader:
    """close() 需要 0.3 秒"""

    def __init__(self):
        self.events = []

    async def close(self):
        self.events.append("close-start")
        await asyncio.sleep(0.3)
        self.events.append("close-done")


async def _close_with_timeout(timeout):
    crawler = MagicMock()
    crawler.settings = SettingManager()
    crawler.settings.set("DOWNLOADER_CLOSE_TIMEOUT", timeout)
    engine = Engine(crawler)
    downloader = _SlowCloseDownloader()
    engine.downloader = downloader
    started = time.monotonic()
    await engine.close_spider()
    return downloader.events, time.monotonic() - started


async def test_timeout_shorter_than_close_abandons_downloader():
    """超时小于关闭耗时（相当于旧的写死上限不够用）：不等关闭完成即继续"""
    events, elapsed = await _close_with_timeout(0.05)
    assert events == ["close-start"]
    assert elapsed < 0.25


async def test_timeout_longer_than_close_waits_for_downloader():
    """超时足够（新默认 30 秒的语义）：等下载器关闭完成"""
    events, _ = await _close_with_timeout(2.0)
    assert events == ["close-start", "close-done"]
