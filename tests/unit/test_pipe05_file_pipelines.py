# -*- coding: utf-8 -*-
"""PIPE-05：文件管道缓冲写 / JsonArray 流式写 / to_thread 批量落盘"""

import asyncio
import csv
import io
import json
import threading
import types
from unittest.mock import Mock

import pytest

from crawlo.settings.setting_manager import SettingManager

ITEMS = [
    {"title": "你好，世界", "url": "https://example.com/a", "n": 1},
    {"title": 'with "quote", comma', "url": "https://e.com/b", "n": 2},
    {"title": "多行\n文本", "url": None, "n": 3.5},
    {"title": "emoji 🚀", "url": "https://e.com/ü", "n": 0},
    {"n": 9, "title": "乱序键"},
]


def _crawler(settings=None):
    crawler = Mock()
    crawler.settings = SettingManager(settings or {})
    crawler.spider = types.SimpleNamespace(name="probe", custom_settings={})
    return crawler


@pytest.fixture
def to_thread_calls(monkeypatch):
    """记录 asyncio.to_thread 调用（仍委托原实现），并记录执行线程"""
    calls = []
    original = asyncio.to_thread

    async def recorder(func, *args, **kwargs):
        def run():
            calls.append(threading.get_ident())
            return func(*args, **kwargs)

        return await original(run)

    monkeypatch.setattr(asyncio, "to_thread", recorder)
    return calls


def _expected_csv(items):
    """旧版逐行写的输出：表头取第一个 item 的键，按表头取值，None 写空串"""
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, delimiter=",", quotechar='"', quoting=csv.QUOTE_MINIMAL)
    cols = list(items[0].keys())
    writer.writerow(cols)
    for it in items:
        writer.writerow([str(it.get(c)) if it.get(c) is not None else "" for c in cols])
    return buf.getvalue().encode("utf-8")


async def _close(pipeline):
    await pipeline._close_pipeline()


# ---------------------------------------------------------------- CSV


@pytest.mark.asyncio
@pytest.mark.parametrize("buffered", [False, True])
async def test_csv_output_bytes_unchanged(tmp_path, buffered):
    from crawlo.pipelines.file.csv import CsvPipeline

    out = tmp_path / "out.csv"
    pipeline = CsvPipeline(
        _crawler(
            {"CSV_FILE": str(out), "CSV_USE_BUFFER": buffered, "CSV_BATCH_SIZE": 2}
        )
    )
    for it in ITEMS:
        assert await pipeline.process_item(dict(it), Mock()) == it
    await _close(pipeline)

    assert out.read_bytes() == _expected_csv(ITEMS)


@pytest.mark.asyncio
async def test_csv_buffered_writes_in_batches_via_to_thread(
    tmp_path, to_thread_calls, monkeypatch
):
    """STAB-04 起不再攒满 CSV_BATCH_SIZE 才落盘：每行在 process_item 返回前写入，
    并发到达的行合并为一次写入（组提交）；超过内联上限的写入放到工作线程"""
    from crawlo.pipelines.file import _commit
    from crawlo.pipelines.file.csv import CsvPipeline

    monkeypatch.setattr(_commit, "INLINE_WRITE_LIMIT", 0)  # 全部走工作线程
    out = tmp_path / "out.csv"
    pipeline = CsvPipeline(
        _crawler({"CSV_FILE": str(out), "CSV_USE_BUFFER": True, "CSV_BATCH_SIZE": 4})
    )
    items = [{"i": i, "v": f"值{i}"} for i in range(10)]
    await pipeline.process_item(items[0], Mock())
    assert len(to_thread_calls) == 1
    await asyncio.gather(*(pipeline.process_item(it, Mock()) for it in items[1:]))
    # 第一个拿到锁的写 1 行，其余行合并写入
    assert len(to_thread_calls) <= 3
    assert pipeline.batch_buffer == []
    await _close(pipeline)
    assert all(t != threading.get_ident() for t in to_thread_calls)
    assert out.read_bytes() == _expected_csv(items)
    # 缓冲模式下 items_written 不再重复计数
    written = [
        c
        for c in pipeline.crawler.stats.inc_value.call_args_list
        if c.args[0] == "csv_pipeline/items_written"
    ]
    assert len(written) == 10 and all(len(c.args) == 1 for c in written)


