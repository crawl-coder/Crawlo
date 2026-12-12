#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
1.7.5 P1 缺陷回归测试（queue_core 组）

QUE-B1  QueueManager.size() 对 Redis ZSET 恒 0
QUE-B3b ZSET 出队后不 HDEL，requests_data HASH 无限增长
QUE-B6  Stream empty() 字符串比较消息 ID
QUE-B14 AioRedisFilter SISMEMBER→SADD 非原子，并发同一新 URL 都放行
QUE-B16 AioRedisFilter 一次连接失败后永久不去重
CORE-B4 集群 drain / leader 空闲判断不看 task_manager 在途任务
CORE-B5 close_spider 在 reason='finished' 时不等在途任务
CORE-B7 Spider.spider_opened() 从未被调用
"""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

fakeredis = pytest.importorskip("fakeredis")

from crawlo import Request  # noqa: E402
from crawlo.core.cluster_node import ClusterNode, EngineClusterHooks  # noqa: E402
from crawlo.core.engine import Engine  # noqa: E402
from crawlo.core.scheduling.task_manager import TaskManager  # noqa: E402
from crawlo.filters.aioredis_filter import AioRedisFilter  # noqa: E402
from crawlo.queue.backends.redis_priority import RedisPriorityQueue  # noqa: E402
from crawlo.queue.backends.redis_stream import RedisStreamQueue  # noqa: E402
from crawlo.queue.config import QueueConfig  # noqa: E402
from crawlo.queue.queue_manager import QueueManager  # noqa: E402
from crawlo.queue.queue_types import QueueType  # noqa: E402


@pytest.fixture
def redis():
    return fakeredis.aioredis.FakeRedis()


def _zset_queue(redis):
    q = RedisPriorityQueue(
        redis_url="redis://unused", project_name="p1proj", spider_name="p1spider"
    )
    q._redis = redis
    q._ensure_connection = AsyncMock()
    return q


# ---------------------------------------------------------------------------
# QUE-B1
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_queue_manager_size_reflects_redis_zset_backend(redis):
    backend = _zset_queue(redis)
    await backend.put(Request("http://example.com/a"), 0)
    await backend.put(Request("http://example.com/b"), 0)

    manager = QueueManager(QueueConfig(queue_type="redis"))
    manager._queue = backend
    manager._queue_type = QueueType.REDIS

    assert await manager.size() == 2
    assert await manager.async_empty() is False


# ---------------------------------------------------------------------------
# QUE-B3b
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["get", "get_blocking"])
async def test_zset_dequeue_removes_payload_from_data_hash(redis, method):
    queue = _zset_queue(redis)
    data_key = queue.key_manager.get_requests_data_key()
    await queue.put(Request("http://example.com/a"), 0)
    assert await redis.hlen(data_key) == 1

    request = await getattr(queue, method)(timeout=1)

    assert request is not None and request.url == "http://example.com/a"
    assert await redis.zcard(queue.queue_name) == 0
    assert await redis.hlen(data_key) == 0


# ---------------------------------------------------------------------------
# QUE-B6
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stream_empty_compares_message_ids_numerically():
    queue = RedisStreamQueue(
        redis_url="redis://unused", project_name="p", spider_name="s"
    )
    queue._connected = True
    queue._redis = Mock()
    queue._redis.xinfo_stream = AsyncMock(
        return_value={"last-generated-id": b"5-10", "length": 10}
    )
    queue._redis.xinfo_groups = AsyncMock(
        return_value=[{"pending": 0, "last-delivered-id": b"5-9"}]
    )

    # 5-9 < 5-10：仍有未投递消息，不能判空（字符串比较会认为 '5-9' > '5-10'）
    assert await queue.empty() is False

    queue._redis.xinfo_groups = AsyncMock(
        return_value=[{"pending": 0, "last-delivered-id": b"5-10"}]
    )
    assert await queue.empty() is True


# ---------------------------------------------------------------------------
# QUE-B14 / QUE-B16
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
            await asyncio.sleep(0.01)
            return await attr(*args, **kwargs)

        return call


@pytest.mark.asyncio
async def test_redis_filter_concurrent_same_url_only_one_passes(redis):
    filters = [
        AioRedisFilter(redis_key="p1:filter", client=_YieldingRedis(redis))
        for _ in range(2)
    ]
    request = Request("http://example.com/new")

    results = await asyncio.gather(*(f.requested_async(request) for f in filters))

    assert sorted(results) == [False, True]


@pytest.mark.asyncio
async def test_redis_filter_recovers_after_connection_failure(redis):
    pool = Mock()
    pool.get_connection = AsyncMock(side_effect=[ConnectionError("down"), redis])
    dupe_filter = AioRedisFilter(redis_key="p1:filter", client=None)
    dupe_filter._redis_pool = pool
    request = Request("http://example.com/x")

    # 首次连接失败：放行
    assert await dupe_filter.requested_async(request) is False
    # 重试间隔过去后应重新连接并恢复去重
    dupe_filter._connection_failed_at = -1e9
    assert await dupe_filter.requested_async(request) is False
    assert await dupe_filter.requested_async(request) is True


# ---------------------------------------------------------------------------
# CORE-B4
# ---------------------------------------------------------------------------


def _cluster_node():
    """ClusterNode + 真实 EngineClusterHooks（在途取自 engine.task_manager.current_task）"""
    engine = Mock()
    engine.running = True
    engine.scheduler = None
    engine._background_tasks = set()
    engine._start_requests_source = None
    engine._crawl_pending = 0
    engine.task_manager = TaskManager(4)
    node = ClusterNode({}, EngineClusterHooks(engine), logger=Mock())
    return node, engine


@pytest.mark.asyncio
async def test_leader_not_idle_while_task_manager_has_inflight_crawl():
    node, engine = _cluster_node()
    task = asyncio.ensure_future(asyncio.sleep(10))
    engine.task_manager.current_task.add(task)
    try:
        assert await node.check_leader_shutdown_conditions() is False
    finally:
        task.cancel()


@pytest.mark.asyncio
async def test_drain_waits_for_task_manager_inflight_crawl():
    node, engine = _cluster_node()
    finished = []

    async def crawl():
        await asyncio.sleep(0.05)
        finished.append(True)

    task = asyncio.ensure_future(crawl())
    engine.task_manager.current_task.add(task)

    await node.drain()

    assert finished == [True]


@pytest.mark.asyncio
async def test_leader_not_idle_while_request_waits_for_slot():
    """[01 B4]：已派发、仍在等并发槽的请求（_crawl_pending）同样算在途"""
    node, engine = _cluster_node()
    engine._crawl_pending = 1
    assert node.hooks.inflight_count() == 1
    assert node.hooks.is_locally_idle() is False
    assert await node.check_leader_shutdown_conditions() is False


# ---------------------------------------------------------------------------
# CORE-B5
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_close_spider_finished_waits_for_inflight_before_closing_pipelines():
    engine = Engine.__new__(Engine)
    engine._spider_closed = False
    engine._close_reason = "finished"
    engine.logger = Mock()
    engine.spider = None
    engine.crawler = None
    engine.downloader = None
    engine.scheduler = None
    engine.days = 0
    engine._checkpoint = Mock(clear_checkpoint=AsyncMock(), save_checkpoint=AsyncMock())
    engine._cluster_node = Mock(stop=AsyncMock())
    engine.task_manager = TaskManager(4)

    events = []

    async def crawl():
        await asyncio.sleep(0.05)
        events.append("crawl_done")

    async def close_pipelines():
        events.append("pipelines_closed")

    engine.processor = Mock()
    engine.processor.pipelines.close = close_pipelines
    task = asyncio.ensure_future(crawl())
    engine.task_manager.current_task.add(task)

    await engine.close_spider(reason="finished")

    assert events == ["crawl_done", "pipelines_closed"]


# ---------------------------------------------------------------------------
# CORE-B7
# ---------------------------------------------------------------------------


def _engine_for_open(spider):
    engine = Engine.__new__(Engine)
    engine.spider = spider
    engine.logger = Mock()
    engine._background_tasks = set()
    engine.crawler = Mock()
    engine.crawler.subscriber.notify = AsyncMock()
    engine.crawl = AsyncMock()
    return engine


@pytest.mark.asyncio
async def test_open_spider_calls_async_spider_opened_hook():
    calls = []

    class S:
        async def spider_opened(self):
            calls.append("async")

    engine = _engine_for_open(S())
    await engine._open_spider()

    assert calls == ["async"]
    engine.crawl.assert_awaited_once()


@pytest.mark.asyncio
async def test_open_spider_tolerates_sync_missing_and_failing_hook():
    calls = []

    class Sync:
        def spider_opened(self):
            calls.append("sync")

    class Failing:
        async def spider_opened(self):
            raise RuntimeError("boom")

    for spider in (Sync(), object(), Failing()):
        engine = _engine_for_open(spider)
        await engine._open_spider()
        engine.crawl.assert_awaited_once()

    assert calls == ["sync"]
