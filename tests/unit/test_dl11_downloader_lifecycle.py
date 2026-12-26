"""
DL-11：下载器生命周期——aopen()、close() 模板方法（只执行一次、置 _closed）、
idle() 由基类统一判断（子类覆盖告警）、DOWNLOADER_CLOSE_TIMEOUT
"""

import asyncio
from unittest.mock import MagicMock

import pytest

from crawlo.downloader import DownloaderBase
from crawlo.settings.setting_manager import SettingManager


def _crawler():
    crawler = MagicMock()
    crawler.settings = SettingManager()
    return crawler


class _Recording(DownloaderBase):
    def __init__(self, crawler):
        super().__init__(crawler)
        self.closes = 0

    async def download(self, request):
        return None

    async def close(self):  # 不调用 super().close()
        self.closes += 1
        self.logger = None  # 模拟内置下载器关闭时清空引用


def test_default_aopen_calls_open(monkeypatch):
    downloader = _Recording(_crawler())
    calls = []
    monkeypatch.setattr(downloader, "open", lambda: calls.append("open"))
    asyncio.run(downloader.aopen())
    assert calls == ["open"]


def test_close_runs_once_and_marks_closed():
    downloader = _Recording(_crawler())

    async def go():
        await downloader.close()
        await downloader.close()  # 第二次直接返回（此前会因引用已清空而报错）

    asyncio.run(go())
    assert downloader.closes == 1
    assert downloader._closed is True
    with pytest.raises(RuntimeError):
        downloader.open()  # 已关闭的下载器不能重新打开


def test_builtin_protocol_downloaders_use_base_idle():
    from crawlo.downloader.aiohttp_downloader import AioHttpDownloader
    from crawlo.downloader.httpx_downloader import HttpXDownloader

    assert "idle" not in AioHttpDownloader.__dict__
    assert "idle" not in HttpXDownloader.__dict__
    assert AioHttpDownloader.idle is DownloaderBase.idle


def test_user_idle_override_warns():
    with pytest.warns(DeprecationWarning, match="idle"):

        class Custom(DownloaderBase):
            __module__ = "user_project.downloaders"

            async def download(self, request):
                return None

            def idle(self):
                return True


def test_close_timeout_setting_default():
    assert SettingManager().get_float("DOWNLOADER_CLOSE_TIMEOUT") == 30.0
