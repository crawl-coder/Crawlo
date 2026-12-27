# -*- coding: utf-8 -*-
"""STAB-15：种子 worker 中途退出后剩余种子由在线 worker 接手

- 没抢到种子锁的 worker 在"种子已全部生成"标记写入前关注种子锁，持有者失效（心跳超时 / 锁已释放）
  后抢锁并重新运行 start_requests；持有者健在（心跳正常、锁在续期）时不接手；
- 标记写入前不按空闲退出，leader 也不发起协调退出；
- 启动时抢到锁的 worker 清除上一轮留下的标记；种子生成跑完（耗尽或抛错）后写入标记，被停止中断时不写。

真实 Redis + kill -9 的端到端验证见 tests/scenarios/distributed/test_seed_takeover.py。
"""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

fakeredis = pytest.importorskip("fakeredis")

from crawlo.core.cluster_node import ClusterNode  # noqa: E402
from crawlo.core.runtime.seeds import SeedFeeder  # noqa: E402
from crawlo.utils.redis.keys import ClusterKeys  # noqa: E402
from tests.fixtures.cluster_node import FakeHooks  # noqa: E402

KEYS = ClusterKeys("p", "s")
LOCK = KEYS.seed_generator_lock
DONE = KEYS.seed_generator_done
SETTINGS = {
    "RUN_MODE": "distributed",
    "PROJECT_NAME": "p",
    "SPIDER_NAME": "s",
    "CLUSTER_HEARTBEAT_INTERVAL": 1,
    "CLUSTER_GRACEFUL_SHUTDOWN_TIMEOUT": 1,
}


def _registry(redis, timeout=8):
    from crawlo.cluster.registry import WorkerRegistry
    from crawlo.utils.redis.keys import RedisKeyManager

    return WorkerRegistry(redis, RedisKeyManager("p", "s"), worker_timeout=timeout)


async def _node(redis, registry, settings=None):
    node = ClusterNode(dict(SETTINGS, **(settings or {})), FakeHooks(), logger=Mock())
    node.state.redis = redis
    node.state.registry = registry
    node.state.worker_id = await registry.register({})
    return node


async def _follower(redis, registry, holder_id):
    """启动时没抢到种子锁（锁由 holder_id 持有）的 worker"""
    await redis.set(LOCK, holder_id, ex=120)
    node = await _node(redis, registry)
    assert await node.acquire_seed_role() is False
    assert node._awaiting_cluster_seeds is True
    return node


async def _kill_heartbeat(redis, registry, worker_id):
    await redis.zadd(registry.heartbeats_key, {f"worker:{worker_id}": time.time() - 60})


async def test_live_holder_generating_slowly_is_not_taken_over():
    redis = fakeredis.aioredis.FakeRedis()
    registry = _registry(redis)
    holder = await registry.register({})
    node = await _follower(redis, registry, holder)
    # 持有者心跳正常、锁在续期（剩余 TTL 很短也不接手：以持有者是否存活为准）
    for _ in range(3):
        await redis.expire(LOCK, 5)
        assert await node._try_take_over_seeds() is False
    assert (await redis.get(LOCK)).decode() == holder
    assert getattr(node.hooks, "seed_generation_starts", 0) == 0
    assert node._awaiting_cluster_seeds is True
    assert node.seed_lock_key is None


async def test_watch_loop_keeps_waiting_while_holder_alive():
    redis = fakeredis.aioredis.FakeRedis()
    registry = _registry(redis)
    holder = await registry.register({})
    node = await _follower(redis, registry, holder)
    task = asyncio.create_task(node.seed_watch_loop())
    await asyncio.sleep(0.2)
    assert not task.done()
    assert (await redis.get(LOCK)).decode() == holder
    # 种子 worker 跑完：写入标记后关注循环结束，不再接手
    await redis.set(DONE, holder)
    node._stop_signal.set()
    await asyncio.wait_for(task, 2)
    assert getattr(node.hooks, "seed_generation_starts", 0) == 0


async def test_dead_holder_is_taken_over_and_start_requests_rerun():
    redis = fakeredis.aioredis.FakeRedis()
    registry = _registry(redis)
    holder = await registry.register({})
    node = await _follower(redis, registry, holder)
    await _kill_heartbeat(redis, registry, holder)
    gen = asyncio.get_running_loop().create_future()
    node.hooks.seed_task = gen

    assert await node._try_take_over_seeds() is True
    assert (await redis.get(LOCK)).decode() == node.worker_id
    assert node.hooks.seed_generation_starts == 1
    assert node.seed_lock_key == LOCK
    assert node._awaiting_cluster_seeds is False
    assert node._seed_takeover_task is gen
    assert node.seed_renewal_task is not None
    # 接手者种子未生成完前不写标记；跑完后写入
    assert await redis.get(DONE) is None
    await node.mark_seeds_done()
    assert (await redis.get(DONE)).decode() == node.worker_id
    await node.cancel_seed_renewal()
    assert gen.cancelled()


async def test_released_lock_without_done_marker_is_taken_over():
    """持有者被 SIGTERM 等优雅停止（释放锁）但种子未生成完：同样接手"""
    redis = fakeredis.aioredis.FakeRedis()
    registry = _registry(redis)
    holder = await registry.register({})
    node = await _follower(redis, registry, holder)
    await redis.delete(LOCK)
    assert await node._try_take_over_seeds() is True
    # 没有生成任务（start_requests 没有种子）：直接记为完成，其他 worker 不再等待
    assert (await redis.get(DONE)).decode() == node.worker_id
    await node.cancel_seed_renewal()


