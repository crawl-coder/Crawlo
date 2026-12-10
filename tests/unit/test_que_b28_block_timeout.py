#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
QUE-B28：阻塞读的单次阻塞时长必须短于客户端 socket_timeout，
否则客户端超时放弃后，服务端投递 / 弹出的消息无人接收。
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from crawlo.queue.backends import redis_priority, redis_stream


@pytest.mark.asyncio
async def test_stream_read_caps_block_below_socket_timeout():
    queue = redis_stream.RedisStreamQueue.__new__(redis_stream.RedisStreamQueue)
    queue._priority_enabled = False
    queue._stream = queue._high_stream = "s"
    queue._group_name = "g"
    queue._redis = MagicMock()
    queue._is_cluster = False
    queue.logger = MagicMock()

    with patch.object(
        redis_stream, "stream_read", AsyncMock(return_value=None)
    ) as read:
        await queue._read("c", count=1, block=120_000)

    assert read.await_args.kwargs["block"] == redis_stream._MAX_BLOCK_MS
    assert redis_stream._MAX_BLOCK_MS / 1000 < redis_stream._SOCKET_TIMEOUT


@pytest.mark.asyncio
async def test_stream_client_sets_socket_timeout():
    queue = redis_stream.RedisStreamQueue(redis_url="redis://127.0.0.1:1/0")
    with patch("redis.asyncio.from_url") as from_url:
        from_url.side_effect = RuntimeError("stop after client creation")
        with pytest.raises(Exception):
            await queue.connect()

    assert from_url.call_args.kwargs["socket_timeout"] == redis_stream._SOCKET_TIMEOUT


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", [None, 30, 120])
async def test_bzpopmin_timeout_capped(timeout):
    queue = redis_priority.RedisPriorityQueue.__new__(redis_priority.RedisPriorityQueue)
    queue._ensure_connection = AsyncMock()
    queue._redis = MagicMock()
    queue._redis.bzpopmin = AsyncMock(return_value=None)
    queue._is_cluster_mode = MagicMock(return_value=False)
    queue.queue_name = "q"

    await queue.get_blocking(timeout=timeout)

    assert (
        queue._redis.bzpopmin.await_args.kwargs["timeout"]
        == redis_priority._MAX_BZPOP_TIMEOUT
    )
