#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
测试 HIGH-3: DynamicSemaphore 锁使用不一致的修复

验证点：
1. release() 和 _adjust_semaphore_value() 使用相同的 _wake_waiters() 逻辑
2. _wake_waiters() 方法存在且被两个方法调用
3. 信号量基本功能正常
"""

import asyncio

import pytest


async def _blocked_waiters(sem, n):
    """占满信号量后再挂起 n 个等待者，返回等待任务"""
    while sem.active_count < sem.current_value:
        await sem.acquire()
    tasks = [asyncio.create_task(sem.acquire()) for _ in range(n)]
    while len(sem._waiters) < n:
        await asyncio.sleep(0)
    return tasks


class TestDynamicSemaphoreConsistency:
    """release() 与扩容走同一套唤醒逻辑：按上限唤醒、计数一致"""

    @pytest.mark.asyncio
    async def test_release_wakes_exactly_one_waiter(self):
        from crawlo.core.scheduling.task_manager import DynamicSemaphore

        sem = DynamicSemaphore(initial_value=2)
        tasks = await _blocked_waiters(sem, 3)

        sem.release()
        await asyncio.sleep(0)

        assert sum(t.done() for t in tasks) == 1
        assert sem.active_count == 2
        for t in tasks:
            t.cancel()

    @pytest.mark.asyncio
    async def test_grow_wakes_up_to_new_limit(self):
        from crawlo.core.scheduling.task_manager import DynamicSemaphore

        sem = DynamicSemaphore(initial_value=2)
        tasks = await _blocked_waiters(sem, 5)

        await sem._adjust_semaphore_value(4)
        await asyncio.sleep(0)

        assert sum(t.done() for t in tasks) == 2
        assert sem.active_count == 4
        assert len(sem._waiters) == 3
        for t in tasks:
            t.cancel()

    @pytest.mark.asyncio
    async def test_shrink_wakes_nobody_until_below_limit(self):
        from crawlo.core.scheduling.task_manager import DynamicSemaphore

        sem = DynamicSemaphore(initial_value=3)
        tasks = await _blocked_waiters(sem, 1)

        await sem._adjust_semaphore_value(1)
        sem.release()  # 3 -> 2，仍高于新上限 1
        await asyncio.sleep(0)

        assert not tasks[0].done()
        assert sem.active_count == 2
        tasks[0].cancel()


class TestDynamicSemaphoreFunctionality:
    """测试 DynamicSemaphore 基本功能"""

    @pytest.mark.asyncio
    async def test_acquire_release(self):
        """基本的获取和释放"""
        from crawlo.core.scheduling.task_manager import DynamicSemaphore

        sem = DynamicSemaphore(initial_value=2)

        assert sem.active_count == 0

        await sem.acquire()
        assert sem.active_count == 1

        await sem.acquire()
        assert sem.active_count == 2

        sem.release()
        assert sem.active_count == 1

        sem.release()
        assert sem.active_count == 0

    @pytest.mark.asyncio
    async def test_concurrent_acquire(self):
        """并发获取信号量"""
        from crawlo.core.scheduling.task_manager import DynamicSemaphore

        sem = DynamicSemaphore(initial_value=3)

        acquired = []

        async def worker(worker_id):
            await sem.acquire()
            acquired.append(worker_id)
            await asyncio.sleep(0.01)
            sem.release()

        tasks = [asyncio.create_task(worker(i)) for i in range(5)]
        await asyncio.gather(*tasks)

        assert len(acquired) == 5

    @pytest.mark.asyncio
    async def test_cancelled_waiter_does_not_leak_slot(self):
        """等待者被取消后不得残留事件或永久占用并发槽"""
        from crawlo.core.scheduling.task_manager import DynamicSemaphore

        sem = DynamicSemaphore(initial_value=1)
        await sem.acquire()

        waiter = asyncio.create_task(sem.acquire())
        while not sem._waiters:
            await asyncio.sleep(0)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter

        assert len(sem._waiters) == 0
        assert sem.active_count == 1

        sem.release()
        assert await sem.acquire() is True
        assert sem.active_count == 1
