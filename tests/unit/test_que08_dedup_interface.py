#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
QUE-08：去重接口

- BaseFilter 提供 requested_async 默认实现（fp → await _add → not added），
  任何子类都有"检查并添加"语义的异步入口
- 统计单点：filtered_count 只计一次（[03 B13]：同步 requested + Scheduler.log_stats 双计数）
- AioRedisFilter 单次 SADD（两个实例共享同一 Redis 并发同 URL 只放行一个）、
  首次创建的集合带 TTL（B15）、不可用放行计数（B16）
"""

import asyncio
import uuid
from collections import defaultdict

import pytest

from crawlo import Request
from crawlo.core.scheduling.task_scheduler import Scheduler
from crawlo.filters import BaseFilter
from crawlo.filters.aioredis_filter import AioRedisFilter
from crawlo.filters.memory_filter import MemoryFileFilter, MemoryFilter
from crawlo.logging import get_logger


class _Stats:
    def __init__(self):
        self.values = defaultdict(int)

    def inc_value(self, key, count=1, start=0):
        self.values[key] += count


class _Settings(dict):
    def get_bool(self, key, default=False):
        return bool(self.get(key, default))


class _Crawler:
    def __init__(self, **settings):
        self.settings = _Settings(settings)
        self.stats = _Stats()


class _SetFilter(BaseFilter):
    """只实现 add_fingerprint / __contains__ 的最小自定义过滤器（旧式子类）"""

    def __init__(self, stats=None):
        super().__init__(get_logger('SetFilter'), stats or _Stats())
        self.fps = set()

    def add_fingerprint(self, fp):
        self.fps.add(fp)

    def __contains__(self, fp):
        return fp in self.fps


class _SyncOnlyFilter(BaseFilter):
    """只重写同步 requested 的旧自定义子类"""

    def __init__(self):
        super().__init__(get_logger('SyncOnly'), _Stats())
        self.calls = 0

    def requested(self, request):
        self.calls += 1
        return self.calls > 1

    def add_fingerprint(self, fp):
        pass

    def __contains__(self, fp):
        return False


# ---------------------------------------------------------------------------
# BaseFilter 默认 requested_async
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_base_default_requested_async_check_and_add():
    f = _SetFilter()
    req = Request('http://example.com/a')
    assert await f.requested_async(req) is False
    assert await f.requested_async(req) is True
    assert await f.requested_async(Request('http://example.com/b')) is False
    assert f.get_stats()['total_requests'] == 3
    assert f.get_stats()['duplicate_requests'] == 1


@pytest.mark.asyncio
async def test_base_default_requested_async_concurrent_only_one_passes():
    f = _SetFilter()
    reqs = [Request('http://example.com/same') for _ in range(20)]
    results = await asyncio.gather(*(f.requested_async(r) for r in reqs))
    assert results.count(False) == 1


@pytest.mark.asyncio
async def test_legacy_sync_requested_override_is_delegated():
    f = _SyncOnlyFilter()
    req = Request('http://example.com/a')
    assert await f.requested_async(req) is False
    assert await f.requested_async(req) is True
    assert f.calls == 2


# ---------------------------------------------------------------------------
# 统计单点（B13）
# ---------------------------------------------------------------------------


def _filters_for_stats(tmp_path):
    crawler = _Crawler(REQUEST_DIR=str(tmp_path))
    yield 'SetFilter', _SetFilter()
    yield 'MemoryFilter', MemoryFilter(_Crawler())
    mff = MemoryFileFilter(crawler)
    yield 'MemoryFileFilter', mff
    mff.close()


@pytest.mark.asyncio
async def test_scheduler_counts_duplicate_once(tmp_path):
    for name, f in _filters_for_stats(tmp_path):
        scheduler = Scheduler(None, f, f.stats, 0)
        req = Request('http://example.com/dup')
        await scheduler.enqueue_request(req)  # 新请求（无队列，返回 False 但已入指纹）
        assert await scheduler.enqueue_request(req) is False
        assert await scheduler.enqueue_request(req) is False
        key = f'{f}/filtered_count'
        assert f.stats.values[key] == 2, name
        assert scheduler._duplicate_filtered_count == 2


def test_sync_requested_then_log_stats_counts_once():
    f = _SetFilter()
    req = Request('http://example.com/a')
    assert f.requested(req) is False
    assert f.requested(req) is True
    f.log_stats(req)  # 旧 Scheduler 的调用顺序
    assert f.stats.values['_SetFilter/filtered_count'] == 1


def test_direct_log_stats_still_counts():
    f = _SetFilter()
    f.log_stats(Request('http://example.com/x'))
    f.log_stats(Request('http://example.com/x'))
    assert f.stats.values['_SetFilter/filtered_count'] == 2


@pytest.mark.asyncio
async def test_memory_file_filter_async_path_no_deprecation_warning(tmp_path):
    # pytest 配置 error::DeprecationWarning：若仍走 add_fingerprint 会直接抛（B18）
    f = MemoryFileFilter(_Crawler(REQUEST_DIR=str(tmp_path)))
    try:
        assert await f.requested_async(Request('http://example.com/a')) is False
        assert await f.requested_async(Request('http://example.com/a')) is True
    finally:
        f.close()


@pytest.mark.asyncio
async def test_memory_filter_stats_summary_counters():
    f = MemoryFilter(_Crawler())
    req = Request('http://example.com/a')
    await f.requested_async(req)
    await f.requested_async(req)
    summary = f.stats_summary
    assert summary['uniques'] == 1
    assert summary['duplicates'] == 1
    assert f.stats.values['MemoryFilter/filtered_count'] == 1


# ---------------------------------------------------------------------------
# AioRedisFilter（127.0.0.1:6379，唯一 key + 清理）
# ---------------------------------------------------------------------------


class _YieldingRedis:
    """每次命令前让出事件循环，模拟网络往返，使多 worker 的命令交错执行。"""

    def __init__(self, redis):
        self._redis = redis

    def __getattr__(self, name):
        attr = getattr(self._redis, name)
        if not callable(attr):
            return attr

        async def call(*args, **kwargs):
            await asyncio.sleep(0.005)
            return await attr(*args, **kwargs)

        return call


@pytest.fixture
async def redis_client():
    redis_asyncio = pytest.importorskip('redis.asyncio')
    client = redis_asyncio.Redis(host='127.0.0.1', port=6379, socket_timeout=2)
    try:
        await client.ping()
    except Exception:
        await client.aclose()
        pytest.skip('Redis 127.0.0.1:6379 不可达')
    keys = []
    yield client, keys
    if keys:
        await client.delete(*keys)
    await client.aclose()


def _key(keys):
    key = f'crawlo:test:que08:{uuid.uuid4().hex}:filter'
    keys.append(key)
    return key


@pytest.mark.asyncio
async def test_redis_two_instances_same_url_only_one_passes(redis_client):
    client, keys = redis_client
    key = _key(keys)
    filters = [
        AioRedisFilter(redis_key=key, client=_YieldingRedis(client)) for _ in range(2)
    ]
    reqs = [Request('http://example.com/new') for _ in range(10)]
    results = await asyncio.gather(
        *(filters[i % 2].requested_async(r) for i, r in enumerate(reqs))
    )
    assert results.count(False) == 1
    assert await client.scard(key) == 1


@pytest.mark.asyncio
async def test_redis_single_sadd_per_request(redis_client):
    client, keys = redis_client
    key = _key(keys)

    calls = []

    class _Spy:
        def __getattr__(self, name):
            calls.append(name)
            return getattr(client, name)

    f = AioRedisFilter(redis_key=key, client=_Spy())
    req = Request('http://example.com/a')
    assert await f.requested_async(req) is False
    assert await f.requested_async(req) is True
    assert calls == ['sadd', 'sadd']


@pytest.mark.asyncio
async def test_redis_ttl_set_on_first_creation(redis_client):
    client, keys = redis_client
    key = _key(keys)
    f = AioRedisFilter(redis_key=key, client=client, ttl=100)
    assert await f.requested_async(Request('http://example.com/a')) is False
    assert 0 < await client.ttl(key) <= 100

    key2 = _key(keys)
    f2 = AioRedisFilter(redis_key=key2, client=client, ttl=100)
    assert await f2._add_fingerprint_async('fp1') is True
    assert await f2._add_fingerprint_async('fp1') is False
    assert 0 < await client.ttl(key2) <= 100


@pytest.mark.asyncio
async def test_redis_filtered_count_once_via_scheduler(redis_client):
    client, keys = redis_client
    stats = _Stats()
    f = AioRedisFilter(redis_key=_key(keys), client=client, stats=stats)
    scheduler = Scheduler(None, f, stats, 0)

    class _AcceptingQueue:
        """入队总是成功的队列替身（STAB-16：Redis 去重在入队成功后才登记指纹）"""

        async def put(self, request, priority=0, **kwargs):
            return True

    scheduler.queue_manager = _AcceptingQueue()
    req = Request('http://example.com/a')
    assert await scheduler.enqueue_request(req) is True
    assert await scheduler.enqueue_request(req) is False
    assert stats.values['AioRedisFilter/filtered_count'] == 1


@pytest.mark.asyncio
async def test_redis_unavailable_passes_and_counts_bypass():
    class _Broken:
        async def sadd(self, *a, **k):
            raise ConnectionError('down')

    stats = _Stats()
    f = AioRedisFilter(redis_key='unused', client=_Broken(), stats=stats)
    req = Request('http://example.com/a')
    assert await f.requested_async(req) is False
    assert await f.requested_async(req) is False
    assert stats.values['AioRedisFilter/dedup_bypassed_count'] == 2
    assert stats.values['AioRedisFilter/filtered_count'] == 0
