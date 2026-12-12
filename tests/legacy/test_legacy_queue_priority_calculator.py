#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""TEST-11 开关矩阵：LEGACY_QUEUE_PRIORITY_CALCULATOR 两种取值的行为用例

- False（1.8 默认）：QueueManager 不改写优先级，同优先级严格 FIFO（QUE-03）；
- True（旧行为）：PriorityCalculator 按域名访问次数等再调整优先级，同域名同优先级不再按入队顺序出队。
"""

import pytest

from crawlo import Request
from crawlo.queue.config import QueueConfig
from crawlo.queue.queue_manager import QueueManager
from crawlo.queue.queue_types import QueueType
from crawlo.settings.setting_manager import SettingManager

URLS = [f"http://a.example/{i}" for i in range(5)]


async def _qm(legacy):
    config = QueueConfig(queue_type=QueueType.MEMORY, max_queue_size=1000)
    config.settings = SettingManager({'LEGACY_QUEUE_PRIORITY_CALCULATOR': legacy})
    qm = QueueManager(config)
    await qm.initialize()
    return qm


async def _put_and_drain(qm):
    for url in URLS:
        await qm.put(Request(url), priority=0)
    out = []
    while (req := await qm.get()) is not None:
        out.append(req.url)
    return out


@pytest.mark.asyncio
async def test_new_value_false_keeps_fifo():
    qm = await _qm(False)
    try:
        assert qm.use_priority_calculator is False
        assert await _put_and_drain(qm) == URLS
        # 不改写优先级时计算器不累计任何统计
        assert qm._priority_calculator.domain_stats == {}
    finally:
        await qm.close()


@pytest.mark.asyncio
async def test_old_value_true_rewrites_priority():
    qm = await _qm(True)
    try:
        assert qm.use_priority_calculator is True
        order = await _put_and_drain(qm)
        assert sorted(order) == sorted(URLS)  # 不丢请求
        assert order != URLS  # 旧行为：同域名同优先级被重新调整，不按入队顺序出队
        assert "a.example" in qm._priority_calculator.domain_stats
    finally:
        await qm.close()
