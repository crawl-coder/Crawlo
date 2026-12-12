"""
CLUSTER_CONTROL_POLL_INTERVAL（CLU-04）：分布式主循环查询 control:state 的兜底间隔。
- 默认 5 秒：主循环不再每轮 GET（暂停 / 恢复 / 停止由 pubsub 推送即时生效），启动时第一次照常查询；
- 0：每轮主循环都查询（1.7 行为）。
"""

from unittest.mock import AsyncMock

from crawlo.settings.setting_manager import SettingManager
from tests.fixtures.cluster_node import make_node


def _node(interval):
    settings = SettingManager()
    settings.set("CLUSTER_CONTROL_POLL_INTERVAL", interval)
    node = make_node(settings)
    node.state.dynamic_config = AsyncMock()
    node.state.dynamic_config.get_control_state = AsyncMock(return_value="running")
    return node


async def test_default_interval_polls_once_then_relies_on_pubsub():
    node = _node(5.0)
    for _ in range(100):
        assert await node.check_control_state() is True
    assert node.state.dynamic_config.get_control_state.await_count == 1
    # pubsub 推送的暂停 / 恢复即时生效，主循环读 node.paused
    await node.on_control_message({"action": "pause"})
    assert node.paused is True
    await node.on_control_message({"action": "resume"})
    assert node.paused is False


async def test_interval_elapsed_polls_again(monkeypatch):
    node = _node(5.0)
    await node.check_control_state()
    node._last_control_poll -= 6  # 超过兜底间隔
    node.state.dynamic_config.get_control_state.return_value = "paused"
    await node.check_control_state()
    assert node.state.dynamic_config.get_control_state.await_count == 2
    assert node.paused is True


async def test_zero_restores_per_loop_get():
    node = _node(0)
    for _ in range(10):
        await node.check_control_state()
    assert node.state.dynamic_config.get_control_state.await_count == 10


async def test_shutdown_state_seen_at_startup_stops():
    node = _node(5.0)
    node.state.dynamic_config.get_control_state.return_value = "shutdown"
    node.settings.set("CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START", False)
    assert await node.check_control_state() is False
    assert node.hooks.stop_reasons == ["shutdown"]
