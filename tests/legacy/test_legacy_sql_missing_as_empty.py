#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
TEST-11 开关矩阵：LEGACY_SQL_MISSING_AS_EMPTY 新旧两种取值的行为用例（PIPE-06 / PIPE-B13）

- False（1.8 默认）：SQL 管道批量写入取整批列的并集（按首次出现顺序），某行缺失的列写 NULL；
- True（1.7 行为）：只取首行的列，其余行多出的列被静默丢弃，缺失列写 ''。

SQLite 用内存库真实写入；ClickHouse 断言交给驱动的列与行。
"""

import types
from unittest.mock import AsyncMock, Mock

import aiosqlite
import pytest

from crawlo.pipelines.sql.clickhouse import ClickHousePipeline
from crawlo.pipelines.sql.sqlite import SQLitePipeline
from crawlo.settings.setting_manager import SettingManager

BATCH = [
    {'id': 1, 'title': 'a'},
    {'id': 2, 'title': 'b', 'price': 9.5},
    {'id': 3, 'price': 1.0},
]


def _crawler(**settings):
    crawler = Mock()
    crawler.settings = SettingManager(settings)
    crawler.spider = types.SimpleNamespace(name='probe', custom_settings={})
    return crawler


async def _sqlite_pipeline(legacy, use_transaction):
    pipeline = SQLitePipeline(
        _crawler(
            LEGACY_SQL_MISSING_AS_EMPTY=legacy,
            SQLITE_TABLE='items',
            SQLITE_INSERT_IGNORE=False,
        )
    )
    pipeline.pool = await aiosqlite.connect(':memory:')
    await pipeline.pool.execute(
        'CREATE TABLE items (id INTEGER PRIMARY KEY, title TEXT, price REAL)'
    )
    writer = (
        pipeline._do_batch_insert
        if use_transaction
        else pipeline._do_batch_insert_no_tx
    )
    return pipeline, writer


async def _rows(pipeline):
    cursor = await pipeline.pool.execute(
        'SELECT id, title, price FROM items ORDER BY id'
    )
    rows = await cursor.fetchall()
    await pipeline.pool.close()
    return rows


@pytest.mark.parametrize('use_transaction', [False, True])
async def test_new_false_sqlite_union_columns_and_null(use_transaction):
    pipeline, writer = await _sqlite_pipeline(False, use_transaction)
    await writer(BATCH)
    assert await _rows(pipeline) == [
        (1, 'a', None),
        (2, 'b', 9.5),  # 首行没有的 price 不再被丢弃
        (3, None, 1.0),  # 缺失的 title 写 NULL
    ]


@pytest.mark.parametrize('use_transaction', [False, True])
async def test_legacy_true_sqlite_first_row_columns_and_empty(use_transaction):
    pipeline, writer = await _sqlite_pipeline(True, use_transaction)
    await writer(BATCH)
    assert await _rows(pipeline) == [
        (1, 'a', None),
        (2, 'b', None),  # 旧行为：price 不在首行，被丢弃
        (3, '', None),
    ]


def _clickhouse(legacy, monkeypatch):
    # 不依赖 clickhouse-connect：只验证交给驱动的列与行
    monkeypatch.setattr(
        'crawlo.pipelines.sql.clickhouse.CLICKHOUSE_AVAILABLE', True, raising=False
    )
    pipeline = ClickHousePipeline(
        _crawler(LEGACY_SQL_MISSING_AS_EMPTY=legacy, CLICKHOUSE_TABLE='items')
    )
    pipeline._insert_rows = AsyncMock(side_effect=lambda rows, cols: len(rows))
    return pipeline


async def test_new_false_clickhouse_union_columns_and_none(monkeypatch):
    pipeline = _clickhouse(False, monkeypatch)
    assert await pipeline._do_batch_insert_no_tx(BATCH) == 3
    rows, cols = pipeline._insert_rows.await_args.args
    assert cols == ['id', 'title', 'price']
    assert rows == [[1, 'a', None], [2, 'b', 9.5], [3, None, 1.0]]


async def test_legacy_true_clickhouse_first_row_columns_and_empty(monkeypatch):
    pipeline = _clickhouse(True, monkeypatch)
    await pipeline._do_batch_insert_no_tx(BATCH)
    rows, cols = pipeline._insert_rows.await_args.args
    assert cols == ['id', 'title']
    assert rows == [[1, 'a'], [2, 'b'], [3, '']]
