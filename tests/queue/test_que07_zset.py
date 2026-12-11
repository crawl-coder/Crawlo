"""
QUE-07 Redis ZSET 队列：
- member = 请求指纹 + 唯一后缀（[03 B3]）：同 URL 不同 method/body 不再合并；
- 读取兼容 1.7 的旧 member（hash(url)）；LEGACY_REDIS_PRIORITY_MEMBER_HASH=True 新写入仍用旧 member；
- 出队以一个 Lua 原子完成 ZPOPMIN + HGET + HDEL；不再每次操作前 PING。
"""

import uuid

import pytest

from crawlo import Request
from tests.queue.test_backend_consistency import REDIS_UP, REDIS_URL, _cleanup_redis

pytestmark = pytest.mark.skipif(not REDIS_UP, reason="Redis (127.0.0.1:6379) 不可达")


async def _open(project, **extra):
    from crawlo.queue.config import QueueConfig
    from crawlo.queue.queue_manager import QueueManager

    settings = {
        "PROJECT_NAME": project,
        "SPIDER_NAME": "que07",
        "QUEUE_SERIALIZATION_FORMAT": "json",
        **extra,
    }
    manager = QueueManager(
        QueueConfig(queue_type="redis", redis_url=REDIS_URL, settings=settings)
    )
    await manager.initialize()
    return manager


@pytest.fixture
async def project():
    name = f"que07_{uuid.uuid4().hex[:10]}"
    yield name
    await _cleanup_redis(name)


async def _members(queue):
    return [
        m.decode() if isinstance(m, bytes) else m
        for m in await queue._redis.zrange(queue._queue_key(), 0, -1)
    ]


async def test_same_url_different_method_not_merged(project):
    manager = await _open(project)
    queue = manager.backend
    try:
        await manager.put(Request("http://a.com/x"), priority=0)
        await manager.put(
            Request("http://a.com/x", method="POST", body=b"a"), priority=0
        )
        await manager.put(
            Request("http://a.com/x", method="POST", body=b"b"), priority=0
        )
        members = await _members(queue)
        assert len(members) == 3  # 此前三者 member 相同、合并为 1 个
        assert all(":req:" in m for m in members)
        got = [await manager.get() for _ in range(3)]
        assert sorted((r.method, r.body or b"") for r in got) == [
            ("GET", b""),
            ("POST", b"a"),
            ("POST", b"b"),
        ]
        # 出队后载荷已从 data hash 删除
        assert await queue._redis.hlen(queue._data_key()) == 0
    finally:
        await manager.close()


async def test_reads_legacy_members_and_legacy_switch(project):
    manager = await _open(project, LEGACY_REDIS_PRIORITY_MEMBER_HASH=True)
    queue = manager.backend
    try:
        assert queue.legacy_member_hash is True
        await manager.put(Request("http://a.com/old"), priority=0)
        assert all(":url:" in m for m in await _members(queue))
    finally:
        await manager.close()

    # 新版本（默认）读取旧 member 写入的数据，并与新 member 混合出队
    manager = await _open(project)
    try:
        await manager.put(Request("http://a.com/new"), priority=0)
        urls = {(await manager.get()).url for _ in range(2)}
        assert urls == {"http://a.com/old", "http://a.com/new"}
        assert await manager.size() == 0
    finally:
        await manager.close()


async def test_pop_is_single_lua_and_no_ping(project, monkeypatch):
    manager = await _open(project)
    queue = manager.backend
    try:
        await manager.put(Request("http://a.com/1"), priority=0)
        await manager.get()  # 建立连接与脚本缓存

        calls = []

        async def fail_ping(*a, **k):
            calls.append("ping")
            raise AssertionError("不应每次 PING")

        for name in ("ping", "zpopmin", "hget", "hdel"):
            monkeypatch.setattr(queue._redis, name, fail_ping)
        await manager.put(Request("http://a.com/2"), priority=0)
        assert (await manager.get()).url == "http://a.com/2"
        assert calls == []
    finally:
        monkeypatch.undo()
        await manager.close()


async def test_retry_counter_shared_across_members(project):
    """fail() 的重试计数按指纹（不含唯一后缀），各进程一致"""
    manager = await _open(project)
    queue = manager.backend
    try:
        request = Request("http://a.com/r")
        assert queue._get_request_key(request) != queue._get_request_key(request)
        assert queue._retry_id(request) == queue._retry_id(Request("http://a.com/r"))
    finally:
        await manager.close()
