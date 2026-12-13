# -*- coding: utf-8 -*-
"""
分布式失败确认与协调退出（DOC-04 审查发现的两处缺陷）：

1. 有意放弃的请求（``IgnoreRequestError``：Offsite、``HttpError`` 等）与回调异常此前一律
   NACK 为 RETRY，被反复重投到 ``STREAM_DELIVERY_COUNT_LIMIT`` 后才进死信，每次都重新下载并再调
   errback。现在直接 ACK；网络错误与未知下载异常仍 RETRY。
2. leader 协调退出 / 控制消息停止时，空闲的 Worker 正阻塞在出队上（最长约 30 秒）才退出。
   现在停止信号立即打断空闲等待。
"""

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from crawlo.cluster.coordinator import ack_stream_message
from crawlo.core.cluster_node import ClusterNode
from crawlo.http.exceptions import HttpError, IgnoreRequestError
from crawlo.queue.task_tracker import TaskResult, TaskTracker
from crawlo.settings.setting_manager import SettingManager


class _Offsite(IgnoreRequestError):
    pass


@pytest.mark.parametrize(
    "error, expected",
    [
        (IgnoreRequestError("Offsite request filtered"), TaskResult.ACK),
        (_Offsite("x"), TaskResult.ACK),
        (HttpError(SimpleNamespace(status=403)), TaskResult.ACK),
        (TimeoutError(), TaskResult.RETRY),
        (ConnectionResetError(), TaskResult.RETRY),
        (ValueError("weird"), TaskResult.RETRY),
    ],
)
def test_classify_error(error, expected):
    assert TaskTracker().classify_error(error) is expected


async def test_explicit_result_skips_classification():
    scheduler = MagicMock()
    scheduler.nack_request = AsyncMock()
    tracker = MagicMock()
    request = SimpleNamespace(meta={"__stream_message_id": "1-0"})
    await ack_stream_message(
        request,
        worker_id="w",
        scheduler=scheduler,
        success=False,
        error=ValueError("callback bug"),
        task_tracker=tracker,
        result=TaskResult.ACK,
    )
    tracker.classify_error.assert_not_called()
    scheduler.nack_request.assert_awaited_once_with("1-0", result=TaskResult.ACK)


def _runtime_engine():
    from crawlo.core.runtime.engine import RuntimeEngine

    engine = RuntimeEngine.__new__(RuntimeEngine)
    engine.logger = MagicMock()
    engine.crawler = SimpleNamespace(stats=None)
    engine._cluster_node = SimpleNamespace(ack=AsyncMock())
    return engine


async def test_callback_error_is_acked_download_error_is_classified():
    engine = _runtime_engine()
    request = SimpleNamespace(url="http://a/", errback=None)

    await engine._handle_request_failure(request, KeyError("x"), phase="callback")
    _, kwargs = engine._cluster_node.ack.await_args
    assert kwargs["result"] is TaskResult.ACK

    await engine._handle_request_failure(request, ConnectionError("x"))
    _, kwargs = engine._cluster_node.ack.await_args
    assert kwargs["result"] is None  # 交给 TaskTracker 分类（RETRY）


class _Hooks:
    def __init__(self, scheduler):
        self.scheduler = scheduler
        self.stops = []

    def request_stop(self, reason=None):
        self.stops.append(reason)

    def get_scheduler(self):
        return self.scheduler

    def get_stats(self):
        return None

    def dispatch(self, request):
        raise AssertionError("stopped worker must not dispatch")


class _SlowScheduler:
    def __init__(self):
        self.cancelled = False

    async def next_request_blocking(self, timeout=30.0):
        try:
            await asyncio.sleep(timeout)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return None


async def test_stop_interrupts_idle_wait():
    settings = SettingManager()
    settings.set("DISTRIBUTED_WORKER_IDLE_TIMEOUT", 0)  # 无空闲超时：每轮阻塞 30 秒
    scheduler = _SlowScheduler()
    hooks = _Hooks(scheduler)
    node = ClusterNode(settings, hooks)

    started = time.monotonic()
    idle = asyncio.create_task(node._on_idle(1))
    await asyncio.sleep(0.05)
    await node.on_control_message({"action": "shutdown"})
    assert await asyncio.wait_for(idle, 2) is True
    assert time.monotonic() - started < 2
    # 人工 shutdown 的关闭原因记为 shutdown（与轮询读到 control:state 的路径一致）
    assert hooks.stops == ["shutdown"]
    assert scheduler.cancelled
    # 停止后再次进入空闲处理立即返回，不再出队
    assert await asyncio.wait_for(node._on_idle(2), 0.5) is True


async def test_idle_wait_still_returns_requests():
    class _Scheduler:
        async def next_request_blocking(self, timeout=30.0):
            return SimpleNamespace(url="http://a/")

    dispatched = []
    hooks = _Hooks(_Scheduler())
    hooks.dispatch = dispatched.append
    node = ClusterNode(SettingManager(), hooks)
    assert await node._on_idle(1) is False
    assert [r.url for r in dispatched] == ["http://a/"]


async def test_idle_wait_bounded_by_control_poll_interval():
    """未启用 Pub/Sub 时退出信号靠轮询 control:state：空闲等待不超过轮询间隔"""
    seen = []

    class _Scheduler:
        async def next_request_blocking(self, timeout=30.0):
            seen.append(timeout)
            return None

    settings = SettingManager()
    settings.set("DISTRIBUTED_WORKER_IDLE_TIMEOUT", 0)
    settings.set("CLUSTER_CONTROL_POLL_INTERVAL", 2.0)
    await ClusterNode(settings, _Hooks(_Scheduler()))._on_idle(1)
    settings.set("CLUSTER_CONTROL_POLL_INTERVAL", 0)
    await ClusterNode(settings, _Hooks(_Scheduler()))._on_idle(1)
    assert seen == [2.0, 30.0]
