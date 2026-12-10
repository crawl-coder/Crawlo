#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""CORE-03：事件开销——无订阅者零开销、单订阅者不建任务、emit_nowait 只建一个任务"""

import asyncio
from unittest.mock import patch

import pytest

from crawlo.event import Subscriber


def test_emit_without_subscribers_creates_nothing():
    sub = Subscriber()
    with patch.object(sub, "notify") as notify:
        assert sub.emit_nowait("response_received", object()) is None
    notify.assert_not_called()
    assert not sub.has_subscribers("response_received")
    assert "response_received" not in sub._subscribers  # 不为未知事件建空条目


@pytest.mark.asyncio
async def test_single_subscriber_is_awaited_without_extra_task():
    sub = Subscriber(timeout=0)
    seen = []

    async def handler(x):
        seen.append(x)
        return x * 2

    sub.subscribe(handler, event="e")
    with patch("crawlo.event.asyncio.create_task", wraps=asyncio.create_task) as ct:
        assert await sub.notify("e", 21) == [42]
    assert ct.call_count == 0
    assert seen == [21]


@pytest.mark.asyncio
async def test_multiple_subscribers_still_run_concurrently():
    sub = Subscriber(timeout=1)
    started = asyncio.Event()
    order = []

    async def slow():
        await started.wait()
        order.append("slow")

    async def fast():
        order.append("fast")
        started.set()

    sub.subscribe(slow, event="e", priority=0)
    sub.subscribe(fast, event="e", priority=1)
    await asyncio.wait_for(sub.notify("e"), 1)
    assert order == ["fast", "slow"]


@pytest.mark.asyncio
async def test_emit_nowait_one_task_with_strong_ref_and_custom_spawn():
    sub = Subscriber()
    done = asyncio.Event()

    async def handler():
        done.set()

    sub.subscribe(handler, event="e")
    task = sub.emit_nowait("e")
    assert task in sub._pending
    await asyncio.wait_for(done.wait(), 1)
    await task
    await asyncio.sleep(0)  # done 回调在下一轮事件循环执行
    assert task not in sub._pending

    spawned = []

    def spawn(coro):
        spawned.append(coro)
        return asyncio.ensure_future(coro)

    await sub.emit_nowait("e", _spawn=spawn)
    assert len(spawned) == 1


@pytest.mark.asyncio
async def test_single_subscriber_timeout_is_reported():
    sub = Subscriber(timeout=0.05)

    async def hang():
        await asyncio.sleep(1)

    sub.subscribe(hang, event="e")
    assert await sub.notify("e") == [None]
    assert sub._last_notify_result.errors


def test_max_concurrency_deprecated():
    with pytest.warns(DeprecationWarning, match="max_concurrency"):
        Subscriber(max_concurrency=4)
