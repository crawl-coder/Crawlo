"""
STAB-13：数据项去重先检查、整条管道链成功后再登记指纹

此前去重管道（优先级 1）在下游管道写入之前就登记了指纹：worker 被 kill -9（或下游写入失败）时，
数据没有写出、指纹却已登记，请求回收重抓后同内容数据被当作重复丢弃。

现在经 ``PipelineManager.process_item`` 处理时：去重管道只检查（进程内同时用一个集合占位，
并发到达的同内容数据只放行一条），数据通过整条管道链后才登记；被下游丢弃、出错或取消时撤销占位、
不登记。直接调用去重管道的 ``process_item``（不经管道链）仍立即登记。
"""

import asyncio
from unittest.mock import MagicMock

import pytest

from crawlo.items import Field, Item
from crawlo.items.exceptions import ItemDiscard
from crawlo.pipelines.base_pipeline import DedupPipeline
from crawlo.pipelines.dedup.bloom import BloomDedupPipeline
from crawlo.pipelines.dedup.memory import MemoryDedupPipeline
from crawlo.pipelines.dedup.redis import RedisDedupPipeline
from crawlo.pipelines.manager import PipelineManager
from crawlo.settings.setting_manager import SettingManager


class _Item(Item):
    a = Field()


def _crawler():
    crawler = MagicMock()
    crawler.settings = SettingManager()
    return crawler


class _FakeRedis:
    def __init__(self):
        self.calls = []
        self.data = set()

    async def sadd(self, key, value):
        self.calls.append("sadd")
        if value in self.data:
            return 0
        self.data.add(value)
        return 1

    async def sismember(self, key, value):
        self.calls.append("sismember")
        return value in self.data


class _Sink:
    """下游管道：可让写入变慢 / 失败 / 丢弃，记录写出的数据"""

    def __init__(self, delay=0.0):
        self.delay = delay
        self.fail = None  # None | 'error' | 'discard'
        self.written = []

    async def process_item(self, item, spider):
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail == "error":
            raise IOError("disk full")
        if self.fail == "discard":
            raise ItemDiscard("invalid")
        self.written.append(dict(item))
        return item


def _manager(crawler, *pipelines):
    manager = PipelineManager.__new__(PipelineManager)
    manager.crawler = crawler
    manager.pipelines = list(pipelines)
    manager.methods = [p.process_item for p in pipelines]
    manager.logger = MagicMock()
    manager._closed = False
    manager._opened = False
    return manager


def _redis_pipe(crawler, redis=None):
    pipe = RedisDedupPipeline(crawler)
    pipe.redis_client = redis or _FakeRedis()
    return pipe


