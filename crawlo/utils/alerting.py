#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
告警出口协议 AlertSink（EXT-08）
================================

此前集群心跳丢失、队列积压、事件循环延迟三处告警各自 ``import crawlo.extensions.notifications``
并写死钉钉渠道，底层（cluster / core）因此依赖扩展层的通知实现。

现在调用方只依赖本模块：

- ``AlertSink``：告警出口协议，``async send(title, content, *, channel)``；
- 通知系统（``crawlo.extensions.notifications``）导入时注册其实现；尚未注册时，首次发送会按模块路径
  加载通知系统（动态导入，调用方不产生对扩展层的静态依赖）；
- ``send_alert(title, content, settings=None)`` 按 ``NOTIFICATION_ALERT_CHANNELS``（默认
  ``['dingtalk']``，与此前一致）逐个渠道发送；出口不可用或发送失败只记调试日志，不向调用方抛错。

是否真正发出仍由通知系统自身的 ``NOTIFICATION_ENABLED`` 等配置决定。

按爬虫取通知配置（STAB-10）：Crawler 启动时把自己的 settings（含 ``custom_settings``）绑定到
``_crawler_settings``（ContextVar，作用于该 crawler 派生的任务树）；``send_alert`` 传入 settings 时
在发送期间绑定它。通知系统发送时优先读取这里绑定的 settings，未绑定时才回落到项目 settings。
"""

from __future__ import annotations

import importlib
from contextvars import ContextVar
from typing import Any, List, Optional, Protocol, runtime_checkable

from crawlo.logging import get_logger

#: 默认告警渠道（与 1.7 写死的钉钉一致）
DEFAULT_ALERT_CHANNELS = ('dingtalk',)

_DEFAULT_SINK_MODULE = 'crawlo.extensions.notifications'

_logger = get_logger(__name__)


@runtime_checkable
class AlertSink(Protocol):
    """告警出口：把一条告警发到指定渠道"""

    async def send(self, title: str, content: str, *, channel: str) -> Any: ...


_sink: Optional[AlertSink] = None

#: 当前 crawler 的 settings（内部使用：Crawler 启动时绑定，通知系统读取，STAB-10）
_crawler_settings: ContextVar[Optional[Any]] = ContextVar(
    'crawlo_crawler_settings', default=None
)
_default_loaded = False


def register_alert_sink(sink: Optional[AlertSink]) -> Optional[AlertSink]:
    """注册（或以 None 清除）进程内的告警出口，返回之前的出口"""
    global _sink
    previous, _sink = _sink, sink
    return previous


def get_alert_sink() -> Optional[AlertSink]:
    """当前告警出口；尚未注册时加载默认实现（通知系统）一次"""
    global _default_loaded
    if _sink is None and not _default_loaded:
        _default_loaded = True
        try:
            importlib.import_module(_DEFAULT_SINK_MODULE)
        except ImportError as e:
            _logger.debug(f"Notification system unavailable, alerts disabled: {e}")
    return _sink


def alert_channels(settings: Any = None) -> List[str]:
    """``NOTIFICATION_ALERT_CHANNELS``：字符串或列表；未设置时为默认渠道"""
    value: Any = None
    if settings is not None:
        try:
            value = settings.get('NOTIFICATION_ALERT_CHANNELS', ['dingtalk'])
        except Exception:
            value = None
    if value is None:
        return list(DEFAULT_ALERT_CHANNELS)
    if isinstance(value, str):
        value = [part.strip() for part in value.split(',')]
    return [str(ch).strip().lower() for ch in value if str(ch).strip()]


async def send_alert(title: str, content: str, settings: Any = None) -> int:
    """按配置的渠道发送告警，返回成功提交的渠道数（出口不可用时为 0，从不抛错）"""
    sink = get_alert_sink()
    if sink is None:
        return 0
    sent = 0
    # 通知配置与渠道列表取自同一份 settings（STAB-10）
    token = _crawler_settings.set(settings) if settings is not None else None
    try:
        for channel in alert_channels(settings):
            try:
                await sink.send(title, content, channel=channel)
                sent += 1
            except Exception as e:
                _logger.debug(f"Failed to send alert '{title}' via {channel}: {e}")
    finally:
        if token is not None:
            _crawler_settings.reset(token)
    return sent


__all__ = [
    'AlertSink',
    'DEFAULT_ALERT_CHANNELS',
    'alert_channels',
    'get_alert_sink',
    'register_alert_sink',
    'send_alert',
]
