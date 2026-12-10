#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""1.7.5：1.8 审计发现的 P0 缺陷回归测试"""

from unittest.mock import AsyncMock, Mock

import pytest

from crawlo import Request


@pytest.mark.parametrize(
    "kwargs",
    [
        {"body": b"raw-bytes"},
        {"body": {"k": "v"}},
        {"body": "text-body"},
        {"json_body": {"j": 1}},
        {"form_data": {"f": "1"}},
    ],
)
def test_request_copy_keeps_body(kwargs):
    """Request.copy() 保留请求体：重试 / Cloudflare 绕过 / 代理降级都用它生成副本，
    此前原始 body 一律被丢弃，POST 重试发出空请求"""
    original = Request("http://example.com/api", method="POST", **kwargs)
    clone = original.copy()
    assert clone.body == original.body and clone.body
    assert clone.method == "POST"
    assert clone.headers.get("Content-Type") == original.headers.get("Content-Type")


@pytest.mark.asyncio
async def test_mongo_batch_flush_writes_buffered_docs():
    """MONGO_USE_BATCH=True 时批量刷新必须写入缓冲区中的文档，此前每批都被静默丢弃"""
    pytest.importorskip("pymongo")
    from crawlo.pipelines.doc.mongo import MongoPipeline
    from crawlo.settings.setting_manager import SettingManager

    crawler = Mock()
    crawler.settings = SettingManager({"MONGO_USE_BATCH": True, "MONGO_BATCH_SIZE": 3})
    pipeline = MongoPipeline(crawler)
    pipeline._do_batch_upsert = AsyncMock(return_value=3)
    docs = [{"n": i} for i in range(3)]
    pipeline.batch_buffer = list(docs)

    await pipeline._flush_batch(Mock(name="spider"))

    pipeline._do_batch_upsert.assert_awaited_once_with(docs)
    assert pipeline.batch_buffer == []


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["next_request", "next_request_blocking"])
async def test_scheduler_restores_callback_on_both_paths(method):
    """分布式阻塞取请求也要恢复回调，此前 next_request_blocking 跳过恢复，请求被 spider.parse 处理"""
    from crawlo import Spider
    from crawlo.core.scheduling.task_scheduler import Scheduler
    from crawlo.utils.request.request_serializer import RequestSerializer

    class DetailSpider(Spider):
        name = "callback_restore_probe"

        def parse(self, response):
            pass

        def parse_detail(self, response):
            pass

    spider = DetailSpider()
    # 模拟经过 Redis 队列：序列化成 dict 再还原，回调只剩 meta 里的方法名
    queued = Request.from_dict(
        Request("http://example.com/d", callback=spider.parse_detail).to_dict()
    )
    assert queued.callback is None

    scheduler = Scheduler.__new__(Scheduler)
    scheduler.crawler = Mock(spider=spider)
    scheduler.request_serializer = RequestSerializer()
    scheduler.logger = Mock()
    scheduler.queue_manager = Mock()
    scheduler.queue_manager.get = AsyncMock(return_value=queued)
    scheduler.queue_manager.get_blocking = AsyncMock(return_value=queued)

    request = await getattr(scheduler, method)()
    assert request.callback.__name__ == "parse_detail"


def test_stream_compact_format_keeps_headers_and_cookies():
    """Stream 默认精简格式保留显式请求头与 Cookie，此前分布式请求丢失 Authorization 等"""
    from crawlo.queue.backends.redis_stream import RedisStreamQueue

    queue = RedisStreamQueue(
        redis_url="redis://unused", project_name="p", spider_name="s"
    )
    request = Request(
        "http://example.com/api",
        headers={"Authorization": "Bearer t", "Referer": "http://r/"},
        cookies={"sid": "abc"},
    )

    restored = queue._deserialize_request(queue._serialize_request(request))

    assert restored.headers.get("Authorization") == "Bearer t"
    assert restored.headers.get("Referer") == "http://r/"
    assert restored.cookies == {"sid": "abc"}


