#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
PERF-04：Redis Stream 消费端批量读取

- 设置了 ``_read_budget`` 时一次 XREADGROUP 读多条，第一条返回、其余进本地缓冲，之后从缓冲取、不访问 Redis；
- 读到的条数不超过 budget（双流阻塞读取每个流 budget // 2），高优消息排在前面；
- 没有读满（流已读空）后，短时间内的非阻塞读取不访问 Redis，阻塞读取不受影响；
- 未设置 budget（现有引擎 / 其他调用方）时读法不变；
- 新运行时分布式派发循环：按剩余额度设置 budget；下载槽全占用时等空位攒够再读；
  缓冲中有消息时不进入空闲处理（STAB-02）。
"""

import asyncio
from collections import deque
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from crawlo.core.runtime.dispatch import RuntimeDispatcher
from crawlo.queue.backends.redis_stream import RedisStreamQueue


def _queue(*, dual=False, budget=None):
    queue = RedisStreamQueue.__new__(RedisStreamQueue)
    queue._priority_enabled = dual
    queue._stream = "s"
    queue._high_stream = "s:high" if dual else "s"
    queue._group_name = "g"
    queue._consumer_name = "c"
    queue._redis = MagicMock()
    queue._is_cluster = False
    queue._connected = True
    queue._ensure_connected = lambda: None
    queue.logger = MagicMock()
    queue._read_buffer = deque()
    queue._read_budget = budget
    return queue


def _msgs(stream, *ids):
    return [(stream, [(i, {b"data": b"x"}) for i in ids])]


def _ids(result):
    return result[0][1][0][0]


async def test_nonblocking_batch_reads_budget_and_buffers_rest():
    queue = _queue(budget=4)
    queue._redis.xreadgroup = AsyncMock(
        return_value=_msgs("s", "1-0", "2-0", "3-0", "4-0")
    )
    first = await queue._read("c")
    assert _ids(first) == "1-0"
    assert queue._redis.xreadgroup.await_args.kwargs["count"] == 4
    # 其余 3 条从本地缓冲取，不再访问 Redis
    got = [_ids(await queue._read("c")) for _ in range(3)]
    assert got == ["2-0", "3-0", "4-0"]
    assert queue._redis.xreadgroup.await_count == 1


async def test_dual_nonblocking_reads_high_first_then_normal_only():
    queue = _queue(dual=True, budget=5)
    queue._redis.xreadgroup = AsyncMock(side_effect=[[], _msgs("s", "1-0", "2-0")])
    assert _ids(await queue._read("c")) == "1-0"
    high_call, normal_call = queue._redis.xreadgroup.await_args_list
    assert high_call.args[2] == {"s:high": ">"} and high_call.kwargs["count"] == 5
    # 高优流为空时只读普通流（不再两个流合读，读到的条数不超过 budget）
    assert normal_call.args[2] == {"s": ">"} and normal_call.kwargs["count"] == 5
    assert "block" not in normal_call.kwargs


async def test_dual_high_messages_returned_without_reading_normal():
    queue = _queue(dual=True, budget=5)
    queue._redis.xreadgroup = AsyncMock(return_value=_msgs("s:high", "9-0", "9-1"))
    assert _ids(await queue._read("c")) == "9-0"
    assert queue._redis.xreadgroup.await_count == 1
    # 只读了高优流：普通流是否为空未知，不进入读空退避
    queue._redis.xreadgroup = AsyncMock(return_value=_msgs("s", "1-0"))
    await queue._read("c")  # 缓冲中的 9-1
    assert _ids(await queue._read("c")) == "1-0"


async def test_dual_blocking_single_read_splits_budget_and_orders_high_first():
    queue = _queue(dual=True, budget=6)
    queue._redis.xreadgroup = AsyncMock(
        return_value=_msgs("s", "1-0", "2-0") + _msgs("s:high", "5-0")
    )
    first = await queue._read("c", block=1000)
    assert _ids(first) == "5-0"  # 高优在前
    call = queue._redis.xreadgroup.await_args
    assert queue._redis.xreadgroup.await_count == 1  # 不再先单独读一次高优流
    assert call.args[2] == {"s:high": ">", "s": ">"}
    assert call.kwargs == {"count": 3, "block": 1000}
    assert [m[1][0] for m in queue._read_buffer] == ["1-0", "2-0"]


async def test_short_read_skips_following_nonblocking_reads_but_not_blocking():
    queue = _queue(budget=4)
    queue._redis.xreadgroup = AsyncMock(return_value=_msgs("s", "1-0"))
    await queue._read("c")
    queue._redis.xreadgroup.reset_mock()
    # 流已读空：紧接着的非阻塞读取直接返回 None
    assert await queue._read("c") is None
    assert queue._redis.xreadgroup.await_count == 0
    # 阻塞读取照常访问 Redis
    queue._redis.xreadgroup = AsyncMock(return_value=_msgs("s", "2-0"))
    assert _ids(await queue._read("c", block=500)) == "2-0"


async def test_empty_read_backoff_grows_and_full_read_resets(monkeypatch):
    import crawlo.queue.backends.redis_stream as mod

    clock = [100.0]
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock[0])
    queue = _queue(budget=2)
    queue._redis.xreadgroup = AsyncMock(return_value=[])
    waits = []
    for _ in range(7):
        await queue._read("c")
        waits.append(round(queue._empty_until - clock[0], 3))
        clock[0] = queue._empty_until
    assert waits == [0.01, 0.02, 0.04, 0.05, 0.05, 0.05, 0.05]
    queue._redis.xreadgroup = AsyncMock(return_value=_msgs("s", "1-0", "2-0"))
    await queue._read("c")
    assert queue._empty_until == 0.0 and queue._empty_streak == 0


@pytest.mark.parametrize("block", [None, 10])
async def test_without_budget_reads_one_at_a_time_as_before(block):
    queue = _queue(dual=True, budget=None)
    queue._redis.xreadgroup = AsyncMock(side_effect=[[], _msgs("s", "1-0")])
    assert _ids(await queue._read("c", block=block)) == "1-0"
    high_call, dual_call = queue._redis.xreadgroup.await_args_list
    assert high_call.kwargs["count"] == 1
    assert dual_call.args[2] == {"s:high": ">", "s": ">"}
    assert dual_call.kwargs["count"] == 1


async def test_get_with_receipt_uses_buffered_messages():
    queue = _queue(budget=3)
    queue._message_stream = {}
    queue._stream_compact = False
    queue._deserialize_request = lambda raw, priority=None: SimpleNamespace(meta={})
    queue._redis.xreadgroup = AsyncMock(return_value=_msgs("s", "1-0", "2-0", "3-0"))
    receipts = [(await queue.get_with_receipt(timeout=0.1))[1] for _ in range(3)]
    assert receipts == ["1-0", "2-0", "3-0"]
    assert queue._redis.xreadgroup.await_count == 1


# ----------------------------------------------------------------------
# 派发循环
# ----------------------------------------------------------------------


def _dispatcher(*, in_use, capacity=8, unslotted=0, buffered=0):
    reader = SimpleNamespace(
        _read_buffer=deque([("s", ("x", {}))] * buffered), _read_budget=None
    )
    engine = SimpleNamespace(
        limiter=SimpleNamespace(in_use=in_use, capacity=capacity),
        _unslotted=unslotted,
        _crawl_pending=0,
        _ready_window=2 * capacity,
        _max_waiting=1000,
        scheduler=SimpleNamespace(queue_manager=SimpleNamespace(_queue=reader)),
    )
    dispatcher = RuntimeDispatcher.__new__(RuntimeDispatcher)
    dispatcher.engine = engine
    return dispatcher, reader


def test_refill_due_waits_for_half_window_when_slots_full():
    dispatcher, _ = _dispatcher(in_use=8, unslotted=6)
    assert dispatcher._distributed_room() == 2
    assert dispatcher._refill_due(2) is False  # 下载槽全占用、本地还有就绪请求：先不读
    assert dispatcher._refill_due(4) is True  # 空出 并发 // 2 个位置再批量读
    dispatcher.engine.limiter.in_use = 7  # 有空闲下载槽：照常立即出队
    assert dispatcher._refill_due(1) is True
    assert dispatcher._refill_due(0) is False


def test_stream_reader_only_for_stream_backend():
    dispatcher, reader = _dispatcher(in_use=0)
    assert dispatcher._stream_reader() is reader
    dispatcher.engine.scheduler = SimpleNamespace(
        queue_manager=SimpleNamespace(_queue=MagicMock())
    )
    assert dispatcher._stream_reader() is None
    dispatcher.engine.scheduler = None
    assert dispatcher._stream_reader() is None


class _Node:
    control_enabled = False

    def __init__(self):
        self.idle_calls = 0
        self.active = 0

    def mark_active(self):
        self.active += 1

    async def on_idle(self, idle_count):
        self.idle_calls += 1
        self.buffered_at_idle = self.reader_buffer_len()
        return True


async def _run_loop(dispatcher, requests):
    """驱动主循环：_get_next_request 依次返回 requests，之后返回 None；
    缓冲非空时取出一条并返回 None（模拟该条反序列化失败）"""
    engine = dispatcher.engine
    reader = engine.scheduler.queue_manager._queue
    budgets = []
    pending = list(requests)
    events = []

    async def get_next():
        budgets.append(reader._read_budget)
        if reader._read_buffer:
            reader._read_buffer.popleft()
            events.append("bad")
            return None
        if pending:
            return pending.pop(0)
        events.append("empty")
        return None

    engine._get_next_request = get_next
    engine._start_requests_source = None
    engine._request_available = asyncio.Event()
    engine.task_manager = SimpleNamespace(_concurrency_limit=8)
    engine._cluster_node = _Node()
    engine._cluster_node.reader_buffer_len = lambda: len(reader._read_buffer)
    dispatcher._settings = {"RUN_MODE": "distributed"}
    dispatcher._logger = MagicMock()
    dispatcher._slot_available = asyncio.Event()
    dispatched = []

    async def dispatch(reqs, _max):
        dispatched.extend(reqs)
        if not pending:
            engine.running = False

    dispatcher.dispatch_requests = dispatch
    calls = {"n": 0}

    def running():
        calls["n"] += 1
        return calls["n"] < 20 and getattr(engine, "running", True)

    dispatcher._running = running
    dispatcher._request_available = lambda: engine._request_available
    await dispatcher.run_main_loop()
    engine._cluster_node.events = events
    return budgets, dispatched, engine._cluster_node


async def test_main_loop_sets_remaining_budget_per_dequeue():
    dispatcher, _ = _dispatcher(in_use=0, capacity=4)
    budgets, dispatched, _ = await _run_loop(dispatcher, ["a", "b", "c"])
    # 窗口 2×4=8，batch_size=max(4,10)=10 → 本轮额度 8；每次出队前 budget = 剩余额度
    assert budgets[:4] == [8, 7, 6, 5]
    assert dispatched == ["a", "b", "c"]


async def test_main_loop_buffered_messages_not_counted_as_idle():
    dispatcher, reader = _dispatcher(in_use=0, capacity=4, buffered=3)
    _, _, node = await _run_loop(dispatcher, [])
    # 取到 None 时缓冲中还有消息：继续取，缓冲取空后才进入空闲处理（STAB-02）
    assert node.events == ["bad", "bad", "bad"]
    assert node.idle_calls == 1 and node.buffered_at_idle == 0
