#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""QUE-03：PriorityCalculator 默认关闭；内存队列同优先级 FIFO；DEPTH_PRIORITY ±1 顺序"""

from unittest.mock import MagicMock

import pytest

from crawlo import Request
from crawlo.queue.config import QueueConfig
from crawlo.queue.queue_manager import QueueManager
from crawlo.queue.queue_types import QueueType
from crawlo.settings.setting_manager import SettingManager
from crawlo.utils.request.request import set_request


async def _qm(legacy=False):
    config = QueueConfig(queue_type=QueueType.MEMORY, max_queue_size=1000)
    config.settings = SettingManager({'LEGACY_QUEUE_PRIORITY_CALCULATOR': legacy})
    qm = QueueManager(config)
    await qm.initialize()
    return qm


async def _drain(qm):
    out = []
    while (req := await qm.get()) is not None:
        out.append(req)
    return out


def _put_args(req):
    # 与调度器一致：Request.priority 已是内部值（用户优先级取反，数值越小越先出）
    return req, req.priority


@pytest.mark.asyncio
async def test_same_priority_is_fifo_same_and_distinct_domains():
    qm = await _qm()
    urls = [f"http://a.example/{i}" for i in range(5)] + [
        f"http://site{i}.example/" for i in range(5)
    ]
    for url in urls:
        await qm.put(Request(url), priority=0)
    assert [r.url for r in await _drain(qm)] == urls
    await qm.close()


@pytest.mark.asyncio
async def test_user_priority_respected_without_calculator():
    qm = await _qm()
    for p in (-10, 0, 5, 10, -5, 20):
        req = Request(f"http://a.example/p{p}", priority=p)
        await qm.put(*_put_args(req))
    assert [r.url.rsplit("p", 1)[1] for r in await _drain(qm)] == [
        "20",
        "10",
        "5",
        "0",
        "-5",
        "-10",
    ]
    await qm.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
async def test_legacy_switch_controls_calculator(legacy):
    qm = await _qm(legacy)
    qm._priority_calculator = MagicMock()
    qm._priority_calculator.calculate_priority.return_value = 0
    await qm.put(Request("http://a.example/x"), priority=0)
    assert qm.use_priority_calculator is legacy
    assert qm._priority_calculator.calculate_priority.called is legacy
    await qm.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "depth_priority, expected_first_depth", [(1, 3), (-1, 1), (0, 1)]
)
async def test_depth_priority_order(depth_priority, expected_first_depth):
    """DEPTH_PRIORITY=1 深度优先（先深后浅），-1 广度优先，0 按入队顺序"""
    qm = await _qm()
    for depth in (1, 2, 3):
        req = Request(f"http://a.example/d{depth}", meta={'depth': depth})
        set_request(req, depth_priority)
        await qm.put(*_put_args(req))
    depths = [r.meta['depth'] for r in await _drain(qm)]
    assert depths[0] == expected_first_depth
    assert sorted(depths) == [1, 2, 3]
    await qm.close()