@pytest.mark.skipif(__import__("sys").platform == "win32", reason="POSIX 进程模型")
def test_browser_cleanup_only_kills_own_descendants(tmp_path):
    """浏览器清理只终止本进程启动的子孙进程，不再 pkill -f chrome 误杀用户与其他爬虫的浏览器"""
    import subprocess
    import sys
    import time

    from crawlo.downloader._process_cleanup import kill_descendant_browsers

    sleeper = [sys.executable, "-c", "import time; time.sleep(30)"]
    own = subprocess.Popen(sleeper + ["fake-chromium-own"])
    # 由已退出的 sh 后台启动 → 被系统接管，不是本进程的子孙
    pid_file = tmp_path / "foreign.pid"
    subprocess.run(
        [
            "sh",
            "-c",
            f'"{sys.executable}" -c "import time; time.sleep(30)" fake-chromium-foreign & echo $! > {pid_file}',
        ],
        check=True,
    )
    foreign_pid = int(pid_file.read_text().strip())
    try:
        killed = kill_descendant_browsers(patterns=("fake-chromium",))
        own.wait(timeout=5)
        time.sleep(0.2)
        assert killed == 1
        assert own.returncode is not None  # 自己启动的被终止
        import os

        os.kill(foreign_pid, 0)  # 外部进程仍存活（不存在会抛异常）
    finally:
        import os
        import signal

        for pid in (own.pid, foreign_pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("redis://:secret@h:6379/0", "redis://:***@h:6379/0"),
        ("redis://user:p%40ss@h:6379/0", "redis://user:***@h:6379/0"),
        (
            "mongodb://u:pw@a:1,b:2/db?authSource=admin",
            "mongodb://u:***@a:1,b:2/db?authSource=admin",
        ),
        ("redis://h:6379/0", "redis://h:6379/0"),
    ],
)
def test_redact_url(raw, expected):
    """日志中的 Redis URL / Mongo URI 不再包含密码"""
    from crawlo.utils.redact import redact_url

    assert redact_url(raw) == expected


@pytest.mark.asyncio
async def test_mcp_cookies_scoped_per_host(tmp_path, monkeypatch):
    """MCP fetch 只发送属于目标主机的 Cookie，持久化文件权限 0600；此前所有站点的 Cookie 发给任意 URL"""
    import os
    import stat

    from crawlo.mcp import quick_fetcher as qf

    monkeypatch.setattr(qf, "_COOKIE_FILE", str(tmp_path / "mcp_cookies_v2.json"))
    fetcher = qf.QuickFetcher()
    sent = []

    async def fake_basic(url, timeout, cookies, headers):
        sent.append((url, dict(cookies)))
        response = Mock(status=200, headers={}, body=b"<html></html>")
        response.cookies = {"sid": "secret"} if "a.example.com" in url else {}
        return response

    monkeypatch.setattr(fetcher, "_fetch_basic", fake_basic)
    for url in (
        "https://a.example.com/login",
        "https://other.test/",
        "https://sub.a.example.com/",
        "https://evil-a.example.com.attacker.test/",
    ):
        await fetcher.fetch(url, format="html")

    by_url = dict(sent)
    assert by_url["https://other.test/"] == {}
    assert by_url["https://sub.a.example.com/"] == {"sid": "secret"}
    assert by_url["https://evil-a.example.com.attacker.test/"] == {}
    mode = stat.S_IMODE(os.stat(qf._COOKIE_FILE).st_mode)
    assert mode == 0o600


def test_stats_prefixed_keys_legacy_switch():
    """统计输出默认不带前缀；LEGACY_STATS_PREFIXED_KEYS=True 恢复 1.7.4 的带前缀键名"""
    from crawlo.stats.backends import StatsBackendFactory

    def stats_keys(**overrides):
        backend = StatsBackendFactory.from_settings(
            {"STATS_BACKEND": "memory", "STATS_PREFIX": "crawlo", **overrides}
        )
        backend.inc_value("item_successful_count")
        return set(backend.get_stats())

    assert stats_keys() == {"item_successful_count"}
    assert stats_keys(LEGACY_STATS_PREFIXED_KEYS=True) == {
        "crawlo:item_successful_count"
    }


def test_default_accept_encoding_matches_installed_decoders(monkeypatch):
    """未安装 Brotli 时默认请求头不声明 br：此前站点返回 br 内容时默认下载器（aiohttp）每个请求都失败"""
    import importlib
    import importlib.util

    from crawlo.settings import default_settings

    real_find_spec = importlib.util.find_spec

    def reload_with(available):
        def fake(name, *a, **kw):
            if name in ("brotli", "brotlicffi"):
                return object() if available else None
            return real_find_spec(name, *a, **kw)

        monkeypatch.setattr(importlib.util, "find_spec", fake)
        return importlib.reload(default_settings).DEFAULT_REQUEST_HEADERS[
            "Accept-Encoding"
        ]

    try:
        assert "br" not in reload_with(False)
        assert reload_with(True) == "gzip, deflate, br"
    finally:
        monkeypatch.setattr(importlib.util, "find_spec", real_find_spec)
        importlib.reload(default_settings)
