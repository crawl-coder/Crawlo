# -*- coding: UTF-8 -*-
"""STAB-16：请求去重先检查、入队成功后再登记指纹（进程被杀时不丢请求）。

此前调度器先登记指纹（Redis 去重 SADD），隔几次往返才写入队列；worker 在这之间被 kill -9 时
指纹已存在、请求不在队列中，父请求回收重抓 / 种子接手重跑时该请求被去重过滤而永久漏抓。
现在 Redis 去重先占位（未登记时 ``SET NX PX 租期``，worker 之间互斥），入队成功后再登记并删除占位：
入队前被 kill -9 时占位在租期后失效，重放可以重新入队；入队与登记之间被杀只会多一条重复请求。

"进程被杀"用 BaseException 子类模拟：在指定步骤抛出后丢弃整个 worker 状态（调度器、过滤器实例），
只保留 Redis 中的数据（fakeredis 共享服务端），再用新的 worker 重放同一请求。
"""

import asyncio
from unittest.mock import MagicMock

import fakeredis
import pytest

from crawlo import Request
from crawlo.core.scheduling.task_scheduler import Scheduler
from crawlo.filters import aioredis_filter
from crawlo.filters.aioredis_filter import AioRedisFilter
from crawlo.queue.config import QueueConfig
from crawlo.queue.queue_manager import QueueManager
from crawlo.settings.setting_manager import SettingManager

_KEY = "crawlo:p:s:dedup:request"


class _Killed(BaseException):
    """模拟 kill -9：不被任何 except Exception 捕获，worker 状态随后整体丢弃"""


class _Stats:
    def __init__(self):
        self.values = {}

    def inc_value(self, key, count=1):
        self.values[key] = self.values.get(key, 0) + count


class _Queue:
    """记录入队的请求；``kill_on_put`` 为真时在写入前"被杀"，``kill_after_put`` 在写入后"被杀"，
    ``yield_on_put`` 在写入前让出事件循环（模拟一次 Redis 往返）"""

    def __init__(self, stored, *, kill_on_put=False, kill_after_put=False):
        self.stored = stored
        self.kill_on_put = kill_on_put
        self.kill_after_put = kill_after_put

    async def put(self, request, priority=0, **kwargs):
        await asyncio.sleep(0)
        if self.kill_on_put:
            raise _Killed()
        self.stored.append(request.url)
        if self.kill_after_put:
            raise _Killed()
        return True


async def _worker(server, stored, *, checkpoint=False, lease_ms=None, **queue_kwargs):
    """一个 worker：新的调度器 + 新的 AioRedisFilter 实例，共享 fakeredis 服务端"""
    crawler = MagicMock()
    settings = SettingManager()
    settings.set("CHECKPOINT_ENABLED", checkpoint)
    crawler.settings = settings
    stats = _Stats()
    flt = AioRedisFilter(redis_key=_KEY, client=None, stats=stats)
    flt.redis = fakeredis.aioredis.FakeRedis(server=server)
    if lease_ms is not None:
        flt._claim_lease_ms = lease_ms
    scheduler = Scheduler(crawler, flt, stats, 0)
    qm = QueueManager(
        QueueConfig(queue_type="memory", max_queue_size=1000, settings=SettingManager())
    )
    await qm.initialize()
    queue = _Queue(stored, **queue_kwargs)
    qm.put = queue.put
    scheduler.queue_manager = qm
    return scheduler, flt, stats


