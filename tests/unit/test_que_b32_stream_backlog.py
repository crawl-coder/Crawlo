#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""QUE-B32：Stream 的待消费数 = XLEN - pending，QueueManager.size() 使用它"""

from unittest.mock import AsyncMock, MagicMock

import pytest

from crawlo.queue.backends.redis_stream import RedisStreamQueue
from crawlo.queue.config import QueueConfig
from crawlo.queue.queue_manager import QueueManager
from crawlo.queue.queue_types import QueueType


def _stream_queue(lengths, pendings):
    q = RedisStreamQueue.__new__(RedisStreamQueue)
    q._stream, q._high_stream, q._group_name = "s", "s:high", "g"
    q._redis = MagicMock()
    q._redis.xlen = AsyncMock(side_effect=lambda k: lengths[k])
    q._redis.xpending = AsyncMock(side_effect=lambda k, g: {"pending": pendings[k]})
    q._ensure_connected = MagicMock()
    q.logger = MagicMock()
    return q


@pytest.mark.asyncio
async def test_backlog_excludes_pending():
    q = _stream_queue({"s": 10, "s:high": 3}, {"s": 4, "s:high": 3})
    assert await q.backlog() == 6


@pytest.mark.asyncio
async def test_backlog_never_negative():
    q = _stream_queue({"s": 1, "s:high": 0}, {"s": 2, "s:high": 0})
    assert await q.backlog() == 0


@pytest.mark.asyncio
async def test_queue_manager_size_uses_backlog_for_stream():
    qm = QueueManager(QueueConfig(max_queue_size=10))
    qm._queue_type = QueueType.REDIS_STREAM
    qm._queue = MagicMock(spec=["backlog", "size"])
    qm._queue.backlog = AsyncMock(return_value=7)
    qm._queue.size = AsyncMock(return_value=999)  # 历史 / 总量，不应被使用

    assert await qm.size() == 7