def _all_dedups(crawler):
    return [
        MemoryDedupPipeline(crawler),
        _redis_pipe(crawler),
        BloomDedupPipeline(crawler),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", ["error", "discard"])
@pytest.mark.parametrize("which", [0, 1, 2], ids=["memory", "redis", "bloom"])
async def test_fingerprint_not_recorded_when_downstream_fails(which, fail):
    crawler = _crawler()
    dedup = _all_dedups(crawler)[which]
    sink = _Sink()
    manager = _manager(crawler, dedup, sink)

    sink.fail = fail
    expected = ItemDiscard if fail == "discard" else IOError
    with pytest.raises(expected):
        await manager.process_item(_Item(a=1))
    assert sink.written == []

    # 重抓得到同内容数据：不能被当作重复丢弃
    sink.fail = None
    await manager.process_item(_Item(a=1))
    assert sink.written == [{"a": 1}]

    # 已写出后再来的同内容数据才是重复
    with pytest.raises(ItemDiscard):
        await manager.process_item(_Item(a=1))
    assert sink.written == [{"a": 1}]


@pytest.mark.asyncio
@pytest.mark.parametrize("which", [0, 1, 2], ids=["memory", "redis", "bloom"])
async def test_fingerprint_not_recorded_when_cancelled_mid_chain(which):
    """进程被杀等价于管道链中途中断：中断前指纹不得登记"""
    crawler = _crawler()
    dedup = _all_dedups(crawler)[which]
    sink = _Sink(delay=10)
    manager = _manager(crawler, dedup, sink)

    task = asyncio.ensure_future(manager.process_item(_Item(a=1)))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    sink.delay = 0
    await manager.process_item(_Item(a=1))
    assert sink.written == [{"a": 1}]


@pytest.mark.asyncio
async def test_redis_fingerprint_recorded_only_after_downstream_write():
    crawler = _crawler()
    redis = _FakeRedis()
    dedup = _redis_pipe(crawler, redis)
    seen_by_sink = []

    class Probe:
        async def process_item(self, item, spider):
            # 下游写入时 Redis 中还没有这条数据的指纹
            seen_by_sink.append(len(redis.data))
            return item

    manager = _manager(crawler, dedup, Probe())
    await manager.process_item(_Item(a=1))
    assert seen_by_sink == [0]
    assert len(redis.data) == 1
    assert redis.calls == ["sismember", "sadd"]


@pytest.mark.asyncio
@pytest.mark.parametrize("which", [0, 1, 2], ids=["memory", "redis", "bloom"])
async def test_concurrent_same_content_written_once(which):
    crawler = _crawler()
    dedup = _all_dedups(crawler)[which]
    sink = _Sink(delay=0.05)
    manager = _manager(crawler, dedup, sink)

    results = await asyncio.gather(
        *(manager.process_item(_Item(a=1)) for _ in range(5)),
        manager.process_item(_Item(a=2)),
        return_exceptions=True,
    )
    assert sorted(sink.written, key=lambda d: d["a"]) == [{"a": 1}, {"a": 2}]
    assert sum(isinstance(r, ItemDiscard) for r in results) == 4
    assert dedup.dropped_count == 4


@pytest.mark.asyncio
async def test_two_dedup_pipelines_in_chain_both_deferred():
    crawler = _crawler()
    redis = _FakeRedis()
    first, second = MemoryDedupPipeline(crawler), _redis_pipe(crawler, redis)
    sink = _Sink()
    sink.fail = "error"
    manager = _manager(crawler, first, second, sink)
    with pytest.raises(IOError):
        await manager.process_item(_Item(a=1))
    assert first.seen_items == set() and redis.data == set()
    assert not first._inflight_fingerprints and not second._inflight_fingerprints

    sink.fail = None
    await manager.process_item(_Item(a=1))
    assert len(first.seen_items) == 1 and len(redis.data) == 1


@pytest.mark.asyncio
async def test_direct_process_item_still_records_immediately():
    """不经管道链直接调用：行为不变（一次往返、立即登记）"""
    crawler = _crawler()
    redis = _FakeRedis()
    pipe = _redis_pipe(crawler, redis)
    await pipe.process_item(_Item(a=1), None)
    assert redis.calls == ["sadd"]
    with pytest.raises(ItemDiscard):
        await pipe.process_item(_Item(a=1), None)

    mem = MemoryDedupPipeline(crawler)
    await mem.process_item(_Item(a=1), None)
    assert len(mem.seen_items) == 1


@pytest.mark.asyncio
async def test_redis_error_during_check_lets_item_through():
    crawler = _crawler()

    class Broken:
        async def sismember(self, *a):
            raise ConnectionError("down")

        async def sadd(self, *a):
            raise ConnectionError("down")

    pipe = _redis_pipe(crawler, Broken())
    sink = _Sink()
    manager = _manager(crawler, pipe, sink)
    await manager.process_item(_Item(a=1))
    assert sink.written == [{"a": 1}]
    assert not pipe._inflight_fingerprints
    crawler.stats.inc_value.assert_any_call('dedup/redis_error_count')


@pytest.mark.asyncio
async def test_legacy_hook_subclass_is_deferred():
    """只实现旧 check / record 钩子的自定义去重管道同样在链尾登记"""
    calls = []

    class Custom(DedupPipeline):
        def __init__(self, crawler):
            super().__init__(crawler)
            self.store = set()

        async def _check_fingerprint_exists(self, fingerprint):
            calls.append("check")
            return fingerprint in self.store

        async def _record_fingerprint(self, fingerprint):
            calls.append("record")
            self.store.add(fingerprint)

    crawler = _crawler()
    pipe = Custom(crawler)
    sink = _Sink()
    sink.fail = "error"
    manager = _manager(crawler, pipe, sink)
    with pytest.raises(IOError):
        await manager.process_item(_Item(a=1))
    assert pipe.store == set()
    sink.fail = None
    await manager.process_item(_Item(a=1))
    assert len(pipe.store) == 1
    assert calls == ["check", "check", "record"]


@pytest.mark.asyncio
async def test_add_if_absent_only_subclass_keeps_immediate_record():
    """只实现 ``_add_if_absent`` 的自定义去重管道无法拆成两步：保持立即登记"""

    class Custom(DedupPipeline):
        def __init__(self, crawler):
            super().__init__(crawler)
            self.store = set()

        async def _add_if_absent(self, fingerprint):
            if fingerprint in self.store:
                return False
            self.store.add(fingerprint)
            return True

    crawler = _crawler()
    pipe = Custom(crawler)
    manager = _manager(crawler, pipe, _Sink())
    await manager.process_item(_Item(a=1))
    assert len(pipe.store) == 1
    with pytest.raises(ItemDiscard):
        await manager.process_item(_Item(a=1))