async def test_done_marker_prevents_takeover():
    redis = fakeredis.aioredis.FakeRedis()
    registry = _registry(redis)
    holder = await registry.register({})
    node = await _follower(redis, registry, holder)
    await _kill_heartbeat(redis, registry, holder)
    await redis.set(DONE, holder)
    assert await node._try_take_over_seeds() is False
    assert (await redis.get(LOCK)).decode() == holder
    assert node._awaiting_cluster_seeds is False


async def test_startup_acquire_clears_previous_done_marker():
    redis = fakeredis.aioredis.FakeRedis()
    registry = _registry(redis)
    await redis.set(DONE, "previous-run")
    node = await _node(redis, registry)
    assert await node.acquire_seed_role() is True
    assert await redis.get(DONE) is None
    assert node._awaiting_cluster_seeds is False
    await node.cancel_seed_renewal()


async def test_failed_startup_acquire_keeps_done_marker():
    redis = fakeredis.aioredis.FakeRedis()
    registry = _registry(redis)
    holder = await registry.register({})
    await redis.set(DONE, holder)
    await _follower(redis, registry, holder)
    assert (await redis.get(DONE)).decode() == holder


async def test_mark_seeds_done_only_by_holder():
    redis = fakeredis.aioredis.FakeRedis()
    registry = _registry(redis)
    holder = await registry.register({})
    node = await _follower(redis, registry, holder)
    await node.mark_seeds_done()
    assert await redis.get(DONE) is None


async def test_idle_not_counted_until_cluster_seeds_done():
    redis = fakeredis.aioredis.FakeRedis()
    registry = _registry(redis)
    holder = await registry.register({})
    node = await _follower(redis, registry, holder)
    node.idle_timeout = 1
    scheduler = SimpleNamespace(next_request_blocking=AsyncMock(return_value=None))
    node.hooks.scheduler = scheduler
    node.idle_since = time.monotonic() - 100  # 已远超空闲超时
    assert await node._on_idle(1) is False
    assert node.idle_since is None
    # 标记写入后，队列空的空闲轮次顺带读到标记并开始空闲计时
    await redis.set(DONE, holder)
    assert await node._on_idle(1) is False
    assert node._awaiting_cluster_seeds is False
    assert node.idle_since is not None
    node.idle_since = time.monotonic() - 100
    assert await node._on_idle(1) is True


async def test_leader_does_not_shutdown_before_cluster_seeds_done(monkeypatch):
    redis = fakeredis.aioredis.FakeRedis()
    registry = _registry(redis)
    holder = await registry.register({})
    node = await _follower(redis, registry, holder)
    node.state.registry = None  # 只看种子条件
    # 跳过协调退出条件中 2 秒后的队列复查等待
    monkeypatch.setattr("crawlo.core.cluster_node.asyncio.sleep", AsyncMock())
    assert await node.check_leader_shutdown_conditions() is False
    # 读到标记后其他条件满足即可退出
    await redis.set(DONE, holder)
    assert await node.check_leader_shutdown_conditions() is True
    assert node._awaiting_cluster_seeds is False


async def test_standalone_node_never_awaits_cluster_seeds():
    node = ClusterNode({}, FakeHooks(), logger=Mock())
    assert await node.acquire_seed_role() is True
    assert node._awaiting_cluster_seeds is False
    assert node._idle_blocked() is False


def _feeder_engine(source, running=True):
    node = SimpleNamespace(mark_seeds_done=AsyncMock())
    sink = SimpleNamespace(enqueue=AsyncMock())
    engine = SimpleNamespace(
        running=running,
        logger=Mock(),
        scheduler=None,
        _start_requests_source=source,
        _start_requests_is_async=False,
        request_sink=sink,
        _request_available=asyncio.Event(),
        _cluster_node=node,
        _generation_stats=Mock(),
        _mark_seed_error=Mock(),
    )
    return engine, node


async def test_seed_feeder_marks_done_after_start_requests_exhausted():
    engine, node = _feeder_engine(iter([1, 2, 3]))
    await SeedFeeder(engine, 0.5).run()
    node.mark_seeds_done.assert_awaited_once()


async def test_seed_feeder_marks_done_after_start_requests_error():
    def broken():
        yield 1
        raise RuntimeError("boom")

    engine, node = _feeder_engine(broken())
    await SeedFeeder(engine, 0.5).run()
    node.mark_seeds_done.assert_awaited_once()


async def test_seed_feeder_interrupted_by_stop_does_not_mark_done():
    engine, node = _feeder_engine(iter(range(100)))

    async def stop_after_first(request, origin="seed"):
        engine.running = False

    engine.request_sink.enqueue = stop_after_first
    await SeedFeeder(engine, 0.5).run()
    node.mark_seeds_done.assert_not_awaited()


async def test_legacy_generation_marks_done_only_when_completed():
    from crawlo.core.engine_generation import RequestGenerationMixin

    class _Gen(RequestGenerationMixin):
        def __init__(self, source):
            self.running = True
            self.scheduler = None
            self.task_manager = None
            self.logger = Mock()
            self._close_reason = "finished"
            self._start_requests_source = source
            self._start_requests_is_async = False
            self._cluster_node = SimpleNamespace(mark_seeds_done=AsyncMock())
            self.enqueued = []

        async def enqueue_request(self, request, **kwargs):
            self.enqueued.append(request)
            if request == "stop":
                self.running = False

    done = _Gen(iter([1, 2]))
    await done._traditional_request_generation()
    done._cluster_node.mark_seeds_done.assert_awaited_once()

    stopped = _Gen(iter(["stop", 1, 2]))
    await stopped._traditional_request_generation()
    stopped._cluster_node.mark_seeds_done.assert_not_awaited()