@pytest.mark.parametrize("checkpoint", [False, True])
@pytest.mark.asyncio
async def test_killed_before_enqueue_request_not_lost_on_replay(checkpoint):
    server = fakeredis.FakeServer()
    stored = []
    scheduler, _, _ = await _worker(
        server, stored, checkpoint=checkpoint, kill_on_put=True, lease_ms=100
    )
    req = Request("http://a.com/child")

    with pytest.raises(_Killed):
        await scheduler.enqueue_request(req, block=False)
    assert stored == []

    # 父请求被 PEL 回收重抓 / 种子接手重跑（晚于占位租期）：新 worker 重放同一请求，必须入队
    await asyncio.sleep(0.2)
    scheduler2, _, stats2 = await _worker(server, stored, checkpoint=checkpoint)
    assert await scheduler2.enqueue_request(Request("http://a.com/child"), block=False)
    assert stored == ["http://a.com/child"]
    assert "AioRedisFilter/filtered_count" not in stats2.values
    # 入队成功后已登记：再产出同一请求被过滤
    assert not await scheduler2.enqueue_request(
        Request("http://a.com/child"), block=False
    )
    assert stats2.values["AioRedisFilter/filtered_count"] == 1


@pytest.mark.asyncio
async def test_killed_after_enqueue_before_register_at_least_once():
    """入队成功、登记前被杀：重放时再入队一次（至少一次，不丢）"""
    server = fakeredis.FakeServer()
    stored = []
    scheduler, _, _ = await _worker(server, stored, kill_after_put=True, lease_ms=100)
    with pytest.raises(_Killed):
        await scheduler.enqueue_request(Request("http://a.com/x"), block=False)

    await asyncio.sleep(0.2)
    scheduler2, _, _ = await _worker(server, stored)
    assert await scheduler2.enqueue_request(Request("http://a.com/x"), block=False)
    assert stored == ["http://a.com/x", "http://a.com/x"]


@pytest.mark.asyncio
async def test_registered_only_after_successful_enqueue():
    server = fakeredis.FakeServer()
    stored = []
    scheduler, flt, _ = await _worker(server, stored)
    client = flt.redis

    async def put(request, priority=0, **kwargs):
        # 入队时指纹尚未登记
        assert not await client.sismember(_KEY, request.fingerprint())
        stored.append(request.url)
        return True

    scheduler.queue_manager.put = put
    req = Request("http://a.com/y")
    assert await scheduler.enqueue_request(req, block=False)
    assert await client.sismember(_KEY, req.fingerprint())
    assert not await client.exists(flt._claim_key(req.fingerprint()))


@pytest.mark.asyncio
async def test_same_process_concurrent_duplicates_enqueued_once():
    server = fakeredis.FakeServer()
    stored = []
    scheduler, flt, stats = await _worker(server, stored)

    results = await asyncio.gather(
        *(
            scheduler.enqueue_request(Request("http://a.com/same"), block=False)
            for _ in range(20)
        )
    )
    assert sum(1 for r in results if r) == 1
    assert stored == ["http://a.com/same"]
    assert stats.values["AioRedisFilter/filtered_count"] == 19
    assert not await flt.redis.exists(
        flt._claim_key(Request("http://a.com/same").fingerprint())
    )
    # 之后再产出仍被过滤（已登记）
    assert not await scheduler.enqueue_request(
        Request("http://a.com/same"), block=False
    )
    assert stored == ["http://a.com/same"]


