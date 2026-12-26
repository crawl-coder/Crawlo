#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""TEST-11 开关矩阵：QUEUE_SERIALIZATION_COMPAT 两种取值的行为用例

- 'v2'（1.8 默认）：队列中的请求 dict 带 ``_v=2``、二进制 body 以 base64 保存（HTTP-04）；
- 'v1'（滚动升级期间）：写 1.7 格式（无 ``_v``），旧 worker 可读；新版本读取两种格式都支持。

用 fakeredis 替换连接池，走 QueueManager.initialize（读取本配置）→ RedisPriorityQueue 写入的真实路径，
再解码 Redis 中保存的载荷检查格式。
"""

import pytest

from crawlo import Request
from crawlo.http import request as request_mod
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
    yield
    # 本配置经 QueueManager.initialize 设置为进程级格式，用例结束后恢复默认
    request_mod.set_serialization_compat(None)


async def _open(compat):
    settings = {
        "PROJECT_NAME": "test11",
        "SPIDER_NAME": "compat",
        "QUEUE_SERIALIZATION_COMPAT": compat,
    }
    manager = QueueManager(
        QueueConfig(
            queue_type="redis", redis_url="redis://127.0.0.1:6379/0", settings=settings
        )
    )
    await manager.initialize()
    return manager


async def _stored_payload(manager):
    """读取 Redis data hash 中唯一一条请求载荷（反序列化为 dict）"""
    queue = manager.backend
    raw = list((await queue._redis.hgetall(queue._data_key())).values())
    assert len(raw) == 1
    return queue._deserialize(raw[0])


async def _round_trip(manager, body):
    """入队、读取 Redis 中的载荷，再出队还原；返回 (载荷 dict, 还原后的 body)"""
    await manager.put(Request("http://a.com/x", method="POST", body=body), priority=0)
    payload = await _stored_payload(manager)
    restored = await manager.get()
    assert restored.url == "http://a.com/x" and restored.method == "POST"
    return payload, restored.body


@pytest.mark.asyncio
async def test_new_value_v2_writes_versioned_dict():
    manager = await _open("v2")
    try:
        payload, body = await _round_trip(manager, b"\xff\x00bin")
        assert payload["_v"] == 2
        assert payload["body_b64"] is True
        assert body == b"\xff\x00bin"  # 二进制 body 原样还原
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_old_value_v1_writes_17_format():
    manager = await _open("v1")
    try:
        payload, body = await _round_trip(manager, b"a=1")
        assert "_v" not in payload  # 1.7 格式没有版本号
        assert "body_b64" not in payload
        assert isinstance(payload["body"], str)  # 1.7 语义：文本 body
        assert body == b"a=1"
    finally:
        await manager.close()
