# -*- coding: utf-8 -*-
"""STAB-03：SQL 管道写入失败可见

此前插入失败（未建表、列不匹配、连接断开）时：逐条写入只抛 ``ItemDiscard``（管理器记 DEBUG），
没有 ERROR；批量写入失败超过降级阈值时整批丢弃且不计数，批量遇到"可跳过"错误（如一行重复）
时整批静默丢弃；SQLite 管道日志谎称"首次 INSERT 时自动建表"。
"""

import logging
import types
from collections import defaultdict
from unittest.mock import AsyncMock, Mock

import pytest

from crawlo.items.exceptions import ItemDiscard
from crawlo.settings.setting_manager import SettingManager

pytest.importorskip("aiosqlite")

from crawlo.pipelines.sql.sqlite import SQLitePipeline  # noqa: E402

SECRET = "s3cr3t-value-should-not-be-logged"


class _Stats:
    def __init__(self):
        self.values = defaultdict(int)

    def inc_value(self, key, count=1, start=0):
        self.values[key] += count

    def get_value(self, key, default=None):
        return self.values.get(key, default)


class _ListHandler(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def messages(self, level):
        return [r.getMessage() for r in self.records if r.levelno == level]


def _pipeline(tmp_path, **settings):
    base = {
        "SQLITE_PATH": str(tmp_path),
        "SQLITE_DB": "stab03",
        "SQLITE_TABLE": "missing_table",
        "SQLITE_EXECUTE_RETRY_DELAY": 0,
    }
    base.update(settings)
    crawler = Mock()
    crawler.settings = SettingManager(base)
    crawler.spider = types.SimpleNamespace(name="probe", custom_settings={})
    crawler.stats = _Stats()
    pipeline = SQLitePipeline(crawler)
    handler = _ListHandler()
    logger = logging.getLogger(f"stab03.{id(pipeline)}")
    logger.handlers = [handler]
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    pipeline.logger = logger
    return pipeline, handler, crawler.stats


@pytest.mark.asyncio
async def test_single_insert_missing_table_logs_error_and_counts(tmp_path):
    pipeline, log, stats = _pipeline(tmp_path)
    spider = pipeline.crawler.spider
    try:
        await pipeline.open_spider(spider)
        with pytest.raises(ItemDiscard):
            await pipeline.process_item({"title": SECRET}, spider)
    finally:
        await pipeline._close_pool(pipeline.pool)

    errors = log.messages(logging.ERROR)
    assert errors, "写入失败应记 ERROR"
    assert any("missing_table" in m for m in errors)
    assert any("no such table" in m for m in errors)
    assert not any(SECRET in m for r in log.records for m in [r.getMessage()])
    assert stats.get_value("sqlite/failed") == 1


@pytest.mark.asyncio
async def test_sqlite_missing_table_warning_does_not_claim_auto_create(tmp_path):
    pipeline, log, _ = _pipeline(tmp_path)
    try:
        await pipeline.open_spider(pipeline.crawler.spider)
    finally:
        await pipeline._close_pool(pipeline.pool)
    warnings = " ".join(log.messages(logging.WARNING))
    assert "missing_table" in warnings
    assert "auto-create" not in warnings.lower()
    assert "auto create" not in warnings.lower()


@pytest.mark.asyncio
async def test_batch_insert_missing_table_counts_every_item(tmp_path):
    pipeline, log, stats = _pipeline(
        tmp_path, SQLITE_USE_BATCH=True, SQLITE_BATCH_SIZE=3
    )
    spider = pipeline.crawler.spider
    try:
        await pipeline.open_spider(spider)
        for i in range(3):
            await pipeline.process_item({"title": f"{SECRET}-{i}"}, spider)
    finally:
        await pipeline._close_pool(pipeline.pool)

    errors = log.messages(logging.ERROR)
    assert errors
    assert any("missing_table" in m for m in errors)
    assert not any(SECRET in r.getMessage() for r in log.records)
    assert stats.get_value("sqlite/failed") == 3


@pytest.mark.asyncio
async def test_batch_fallback_threshold_counts_whole_batch(tmp_path):
    """超过降级阈值时整批丢弃：此前只记一条 ERROR、不计数"""
    pipeline, log, stats = _pipeline(
        tmp_path, SQLITE_USE_BATCH=True, SQLITE_FALLBACK_THRESHOLD=1
    )
    pipeline._initialized = True
    pipeline.pool = object()
    pipeline._do_batch_insert_no_tx = AsyncMock(side_effect=RuntimeError("down"))
    pipeline._do_insert = AsyncMock(side_effect=RuntimeError("down"))
    pipeline.batch_buffer = [{"n": i} for i in range(5)]

    with pytest.raises(ItemDiscard):
        await pipeline._flush_batch(pipeline.crawler.spider)

    assert stats.get_value("sqlite/failed") == 5
    assert any("missing_table" in m and "5" in m for m in log.messages(logging.ERROR))


@pytest.mark.asyncio
async def test_batch_skipable_error_falls_back_instead_of_dropping_batch(tmp_path):
    """批量中一行"可跳过"错误（如 MySQL 1062 重复）此前使整批被静默丢弃"""
    pipeline, log, stats = _pipeline(tmp_path, SQLITE_USE_BATCH=True)
    pipeline._initialized = True
    pipeline.pool = object()
    dup = Exception(1062, "Duplicate entry")
    pipeline._do_batch_insert_no_tx = AsyncMock(side_effect=dup)
    written = []

    async def _insert(data):
        if data["n"] == 1:
            raise dup
        written.append(data["n"])
        return 1

    pipeline._do_insert = _insert
    pipeline.batch_buffer = [{"n": i} for i in range(3)]

    await pipeline._flush_batch(pipeline.crawler.spider)

    assert written == [0, 2]
    assert stats.get_value("sqlite/failed", 0) == 0
    assert pipeline._fallback_failures == 0


@pytest.mark.asyncio
async def test_partial_fallback_success_resets_threshold(tmp_path):
    """降级逐条写入有成功（库可用，只是个别行有问题）时不累计降级次数，
    否则连续若干批各有一行坏数据后，后续整批都会被丢弃"""
    pipeline, log, stats = _pipeline(
        tmp_path, SQLITE_USE_BATCH=True, SQLITE_FALLBACK_THRESHOLD=2
    )
    pipeline._initialized = True
    pipeline.pool = object()
    pipeline._do_batch_insert_no_tx = AsyncMock(side_effect=RuntimeError("bad row"))

    async def _insert(data):
        if data["n"] == 0:
            raise RuntimeError("bad row")
        return 1

    pipeline._do_insert = _insert
    for _ in range(4):
        pipeline.batch_buffer = [{"n": i} for i in range(3)]
        await pipeline._flush_batch(pipeline.crawler.spider)

    assert stats.get_value("sqlite/failed") == 4
    assert pipeline._fallback_failures == 0
    assert any("missing_table" in m for m in log.messages(logging.ERROR))
