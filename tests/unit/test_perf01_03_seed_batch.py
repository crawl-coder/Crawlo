# -*- coding: UTF-8 -*-
"""PERF-01～03：种子背压按批检查、种子按批入队、种子 worker 参与消费。

- PERF-01：SeedFeeder 不再每个种子查询一次队列长度（Redis Stream 下每次 2 条 XLEN + XPENDING），
  缓存长度并按已入队数累加，每 256 个种子或接近水位时才重新查询；水位语义不变；
- PERF-02：Redis 去重 + Redis 队列时一批种子（≤ 64）一次 pipeline 占位、一次 pipeline 写入、一次
  pipeline 登记（STAB-16 的"先占位 → 入队成功 → 登记 / 失败释放"不变）；写入失败逐个走 STAB-01 的
  "后端不可达时等待恢复后重试"；去重、优先级、ENQUEUE_FULL_POLICY 不变；
- PERF-03：每产出一批种子让出一次事件循环。
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import fakeredis
import pytest

from crawlo import Request
from crawlo.core.runtime import seeds
from crawlo.core.runtime.seeds import SeedFeeder
from crawlo.core.scheduling.task_scheduler import Scheduler
from crawlo.filters.aioredis_filter import AioRedisFilter
from crawlo.filters.memory_filter import MemoryFilter
from crawlo.queue.backends.redis_priority import RedisPriorityQueue
from crawlo.queue.backends.redis_stream import RedisStreamQueue
from crawlo.queue.config import QueueConfig
from crawlo.queue.exceptions import QueueFullTimeout
from crawlo.queue.queue_manager import QueueManager
from crawlo.queue.queue_types import QueueType
from crawlo.settings.setting_manager import SettingManager

_KEY = "crawlo:p:s:dedup:request"


class _Killed(BaseException):
    """模拟 kill -9（不被 except Exception 捕获）"""


class _Stats:
    def __init__(self):
        self.values = {}

    def inc_value(self, key, count=1):
        self.values[key] = self.values.get(key, 0) + count


def _filter(server, lease_ms=None):
    flt = AioRedisFilter(redis_key=_KEY, client=None, stats=_Stats())
    flt.redis = fakeredis.aioredis.FakeRedis(server=server)
    if lease_ms is not None:
        flt._claim_lease_ms = lease_ms
    return flt


class _BatchQueue:
    """支持 _put_many 的假后端：记录写入；``fail`` 中的 URL 写入失败；``kill`` 时写入前"被杀"；
    ``calls`` 记录每次 _put_many 的批大小"""

    def __init__(self, stored, *, fail=(), kill=False):
        self.stored = stored
        self.fail = set(fail)
        self.kill = kill
        self.calls = []
        self.single_puts = []

    async def _put_many(self, items):
        await asyncio.sleep(0)
        self.calls.append(len(items))
        if self.kill:
            raise _Killed()
        out = []
        for request, priority in items:
            if request.url in self.fail:
                out.append(False)
            else:
                self.stored.append((request.url, priority))
                out.append(True)
        return out

    async def put(self, request, priority=0):
        self.single_puts.append(request.url)
        self.stored.append((request.url, priority))
        return True

    def qsize(self):
        return len(self.stored)


async def _scheduler(server, stored, *, lease_ms=None, policy=None, **queue_kwargs):
    crawler = MagicMock()
    settings = SettingManager()
    crawler.settings = settings
    crawler.engine = SimpleNamespace(running=True)
    stats = _Stats()
    flt = _filter(server, lease_ms)
    scheduler = Scheduler(crawler, flt, stats, 0)
    config = QueueConfig(
        queue_type="memory", max_queue_size=1000, settings=SettingManager()
    )
    if policy is not None:
        config.enqueue_full_policy = policy
        config.enqueue_drop_timeout = 0.01
    qm = QueueManager(config)
    await qm.initialize()
    backend = _BatchQueue(stored, **queue_kwargs)
    qm._queue = backend
    qm._queue_type = QueueType.REDIS_STREAM
    qm._queue_semaphore = None
    scheduler.queue_manager = qm
    return scheduler, flt, stats, backend


# ---------------------------------------------------------------------------
# PERF-02：AioRedisFilter 批量占位 / 登记 / 释放
# ---------------------------------------------------------------------------


async def test_filter_batch_claim_matches_single_semantics():
    server = fakeredis.FakeServer()
    flt = _filter(server)
    other = _filter(server)  # 另一个 worker
    await flt.redis.sadd(_KEY, "done")
    held = await other._claim_fingerprint("held")
    assert held is not None

    claims = await flt._claim_fingerprints(["a", "b", "a", "done", "held"])
    assert [c is not None for c in claims] == [True, True, False, False, False]

    # 登记 a、释放 b：a 之后重复，b 可再次占位
    await flt._commit_fingerprints([claims[0]])
    await flt._release_fingerprints([claims[1]])
    assert await flt.redis.sismember(_KEY, "a")
    assert not await flt.redis.sismember(_KEY, "b")
    again = await other._claim_fingerprints(["a", "b"])
    assert again[0] is None and again[1] is not None
    # 登记删除了占位键
    assert not await flt.redis.exists(flt._claim_key("a"))


async def test_filter_batch_reserve_counts_duplicates_once():
    server = fakeredis.FakeServer()
    flt = _filter(server)
    reqs = [
        Request("http://a.com/1"),
        Request("http://a.com/1"),
        Request("http://a.com/2"),
    ]
    claims = await flt._reserve_fingerprints(reqs)
    assert [c is not None for c in claims] == [True, False, True]
    assert flt._request_count == 3
    assert flt._duplicate_count == 1
    assert flt.stats.values["AioRedisFilter/filtered_count"] == 1


async def test_filter_batch_reloads_scripts_after_noscript():
    """Redis 重启后脚本缓存丢失（NOSCRIPT）：SCRIPT LOAD 后重发，结果不受影响"""
    server = fakeredis.FakeServer()
    flt = _filter(server)
    await flt.redis.script_flush()
    claims = await flt._claim_fingerprints(["x", "y"])
    assert all(c is not None for c in claims)
    await flt.redis.script_flush()
    await flt._commit_fingerprints(claims)
    assert await flt.redis.smembers(_KEY) == {b"x", b"y"}


async def test_filter_batch_claim_redis_down_bypasses():
    flt = AioRedisFilter(redis_key=_KEY, client=None, stats=_Stats())
    broken = MagicMock()
    broken.pipeline.side_effect = ConnectionError("down")
    flt.redis = broken
    claims = await flt._claim_fingerprints(["a", "b"])
    assert all(c is not None for c in claims)  # 宁可重复，不可丢失
    assert flt.stats.values["AioRedisFilter/dedup_bypassed_count"] == 2


async def test_memory_filter_batch_default_is_atomic_check_and_claim():
    flt = _memory_filter()
    reqs = [Request("http://a.com/1"), Request("http://a.com/1")]
    claims = await flt._reserve_fingerprints(reqs)
    assert [c is not None for c in claims] == [True, False]


def _memory_filter():
    return MemoryFilter(SimpleNamespace(settings=SettingManager(), stats=None))


# ---------------------------------------------------------------------------
# PERF-02：Scheduler._enqueue_seed_batch
# ---------------------------------------------------------------------------


async def test_seed_batch_enqueues_once_and_registers_after_put():
    server = fakeredis.FakeServer()
    stored = []
    scheduler, flt, stats, backend = await _scheduler(server, stored)
    assert scheduler._supports_seed_batch()
    reqs = [Request(f"http://a.com/{i}") for i in range(5)]
    reqs.append(Request("http://a.com/1"))  # 批内重复
    reqs.append(Request("http://a.com/1", dont_filter=True))  # 不去重
    results = await scheduler._enqueue_seed_batch(reqs)
    assert results == [True] * 5 + [False, True]
    assert backend.calls == [6]  # 一次写入
    assert len(stored) == 6
    assert stats.values["request_scheduler_count"] == 6
    assert await flt.redis.scard(_KEY) == 5
    # 再产出同一批：全部被过滤
    again = await scheduler._enqueue_seed_batch(
        [Request(f"http://a.com/{i}") for i in range(5)]
    )
    assert again == [False] * 5
    assert backend.calls == [6]
    assert scheduler._duplicate_filtered_count == 6
    assert flt.stats.values["AioRedisFilter/filtered_count"] == 6


async def test_seed_batch_concurrent_workers_enqueue_once():
    server = fakeredis.FakeServer()
    stored = []
    s1, *_ = await _scheduler(server, stored)
    s2, *_ = await _scheduler(server, stored)
    batch = lambda: [Request(f"http://a.com/{i}") for i in range(64)]  # noqa: E731
    r1, r2 = await asyncio.gather(
        s1._enqueue_seed_batch(batch()), s2._enqueue_seed_batch(batch())
    )
    assert sum(r1) + sum(r2) == 64
    assert sorted(u for u, _ in stored) == sorted(r.url for r in batch())


async def test_seed_batch_keeps_priority_and_depth_priority():
    server = fakeredis.FakeServer()
    stored = []
    scheduler, *_ = await _scheduler(server, stored)
    await scheduler._enqueue_seed_batch(
        [Request("http://a.com/hi", priority=200), Request("http://a.com/lo")]
    )
    assert dict(stored) == {"http://a.com/hi": -200, "http://a.com/lo": 0}


async def test_seed_batch_killed_before_put_claims_expire_and_replay_enqueues():
    """STAB-16：一批占位后、写入前被杀，占位到期后重放全部入队"""
    server = fakeredis.FakeServer()
    stored = []
    scheduler, *_ = await _scheduler(server, stored, lease_ms=100, kill=True)
    with pytest.raises(_Killed):
        await scheduler._enqueue_seed_batch(
            [Request(f"http://a.com/{i}") for i in range(3)]
        )
    assert stored == []
    await asyncio.sleep(0.2)
    scheduler2, *_ = await _scheduler(server, stored)
    assert (
        await scheduler2._enqueue_seed_batch(
            [Request(f"http://a.com/{i}") for i in range(3)]
        )
        == [True] * 3
    )


async def test_seed_batch_failed_put_releases_claim_and_counts():
    """写入失败且后端可达：计 queue/put_failed、释放占位（之后同一请求还能入队）"""
    server = fakeredis.FakeServer()
    stored = []
    scheduler, flt, stats, backend = await _scheduler(
        server, stored, fail={"http://a.com/bad"}
    )
    scheduler.queue_manager._backend_unreachable = AsyncMock(return_value=False)
    results = await scheduler._enqueue_seed_batch(
        [Request("http://a.com/ok"), Request("http://a.com/bad")]
    )
    assert results == [True, False]
    assert stats.values["queue/put_failed"] == 1
    assert await flt.redis.smembers(_KEY) == {
        flt._get_fingerprint(Request("http://a.com/ok")).encode()
    }
    backend.fail.clear()
    assert await scheduler._enqueue_seed_batch([Request("http://a.com/bad")]) == [True]


async def test_seed_batch_backend_unreachable_holds_and_retries(monkeypatch):
    """STAB-01：写入失败且后端不可达时等待恢复后逐个重试，成功后登记"""
    from crawlo.core.scheduling import task_scheduler

    monkeypatch.setattr(task_scheduler, "_PUT_RETRY_INITIAL_DELAY", 0.01)
    server = fakeredis.FakeServer()
    stored = []
    scheduler, flt, stats, backend = await _scheduler(
        server, stored, fail={"http://a.com/1", "http://a.com/2"}
    )
    probes = iter([True, True])
    scheduler.queue_manager._backend_unreachable = AsyncMock(
        side_effect=lambda: next(probes, False)
    )
    results = await scheduler._enqueue_seed_batch(
        [
            Request("http://a.com/0"),
            Request("http://a.com/1"),
            Request("http://a.com/2"),
        ]
    )
    assert results == [True, True, True]
    assert backend.single_puts == ["http://a.com/1", "http://a.com/2"]
    assert await flt.redis.scard(_KEY) == 3
    assert "queue/put_failed" not in stats.values
    assert stats.values["queue/backend_unavailable"] >= 2


@pytest.mark.parametrize("policy", ["drop_with_counter", "raise"])
async def test_seed_batch_queue_full_policy(policy):
    server = fakeredis.FakeServer()
    stored = []
    scheduler, flt, stats, backend = await _scheduler(server, stored, policy=policy)
    timeout = QueueFullTimeout(
        queue_name="q", waited_seconds=0.01, queue_size=9, max_size=9
    )
    scheduler.queue_manager.wait_for_capacity = AsyncMock(side_effect=timeout)
    reqs = [Request("http://a.com/1"), Request("http://a.com/2")]
    if policy == "raise":
        with pytest.raises(QueueFullTimeout):
            await scheduler._enqueue_seed_batch(reqs)
    else:
        assert await scheduler._enqueue_seed_batch(reqs) == [False, False]
        assert stats.values["scheduler/enqueue_dropped_count"] == 2
    assert backend.calls == []
    # 占位已释放、指纹未登记：之后还能入队
    scheduler.queue_manager.wait_for_capacity = AsyncMock()
    assert await scheduler._enqueue_seed_batch(reqs) == [True, True]


async def test_seed_batch_falls_back_when_checkpoint_or_memory_filter():
    server = fakeredis.FakeServer()
    stored = []
    scheduler, *_ = await _scheduler(server, stored)
    scheduler._complete_enqueue = True  # 启用检查点：逐个入队（SCN-B-06）
    assert not scheduler._supports_seed_batch()
    scheduler._complete_enqueue = False
    scheduler.dupe_filter = _memory_filter()
    assert not scheduler._supports_seed_batch()
    scheduler.queue_manager.legacy_backpressure = True
    assert not scheduler.queue_manager._supports_put_many()


# ---------------------------------------------------------------------------
# PERF-02：后端 _put_many
# ---------------------------------------------------------------------------


async def test_stream_put_many_routes_priority_and_reports_per_item():
    redis = fakeredis.aioredis.FakeRedis()
    q = RedisStreamQueue(
        redis_url="redis://unused", project_name="p", spider_name="s", consumer_name="c"
    )
    q._redis = redis
    q._connected = True
    await q._ensure_consumer_groups()

    bad = Request("http://a.com/bad")
    original = q._serialize_request

    def serialize(request):
        if request is bad:
            raise ValueError("cannot serialize")
        return original(request)

    q._serialize_request = serialize
    results = await q._put_many(
        [(Request("http://a.com/1"), 0), (bad, 0), (Request("http://a.com/hi"), -200)]
    )
    assert results == [True, False, True]
    assert await redis.xlen(q.stream) == 1
    assert await redis.xlen(q.high_stream) == 1
    first = await q.get(timeout=0)
    assert first.url == "http://a.com/hi"  # 高优先出队


async def test_stream_put_many_redis_error_returns_all_false(monkeypatch):
    from crawlo.queue.backends import redis_stream

    monkeypatch.setattr(redis_stream, "_WRITE_RETRY_DELAYS", ())
    q = RedisStreamQueue(
        redis_url="redis://unused", project_name="p", spider_name="s", consumer_name="c"
    )
    broken = MagicMock()
    broken.pipeline.side_effect = ConnectionError("down")
    q._redis = broken
    q._connected = True
    assert await q._put_many([(Request("http://a.com/1"), 0)]) == [False]


async def test_zset_put_many():
    redis = fakeredis.aioredis.FakeRedis()
    q = RedisPriorityQueue(
        redis_url="redis://unused", project_name="p", spider_name="s"
    )
    q._redis = redis
    q._ensure_connection = AsyncMock()
    results = await q._put_many(
        [(Request("http://a.com/lo"), 5), (Request("http://a.com/hi"), -5)]
    )
    assert results == [True, True]
    assert await q.size() == 2
    assert (await q.get(timeout=0)).url == "http://a.com/hi"


# ---------------------------------------------------------------------------
# PERF-01 / PERF-03：SeedFeeder
# ---------------------------------------------------------------------------


class _FakeScheduler:
    """队列长度 = 已入队数 - 已消费数；记录 async_size 调用次数"""

    def __init__(self, max_size):
        self.queue_manager = SimpleNamespace(max_size=max_size)
        self.queued = 0
        self.consumed = 0
        self.size_calls = 0
        self.peak = 0

    async def async_size(self):
        self.size_calls += 1
        return self.queued - self.consumed

    def add(self, n):
        self.queued += n
        self.peak = max(self.peak, self.queued - self.consumed)


def _feeder_engine(source, scheduler, *, batch):
    batches = []

    async def enqueue(request, origin="seed"):
        scheduler.add(1)
        batches.append(1)
        return True

    async def schedule_batch(requests):
        scheduler.add(len(requests))
        batches.append(len(requests))
        return len(requests)

    engine = SimpleNamespace(
        running=True,
        logger=MagicMock(),
        scheduler=scheduler,
        _start_requests_source=source,
        _start_requests_is_async=False,
        request_sink=SimpleNamespace(enqueue=enqueue),
        _request_available=asyncio.Event(),
        _cluster_node=None,
        _generation_stats=MagicMock(),
        _mark_seed_error=MagicMock(),
        _seed_batch_supported=lambda: batch,
        _schedule_seed_batch=schedule_batch,
    )
    return engine, batches


@pytest.mark.parametrize("batch", [False, True])
async def test_feeder_does_not_query_size_per_seed(batch):
    scheduler = _FakeScheduler(max_size=100000)
    engine, batches = _feeder_engine(iter(range(3000)), scheduler, batch=batch)
    feeder = SeedFeeder(engine, 0.5)
    await feeder.run()
    assert scheduler.queued == 3000
    # 每 256 个种子重新查询一次（此前 3000 次）
    assert scheduler.size_calls <= 3000 // 256 + 2
    if batch:
        assert max(batches) == 64 and len(batches) == -(-3000 // 64)
    else:
        assert set(batches) == {1}


@pytest.mark.parametrize("batch", [False, True])
async def test_feeder_respects_watermark_with_cached_size(monkeypatch, batch):
    """水位 = 40 × 0.5 = 20：队列长度不超过水位；达到水位时暂停，消费后继续"""
    scheduler = _FakeScheduler(max_size=40)
    engine, batches = _feeder_engine(iter(range(200)), scheduler, batch=batch)
    real_sleep = asyncio.sleep

    async def consuming_sleep(delay, *args):
        if delay:
            scheduler.consumed = min(scheduler.queued, scheduler.consumed + 7)
        await real_sleep(0)

    monkeypatch.setattr(seeds.asyncio, "sleep", consuming_sleep)
    feeder = SeedFeeder(engine, 0.5)
    await feeder.run()
    assert scheduler.queued == 200
    assert scheduler.peak <= 20
    assert feeder.paused > 0
    if batch:
        assert max(batches) <= 20  # 批大小不超过到水位的余量


async def test_feeder_enqueues_pulled_seeds_before_reporting_error():
    scheduler = _FakeScheduler(max_size=0)

    def broken():
        yield from range(10)
        raise RuntimeError("boom")

    engine, batches = _feeder_engine(broken(), scheduler, batch=True)
    node = SimpleNamespace(mark_seeds_done=AsyncMock())
    engine._cluster_node = node
    await SeedFeeder(engine, 0.5).run()
    assert scheduler.queued == 10
    engine._mark_seed_error.assert_called_once()
    node.mark_seeds_done.assert_awaited_once()


async def test_feeder_yields_after_each_batch(monkeypatch):
    scheduler = _FakeScheduler(max_size=0)
    engine, _ = _feeder_engine(iter(range(640)), scheduler, batch=True)
    yields = []
    real_sleep = asyncio.sleep

    async def counting_sleep(delay, *args):
        yields.append(delay)
        await real_sleep(delay)

    monkeypatch.setattr(seeds.asyncio, "sleep", counting_sleep)
    await SeedFeeder(engine, 0.5).run()
    assert yields.count(0) >= 9  # 每批 64 个让出一次


async def test_feeder_stop_while_paused_does_not_pull_more():
    scheduler = _FakeScheduler(max_size=10)
    scheduler.queued = 10  # 已达水位
    engine, batches = _feeder_engine(iter(range(100)), scheduler, batch=True)

    async def stop_soon():
        await asyncio.sleep(0.12)
        engine.running = False

    await asyncio.gather(SeedFeeder(engine, 0.5).run(), stop_soon())
    assert batches == []
