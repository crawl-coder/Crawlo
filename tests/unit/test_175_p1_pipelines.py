#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""1.7.5：1.8 审计 P1 缺陷回归测试（管道 / 统计 / 检查点 / 日志）"""

import asyncio
import json
import logging
import sys
import types
from logging.handlers import TimedRotatingFileHandler
from unittest.mock import AsyncMock, Mock

import pytest

from crawlo import Request
from crawlo.settings.setting_manager import SettingManager


def _crawler(settings=None, spider_name="probe"):
    crawler = Mock()
    crawler.settings = SettingManager(settings or {})
    crawler.spider = types.SimpleNamespace(name=spider_name, custom_settings={})
    return crawler


# ---------------------------------------------------------------- PIPE-B2


@pytest.mark.asyncio
async def test_elasticsearch_init_registers_client(monkeypatch):
    """[PIPE-B2] ES 管道注册客户端时 resource_type=None 抛 AttributeError，管道无法启动"""
    from crawlo.pipelines.doc import elasticsearch as es_mod

    client = Mock()
    client.indices.exists = AsyncMock(return_value=True)
    client.close = AsyncMock()
    monkeypatch.setattr(es_mod, "ES_AVAILABLE", True)
    monkeypatch.setattr(
        es_mod, "AsyncElasticsearch", Mock(return_value=client), raising=False
    )

    pipeline = es_mod.ElasticsearchPipeline(_crawler())
    await pipeline._initialize_resources()

    await pipeline._resource_manager.cleanup_all()
    client.close.assert_awaited_once()


# ---------------------------------------------------------------- PIPE-B3


def test_mysql_dedup_from_crawler(monkeypatch):
    """[PIPE-B3] MySQLDedupPipeline.from_crawler 调用不存在的 settings.getint"""
    monkeypatch.setitem(sys.modules, "asyncmy", types.ModuleType("asyncmy"))
    monkeypatch.delitem(sys.modules, "crawlo.pipelines.dedup.mysql", raising=False)
    from crawlo.pipelines.dedup.mysql import MySQLDedupPipeline

    pipeline = MySQLDedupPipeline.from_crawler(_crawler({"MYSQL_PORT": "3307"}))
    assert pipeline.db_config["port"] == 3307


# ---------------------------------------------------------------- PIPE-B4


def test_memory_stats_backend_keys_have_no_prefix():
    """[PIPE-B4] 默认 STATS_PREFIX='crawlo' 时 get_stats() 返回 'crawlo:xxx'，收尾找不到 start_time 等键"""
    from crawlo.stats.backends import StatsBackendFactory

    backend = StatsBackendFactory.from_settings(
        SettingManager({"STATS_PREFIX": "crawlo"})
    )
    backend.set_value("start_time", "2026-01-01 00:00:00")
    backend.inc_value("item_successful_count", 2)

    stats = backend.get_stats()
    assert stats == {"start_time": "2026-01-01 00:00:00", "item_successful_count": 2}
    assert backend.get_value("item_successful_count") == 2


# ---------------------------------------------------------------- PIPE-B5


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["sql", "doc"])
async def test_add_to_batch_full_buffer_does_not_deadlock(kind):
    """[PIPE-B5] 缓冲区满时持 self._lock 调用 _flush_batch（内部再取锁）→ 死锁"""
    if kind == "doc":
        pytest.importorskip("pymongo")
        from crawlo.pipelines.doc.mongo import MongoPipeline

        pipeline = MongoPipeline(_crawler({"MONGO_USE_BATCH": True}))
        pipeline._do_batch_upsert = AsyncMock(return_value=2)
        writer = pipeline._do_batch_upsert
    else:
        pytest.importorskip("aiosqlite")
        from crawlo.pipelines.sql.sqlite import SQLitePipeline

        pipeline = SQLitePipeline(_crawler({"SQLITE_USE_BATCH": True}))
        pipeline._do_batch_insert_no_tx = AsyncMock(return_value=2)
        pipeline._do_batch_insert = AsyncMock(return_value=2)
        writer = (
            pipeline._do_batch_insert_no_tx
            if not pipeline.use_transaction
            else pipeline._do_batch_insert
        )

    pipeline.batch_size = 2
    pipeline.max_buffer_size = 2
    pipeline.batch_buffer = [{"n": 0}, {"n": 1}]

    await asyncio.wait_for(
        pipeline._add_to_batch({"n": 2}, Mock(name="spider")), timeout=2
    )

    writer.assert_awaited_once_with([{"n": 0}, {"n": 1}])
    assert pipeline.batch_buffer == [{"n": 2}]


