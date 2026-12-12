# -*- coding: utf-8 -*-
"""CLU-05：failover 只回收死亡 consumer 的 PEL、原子重入队、与主动扫描合并；registry 修复（[08 C2/C3]）。

- [08 B2] ``update_status`` 不刷新心跳 → 标 suspect 后 suspect_timeout 到期即确认死亡
- [08 B3] 先检测后清理（回归）
- [08 B4] ``get_active_workers`` 无副作用
- [08 B5] failover / 主动 stale 扫描不回收活着但很慢的 worker 的消息
- [08 B9] 心跳恢复时 suspect → running
- 维护循环：failover 与 leader 协调退出共用一个循环、一把锁
"""

import asyncio
import time
from unittest.mock import AsyncMock, Mock

import pytest

fakeredis = pytest.importorskip("fakeredis")

from crawlo.cluster.failover import FailoverManager  # noqa: E402
from crawlo.cluster.lock import DistributedLock  # noqa: E402
from crawlo.cluster.registry import WorkerRegistry, worker_consumer_matcher  # noqa: E402
from crawlo.http.request import Request  # noqa: E402
from crawlo.queue.backends.redis_stream import RedisStreamQueue  # noqa: E402
from crawlo.utils.redis.keys import RedisKeyManager  # noqa: E402
from tests.fixtures.cluster_node import make_node  # noqa: E402


def _registry(redis, timeout=2):
    return WorkerRegistry(redis, RedisKeyManager("p", "s"), worker_timeout=timeout)


async def _queue(redis, consumer, *, limit=3):
    q = RedisStreamQueue(
        redis_url="redis://unused",
        project_name="p",
        spider_name="s",
        consumer_name=consumer,
        consumer_idle_timeout=50,
        delivery_count_limit=limit,
        priority_enabled=False,
    )
    q._redis = redis
    q._connected = True
    await q._ensure_consumer_groups()
    return q


async def _take(q, n):
    """以 q 的 consumer 读 n 条但不 ACK（制造 pending）"""
    got = []
    for _ in range(n):
        item = await q.get_with_receipt(timeout=0.05)
        assert item is not None
        got.append(item)
    return got


async def _pending_by_consumer(redis, q):
    rows = await redis.xpending_range(q.stream, q.group_name, "-", "+", 100)
    out = {}
    for r in rows:
        name = r["consumer"].decode()
        out[name] = out.get(name, 0) + 1
    return out


def _failover(registry, queue, redis, suspect_timeout=0):
    lock = DistributedLock(redis, "p:s:lock:failover", retry_count=0)
    return FailoverManager(
        registry, queue, lock, redis, suspect_timeout=suspect_timeout
    )


# ---------------------------------------------------------------------------
# registry：B2 / B4 / B9 / consumer 记录
# ---------------------------------------------------------------------------


async def test_b2_update_status_does_not_refresh_heartbeat():
    redis = fakeredis.aioredis.FakeRedis()
    registry = _registry(redis)
    wid = await registry.register({"consumer": "c1"})
    old = time.time() - 100
    await redis.zadd(registry.heartbeats_key, {f"worker:{wid}": old})

    await registry.update_status(wid, registry.STATUS_SUSPECT, suspect_since=1.0)

    assert await redis.zscore(registry.heartbeats_key, f"worker:{wid}") == old
    assert await registry.detect_dead_workers() == [wid]


async def test_b2_suspect_confirmed_after_suspect_timeout():
    """标 suspect 后 suspect_timeout 到期即确认死亡（不再多等一个 worker_timeout）"""
    redis = fakeredis.aioredis.FakeRedis()
    registry = _registry(redis)
    q = await _queue(redis, "leader-c")
    wid = await registry.register({"consumer": "dead-c"})
    await redis.zadd(registry.heartbeats_key, {f"worker:{wid}": time.time() - 10})
    fm = _failover(registry, q, redis, suspect_timeout=0)

    first = await fm.check_and_recover()
    assert first["suspect_marked"] == 1 and first["dead_workers"] == 0
    second = await fm.check_and_recover()
    assert second["dead_workers"] == 1
    assert await registry.get_worker_info(wid) is None


async def test_b4_get_active_workers_has_no_side_effect():
    redis = fakeredis.aioredis.FakeRedis()
    registry = _registry(redis, timeout=2)
    live = await registry.register({"consumer": "live-c"})
    dead = await registry.register({"consumer": "dead-c"})
    await redis.zadd(registry.heartbeats_key, {f"worker:{dead}": time.time() - 100})

    active = await registry.get_active_workers()

    assert [w["id"] for w in active] == [live]
    # 死节点心跳仍在，failover 仍能检测到
    assert await redis.zscore(registry.heartbeats_key, f"worker:{dead}") is not None
    assert await registry.detect_dead_workers() == [dead]


