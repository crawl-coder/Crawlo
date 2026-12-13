# -*- coding: utf-8 -*-
"""
Redis Stream 队列的集群语义（ACK、种子锁、协调退出）只在 ``RUN_MODE='distributed'`` 下启用：

1. ``examples/real_world_catalog`` 的 ``--distributed`` 得到 ``RUN_MODE='distributed'``；
2. ``QUEUE_TYPE='redis_stream'`` 搭配非 distributed 的 RUN_MODE 时启动告警（集群组件不启用）。
"""

import runpy
from pathlib import Path

import pytest

from crawlo.settings.setting_manager import SettingManager
from tests.fixtures.cluster_node import make_node

REPO_ROOT = Path(__file__).resolve().parents[2]
CATALOG_SETTINGS = (
    REPO_ROOT / "examples" / "real_world_catalog" / "real_world_catalog" / "settings.py"
)


def test_real_world_catalog_distributed_sets_run_mode(monkeypatch):
    monkeypatch.setenv("CRAWLO_MODE", "distributed")
    ns = runpy.run_path(str(CATALOG_SETTINGS))
    assert ns["RUN_MODE"] == "distributed"
    assert ns["QUEUE_TYPE"] == "redis_stream"
    assert ns["FILTER_CLASS"] == "crawlo.filters.AioRedisFilter"
    assert ns["CONCURRENCY"] == 8


@pytest.mark.parametrize("run_mode", ["auto", "standalone"])
async def test_redis_stream_without_distributed_warns(run_mode):
    settings = SettingManager()
    settings.set("RUN_MODE", run_mode)
    settings.set("QUEUE_TYPE", "redis_stream")
    node = make_node(settings)
    assert await node.start() is None
    node.logger.warning.assert_called_once()
    assert "RUN_MODE='distributed'" in node.logger.warning.call_args[0][0]


async def test_memory_queue_does_not_warn():
    settings = SettingManager()
    settings.set("RUN_MODE", "standalone")
    settings.set("QUEUE_TYPE", "memory")
    node = make_node(settings)
    assert await node.start() is None
    node.logger.warning.assert_not_called()