# ---------------------------------------------------------------- PIPE-B7


def test_redis_stats_backend_uses_sync_client(monkeypatch):
    """[PIPE-B7] 工厂给同步的 RedisStatsBackend 传 redis.asyncio 客户端，写入全是未 await 的协程"""
    fakeredis = pytest.importorskip("fakeredis")
    import redis
    import redis.asyncio

    server = fakeredis.FakeServer()
    monkeypatch.setattr(
        redis, "from_url", lambda *a, **k: fakeredis.FakeRedis(server=server)
    )
    monkeypatch.setattr(
        redis.asyncio,
        "from_url",
        lambda *a, **k: fakeredis.aioredis.FakeRedis(server=server),
    )

    from crawlo.stats.backends import StatsBackendFactory

    backend = StatsBackendFactory.from_settings(
        SettingManager(
            {
                "STATS_BACKEND": "redis",
                "REDIS_URL": "redis://localhost:6379/0",
            }
        )
    )
    backend.inc_value("item_successful_count", 3)
    backend.set_value("spider_name", "probe")

    assert backend.get_value("item_successful_count") == 3
    assert backend.get_stats()["spider_name"] == "probe"


# ---------------------------------------------------------------- PIPE-B8


def test_checkpoint_restore_is_symmetric_with_save():
    """[PIPE-B8] 检查点恢复丢 query 参数、callback 回落 parse、优先级符号反转"""
    from crawlo import Spider
    from crawlo.checkpoint.manager import CheckpointManager
    from crawlo.utils.request.request_serializer import RequestSerializer

    class DetailSpider(Spider):
        name = "ckpt_probe"

        def parse(self, response):
            pass

        def parse_detail(self, response):
            pass

    spider = DetailSpider()
    original = Request(
        "http://e.com/list",
        params={"page": 3},
        callback=spider.parse_detail,
        priority=10,
    )
    # 保存端：scheduler.request_serializer + JSON 存储
    saved = json.loads(
        json.dumps(RequestSerializer().prepare_for_serialization(original))
    )
    snapshot = json.loads(json.dumps(saved))

    restored = CheckpointManager("ckpt_probe").restore_request(saved, spider)

    assert restored.url == original.url
    assert "page=3" in restored.url
    assert restored.callback.__name__ == "parse_detail"
    assert restored.priority == original.priority
    assert saved == snapshot  # 不修改调用方传入的 dict


# ---------------------------------------------------------------- PIPE-B9 / B10


@pytest.fixture
def _logging_reset():
    from crawlo.logging.factory import LoggerFactory
    from crawlo.logging.manager import LogManager

    LogManager().reset()
    LoggerFactory.clear_cache()
    yield
    LogManager().reset()
    LoggerFactory.clear_cache()


def _close_file_handlers(*names):
    for name in names:
        lg = logging.getLogger(name)
        for h in list(lg.handlers):
            if isinstance(h, TimedRotatingFileHandler):
                h.close()
                lg.removeHandler(h)


def test_log_levels_setting_takes_effect(_logging_reset):
    """[PIPE-B9] get_module_level 返回值被丢弃，logger 固定 DEBUG，LOG_LEVELS 无效"""
    from crawlo.logging import configure_logging
    from crawlo.logging.factory import LoggerFactory

    configure_logging(
        SettingManager(
            {
                "LOG_LEVEL": "INFO",
                "LOG_FILE": None,
                "LOG_LEVELS": {"p1probe.noisy": "ERROR"},
            }
        )
    )
    noisy = LoggerFactory.get_logger("p1probe.noisy.sub")
    normal = LoggerFactory.get_logger("p1probe.normal")

    assert not noisy.isEnabledFor(logging.WARNING)
    assert noisy.isEnabledFor(logging.ERROR)
    assert normal.isEnabledFor(logging.INFO)
    assert not normal.isEnabledFor(logging.DEBUG)  # DEBUG 在 logger 层短路


def test_log_file_level_lower_than_log_level_still_works(_logging_reset, tmp_path):
    """[PIPE-B9] 兼容：LOG_FILE_LEVEL 低于 LOG_LEVEL 时文件仍能收到低级别日志"""
    from crawlo.logging import configure_logging
    from crawlo.logging.factory import LoggerFactory

    configure_logging(
        SettingManager(
            {
                "LOG_LEVEL": "INFO",
                "LOG_FILE_LEVEL": "DEBUG",
                "LOG_FILE": str(tmp_path / "app.log"),
                "LOG_CONSOLE_ENABLED": False,
            }
        )
    )
    try:
        lg = LoggerFactory.get_logger("p1probe.filedebug")
        assert lg.isEnabledFor(logging.DEBUG)
    finally:
        _close_file_handlers("p1probe.filedebug")


