"""
QUE-16：SpiderPriorityQueue 按域名感知出队；不传 saturated 时顺序与单个优先级堆完全相同
"""

import asyncio
import random

import pytest

from crawlo import Request
from crawlo.queue.backends.memory import SpiderPriorityQueue
from crawlo.queue.protocol import SupportsDomainAwareGet, _BackendAdapter


def _r(host, i):
    return Request(f"http://{host}/{i}")


@pytest.mark.asyncio
async def test_order_matches_priority_then_fifo_without_exclusion():
    rng = random.Random(7)
    q = SpiderPriorityQueue()
    expected = []
    for i in range(300):
        prio = rng.choice([-1, 0, 0, 1])
        req = _r(f"d{rng.randrange(5)}.com", i)
        await q.put(req, prio)
        expected.append((prio, i, req))
    expected.sort(key=lambda t: (t[0], t[1]))
    got = [await q.get(timeout=0) for _ in range(300)]
    assert got == [t[2] for t in expected]
    assert q.qsize() == 0 and q.empty()


@pytest.mark.asyncio
async def test_saturated_domains_are_skipped_and_kept():
    q = SpiderPriorityQueue()
    for i in range(3):
        await q.put(_r("a.com", i))
    await q.put(_r("b.com", 0))
    await q.put(_r("c.com", 0), priority=5)

    got = await q.get(timeout=0, saturated={"a.com"})
    assert got.url == "http://b.com/0"
    got = await q.get(timeout=0, saturated={"a.com"})
    assert got.url == "http://c.com/0"  # 低优先级的其他域名也比被跳过的域名先出
    assert (
        await q.get(timeout=0, saturated={"a.com"}) is None
    )  # 只剩被跳过的域名：立即返回
    assert q.qsize() == 3
    assert [(await q.get(timeout=0)).url for _ in range(3)] == [
        "http://a.com/0",
        "http://a.com/1",
        "http://a.com/2",
    ]


@pytest.mark.asyncio
async def test_saturated_on_empty_queue_returns_none_without_waiting():
    """传入 saturated 时不在空队列上等待：否则随后入队的饱和域名请求会被直接返回"""
    q = SpiderPriorityQueue()
    t0 = asyncio.get_running_loop().time()
    assert await q.get(timeout=1, saturated={"a.com"}) is None
    assert asyncio.get_running_loop().time() - t0 < 0.1
    await q.put(_r("a.com", 1))
    assert await q.get(timeout=1, saturated={"a.com"}) is None
    assert (await q.get(timeout=0.1)).url == "http://a.com/1"  # 不传 saturated 照常取


@pytest.mark.asyncio
async def test_download_slot_meta_is_the_domain():
    q = SpiderPriorityQueue()
    await q.put(Request("http://a.com/1", meta={"download_slot": "s1"}))
    await q.put(Request("http://a.com/2", meta={"download_slot": "s2"}))
    assert (await q.get(timeout=0, saturated={"s1"})).url == "http://a.com/2"


@pytest.mark.asyncio
async def test_legacy_tuple_items_still_work():
    q = SpiderPriorityQueue()
    await q.put((2, "low"))
    await q.put((1, "high"))
    assert await q.get(timeout=0) == (1, "high")
    assert await q.get(timeout=0, saturated={"a.com"}) == (2, "low")


def test_capability_detected_by_adapter():
    q = SpiderPriorityQueue()
    assert isinstance(q, SupportsDomainAwareGet)
    assert _BackendAdapter(q).has_domain_aware_get is True

    class Plain:
        async def get(self, timeout=0):
            return None

    assert _BackendAdapter(Plain()).has_domain_aware_get is False
