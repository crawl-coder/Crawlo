# -*- coding: utf-8 -*-
"""
分布式动态配置下发到 Worker（DOC-04 审查发现）：

1. ``set_rate_limit`` 写入 ``config:rate_limits`` 的速率，后加入的 worker 启动时加载；
2. ``on_config_message`` 处理 ``capacity``、``rate_limit_remove`` 与 ``concurrency``
   （新运行时作用于 Limiter 的全局并发；现有引擎告警不支持）；
3. Limiter：等分布式令牌的请求按"延迟"计，运行中可调整并发；
4. 恢复（resume）时暂停期间不计入空闲时间。
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from crawlo.cluster.rate_limiter import DistributedRateLimiter
from crawlo.core.cluster_node import EngineClusterHooks
from crawlo.core.runtime.limiter import Limiter
from crawlo.settings.setting_manager import SettingManager
from tests.fixtures.cluster_node import make_node


def _node_with_limiter(**kwargs):
    node = make_node(**kwargs)
    node.state.rate_limiter = DistributedRateLimiter(
        AsyncMock(), "crawlo:p:s", enabled=True, default_rate=0, default_capacity=10
    )
    return node


async def test_rate_limit_message_applies_capacity():
    node = _node_with_limiter()
    limiter = node.state.rate_limiter
    await node.on_config_message(
        {"action": "rate_limit", "domain": "x.com", "rate": 2.0, "capacity": 5}
    )
    assert limiter.rate_for("x.com") == 2.0
    assert limiter._domain_capacities["x.com"] == 5
    # 再次下发不带 capacity：回到默认桶容量（与 config:rate_limits 中的值一致）
    await node.on_config_message(
        {"action": "rate_limit", "domain": "x.com", "rate": 3, "capacity": None}
    )
    assert limiter.rate_for("x.com") == 3.0
    assert "x.com" not in limiter._domain_capacities


async def test_rate_limit_remove_message():
    node = _node_with_limiter()
    limiter = node.state.rate_limiter
    await limiter.set_rate("x.com", 2.0, 5)
    await node.on_config_message({"action": "rate_limit_remove", "domain": "x.com"})
    assert limiter.rate_for("x.com") == 0
    assert "x.com" not in limiter._domain_capacities


async def test_persisted_rate_limits_loaded_on_start():
    node = _node_with_limiter()
    node.state.dynamic_config = SimpleNamespace(
        get_rate_limits=AsyncMock(
            return_value={"a.com": {"rate": 1.5, "capacity": 3}, "b.com": {"rate": 4}}
        )
    )
    await node._load_rate_limits()
    limiter = node.state.rate_limiter
    assert limiter.rate_for("a.com") == 1.5
    assert limiter._domain_capacities["a.com"] == 3
    assert limiter.rate_for("b.com") == 4.0
    assert "b.com" not in limiter._domain_capacities


async def test_load_rate_limits_failure_is_not_fatal():
    node = _node_with_limiter()
    node.state.dynamic_config = SimpleNamespace(
        get_rate_limits=AsyncMock(side_effect=ConnectionError("down"))
    )
    await node._load_rate_limits()
    node.logger.warning.assert_called_once()


async def test_concurrency_message_only_for_this_worker():
    node = make_node()
    node.state.worker_id = "w1"
    await node.on_config_message(
        {"action": "concurrency", "worker_id": "w2", "concurrency": 3}
    )
    assert node.hooks.max_concurrency == 8
    await node.on_config_message(
        {"action": "concurrency", "worker_id": "w1", "concurrency": 3}
    )
    assert node.hooks.max_concurrency == 3


async def test_concurrency_message_warns_on_legacy_engine():
    node = make_node()
    node.state.worker_id = "w1"
    node.hooks.supports_set_concurrency = False
    await node.on_config_message(
        {"action": "concurrency", "worker_id": "w1", "concurrency": 3}
    )
    node.logger.warning.assert_called_once()
    assert "legacy engine" in node.logger.warning.call_args[0][0]


async def test_engine_hooks_resize_runtime_limiter():
    limiter = Limiter(2)
    settings = SettingManager()
    engine = SimpleNamespace(
        limiter=limiter,
        settings=settings,
        _ready_window=4,
        _max_waiting=1000,
        task_manager=SimpleNamespace(_concurrency_limit=2),
    )
    hooks = EngineClusterHooks(engine)
    assert hooks.set_concurrency(5) is True
    assert limiter.capacity == 5
    assert limiter.per_domain == 5  # 未设置 CONCURRENCY_PER_DOMAIN 时随全局并发
    assert engine._ready_window == 10
    assert hooks.concurrency() == 5

    # 现有引擎没有 Limiter：不支持
    assert (
        EngineClusterHooks(SimpleNamespace(task_manager=None)).set_concurrency(5)
        is False
    )


async def test_limiter_resize_wakes_waiters():
    limiter = Limiter(1)
    first = await limiter.acquire(SimpleNamespace(url="http://a/", meta={}))
    second = asyncio.ensure_future(
        limiter.acquire(SimpleNamespace(url="http://b/", meta={}))
    )
    await asyncio.sleep(0)
    assert not second.done()
    limiter._resize(2)
    slot = await asyncio.wait_for(second, 1)
    assert limiter.in_use == 2
    limiter.release(first)
    limiter.release(slot)


async def test_token_wait_counts_as_delayed_and_saturates_domain():
    gate = asyncio.Event()

    class Tokens:
        async def acquire(self, domain):
            if domain == "hot":
                await gate.wait()

    limiter = Limiter(4, per_domain=1, token_source=Tokens())
    hot = [
        asyncio.ensure_future(
            limiter.acquire(
                SimpleNamespace(url="http://h/", meta={"download_slot": "hot"})
            )
        )
        for _ in range(3)
    ]
    await asyncio.sleep(0)
    assert limiter.waiting == 3
    assert limiter.delayed == 3  # 不占就绪窗口
    assert limiter.ready_waiting == 0
    assert limiter.saturated_domains() == {"hot"}
    # 其他域名不受影响
    other = await asyncio.wait_for(
        limiter.acquire(SimpleNamespace(url="http://o/", meta={})), 1
    )
    limiter.release(other)
    for task in hot:
        task.cancel()
    await asyncio.gather(*hot, return_exceptions=True)
    assert limiter.waiting == 0 and limiter.delayed == 0


@pytest.mark.parametrize("via_poll", [False, True])
async def test_resume_resets_idle_clock(via_poll):
    node = make_node()
    node.idle_since = 1.0
    node.idle_scan_counter = 7.0
    await node.on_control_message({"action": "pause"})
    assert node.paused
    if via_poll:
        node.state.dynamic_config = SimpleNamespace(
            get_control_state=AsyncMock(return_value="running")
        )
        assert await node._check_control_state() is True
    else:
        await node.on_control_message({"action": "resume"})
    assert not node.paused
    assert node.idle_since is None
    assert node.idle_scan_counter == 0.0


async def test_running_poll_keeps_idle_clock():
    """未暂停时轮询到 running 不重置空闲计时（否则空闲超时永远不会触发）"""
    node = make_node()
    node.idle_since = 1.0
    node.state.dynamic_config = SimpleNamespace(
        get_control_state=AsyncMock(return_value="running")
    )
    await node._check_control_state()
    assert node.idle_since == 1.0


@pytest.mark.parametrize("action, state", [("pause", "paused"), ("resume", "running")])
async def test_cli_pause_resume_publishes(monkeypatch, action, state):
    """``crawlo cluster pause/resume`` 除写 control:state 外发 Pub/Sub，在线 worker 立即生效"""
    import redis.asyncio as aioredis

    from crawlo.commands import cluster as cluster_cmd

    client = AsyncMock()
    monkeypatch.setattr(aioredis, "from_url", lambda *a, **k: client)
    await getattr(cluster_cmd, f"_{action}")("proj", "spi", "redis://x")
    client.set.assert_awaited_once_with("crawlo:proj:spi:control:state", state)
    topic, payload = client.publish.await_args[0]
    assert topic == "crawlo:proj:spi:control"
    assert action in payload
