# -*- coding: utf-8 -*-
"""
EXT-08：告警出口协议 ``crawlo.utils.alerting.AlertSink``。
- 集群心跳丢失、队列积压、事件循环延迟三处告警只依赖协议，不再直接导入通知系统；
- 渠道由 ``NOTIFICATION_ALERT_CHANNELS`` 决定（默认钉钉，与此前一致）；
- 通知系统导入时注册实现；未注册时首次发送自动加载；出口异常不影响调用方。
"""

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from crawlo.settings.setting_manager import SettingManager
from crawlo.utils import alerting

ROOT = Path(__file__).resolve().parents[2]


class RecordingSink:
    def __init__(self, fail=()):
        self.sent = []
        self.fail = set(fail)

    async def send(self, title, content, *, channel):
        if channel in self.fail:
            raise RuntimeError("boom")
        self.sent.append((title, channel))


@pytest.fixture
def sink():
    s = RecordingSink()
    previous = alerting.register_alert_sink(s)
    yield s
    alerting.register_alert_sink(previous)


def _settings(**kv):
    s = SettingManager()
    for k, v in kv.items():
        s.set(k, v)
    return s


def test_sink_protocol():
    assert isinstance(RecordingSink(), alerting.AlertSink)


async def test_default_channel_is_dingtalk(sink):
    assert await alerting.send_alert("t", "c", _settings()) == 1
    assert await alerting.send_alert("t2", "c") == 1
    assert sink.sent == [("t", "dingtalk"), ("t2", "dingtalk")]


async def test_channels_from_settings(sink):
    await alerting.send_alert(
        "a", "c", _settings(NOTIFICATION_ALERT_CHANNELS=["feishu", "WeCom"])
    )
    await alerting.send_alert(
        "b", "c", _settings(NOTIFICATION_ALERT_CHANNELS="email, sms")
    )
    await alerting.send_alert("x", "c", _settings(NOTIFICATION_ALERT_CHANNELS=[]))
    assert sink.sent == [("a", "feishu"), ("a", "wecom"), ("b", "email"), ("b", "sms")]


async def test_sink_failure_does_not_raise():
    s = RecordingSink(fail={"dingtalk"})
    previous = alerting.register_alert_sink(s)
    try:
        sent = await alerting.send_alert(
            "t", "c", _settings(NOTIFICATION_ALERT_CHANNELS=["dingtalk", "feishu"])
        )
    finally:
        alerting.register_alert_sink(previous)
    assert sent == 1
    assert s.sent == [("t", "feishu")]


async def test_notification_system_registers_its_sink(monkeypatch):
    """导入通知系统即注册实现，渠道名转换成 ChannelType 交给 async_send_crawler_alert"""
    import crawlo.extensions.notifications as notifications

    monkeypatch.setattr(alerting, "_sink", None)
    notifications._register_alert_sink()
    registered = alerting.get_alert_sink()
    assert isinstance(registered, notifications.NotificationAlertSink)

    calls = []

    async def fake_send(title, content, channel):
        calls.append((title, channel))

    monkeypatch.setattr(notifications, "async_send_crawler_alert", fake_send)
    await alerting.send_alert(
        "t", "c", _settings(NOTIFICATION_ALERT_CHANNELS=["feishu"])
    )
    assert calls == [("t", notifications.ChannelType.FEISHU)]


def test_user_sink_not_overridden_by_notification_import(sink):
    import crawlo.extensions.notifications as notifications

    notifications._register_alert_sink()
    assert alerting.get_alert_sink() is sink


async def test_cluster_heartbeat_lost_alert_goes_through_sink(sink):
    from crawlo.core.cluster_node import ClusterNode

    node = ClusterNode.__new__(ClusterNode)
    node.settings = _settings(NOTIFICATION_ALERT_CHANNELS=["wecom"])
    node.hooks = SimpleNamespace(get_stats=lambda: None)
    node.logger = SimpleNamespace(debug=lambda *a, **k: None)
    await node._on_failover_stats({"dead_workers": 2})
    await node._on_failover_stats({"dead_workers": 0})
    assert sink.sent == [("Worker 心跳丢失告警", "wecom")]


@pytest.mark.parametrize(
    "path",
    [
        "crawlo/core/cluster_node.py",
        "crawlo/extensions/log_interval.py",
        "crawlo/extensions/eventloop_lag.py",
    ],
)
def test_callers_do_not_import_notifications(path):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    modules = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    } | {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert not any(m.startswith("crawlo.extensions.notifications") for m in modules)
    assert "crawlo.utils.alerting" in modules