@pytest.mark.asyncio
async def test_csv_unbuffered_writes_off_event_loop(tmp_path, to_thread_calls):
    """每条立即落盘；小写入在事件循环中直接写（STAB-04），超过内联上限的放到工作线程"""
    from crawlo.pipelines.file import _commit
    from crawlo.pipelines.file.csv import CsvPipeline

    out = tmp_path / "out.csv"
    pipeline = CsvPipeline(_crawler({"CSV_FILE": str(out), "CSV_USE_BUFFER": False}))
    await pipeline.process_item({"a": 1}, Mock())
    assert to_thread_calls == []
    assert out.read_bytes() == b"a\r\n1\r\n"
    big = "x" * (_commit.INLINE_WRITE_LIMIT + 1)
    await pipeline.process_item({"a": big}, Mock())
    assert len(to_thread_calls) == 1
    assert to_thread_calls[0] != threading.get_ident()
    assert out.read_bytes() == b"a\r\n1\r\n" + big.encode() + b"\r\n"
    await _close(pipeline)


@pytest.mark.asyncio
@pytest.mark.parametrize("buffered", [False, True])
async def test_csv_dict_output_bytes_unchanged(tmp_path, buffered):
    from crawlo.pipelines.file.csv import CsvDictPipeline

    out = tmp_path / "out.csv"
    pipeline = CsvDictPipeline(
        _crawler(
            {"CSV_DICT_FILE": str(out), "CSV_USE_BUFFER": buffered, "CSV_BATCH_SIZE": 2}
        )
    )
    for it in ITEMS:
        await pipeline.process_item(dict(it), Mock())
    await _close(pipeline)

    buf = io.StringIO(newline="")
    w = csv.DictWriter(buf, fieldnames=list(ITEMS[0]), extrasaction="ignore")
    w.writeheader()
    w.writerows(ITEMS)
    assert out.read_bytes() == buf.getvalue().encode("utf-8")


@pytest.mark.asyncio
async def test_csv_dict_extrasaction_raise_discards_only_bad_item(tmp_path):
    from crawlo.items.exceptions import ItemDiscard
    from crawlo.pipelines.file.csv import CsvDictPipeline

    out = tmp_path / "out.csv"
    pipeline = CsvDictPipeline(
        _crawler(
            {
                "CSV_DICT_FILE": str(out),
                "CSV_USE_BUFFER": True,
                "CSV_EXTRASACTION": "raise",
            }
        )
    )
    await pipeline.process_item({"a": 1}, Mock())
    with pytest.raises(ItemDiscard):
        await pipeline.process_item({"a": 2, "zzz": 3}, Mock())
    await pipeline.process_item({"a": 3}, Mock())
    await _close(pipeline)
    assert out.read_bytes() == b"a\r\n1\r\n3\r\n"


# ---------------------------------------------------------------- JSON Array


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 2, 7, 250])
async def test_json_array_bytes_match_json_dumps(tmp_path, count):
    from crawlo.pipelines.file.json import JsonArrayPipeline

    out = tmp_path / "arr.json"
    pipeline = JsonArrayPipeline(_crawler({"JSON_ARRAY_FILE": str(out)}))
    items = [
        dict(ITEMS[i % len(ITEMS)], i=i, nested={"k": [1, {"x": "中"}], "e": {}})
        for i in range(count)
    ]
    for it in items:
        await pipeline.process_item(it, Mock())
    await _close(pipeline)

    text = out.read_text(encoding="utf-8")
    assert json.loads(text) == items
    assert text == json.dumps(items, ensure_ascii=False, indent=2)
    assert not (tmp_path / "arr.json.part").exists()


