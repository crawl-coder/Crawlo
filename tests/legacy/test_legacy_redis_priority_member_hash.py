#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""TEST-11 开关矩阵：LEGACY_REDIS_PRIORITY_MEMBER_HASH 两种取值的行为用例

- False（1.8 默认）：ZSET member = 请求指纹 + 唯一后缀，同 URL 不同 method/body 不合并（QUE-07）；
- True（旧行为）：member = ``hash(url) & 0x7FFFFFFF``，同 URL 的请求合并为一个 member。

用 fakeredis 替换连接池，走 QueueManager → RedisPriorityQueue 的真实入队 / 出队路径，不需要 Redis 服务。
"""

import pytest

from crawlo import Request
from crawlo.queue.backends import redis_priority
from crawlo.queue.config import QueueConfig
from crawlo.queue.queue_manager import QueueManager

fakeredis = pytest.importorskip("fakeredis")


@pytest.fixture(autouse=True)
def fake_redis(monkeypatch):
    server = fakeredis.FakeServer()

    class _Pool:
        async def get_connection(self):
            return fakeredis.aioredis.FakeRedis(server=server)

    monkeypatch.setattr(redis_priority, "get_redis_pool", lambda *a, **k: _Pool())


async def _open(**extra):
    settings = {"PROJECT_NAME": "test11", "SPIDER_NAME": "member", **extra}
    manager = QueueManager(
        QueueConfig(
            queue_type="redis", redis_url="redis://127.0.0.1:6379/0", settings=settings
        )
    )
    await manager.initialize()
    return manager


async def _members(queue):
    return [
        m.decode() if isinstance(m, bytes) else m
        for m in await queue._redis.zrange(queue._queue_key(), 0, -1)
    ]


async def _put_same_url(manager):
    await manager.put(Request("http://a.com/x"), priority=0)
    await manager.put(Request("http://a.com/x", method="POST", body=b"a"), priority=0)


@pytest.mark.asyncio
async def test_new_value_false_fingerprint_members_not_merged():
    manager = await _open(LEGACY_REDIS_PRIORITY_MEMBER_HASH=False)
    try:
        assert manager.backend.legacy_member_hash is False
        await _put_same_url(manager)
        members = await _members(manager.backend)
        assert len(members) == 2
        assert all(":req:" in m for m in members)
        got = sorted([(await manager.get()).method for _ in range(2)])
        assert got == ["GET", "POST"]
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_old_value_true_url_hash_members_merged():
    manager = await _open(LEGACY_REDIS_PRIORITY_MEMBER_HASH=True)
    try:
        assert manager.backend.legacy_member_hash is True
        await _put_same_url(manager)
        members = await _members(manager.backend)
        assert len(members) == 1  # 旧行为：同 URL 合并
        assert ":url:" in members[0]
    finally:
        await manager.close()
