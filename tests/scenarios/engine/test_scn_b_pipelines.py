"""SCN-B Item 与管道：管道抛异常、DropItem / ItemDiscard、慢管道（背压）、多个管道顺序、
内置 JsonLines / CSV / JSON 数组管道写文件（并发写不交错、特殊字符与 Unicode）、Item 字段校验。
"""

import asyncio
import csv
import json
import os
import time

import pytest

from crawlo import Item, Request, Spider
from crawlo.items import Field
from tests.scenarios.engine._scn_b import (
    assert_clean,
    make_settings,
    run_crawl,
    unique,
)

pytestmark = [pytest.mark.scenario, pytest.mark.timeout(120)]

TRACE = {}  # 爬虫名 -> [(管道名, item id), ...]


def _trace(spider, name, item):
    TRACE.setdefault(spider.name, []).append((name, item.get("i")))


class _Base:
    @classmethod
    def from_crawler(cls, crawler):
        return cls()


class PipeA(_Base):
    async def process_item(self, item, spider):
        _trace(spider, "A", item)
        return item


class PipeB(_Base):
    def process_item(self, item, spider):  # 同步管道
        _trace(spider, "B", item)
        return item


class PipeC(_Base):
    async def process_item(self, item, spider):
        _trace(spider, "C", item)
        return item


class RaisingPipe(_Base):
    async def process_item(self, item, spider):
        _trace(spider, "raise", item)
        if item.get("i") % 3 == 0:
            raise RuntimeError("pipeline boom")
        return item


class DropPipe(_Base):
    async def process_item(self, item, spider):
        from crawlo.items.exceptions import DropItem, ItemDiscard

        _trace(spider, "drop", item)
        if item.get("i") % 4 == 1:
            raise DropItem("drop it")
        if item.get("i") % 4 == 2:
            raise ItemDiscard("discard it")
        return item


class SlowPipe(_Base):
    async def process_item(self, item, spider):
        await asyncio.sleep(0.1)
        _trace(spider, "slow", item)
        return item


class BlockingSlowPipe(_Base):
    def process_item(self, item, spider):
        time.sleep(0.05)  # 同步阻塞（用户常见写法）
        _trace(spider, "blocking", item)
        return item


def _pipes(*classes_and_prio):
    return {f"{__name__}.{cls.__name__}": prio for cls, prio in classes_and_prio}


def _item_spider(site, tag, n, make_item=None):
    class S(Spider):
        name = unique("pipe")

        def start_requests(self):
            for i in range(n):
                yield Request(site.url(tag, f"p{i}"), cb_kwargs={"i": i})

        def parse(self, response, i):
            yield make_item(i) if make_item else {"i": i}

    return S


def _settings(legacy, pipelines, extra=None):
    return make_settings(
        legacy,
        {"PIPELINES": pipelines, "DEFAULT_DEDUP_PIPELINE": None, **(extra or {})},
    )


def test_pipeline_order(site, legacy_engine):
    """PIPELINES 数值小者先执行：{A:300, B:100, C:200} → B, C, A（每个 item）"""
    tag = unique("order")
    S = _item_spider(site, tag, 5)
    r = run_crawl(
        S, _settings(legacy_engine, _pipes((PipeA, 300), (PipeB, 100), (PipeC, 200)))
    )
    assert r.reason == "finished"
    per_item = {}
    for name, i in TRACE[S.name]:
        per_item.setdefault(i, []).append(name)
    assert per_item == {i: ["B", "C", "A"] for i in range(5)}, per_item
    assert r.stat("item_successful_count") == 5
    assert_clean(r)


def test_pipeline_exception_isolated(site, legacy_engine, queue_backend):
    """管道抛普通异常：该 item 不再进入后续管道、不计成功；其他 item 照常；关闭原因 finished"""
    tag = unique("praise")
    S = _item_spider(site, tag, 9)
    r = run_crawl(
        S,
        _settings(
            legacy_engine, _pipes((RaisingPipe, 100), (PipeA, 200)), queue_backend
        ),
    )
    assert r.reason == "finished"
    after = sorted(i for name, i in TRACE[S.name] if name == "A")
    assert after == [1, 2, 4, 5, 7, 8], after
    assert r.stat("item_successful_count") == 6
    print(
        f"\n[SCN-B pipeline raise] legacy={legacy_engine} stats="
        f"{ {k: v for k, v in r.stats.items() if 'item' in k} }"
    )
    assert_clean(r)


def test_drop_item_and_item_discard(site, legacy_engine):
    """DropItem 与 ItemDiscard：丢弃、不进入后续管道、计 item_discard_count；关闭原因 finished"""
    tag = unique("pdrop")
    S = _item_spider(site, tag, 8)
    r = run_crawl(S, _settings(legacy_engine, _pipes((DropPipe, 100), (PipeA, 200))))
    assert r.reason == "finished"
    after = sorted(i for name, i in TRACE[S.name] if name == "A")
    assert after == [0, 3, 4, 7], after
    assert r.stat("item_successful_count") == 4
    assert r.stat("item_discard_count") == 4
    assert_clean(r)


