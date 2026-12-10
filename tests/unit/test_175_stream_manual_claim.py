#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""回归：Redis 5.0–6.1 的手动 XPENDING + XCLAIM 回收路径

redis-py 的 xpending_range 返回 time_since_delivered / times_delivered，此前代码读 idle /
delivery_count（恒为默认值 0），手动回收从不回收任何孤儿消息，集群监控的空闲时长与投递次数恒为 0。
"""

import asyncio

import pytest

fakeredis = pytest.importorskip("fakeredis")


@pytest.mark.asyncio
async def test_claim_pending_manual_claims_idle_messages():
    from crawlo.utils.redis.stream_utils import claim_pending_manual

    r = fakeredis.aioredis.FakeRedis()
    await r.xgroup_create("s", "g", id="0", mkstream=True)
    msg_id = await r.xadd("s", {"data": "x"})
    await r.xreadgroup("g", "dead-worker", {"s": ">"})
    await asyncio.sleep(0.02)

    claimed = await claim_pending_manual(
        r, "s", "g", "new-worker", min_idle_ms=10, batch_size=10
    )

    assert [m for m, _ in claimed] == [msg_id]
    pending = await r.xpending_range("s", "g", min="-", max="+", count=10)
    assert pending[0]["consumer"] == b"new-worker"


@pytest.mark.asyncio
async def test_claim_pending_manual_respects_min_idle():
    from crawlo.utils.redis.stream_utils import claim_pending_manual

    r = fakeredis.aioredis.FakeRedis()
    await r.xgroup_create("s", "g", id="0", mkstream=True)
    await r.xadd("s", {"data": "x"})
    await r.xreadgroup("g", "busy-worker", {"s": ">"})

    assert (
        await claim_pending_manual(r, "s", "g", "new-worker", min_idle_ms=60_000) == []
    )
