#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
CLU-B20：只在启动时的首次检查里清除残留 shutdown；运行中收到的 shutdown 必须生效，
即使集群里只剩本 worker。（ClusterNode.check_control_state，CLU-03）
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.unit.test_engine_phase4 import _make_minimal_engine


def _engine(states):
    engine = _make_minimal_engine(
        # 逐次检查语义：每次调用都实际查询（CLU-04 的节流间隔设为 0）
        settings={
            'CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START': True,
            'CLUSTER_CONTROL_POLL_INTERVAL': 0,
        }
    )
    engine.running = True
    engine._cluster_node.state.worker_id = 'w1'
    engine._cluster_node.state.dynamic_config = MagicMock()
    engine._cluster_node.state.dynamic_config.get_control_state = AsyncMock(
        side_effect=states
    )
    engine._cluster_node.state.dynamic_config.resume_spider = AsyncMock()
    engine._cluster_node.state.registry = MagicMock()
    engine._cluster_node.state.registry.get_active_workers = AsyncMock(
        return_value=[{'id': 'w1'}]
    )
    return engine


@pytest.mark.asyncio
async def test_leftover_shutdown_cleared_only_at_startup():
    engine = _engine(['shutdown'])

    assert await engine._cluster_node.check_control_state() is True
    engine._cluster_node.state.dynamic_config.resume_spider.assert_awaited_once()


@pytest.mark.asyncio
async def test_runtime_shutdown_stops_single_worker():
    engine = _engine(['running', 'running', 'shutdown'])
    dc = engine._cluster_node

    assert await dc.check_control_state() is True
    assert await dc.check_control_state() is True
    assert await dc.check_control_state() is False

    assert engine.running is False
    assert engine.close_reason == 'shutdown'  # CLU-B21
    engine._cluster_node.state.dynamic_config.resume_spider.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_first_read_does_not_consume_startup_check():
    engine = _engine([ConnectionError('redis down'), 'shutdown'])
    dc = engine._cluster_node

    assert await dc.check_control_state() is True  # 读取失败按继续运行处理
    assert await dc.check_control_state() is True  # 仍视为启动检查，清除残留
    engine._cluster_node.state.dynamic_config.resume_spider.assert_awaited_once()
