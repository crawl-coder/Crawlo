# -*- coding: utf-8 -*-
"""
``crawlo cluster shutdown`` 默认（cleanup）实际生效：

1. 清理只删 leader 锁，不再把刚写入的 ``control:state=shutdown`` 改回 ``running``；
2. 命令行与 pause/resume 一样同时发布 Pub/Sub；
3. Pub/Sub 的人工 shutdown 关闭原因记为 ``shutdown``（与轮询路径一致），
   leader 协调退出（``reason: finished``）仍按正常完成关闭。
"""

import json

import fakeredis
import pytest

from tests.fixtures.cluster_node import make_node


@pytest.fixture
def fake_redis(monkeypatch):
    import redis.asyncio as aioredis

    server = fakeredis.FakeServer()
    monkeypatch.setattr(
        aioredis,
        "from_url",
        lambda *a, **kw: fakeredis.aioredis.FakeRedis(server=server),
    )
    return lambda: fakeredis.aioredis.FakeRedis(server=server)


@pytest.mark.parametrize("cleanup", [True, False])
async def test_cli_shutdown_keeps_state_and_publishes(fake_redis, cleanup):
    from crawlo.commands import cluster as cmd

    r = fake_redis()
    await r.set("crawlo:p:s:lock:leader", "holder")
    pubsub = r.pubsub()
    await pubsub.subscribe("crawlo:p:s:control")
    await pubsub.get_message(timeout=1)  # subscribe 确认

    await cmd._shutdown("p", "s", "redis://unused", cleanup=cleanup)

    assert await r.get("crawlo:p:s:control:state") == b"shutdown"
    leader = await r.get("crawlo:p:s:lock:leader")
    assert (leader is None) if cleanup else (leader == b"holder")
    msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1)
    assert msg is not None
    assert json.loads(msg["data"])["action"] == "shutdown"
    await pubsub.aclose()


async def test_shutdown_reason_consistent_across_paths():
    node = make_node()
    await node.on_control_message({"action": "shutdown"})
    assert node.hooks.stop_reasons == ["shutdown"]


async def test_coordinated_finish_message_keeps_finished_reason():
    node = make_node()
    await node.on_control_message({"action": "shutdown", "reason": "finished"})
    assert node.hooks.stop_reasons == [None]
