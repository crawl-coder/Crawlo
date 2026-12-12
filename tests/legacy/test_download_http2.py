"""
TEST-11 开关矩阵：DOWNLOAD_HTTP2 两种取值的行为用例

False（默认，旧行为）：协议请求按 HTTP/1.1 走默认协议下载器，非 Hybrid 下载器照常启动；
True（新行为）：HybridDownloader 把协议请求路由到支持 HTTP/2 的下载器；不支持 HTTP/2 的
非 Hybrid 下载器在启动时报错（DL-12）。单请求 meta['http2'] 可覆盖。
"""

from types import SimpleNamespace

import pytest

from crawlo import Request
from crawlo.downloader import http2_enabled
from crawlo.settings.setting_manager import SettingManager


def _crawler(**settings):
    s = SettingManager()
    for k, v in settings.items():
        s.set(k, v)
    return SimpleNamespace(settings=s, spider=None, stats=None, middleware_manager=None)


def _hybrid(**settings):
    from crawlo.downloader.hybrid_downloader import HybridDownloader

    downloader = HybridDownloader(_crawler(**settings))
    downloader.middleware = object()  # 只测下载器本身，不创建中间件管理器
    return downloader


def test_false_old_value_keeps_http1_routing():
    hybrid = _hybrid(DOWNLOAD_HTTP2=False)
    assert http2_enabled(hybrid.crawler.settings) is False
    assert hybrid._wants_http2(Request("https://a.com/")) is False
    # 单请求仍可显式打开
    assert hybrid._wants_http2(Request("https://a.com/", meta={"http2": True}))


async def test_false_old_value_non_hybrid_starts_without_http2_check():
    from crawlo.downloader.aiohttp_downloader import AioHttpDownloader

    crawler = _crawler(
        DOWNLOAD_HTTP2=False, DOWNLOADER="crawlo.downloader.AioHttpDownloader"
    )
    downloader = AioHttpDownloader(crawler)
    downloader.middleware = object()
    downloader.open()  # 不因 HTTP/2 能力报错
    await downloader.close()


def test_true_new_value_routes_protocol_requests_to_http2():
    hybrid = _hybrid(DOWNLOAD_HTTP2=True)
    assert http2_enabled(hybrid.crawler.settings) is True
    assert hybrid._wants_http2(Request("https://a.com/")) is True
    assert not hybrid._wants_http2(Request("https://a.com/", meta={"http2": False}))


def test_true_new_value_non_hybrid_without_http2_fails_at_startup():
    from crawlo.downloader.aiohttp_downloader import AioHttpDownloader

    crawler = _crawler(
        DOWNLOAD_HTTP2=True, DOWNLOADER="crawlo.downloader.AioHttpDownloader"
    )
    downloader = AioHttpDownloader(crawler)
    with pytest.raises(RuntimeError, match="不支持 HTTP/2"):
        downloader.open()
