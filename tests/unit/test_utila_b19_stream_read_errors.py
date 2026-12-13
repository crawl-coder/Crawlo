#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
UTILA-B19：Redis Stream 出队区分"读超时 / 无消息"与"后端故障"

此前 ``stream_read`` 与 ``RedisStreamQueue`` 的出队方法吞掉所有异常返回 None，Redis 故障
表现为"队列空"，分布式 worker 累计空闲后提前退出。现在：

- 读超时（redis-py / 内置 TimeoutError）→ None；
- 连接类错误 → ``stream_read`` 原样上抛，``RedisStreamQueue`` 转为 ``QueueBackendUnavailable``；
- NOGROUP → 重建消费组后当作无消息；
- ``Scheduler.next_request_blocking`` 不吞 ``QueueBackendUnavailable``；
- ``ClusterNode`` 空闲处理遇到后端故障：退避重试并告警、不退出、故障时间不计入空闲。
"""

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ResponseError
from redis.exceptions import TimeoutError as RedisTimeoutError

from crawlo.core.scheduling.task_scheduler import Scheduler
from crawlo.queue.backends.redis_stream import RedisStreamQueue
from crawlo.queue.exceptions import QueueBackendUnavailable
from crawlo.utils.redis.stream_utils import is_read_timeout, stream_read
from tests.fixtures.cluster_node import make_node

# ----------------------------------------------------------------------
# stream_utils.stream_read
# ----------------------------------------------------------------------


def test_is_read_timeout_classification():
    assert is_read_timeout(RedisTimeoutError("Timeout reading from socket"))
    assert is_read_timeout(TimeoutError())
    assert not is_read_timeout(RedisConnectionError("Connection refused"))
    assert not is_read_timeout(ResponseError("NOGROUP No such key"))


@pytest.mark.parametrize("cluster_mode", [False, True])
@pytest.mark.parametrize("exc", [RedisTimeoutError("t"), TimeoutError()])
async def test_stream_read_timeout_is_no_message(exc, cluster_mode):
    client = MagicMock()
    client.xreadgroup = AsyncMock(side_effect=exc)
    assert (
        await stream_read(client, "g", "c", "s", block=100, cluster_mode=cluster_mode)
        is None
    )


@pytest.mark.parametrize("cluster_mode", [False, True])
async def test_stream_read_connection_error_propagates(cluster_mode):
    client = MagicMock()
    client.xreadgroup = AsyncMock(side_effect=RedisConnectionError("refused"))
    with pytest.raises(RedisConnectionError):
        await stream_read(client, "g", "c", "s", block=100, cluster_mode=cluster_mode)


async def test_stream_read_empty_result_is_none():
    client = MagicMock()
    client.xreadgroup = AsyncMock(return_value=[])
    assert await stream_read(client, "g", "c", "s", block=100) is None


# ----------------------------------------------------------------------
# RedisStreamQueue 出队
# ----------------------------------------------------------------------


def _queue(*, dual=False, cluster=False):
    queue = RedisStreamQueue.__new__(RedisStreamQueue)
    queue._priority_enabled = dual
    queue._stream = "s"
    queue._high_stream = "s:high" if dual else "s"
    queue._group_name = "g"
    queue._consumer_name = "c"
    queue._redis = MagicMock()
    queue._is_cluster = cluster
    queue._connected = True
    queue._ensure_connected = lambda: None
    queue.logger = MagicMock()
    return queue


@pytest.mark.parametrize("dual", [False, True])
@pytest.mark.parametrize("method", ["get", "get_blocking", "get_with_receipt"])
async def test_queue_read_timeout_returns_none(method, dual):
    queue = _queue(dual=dual)
    queue._redis.xreadgroup = AsyncMock(side_effect=RedisTimeoutError("t"))
    assert await getattr(queue, method)(timeout=0.05) is None


@pytest.mark.parametrize("cluster", [False, True])
@pytest.mark.parametrize("dual", [False, True])
@pytest.mark.parametrize("method", ["get", "get_blocking", "get_with_receipt"])
async def test_queue_connection_error_raises_unavailable(method, dual, cluster):
    queue = _queue(dual=dual, cluster=cluster)
    queue._redis.xreadgroup = AsyncMock(side_effect=RedisConnectionError("refused"))
    with pytest.raises(QueueBackendUnavailable) as info:
        await getattr(queue, method)(timeout=0.05)
    assert isinstance(info.value.__cause__, RedisConnectionError)


async def test_queue_nogroup_recreates_group_and_returns_none():
    queue = _queue()
    queue._redis.xreadgroup = AsyncMock(
        side_effect=ResponseError("NOGROUP No such key 's' or consumer group 'g'")
    )
    queue._ensure_consumer_groups = AsyncMock()
    assert await queue.get_blocking(timeout=0.05) is None
    queue._ensure_consumer_groups.assert_awaited_once()


async def test_queue_nogroup_recreate_failure_raises_unavailable():
    queue = _queue()
    queue._redis.xreadgroup = AsyncMock(side_effect=ResponseError("NOGROUP x"))
    queue._ensure_consumer_groups = AsyncMock(side_effect=RedisConnectionError("x"))
    with pytest.raises(QueueBackendUnavailable):
        await queue.get_blocking(timeout=0.05)


# ----------------------------------------------------------------------
# Scheduler.next_request_blocking
# ----------------------------------------------------------------------


def _scheduler(get_blocking):
    scheduler = Scheduler.__new__(Scheduler)
    scheduler.queue_manager = Mock(get_blocking=get_blocking)
    scheduler.error_handler = Mock()
    return scheduler


async def test_next_request_blocking_propagates_backend_unavailable():
    scheduler = _scheduler(AsyncMock(side_effect=QueueBackendUnavailable("down")))
    with pytest.raises(QueueBackendUnavailable):
        await scheduler.next_request_blocking(timeout=0.01)


async def test_next_request_blocking_other_errors_still_swallowed():
    scheduler = _scheduler(AsyncMock(side_effect=ValueError("bad")))
    assert await scheduler.next_request_blocking(timeout=0.01) is None
    scheduler.error_handler.handle_error.assert_called_once()


# ----------------------------------------------------------------------
# ClusterNode 空闲处理
# ----------------------------------------------------------------------


class _Stats:
    def __init__(self):
        self.values = {}

    def inc_value(self, key, count=1):
        self.values[key] = self.values.get(key, 0) + count


def _node(next_request_blocking):
    scheduler = Mock(next_request_blocking=next_request_blocking)
    node = make_node(
        {"DISTRIBUTED_WORKER_IDLE_TIMEOUT": 1}, scheduler=scheduler, stats=_Stats()
    )
    node._QUEUE_RETRY_BASE_DELAY = 0.01
    node._control_poll_interval = 0
    node.claim_stale_pending = AsyncMock(return_value=0)
    return node


async def test_on_idle_backend_failure_does_not_count_as_idle():
    node = _node(AsyncMock(side_effect=QueueBackendUnavailable("down")))
    node.idle_since = time.monotonic() - 0.9  # 距离空闲超时只剩 0.1 秒
    for _ in range(8):  # 故障持续超过空闲超时（退避累计约 1.3 秒）
        assert await node.on_idle(1) is False
    # 故障时间不计入空闲：空闲起点随故障时长后移
    assert time.monotonic() - node.idle_since < 1
    assert node.hooks.stats.values["queue/backend_unavailable"] == 8
    assert node.hooks.dispatched == []
    node.claim_stale_pending.assert_not_awaited()
    assert node.logger.warning.call_count >= 3


async def test_on_idle_backend_failure_then_recovery():
    request = Mock()
    get = AsyncMock(side_effect=[QueueBackendUnavailable("down"), request])
    node = _node(get)
    assert await node.on_idle(1) is False
    assert node._queue_failures == 1
    assert await node.on_idle(2) is False
    assert node.hooks.dispatched == [request]
    assert node._queue_failures == 0


async def test_on_idle_backend_failure_respects_stop_signal():
    node = _node(AsyncMock(side_effect=QueueBackendUnavailable("down")))
    node._QUEUE_RETRY_BASE_DELAY = 60.0
    # 退避期间收到停止信号：立即结束等待并返回 True
    asyncio.get_running_loop().call_later(0.05, node._stop_signal.set)
    start = time.monotonic()
    assert await node.on_idle(1) is True
    assert time.monotonic() - start < 1