def test_set_file_path_skips_third_party_loggers(_logging_reset, tmp_path):
    """[PIPE-B10] set_file_path 给进程内所有 logger（含 asyncio）都加文件 handler"""
    from crawlo.logging import configure_logging
    from crawlo.logging.factory import LoggerFactory
    from crawlo.logging.manager import LogManager

    configure_logging(
        SettingManager(
            {
                "LOG_FILE": str(tmp_path / "app.log"),
                "LOG_CONSOLE_ENABLED": False,
            }
        )
    )
    third_party = logging.getLogger("p1probe_thirdparty")
    try:
        own = LoggerFactory.get_logger("p1probe.own")
        assert LogManager().set_file_path(str(tmp_path / "app.worker-1.log"))

        own_files = [h for h in own.handlers if isinstance(h, TimedRotatingFileHandler)]
        assert [h.baseFilename for h in own_files] == [
            str(tmp_path / "app.worker-1.log")
        ]
        assert not any(
            isinstance(h, TimedRotatingFileHandler) for h in third_party.handlers
        )
        assert not any(
            isinstance(h, TimedRotatingFileHandler)
            for h in logging.getLogger("asyncio").handlers
        )
    finally:
        _close_file_handlers("p1probe.own", "p1probe_thirdparty", "asyncio")


# ---------------------------------------------------------------- PIPE-B12


@pytest.mark.asyncio
async def test_manager_close_calls_close_spider_on_resource_managed_pipeline():
    """[PIPE-B12] 有 _cleanup_resources 的管道，用户写的 close_spider 永不调用"""
    from crawlo.pipelines.base_pipeline import ResourceManagedPipeline
    from crawlo.pipelines.manager import PipelineManager

    calls = []

    class UserPipeline(ResourceManagedPipeline):
        async def _initialize_resources(self):
            pass

        async def _cleanup_resources(self):
            calls.append("cleanup")

        async def process_item(self, item, spider, **kwargs):
            return item

        async def close_spider(self, spider):
            calls.append("close_spider")

    crawler = _crawler()
    manager = PipelineManager.__new__(PipelineManager)
    manager.crawler = crawler
    manager.pipelines = [UserPipeline(crawler)]
    manager.methods = []
    manager._closed = False
    manager.logger = Mock()

    await manager.close()
    assert calls == ["close_spider", "cleanup"]


# ---------------------------------------------------------------- PIPE-B14


@pytest.mark.asyncio
@pytest.mark.parametrize("buffered", [False, True])
async def test_csv_rows_follow_header_order(tmp_path, buffered):
    """[PIPE-B14] CSV 表头取第一个 item，之后按各 item 自己的 values() 顺序写 → 错列"""
    import csv
    from crawlo.pipelines.file.csv import CsvPipeline

    out = tmp_path / "out.csv"
    pipeline = CsvPipeline(_crawler({"CSV_FILE": str(out), "CSV_USE_BUFFER": buffered}))
    spider = Mock()
    for item in ({"a": 1, "b": 2}, {"b": 4, "a": 3}, {"a": 5, "c": 9}):
        await pipeline.process_item(item, spider)
    await pipeline._cleanup_resources()
    await pipeline._resource_manager.cleanup_all()

    with open(out, newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    assert rows == [["a", "b"], ["1", "2"], ["3", "4"], ["5", ""]]


# ---------------------------------------------------------------- PIPE-B16


@pytest.mark.asyncio
async def test_mongo_collection_check_does_not_truth_test_database():
    """[PIPE-B16] `not self.db` 对 pymongo/motor Database 抛 NotImplementedError"""
    pytest.importorskip("pymongo")
    from crawlo.pipelines.doc.mongo import MongoPipeline

    class FakeDatabase:
        def __bool__(self):
            raise NotImplementedError(
                "Database objects do not implement truth value testing"
            )

        list_collection_names = AsyncMock(return_value=[])

    pipeline = MongoPipeline(_crawler())
    pipeline.client = object()
    pipeline.db = FakeDatabase()

    await pipeline._check_collection_exists()
    FakeDatabase.list_collection_names.assert_awaited_once()
