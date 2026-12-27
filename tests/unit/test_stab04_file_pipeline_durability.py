# -*- coding: utf-8 -*-
"""STAB-04：文件管道在 ``process_item`` 返回前把这条数据写入文件（flush 到操作系统）

新运行时在请求的输出全部经过管道后才 ACK 该请求；此前 JsonLines（及开启 ``CSV_USE_BUFFER``
的 CSV）管道把数据攒在内存缓冲里，每 100 条才落盘，worker 被 kill -9 时已 ACK 的数据丢失。
现在改为"组提交"：同时到达的数据合并为一次写入，每条数据等到包含它的那次写入完成才返回。
"""

import asyncio
import json
import types
from unittest.mock import Mock

import pytest

from crawlo.items.exceptions import ItemDiscard
from crawlo.settings.setting_manager import SettingManager


def _crawler(settings=None):
    crawler = Mock()
    crawler.settings = SettingManager(settings or {})
    crawler.spider = types.SimpleNamespace(name="probe", custom_settings={})
    return crawler


SPIDER = types.SimpleNamespace(name="probe")


def _disk_lines(path):
    # 另开文件读取：只看已经交给操作系统的内容
    with open(path, encoding="utf-8") as f:
        return f.read().splitlines()


def _counter(pipeline, key):
    return sum(
        c.args[1] if len(c.args) > 1 else 1
        for c in pipeline.crawler.stats.inc_value.call_args_list
        if c.args[0] == key
    )


@pytest.mark.asyncio
async def test_json_lines_item_on_disk_when_process_item_returns(tmp_path):
    from crawlo.pipelines.file.json import JsonLinesPipeline

    out = tmp_path / "out.jsonl"
    pipeline = JsonLinesPipeline(_crawler({"JSON_FILE": str(out)}))
    for i in range(3):
        await pipeline.process_item({"i": i}, SPIDER)
        assert [json.loads(x) for x in _disk_lines(out)] == [
            {"i": k} for k in range(i + 1)
        ]
    await pipeline._close_pipeline()


@pytest.mark.asyncio
@pytest.mark.parametrize("cls_name", ["CsvPipeline", "CsvDictPipeline"])
async def test_buffered_csv_row_on_disk_when_process_item_returns(tmp_path, cls_name):
    from crawlo.pipelines.file import csv as csv_mod

    out = tmp_path / "out.csv"
    cls = getattr(csv_mod, cls_name)
    key = "CSV_FILE" if cls_name == "CsvPipeline" else "CSV_DICT_FILE"
    pipeline = cls(
        _crawler({key: str(out), "CSV_USE_BUFFER": True, "CSV_BATCH_SIZE": 100})
    )
    for i in range(3):
        await pipeline.process_item({"i": i}, SPIDER)
        assert _disk_lines(out) == ["i"] + [str(k) for k in range(i + 1)]
    await pipeline._close_pipeline()


@pytest.mark.asyncio
async def test_concurrent_items_share_one_write(tmp_path, monkeypatch):
    """组提交：工作线程写入期间到达的数据合并为下一次写入，不退化为每条一次线程切换"""
    from crawlo.pipelines.file import _commit
    from crawlo.pipelines.file.json import JsonLinesPipeline

    monkeypatch.setattr(_commit, "INLINE_WRITE_LIMIT", 0)  # 全部走工作线程

    calls = []
    original = asyncio.to_thread

    async def recorder(func, *args, **kwargs):
        calls.append(func)
        return await original(func, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", recorder)
    out = tmp_path / "out.jsonl"
    pipeline = JsonLinesPipeline(_crawler({"JSON_FILE": str(out)}))
    await asyncio.gather(*(pipeline.process_item({"i": i}, SPIDER) for i in range(50)))
    assert sorted(json.loads(x)["i"] for x in _disk_lines(out)) == list(range(50))
    assert len(calls) <= 3, len(calls)
    assert _counter(pipeline, "json_pipeline/items_written") == 50
    await pipeline._close_pipeline()


@pytest.mark.asyncio
async def test_write_failure_discards_every_item_of_that_write(tmp_path, monkeypatch):
    """一次合并写入失败时，其中每条数据都按失败处理（ItemDiscard + items_failed），不报成功"""
    from crawlo.pipelines.file import json as json_mod

    out = tmp_path / "out.jsonl"
    pipeline = json_mod.JsonLinesPipeline(_crawler({"JSON_FILE": str(out)}))

    def boom(fh, text):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(json_mod, "_write_text", boom)
    results = await asyncio.gather(
        *(pipeline.process_item({"i": i}, SPIDER) for i in range(10)),
        return_exceptions=True,
    )
    assert all(isinstance(r, ItemDiscard) for r in results), results
    assert _counter(pipeline, "json_pipeline/items_failed") == 10
    assert _counter(pipeline, "json_pipeline/items_written") == 0
    await pipeline._close_pipeline()
