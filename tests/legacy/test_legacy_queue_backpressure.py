#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""TEST-11 开关矩阵：LEGACY_QUEUE_BACKPRESSURE 两种取值的行为用例

- False（1.8 默认）：put 路径只有硬上限与种子水位，不建内存队列 Semaphore、不做背压延迟（QUE-04）；
- True（旧行为）：内存队列 Semaphore 逐个占用，队列超过 BACKPRESSURE_RATIO 后每次入队 sleep。

用替换 ``asyncio.sleep`` 记录背压延迟，不依赖计时。
"""

import asyncio

import pytest

from crawlo import Request
from crawlo.queue.config import QueueConfig
from crawlo.queue.queue_manager import QueueManager
from crawlo.settings.setting_manager import SettingManager

MAX_SIZE = 10


async def _qm(legacy):
    settings = SettingManager()
    settings.set("MEMORY_SCHEDULER_MAX_QUEUE_SIZE", MAX_SIZE)
    settings.set("SCHEDULER_MAX_QUEUE_SIZE", MAX_SIZE)
    settings.set("LEGACY_QUEUE_BACKPRESSURE", legacy)
    qm = QueueManager(
        QueueConfig(
            queue_type="memory",
            max_queue_size=MAX_SIZE,
            settings=settings,
            backpressure_ratio=0.1,
            backpressure_delay_base=0.05,
            backpressure_delay_max=0.05,
        )
    )
    await qm.initialize()
    return qm


@pytest.fixture
def sleeps(monkeypatch):
    """记录 asyncio.sleep 的调用参数并立即返回"""
    calls = []

    async def fake_sleep(delay, *args, **kwargs):
        calls.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    return calls


@pytest.mark.asyncio
async def test_new_value_false_no_semaphore_no_delay(sleeps):
    qm = await _qm(False)
    try:
        assert qm.legacy_backpressure is False
        assert qm._queue_semaphore is None
        for i in range(9):  # 超过背压阈值（10%），未到硬上限
            assert await qm.put(Request(f"http://a.com/{i}"))
        assert await qm.size() == 9
        assert [d for d in sleeps if d > 0] == []
    finally:
        await qm.close()


@pytest.mark.asyncio
async def test_old_value_true_semaphore_and_delay(sleeps):
    qm = await _qm(True)
    try:
        assert qm.legacy_backpressure is True
        assert qm._queue_semaphore is not None
        for i in range(5):
            assert await qm.put(Request(f"http://a.com/{i}"))
        assert await qm.size() == 5
        assert any(d > 0 for d in sleeps)  # 超过阈值后入队被延迟
        assert qm._queue_semaphore._value == MAX_SIZE - 5  # 每次入队占一个信号量
    finally:
        await qm.close()