@pytest.mark.asyncio
async def test_json_array_zero_items_is_empty_array(tmp_path):
    from crawlo.pipelines.file.json import JsonArrayPipeline

    out = tmp_path / "arr.json"
    pipeline = JsonArrayPipeline(_crawler({"JSON_ARRAY_FILE": str(out)}))
    await pipeline._ensure_initialized()
    await _close(pipeline)
    assert out.read_text(encoding="utf-8") == "[]"
    assert json.loads(out.read_text(encoding="utf-8")) == []


@pytest.mark.asyncio
async def test_json_array_never_used_creates_no_file(tmp_path, monkeypatch):
    from crawlo.pipelines.file.json import JsonArrayPipeline

    monkeypatch.chdir(tmp_path)
    pipeline = JsonArrayPipeline(_crawler())
    await _close(pipeline)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_json_array_streams_in_batches(tmp_path, to_thread_calls):
    from crawlo.pipelines.file import json as json_mod
    from crawlo.pipelines.file.json import JsonArrayPipeline

    out = tmp_path / "arr.json"
    pipeline = JsonArrayPipeline(_crawler({"JSON_ARRAY_FILE": str(out)}))
    n = json_mod.WRITE_BATCH_SIZE * 2 + 5
    for i in range(n):
        await pipeline.process_item({"i": i}, Mock())
        # 内存中最多只保留一批
        assert len(pipeline.items) < pipeline.batch_size
    assert len(to_thread_calls) == 2
    # 未关闭前最终文件不存在，.part 中是已落盘的前缀
    assert not out.exists()
    await _close(pipeline)
    assert len(to_thread_calls) == 4  # 剩余一批 + 收尾
    assert json.loads(out.read_text(encoding="utf-8")) == [{"i": i} for i in range(n)]
    # 重复关闭是幂等的
    await pipeline._cleanup_resources()
    assert json.loads(out.read_text(encoding="utf-8")) == [{"i": i} for i in range(n)]


@pytest.mark.asyncio
async def test_json_array_unserializable_item_discarded_alone(tmp_path):
    from crawlo.items.exceptions import ItemDiscard
    from crawlo.pipelines.file.json import JsonArrayPipeline

    out = tmp_path / "arr.json"
    pipeline = JsonArrayPipeline(_crawler({"JSON_ARRAY_FILE": str(out)}))
    with pytest.raises(ItemDiscard):
        await pipeline.process_item({"bad": object()}, Mock())
    await pipeline.process_item({"ok": 1}, Mock())
    await _close(pipeline)
    assert json.loads(out.read_text(encoding="utf-8")) == [{"ok": 1}]


# ---------------------------------------------------------------- JSON Lines


@pytest.mark.asyncio
async def test_json_lines_bytes_unchanged_and_batched(tmp_path, to_thread_calls):
    """字节与逐行写一致；STAB-04 起每条在 process_item 返回前写入，
    小写入在事件循环中直接写，超过内联上限的放到工作线程"""
    from crawlo.pipelines.file import _commit
    from crawlo.pipelines.file import json as json_mod
    from crawlo.pipelines.file.json import JsonLinesPipeline

    out = tmp_path / "out.jsonl"
    pipeline = JsonLinesPipeline(_crawler({"JSON_FILE": str(out)}))
    spider = types.SimpleNamespace(name="probe")
    n = json_mod.WRITE_BATCH_SIZE + 3
    items = [dict(ITEMS[i % len(ITEMS)], i=i) for i in range(n)]
    items.append({"big": "x" * (_commit.INLINE_WRITE_LIMIT + 1)})
    for it in items[:-1]:
        await pipeline.process_item(it, spider)
    assert to_thread_calls == []
    await pipeline.process_item(items[-1], spider)
    assert len(to_thread_calls) == 1
    await _close(pipeline)
    assert all(t != threading.get_ident() for t in to_thread_calls)

    expected = "".join(
        json.dumps(it, ensure_ascii=False, separators=(",", ":")) + "\n" for it in items
    )
    assert out.read_bytes() == expected.encode("utf-8")