@pytest.mark.parametrize(
    "pipe", [SlowPipe, BlockingSlowPipe], ids=["async_sleep", "sync_blocking"]
)
def test_slow_pipeline_backpressure(site, legacy_engine, pipe):
    """慢管道（每 item 0.1s 异步 / 0.05s 同步阻塞），40 个页面、CONCURRENCY=8：
    全部 item 写入；记录总耗时与抓取完成时间，观察慢管道是否拖慢抓取（背压）"""
    tag = unique("slow")
    S = _item_spider(site, tag, 40)
    r = run_crawl(S, _settings(legacy_engine, _pipes((pipe, 100)), {"CONCURRENCY": 8}))
    hits = site.hits(tag)
    crawl_span = max(h.start for h in hits) - min(h.start for h in hits)
    print(
        f"\n[SCN-B slow pipeline] legacy={legacy_engine} pipe={pipe.__name__} "
        f"total={r.elapsed:.2f}s crawl_span={crawl_span:.2f}s"
    )
    assert r.reason == "finished"
    assert r.stat("item_successful_count") == 40
    assert len(hits) == 40
    assert_clean(r)


SPECIAL_VALUES = [
    "plain",
    "逗号,分号;制表\t",
    'quote " and \'single\'',
    "multi\nline\r\nvalue",
    "emoji 🕷️🚀 中文 日本語 한국어 العربية",
    "back\\slash",
    "",
    "x" * 5000,
]


def _special_item(i):
    return {
        "i": i,
        "text": SPECIAL_VALUES[i % len(SPECIAL_VALUES)],
        "num": i * 1.5,
        "flag": i % 2 == 0,
    }


@pytest.mark.parametrize("kind", ["jsonlines", "csv", "json_array"])
def test_builtin_file_pipelines(site, legacy_engine, scn_tmp, kind):
    """内置文件管道，CONCURRENCY=16、200 个 item（含特殊字符 / Unicode / 超长值）：
    文件内容逐条可解析、条数与内容一致、无交错"""
    n = 200
    tag = unique(f"file_{kind}")
    path = os.path.join(scn_tmp, f"{tag}.{'csv' if kind == 'csv' else 'json'}")
    pipelines = {
        "jsonlines": ({"crawlo.pipelines.JsonLinesPipeline": 300}, "JSON_FILE"),
        "csv": ({"crawlo.pipelines.CsvDictPipeline": 300}, "CSV_DICT_FILE"),
        "json_array": ({"crawlo.pipelines.JsonArrayPipeline": 300}, "JSON_ARRAY_FILE"),
    }[kind]
    S = _item_spider(site, tag, n, make_item=_special_item)
    r = run_crawl(
        S,
        _settings(legacy_engine, pipelines[0], {"CONCURRENCY": 16, pipelines[1]: path}),
    )
    assert r.reason == "finished"
    assert r.stat("item_successful_count") == n
    with open(path, encoding="utf-8", newline="") as f:
        raw = f.read()
    if kind == "jsonlines":
        rows = [json.loads(line) for line in raw.splitlines() if line]
    elif kind == "json_array":
        rows = json.loads(raw)
    else:
        rows = list(csv.DictReader(raw.splitlines(keepends=True)))
        for row in rows:
            row["i"] = int(row["i"])
            row["num"] = float(row["num"])
            row["flag"] = row["flag"] == "True"
    assert len(rows) == n
    expected = {i: _special_item(i) for i in range(n)}
    got = {row["i"]: row for row in rows}
    assert sorted(got) == list(range(n))
    for i, row in got.items():
        assert row == expected[i], (i, row)
    os.remove(path)
    assert_clean(r)


class StrictItem(Item):
    allow_dynamic = False
    title = Field(nullable=False)
    price = Field(field_type=float)


def test_item_field_validation(site, legacy_engine):
    """Item 字段校验发生在回调里构造 / 赋值时：未定义字段（allow_dynamic=False）→ KeyError；
    nullable=False 赋 None → ValueError；类型不符 → TypeError；三者都当作回调异常，不影响其他请求。
    未赋值的 nullable=False 字段不会被检查（观察项：管道收到缺字段的 item）"""
    tag = unique("valid")
    collected = []

    class Collect(_Base):
        async def process_item(self, item, spider):
            collected.append(dict(item))
            return item

    globals()["CollectValid"] = Collect
    Collect.__name__ = "CollectValid"

    class S(Spider):
        name = unique("valid")

        def start_requests(self):
            for kind in ("ok", "undefined", "null", "type", "missing_required"):
                yield Request(site.url(tag, kind), cb_kwargs={"kind": kind})

        def parse(self, response, kind):
            if kind == "ok":
                yield StrictItem(title="t", price=1.0)
            elif kind == "undefined":
                yield StrictItem(title="t", nope=1)
            elif kind == "null":
                yield StrictItem(title=None)
            elif kind == "type":
                yield StrictItem(title="t", price="cheap")
            else:
                yield StrictItem(price=2.0)

    r = run_crawl(S, _settings(legacy_engine, {f"{__name__}.CollectValid": 100}))
    assert r.reason == "finished"
    assert site.count(tag) == 5
    assert {"title": "t", "price": 1.0} in collected
    assert {"price": 2.0} in collected  # 缺必填字段仍进入管道
    assert len(collected) == 2
    if not legacy_engine:
        assert r.stat("spider_exceptions/count") == 3
    assert_clean(r)
