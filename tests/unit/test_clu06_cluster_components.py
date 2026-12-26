"""
CLU-06：
- 默认不创建 ProgressAggregator / ClusterMonitor（[08 C9]，框架不读取它们的结果）；
  DistributedRateLimiter 只在 DISTRIBUTED_RATE_LIMIT_ENABLED=True 时创建；
- 心跳上报真实在途数与暂停状态（[08 B8]：此前 tasks_processing 恒为 0）。
"""

import uuid

import pytest

from crawlo.settings.setting_manager import SettingManager
from tests.fixtures.cluster_node import make_node
from tests.queue.test_backend_consistency import REDIS_UP, REDIS_URL, _cleanup_redis


def _settings(project, **extra):
    s = SettingManager()
    for k, v in {
        "RUN_MODE": "distributed",
        "QUEUE_TYPE": "redis_stream",
        "REDIS_URL": REDIS_URL,
        "PROJECT_NAME": project,
        "SPIDER_NAME": "clu06",
        **extra,
    }.items():
        s.set(k, v)
    return s


@pytest.fixture
async def project():
    name = f"clu06_{uuid.uuid4().hex[:8]}"
    yield name
    await _cleanup_redis(name)


def test_heartbeat_stats_reports_real_inflight():
    node = make_node()
    node.hooks.pending = 3
    assert node.heartbeat_stats() == {"tasks_processing": 3, "paused": False}
    node.state.paused = True
    assert node.heartbeat_stats()["paused"] is True


@pytest.mark.skipif(not REDIS_UP, reason="Redis (127.0.0.1:6379) 不可达")
async def test_default_components(project):
    node = make_node(_settings(project))
    try:
        assert await node.start()
        state = node.state
        assert state.progress is None and state.monitor is None
        assert state.rate_limiter is None
        assert state.registry is not None and state.failover is not None
        # 心跳统计源是节点本身：上报真实在途数
        node.hooks.pending = 2
        assert state.heartbeat._collect_stats()["tasks_processing"] == 2
    finally:
        await node.stop()


@pytest.mark.skipif(not REDIS_UP, reason="Redis (127.0.0.1:6379) 不可达")
async def test_rate_limiter_created_only_when_enabled(project):
    node = make_node(_settings(project, DISTRIBUTED_RATE_LIMIT_ENABLED=True))
    try:
        assert await node.start()
        assert node.state.rate_limiter is not None
    finally:
        await node.stop()
