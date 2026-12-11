# -*- coding: utf-8 -*-
"""PIPE-09：同步客户端调用改走 asyncio.to_thread，不再使用 get_event_loop()"""

import asyncio
import json
import threading
import types
import warnings
from unittest.mock import Mock

import pytest

from crawlo.settings.setting_manager import SettingManager


def _crawler(settings=None):
    crawler = Mock()
    crawler.settings = SettingManager(settings or {})
    crawler.spider = types.SimpleNamespace(name="probe", custom_settings={})
    return crawler


@pytest.fixture
def guard(monkeypatch):
    """get_event_loop 一旦被调用即失败；记录 to_thread 调用及执行线程"""
    calls = []
    original = asyncio.to_thread

    async def recorder(func, *args, **kwargs):
        def run():
            calls.append(threading.get_ident())
            return func(*args, **kwargs)

        return await original(run)

    def forbidden(*a, **k):
        raise AssertionError("asyncio.get_event_loop() must not be used")

    monkeypatch.setattr(asyncio, "to_thread", recorder)
    monkeypatch.setattr(asyncio, "get_event_loop", forbidden)
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        yield calls
    assert all(t != threading.get_ident() for t in calls)


@pytest.mark.asyncio
async def test_hbase_lifecycle_uses_to_thread(monkeypatch, guard):
    from crawlo.pipelines import hbase as hbase_mod

    table = Mock()
    batch_ctx = Mock()
    table.batch.return_value.__enter__ = Mock(return_value=batch_ctx)
    table.batch.return_value.__exit__ = Mock(return_value=False)
    conn = Mock()
    conn.table.return_value = table
    fake = types.SimpleNamespace(Connection=Mock(return_value=conn))
    monkeypatch.setattr(hbase_mod, "HBASE_AVAILABLE", True)
    monkeypatch.setattr(hbase_mod, "happybase", fake, raising=False)

    pipe = hbase_mod.HBasePipeline(
        _crawler({"HBASE_USE_BATCH": False, "HBASE_TABLE": "t"})
    )
    await pipe.process_item({"id": "1", "v": "x"}, Mock())
    table.put.assert_called_once()

    pipe.batch_buffer = [{"id": "2"}]
    await pipe._flush_batch(types.SimpleNamespace(name="probe"))
    batch_ctx.put.assert_called_once()

    await pipe._close_connection(conn)
    conn.close.assert_called_once()
    # connect / table / put / batch / close
    assert len(guard) == 5


@pytest.mark.asyncio
async def test_clickhouse_client_calls_use_to_thread(monkeypatch, guard):
    from crawlo.pipelines.sql import clickhouse as ch_mod

    client = Mock()
    client.query.return_value = types.SimpleNamespace(result_rows=[(1,)])
    monkeypatch.setattr(
        ch_mod,
        "clickhouse_connect",
        types.SimpleNamespace(get_client=Mock(return_value=client)),
        raising=False,
    )
    pipe = object.__new__(ch_mod.ClickHousePipeline)
    pipe.settings = SettingManager({"CLICKHOUSE_HOST": "h"})
    pipe.logger = Mock()
    pipe.pool = None
    pipe.table_name = "t"

    await pipe._initialize_pool()
    assert pipe.pool is client
    ch_mod.clickhouse_connect.get_client.assert_called_once_with(
        host="h", port=8123, database="crawlo", username="default", password=""
    )
    await pipe._check_table_exists()
    client.query.assert_called_once()
    assert await pipe._do_batch_insert_no_tx([{"a": 1}, {"a": 2}]) == 2
    client.insert.assert_called_once_with(
        table="t", data=[[1], [2]], column_names=["a"]
    )
    await pipe._close_pool(client)
    client.close.assert_called_once()
    assert len(guard) == 4


@pytest.mark.asyncio
async def test_generic_doc_failed_batch_saved_via_to_thread(
    tmp_path, monkeypatch, guard
):
    from crawlo.pipelines.generic_doc import GenericDocumentPipeline

    monkeypatch.chdir(tmp_path)
    fake_self = types.SimpleNamespace(
        _PREFIX="MONGO",
        logger=Mock(),
        _write_json_file=GenericDocumentPipeline._write_json_file,
    )
    docs = [{"t": "中文"}]
    await GenericDocumentPipeline._save_failed_batch(fake_self, docs, RuntimeError("x"))

    files = list((tmp_path / "output" / "errors").glob("mongo_failed_batch_*.json"))
    assert len(files) == 1
    data = json.loads(files[0].read_text(encoding="utf-8"))
    assert data["data"] == docs and data["error"] == "x" and data["count"] == 1
    assert len(guard) == 1
    fake_self.logger.error.assert_not_called()