async def test_b3_regression_detected_after_get_active_workers():
    """leader / monitor 先查询活跃 worker，failover 仍能检测并标记 >2×timeout 的死节点"""
    redis = fakeredis.aioredis.FakeRedis()
    registry = _registry(redis, timeout=2)
    dead = await registry.register({"consumer": "dead-c"})
    await redis.zadd(registry.heartbeats_key, {f"worker:{dead}": time.time() - 10})
    await registry.get_active_workers()

    stats = await _failover(registry, None, redis).check_and_recover()

    assert stats["suspect_marked"] == 1
    assert (await registry.get_worker_info(dead))["status"] == "suspect"


async def test_b9_heartbeat_resets_suspect_to_running():
    redis = fakeredis.aioredis.FakeRedis()
    registry = _registry(redis)
    wid = await registry.register({})
    await registry.update_status(wid, registry.STATUS_SUSPECT, suspect_since=1.0)

    await registry.heartbeat(wid, extra={"tasks_processing": 2})

    info = await registry.get_worker_info(wid)
    assert info["status"] == registry.STATUS_RUNNING
    assert "suspect_since" not in info
    assert info["tasks_processing"] == 2


async def test_heartbeat_keeps_stopping_status():
    redis = fakeredis.aioredis.FakeRedis()
    registry = _registry(redis)
    wid = await registry.register({})
    await registry.update_status(wid, registry.STATUS_STOPPING)
    await registry.heartbeat(wid)
    assert (await registry.get_worker_info(wid))["status"] == registry.STATUS_STOPPING


async def test_register_records_consumer_name():
    redis = fakeredis.aioredis.FakeRedis()
    registry = _registry(redis)
    wid = await registry.register({"consumer": "worker-h-1-abc"})
    assert (await registry.get_worker_info(wid))["consumer"] == "worker-h-1-abc"
    wid2 = await registry.register({})
    assert "consumer" not in await registry.get_worker_info(wid2)


def test_worker_consumer_matcher():
    exact = worker_consumer_matcher({"id": "h-1-aa", "consumer": "c-x"})
    assert exact("c-x") and not exact("worker-h-1-bb")
    # 旧版注册信息（无 consumer 字段）：按自动生成命名推导 host-pid 前缀
    legacy = worker_consumer_matcher({"id": "my-host-123-aa"})
    assert legacy("worker-my-host-123-ff")
    assert not legacy("worker-my-host-1234-ff")
    # 自定义 worker_id（不含 pid 段）不匹配任何 consumer
    custom = worker_consumer_matcher({"id": "node-a"})
    assert not custom("worker-node-a") and not custom("worker-node-1-x")


# ---------------------------------------------------------------------------
# B5：只回收死亡 consumer 的 PEL；慢 worker 不受影响
# ---------------------------------------------------------------------------


async def _two_workers_scenario(redis):
    """slow（活着、在途消息 idle > consumer_idle_timeout）与 dead（停止心跳）各持 2 条 pending"""
    registry = _registry(redis, timeout=1)
    slow_q = await _queue(redis, "worker-slow")
    dead_q = await _queue(redis, "worker-dead")
    leader_q = await _queue(redis, "worker-leader")
    slow = await registry.register({"consumer": "worker-slow"})
    dead = await registry.register({"consumer": "worker-dead"})
    await registry.register({"consumer": "worker-leader"})
    for i in range(4):
        await slow_q.put(Request(url=f"http://example.com/{i}"))
    await _take(slow_q, 2)
    await _take(dead_q, 2)
    await asyncio.sleep(0.12)  # 两边 pending 的 idle 都超过 consumer_idle_timeout(50ms)
    await redis.zadd(registry.heartbeats_key, {f"worker:{dead}": time.time() - 10})
    await registry.heartbeat(slow)
    return registry, slow_q, dead_q, leader_q, slow, dead


