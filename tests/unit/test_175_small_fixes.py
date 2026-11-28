#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""1.7.5 收尾检查中发现的小问题回归测试"""
import threading
from unittest.mock import Mock, patch

import pytest
from yarl import URL

from crawlo import Request


def test_request_meta_with_uncopyable_object_falls_back_to_shallow_copy():
    """meta 含不可深拷贝对象（锁、连接等）时降级为浅拷贝，此前抛 NameError"""
    lock = threading.Lock()
    request = Request("http://example.com/", meta={"lock": lock, "n": 1})
    assert request.meta["lock"] is lock
    assert request.meta["n"] == 1


@pytest.mark.asyncio
async def test_queue_full_raise_policy_raises_original_error():
    """ENQUEUE_FULL_POLICY='raise' 时抛出 QueueFullTimeout 本身，此前裸 raise 会变成 RuntimeError"""
    from crawlo.core.scheduling.task_scheduler import Scheduler
    from crawlo.queue.exceptions import QueueFullTimeout

    scheduler = Scheduler.__new__(Scheduler)
    error = QueueFullTimeout("q", 1.0, 10, 10)
    with pytest.raises(QueueFullTimeout) as exc:
        await scheduler._handle_queue_full_timeout(error, Mock(url="http://example.com/"), "raise")
    assert exc.value is error


@pytest.mark.asyncio
async def test_aiohttp_session_keeps_cookies_for_ip_hosts():
    """aiohttp 默认 CookieJar 丢弃 IP 站点的 Cookie；默认下载器改为 aiohttp 后需与 httpx 行为一致"""
    from crawlo.downloader.aiohttp_downloader import AioHttpDownloader
    from crawlo.settings.setting_manager import SettingManager

    crawler = Mock()
    crawler.settings = SettingManager()
    downloader = AioHttpDownloader(crawler)
    from crawlo.downloader import DownloaderBase
    with patch.object(DownloaderBase, "open", lambda self: None):  # 跳过基类中间件初始化
        downloader.open()
    try:
        jar = downloader.session.cookie_jar
        jar.update_cookies({"sid": "abc"}, URL("http://127.0.0.1:8080/"))
        assert "sid" in jar.filter_cookies(URL("http://127.0.0.1:8080/x"))
    finally:
        await downloader.session.close()


@pytest.mark.asyncio
async def test_stats_record_written_when_dir_configured(tmp_path):
    """STATS_RECORD_DIR 设置后爬取结束写入统计记录（crawlo stats 读取），此前从未写入"""
    import json

    from crawlo import Spider
    from crawlo.crawler import CrawlerProcess

    class StatsProbe(Spider):
        name = "stats_record_probe"

        def start_requests(self):
            return []

    await CrawlerProcess().crawl(
        StatsProbe, settings={"LOG_LEVEL": "ERROR", "STATS_RECORD_DIR": str(tmp_path)}
    )

    records = list(tmp_path.glob("stats_record_probe_*.json"))
    assert len(records) == 1
    data = json.loads(records[0].read_text(encoding="utf-8"))
    assert data["spider"] == "stats_record_probe"
    assert isinstance(data["stats"], dict) and data["stats"]