@pytest.mark.asyncio
async def test_put_failure_does_not_register_and_releases_placeholder(monkeypatch):
    """入队失败（后端可达、失败另有原因）：不登记、不需要撤销，同一请求之后还能入队"""
    server = fakeredis.FakeServer()
    stored = []
    scheduler, flt, stats = await _worker(server, stored)
    calls = {"n": 0}

    async def put(request, priority=0, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return False
        stored.append(request.url)
        return True

    async def reachable():
        return False

    scheduler.queue_manager.put = put
    monkeypatch.setattr(scheduler.queue_manager, "_backend_unreachable", reachable)
    req = Request("http://a.com/bad")
    assert not await scheduler.enqueue_request(req, block=False)
    assert stats.values["queue/put_failed"] == 1
    assert "queue/dedup_discard_failed" not in stats.values
    assert not await flt.redis.sismember(_KEY, req.fingerprint())
    assert not await flt.redis.exists(flt._claim_key(req.fingerprint()))
    assert await scheduler.enqueue_request(Request("http://a.com/bad"), block=False)
    assert stored == ["http://a.com/bad"]


@pytest.mark.asyncio
async def test_check_failure_bypasses_dedup_and_still_registers():
    """检查时 Redis 出错：按新请求放行（宁可重复，不丢），计 bypass；入队成功后照常尝试登记"""
    server = fakeredis.FakeServer()
    stored = []
    scheduler, flt, stats = await _worker(server, stored)
    real = flt.redis

    class _BrokenCheck:
        def __getattr__(self, name):
            return getattr(real, name)

        async def evalsha(self, sha, *a, **kw):
            if sha == aioredis_filter._CLAIM_SHA:
                raise ConnectionError("down")
            return await real.evalsha(sha, *a, **kw)

    flt.redis = _BrokenCheck()
    req = Request("http://a.com/b")
    assert await scheduler.enqueue_request(req, block=False)
    assert stats.values["AioRedisFilter/dedup_bypassed_count"] == 1
    assert await real.sismember(_KEY, req.fingerprint())


@pytest.mark.asyncio
async def test_register_failure_after_enqueue_keeps_request():
    """入队后登记失败：请求已在队列中，返回 True（之后可能重复抓取一次）"""
    server = fakeredis.FakeServer()
    stored = []
    scheduler, flt, _ = await _worker(server, stored)
    real = flt.redis

    class _BrokenAdd:
        def __getattr__(self, name):
            return getattr(real, name)

        async def evalsha(self, sha, *a, **kw):
            if sha == aioredis_filter._COMMIT_SHA:
                raise ConnectionError("down")
            return await real.evalsha(sha, *a, **kw)

    flt.redis = _BrokenAdd()
    assert await scheduler.enqueue_request(Request("http://a.com/c"), block=False)
    assert stored == ["http://a.com/c"]
    assert not await real.sismember(_KEY, Request("http://a.com/c").fingerprint())


@pytest.mark.asyncio
async def test_cross_worker_concurrent_duplicates_enqueued_once():
    """不同 worker（各自的过滤器实例、共享 Redis）并发产出同一请求：占位互斥，只入队一次"""
    server = fakeredis.FakeServer()
    stored = []
    workers = [await _worker(server, stored) for _ in range(3)]

    results = await asyncio.gather(
        *(
            workers[i % 3][0].enqueue_request(
                Request("http://a.com/shared"), block=False
            )
            for i in range(30)
        )
    )
    assert sum(1 for r in results if r) == 1
    assert stored == ["http://a.com/shared"]


@pytest.mark.asyncio
async def test_claim_held_by_live_worker_filters_other_workers():
    """持有者正在入队（占位未过期）时，其他 worker 产出的同一请求被过滤"""
    server = fakeredis.FakeServer()
    stored = []
    gate = asyncio.Event()
    scheduler1, _, _ = await _worker(server, stored)

    async def slow_put(request, priority=0, **kwargs):
        await gate.wait()
        stored.append(request.url)
        return True

    scheduler1.queue_manager.put = slow_put
    task = asyncio.ensure_future(
        scheduler1.enqueue_request(Request("http://a.com/slow"), block=False)
    )
    await asyncio.sleep(0.01)
    scheduler2, _, _ = await _worker(server, stored)
    assert not await scheduler2.enqueue_request(
        Request("http://a.com/slow"), block=False
    )
    gate.set()
    assert await task
    assert stored == ["http://a.com/slow"]


@pytest.mark.asyncio
async def test_claim_resent_after_timeout_not_treated_as_duplicate():
    """Redis 卡住超过 socket_timeout 时 redis-py 重发占位命令，服务端两次都执行：
    重发不能把自己刚写下的占位当作"他人占位"而过滤请求（同 STAB-01 的 SADD 重发问题）"""
    server = fakeredis.FakeServer()
    stored = []
    scheduler, flt, _ = await _worker(server, stored)
    real = flt.redis

    class _Resending:
        def __getattr__(self, name):
            return getattr(real, name)

        async def evalsha(self, sha, *a, **kw):
            if sha == aioredis_filter._CLAIM_SHA:
                await real.evalsha(sha, *a, **kw)  # 第一次：回复丢失
            return await real.evalsha(sha, *a, **kw)

    flt.redis = _Resending()
    req = Request("http://a.com/resend")
    assert await scheduler.enqueue_request(req, block=False)
    assert stored == ["http://a.com/resend"]
    assert await real.sismember(_KEY, req.fingerprint())
    assert not await real.exists(flt._claim_key(req.fingerprint()))


@pytest.mark.asyncio
async def test_release_does_not_delete_others_claim():
    """占位过期后被他人重新占位：原持有者入队失败释放时不删除他人的占位"""
    server = fakeredis.FakeServer()
    flt = AioRedisFilter(redis_key=_KEY, client=None, stats=None)
    flt.redis = fakeredis.aioredis.FakeRedis(server=server)
    other = AioRedisFilter(redis_key=_KEY, client=None, stats=None)
    other.redis = fakeredis.aioredis.FakeRedis(server=server)
    flt._claim_lease_ms = 50
    mine = await flt._claim_fingerprint("fp")
    assert mine is not None
    await asyncio.sleep(0.1)
    theirs = await other._claim_fingerprint("fp")
    assert theirs is not None
    await flt._release_fingerprint(mine)
    assert await flt.redis.get(flt._claim_key("fp")) == theirs[1].encode()
    assert await flt._claim_fingerprint("fp") is None
    # 原持有者入队成功后登记：指纹已登记，此后的占位都判为重复
    await flt._commit_fingerprint(mine)
    assert await flt.redis.sismember(_KEY, "fp")
    assert await other._claim_fingerprint("fp") is None


@pytest.mark.asyncio
async def test_noscript_falls_back_to_eval():
    server = fakeredis.FakeServer()
    stored = []
    scheduler, flt, _ = await _worker(server, stored)
    await flt.redis.script_flush()
    assert await scheduler.enqueue_request(Request("http://a.com/n"), block=False)
    assert await flt.redis.sismember(_KEY, Request("http://a.com/n").fingerprint())


def test_claim_lease_from_settings():
    settings = SettingManager()
    # 默认：min(90 - 15, 120) / 2 = 37.5 → 上限 15 秒
    assert aioredis_filter._claim_lease_from_settings(settings) == 15000
    settings.set("CLUSTER_WORKER_TIMEOUT", 8)
    settings.set("CLUSTER_HEARTBEAT_INTERVAL", 2)
    settings.set("DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE", 10)
    assert aioredis_filter._claim_lease_from_settings(settings) == 3000
    settings.set("CLUSTER_WORKER_TIMEOUT", 2)
    assert aioredis_filter._claim_lease_from_settings(settings) == 1000


@pytest.mark.asyncio
async def test_requested_async_contract_unchanged():
    """公开的 requested_async 仍是原子的"检查并登记"（直接调用方不受影响）"""
    server = fakeredis.FakeServer()
    flt = AioRedisFilter(redis_key=_KEY, client=None, stats=None)
    flt.redis = fakeredis.aioredis.FakeRedis(server=server)
    assert await flt.requested_async(Request("http://a.com/r")) is False
    assert await flt.requested_async(Request("http://a.com/r")) is True


@pytest.mark.asyncio
async def test_subclass_overriding_requested_async_keeps_old_path():
    """重写了 requested_async 的自定义子类仍走"判重即登记"的旧路径"""
    seen = []

    class _Custom(AioRedisFilter):
        async def requested_async(self, request):
            seen.append(request.url)
            return False

    server = fakeredis.FakeServer()
    stored = []
    scheduler, _, _ = await _worker(server, stored)
    flt = _Custom(redis_key=_KEY, client=None, stats=None)
    flt.redis = fakeredis.aioredis.FakeRedis(server=server)
    scheduler.dupe_filter = flt
    assert await scheduler.enqueue_request(Request("http://a.com/o"), block=False)
    assert seen == ["http://a.com/o"]
    assert stored == ["http://a.com/o"]