async def test_b5_failover_recovers_only_dead_consumer():
    redis = fakeredis.aioredis.FakeRedis()
    registry, slow_q, _, leader_q, slow, dead = await _two_workers_scenario(redis)
    fm = _failover(registry, leader_q, redis, suspect_timeout=0)

    first = await fm.check_and_recover()
    assert first["suspect_marked"] == 1 and first["claimed_tasks"] == 0
    second = await fm.check_and_recover()

    assert second["dead_workers"] == 1 and second["claimed_tasks"] == 2
    assert await _pending_by_consumer(redis, slow_q) == {"worker-slow": 2}
    # 死 worker 的 2 条重新入队，可被任何 worker 消费，带 failover_from
    entries = await redis.xrange(slow_q.stream)
    reenqueued = [f for _, f in entries if f.get(b"failover_from")]
    assert len(reenqueued) == 2
    assert {f[b"failover_from"].decode() for f in reenqueued} == {dead}
    assert {f[b"retry_count"] for f in reenqueued} == {b"1"}
    got = await _take(leader_q, 2)
    assert len(got) == 2
    assert await registry.get_worker_info(slow) is not None


async def test_b5_stale_scan_skips_live_slow_worker():
    """主动 stale 扫描（ClusterNode.on_idle 路径）只回收非存活 consumer 的消息"""
    redis = fakeredis.aioredis.FakeRedis()
    registry, slow_q, _, leader_q, *_ = await _two_workers_scenario(redis)
    node = make_node()
    node.state.registry = registry
    node._consumer_name = "worker-leader"
    leader_q.set_live_consumer_checker(node.live_consumer_checker)

    recovered = await leader_q.claim_stale_pending(min_idle_sec=0, count=100)

    assert recovered == 2
    assert await _pending_by_consumer(redis, slow_q) == {"worker-slow": 2}


async def test_stale_scan_without_checker_keeps_old_semantics():
    """未注入存活检查器（非集群用法）：所有 consumer 的 stale 消息都回收"""
    redis = fakeredis.aioredis.FakeRedis()
    _, slow_q, _, leader_q, *_ = await _two_workers_scenario(redis)
    assert await leader_q.claim_stale_pending(min_idle_sec=0, count=100) == 4
    assert await _pending_by_consumer(redis, slow_q) == {}


async def test_failover_legacy_worker_without_consumer_field():
    """旧版 worker 注册信息没有 consumer：按 host-pid 前缀在 Consumer Group 中查找"""
    redis = fakeredis.aioredis.FakeRedis()
    registry = _registry(redis, timeout=1)
    dead_q = await _queue(redis, "worker-oldhost-4242-ffff")
    other_q = await _queue(redis, "worker-oldhost-4243-eeee")
    leader_q = await _queue(redis, "worker-leader")
    dead = await registry.register({"id": "oldhost-4242-aaaa"})
    for i in range(2):
        await dead_q.put(Request(url=f"http://example.com/{i}"))
    await _take(dead_q, 1)
    await _take(other_q, 1)
    await redis.zadd(registry.heartbeats_key, {f"worker:{dead}": time.time() - 10})
    await registry.update_status(dead, registry.STATUS_SUSPECT, suspect_since=0)

    stats = await _failover(registry, leader_q, redis).check_and_recover()

    assert stats["dead_workers"] == 1 and stats["claimed_tasks"] == 1
    assert await _pending_by_consumer(redis, other_q) == {"worker-oldhost-4243-eeee": 1}


async def test_failover_skips_when_heartbeat_resumed_before_confirm():
    redis = fakeredis.aioredis.FakeRedis()
    registry = _registry(redis, timeout=5)
    q = await _queue(redis, "worker-leader")
    wid = await registry.register({"consumer": "c-x"})
    await registry.update_status(wid, registry.STATUS_SUSPECT, suspect_since=0)
    fm = _failover(registry, q, redis)
    fm._claim_worker_tasks = AsyncMock(return_value=0)
    stats = {"dead_workers": 0, "claimed_tasks": 0, "suspect_marked": 0}

    # detect 之后、确认之前心跳恢复（心跳是新的）
    await fm._handle_suspected_worker(wid, stats)

    fm._claim_worker_tasks.assert_not_called()
    assert await registry.get_worker_info(wid) is not None


async def test_failover_escalates_to_dead_letter_past_delivery_limit():
    redis = fakeredis.aioredis.FakeRedis()
    registry = _registry(redis, timeout=1)
    dead_q = await _queue(redis, "worker-dead", limit=1)
    leader_q = await _queue(redis, "worker-leader", limit=1)
    dead = await registry.register({"consumer": "worker-dead"})
    await dead_q.put(Request(url="http://example.com/x"))
    await _take(dead_q, 1)
    await redis.zadd(registry.heartbeats_key, {f"worker:{dead}": time.time() - 10})
    await registry.update_status(dead, registry.STATUS_SUSPECT, suspect_since=0)

    stats = await _failover(registry, leader_q, redis).check_and_recover()

    assert stats["claimed_tasks"] == 1
    assert await redis.xlen(leader_q.failed_stream) == 1
    assert await redis.xlen(leader_q.stream) == 0
    assert await _pending_by_consumer(redis, leader_q) == {}


async def test_reenqueue_claim_skips_message_not_idle_enough():
    """Lua 内 XCLAIM 带 min-idle：原 consumer 期间刚取走 / 刷新过的消息不被重复入队"""
    redis = fakeredis.aioredis.FakeRedis()
    owner = await _queue(redis, "worker-owner")
    other = await _queue(redis, "worker-other")
    await owner.put(Request(url="http://example.com/x"))
    ((_, receipt),) = await _take(owner, 1)
    _, msg_id = owner._resolve_receipt(receipt)

    action = await other._reenqueue_claimed_message(
        owner.stream, msg_id, reason="stale", claim_min_idle_ms=10**9
    )

    assert action == -3
    assert await _pending_by_consumer(redis, owner) == {"worker-owner": 1}
    assert await redis.xlen(owner.stream) == 1


async def test_orphan_recovery_uses_shared_implementation():
    redis = fakeredis.aioredis.FakeRedis()
    old = await _queue(redis, "worker-old")
    await old.put(Request(url="http://example.com/x"))
    await _take(old, 1)
    await asyncio.sleep(0.01)
    fresh = await _queue(redis, "worker-new")
    fresh._orphan_idle_threshold_ms = 0
    await fresh._recover_orphan_pending()
    assert await _pending_by_consumer(redis, fresh) == {}
    assert len(await _take(fresh, 1)) == 1


# ---------------------------------------------------------------------------
# 维护循环：failover + leader 共用一个循环、一把锁
# ---------------------------------------------------------------------------


def _maint_node(*, holder=True, leader=True):
    node = make_node()
    state = node.state
    state.leader_lock = Mock()
    state.leader_lock.is_holder = AsyncMock(return_value=True)
    state.failover = Mock()
    state.failover.failover_interval = 0.01
    state.failover.check_and_recover = AsyncMock()
    state.coordinated_shutdown_enabled = leader
    state.dynamic_config = AsyncMock() if leader else None
    if leader:
        state.dynamic_config.get_control_state = AsyncMock(return_value="running")
    node.try_acquire_leader_lock = AsyncMock(return_value=holder)
    node.check_leader_shutdown_conditions = AsyncMock(return_value=False)
    calls = {"n": 0}

    async def run_check():
        calls["n"] += 1
        if calls["n"] >= 2:
            node.hooks.running = False
        return {"dead_workers": 0}

    state.failover.run_check = run_check
    return node, calls


async def test_maintenance_holder_runs_failover_and_leader_check():
    node, calls = _maint_node()
    node.LEADER_CHECK_INTERVAL = 0
    await asyncio.wait_for(node.maintenance_loop(), 5)
    assert calls["n"] == 2
    node.check_leader_shutdown_conditions.assert_awaited()
    # 只用维护锁（leader 锁），不再另取 failover 锁
    node.state.failover.check_and_recover.assert_not_called()


async def test_maintenance_non_holder_does_nothing():
    node, calls = _maint_node(holder=False)

    async def stop_soon():
        await asyncio.sleep(0.05)
        node.hooks.running = False

    await asyncio.gather(node.maintenance_loop(), stop_soon())
    assert calls["n"] == 0
    node.check_leader_shutdown_conditions.assert_not_called()


async def test_maintenance_leader_shutdown_stops_worker():
    node, _ = _maint_node()
    node.check_leader_shutdown_conditions = AsyncMock(return_value=True)
    await asyncio.wait_for(node.maintenance_loop(), 5)
    node.state.dynamic_config.shutdown_cluster.assert_awaited_once_with(cleanup=False)
    assert node.hooks.running is False


async def test_maintenance_failover_only_when_coordinated_shutdown_off():
    node, calls = _maint_node(leader=False)
    await asyncio.wait_for(node.maintenance_loop(), 5)
    assert calls["n"] == 2
    node.check_leader_shutdown_conditions.assert_not_called()


async def test_maintenance_reports_dead_workers():
    node, _ = _maint_node(leader=False)

    async def run_check():
        node.hooks.running = False
        return {"dead_workers": 3}

    node.state.failover.run_check = run_check
    node.inc_stats_counter = Mock()
    await asyncio.wait_for(node.maintenance_loop(), 5)
    node.inc_stats_counter.assert_called_once_with("cluster/worker/heartbeat_lost", 3)
