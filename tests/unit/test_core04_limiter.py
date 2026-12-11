"""
CORE-04：Limiter（全局 + 按域名并发、槽外域名延迟、_not_before、取消安全）与 DelayPolicy
"""

import asyncio
import time

import pytest

from crawlo import Request
from crawlo.core.runtime.limiter import DelayPolicy, Limiter, request_domain


def _req(host, **meta):
    return Request(f"http://{host}/x", meta=meta)


async def _run(limiter, requests, hold=0.02):
    """并发执行，记录每个请求开始时间与峰值在途数"""
    starts = []
    peak = {"global": 0, "per": {}}
    active = {}

    async def one(r):
        slot = await limiter.acquire(r)
        d = request_domain(r)
        active[d] = active.get(d, 0) + 1
        peak["per"][d] = max(peak["per"].get(d, 0), active[d])
        peak["global"] = max(peak["global"], limiter.in_use)
        starts.append((d, time.monotonic()))
        try:
            await asyncio.sleep(hold)
        finally:
            active[d] -= 1
            limiter.release(slot)

    await asyncio.gather(*(one(r) for r in requests))
    return starts, peak


@pytest.mark.asyncio
async def test_global_and_per_domain_caps():
    limiter = Limiter(4, per_domain=2)
    reqs = [_req(f"d{i % 3}.com") for i in range(30)]
    _, peak = await _run(limiter, reqs)
    assert peak["global"] <= 4
    assert max(peak["per"].values()) <= 2
    assert limiter.in_use == 0 and limiter.waiting == 0


@pytest.mark.asyncio
async def test_same_domain_interval_at_least_delay():
    limiter = Limiter(8, delay_fn=lambda d: 0.05)
    starts, _ = await _run(limiter, [_req("a.com") for _ in range(5)], hold=0.0)
    times = sorted(t for _, t in starts)
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert min(gaps) >= 0.045


@pytest.mark.asyncio
async def test_delay_does_not_hold_slot():
    """一个域名在等延迟时，其他域名照常使用并发槽"""
    limiter = Limiter(1, delay_fn=lambda d: 0.3 if d == "slow.com" else 0.0)
    reqs = [_req("slow.com"), _req("slow.com")] + [_req("fast.com") for _ in range(5)]
    t0 = time.monotonic()
    starts, _ = await _run(limiter, reqs, hold=0.01)
    fast_done = max(t for d, t in starts if d == "fast.com") - t0
    assert fast_done < 0.2  # 5 个 fast 请求没有被 slow 的 0.3s 延迟挡住


@pytest.mark.asyncio
async def test_not_before_respected():
    limiter = Limiter(4)
    t0 = time.monotonic()
    slot = await limiter.acquire(_req("a.com", _not_before=time.time() + 0.1))  # 墙钟
    assert time.monotonic() - t0 >= 0.09
    limiter.release(slot)


@pytest.mark.asyncio
async def test_cancel_while_waiting_does_not_leak():
    limiter = Limiter(1)
    held = await limiter.acquire(_req("a.com"))
    waiter = asyncio.create_task(limiter.acquire(_req("b.com")))
    await asyncio.sleep(0.01)
    assert limiter.waiting == 1
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert limiter.waiting == 0
    limiter.release(held)
    limiter.release(held)  # 重复释放无效
    assert limiter.in_use == 0
    slot = await asyncio.wait_for(limiter.acquire(_req("c.com")), 1)
    limiter.release(slot)


@pytest.mark.asyncio
async def test_woken_waiter_passes_turn_when_domain_full():
    """唤醒的等待者若自己的域名仍满，机会交给下一个等待者（不卡死）"""
    limiter = Limiter(2, per_domain=1)
    a1 = await limiter.acquire(_req("a.com"))
    b1 = await limiter.acquire(_req("b.com"))
    a2 = asyncio.create_task(limiter.acquire(_req("a.com")))
    c1 = asyncio.create_task(limiter.acquire(_req("c.com")))
    await asyncio.sleep(0.01)
    limiter.release(b1)  # 全局空出 1 个；a2 的域名仍满，c1 应拿到
    slot_c = await asyncio.wait_for(c1, 1)
    assert slot_c.domain == "c.com"
    assert not a2.done()
    limiter.release(a1)
    slot_a = await asyncio.wait_for(a2, 1)
    limiter.release(slot_a)
    limiter.release(slot_c)


def test_request_domain():
    assert request_domain(Request("http://Example.COM:8080/x")) == "example.com"
    assert (
        request_domain(Request("http://a.com/x", meta={"download_slot": "s1"})) == "s1"
    )


def test_delay_policy_overrides_and_wildcards():
    policy = DelayPolicy(
        1.0,
        overrides={
            "api.example.com": 0.2,
            "*.example.com": 0.5,
            "*.a.example.com": 0.7,
        },
    )
    assert policy("api.example.com") == 0.2
    assert policy("www.example.com") == 0.5
    assert policy("example.com") == 0.5
    assert policy("x.a.example.com") == 0.7  # 更具体的通配优先
    assert policy("badexample.com") == 1.0  # 不再误匹配（[05 B13]）
    assert policy("other.org") == 1.0


def test_delay_policy_randomness_in_range():
    policy = DelayPolicy(1.0, randomness=True, random_range=(0.5, 1.5))
    values = [policy("a.com") for _ in range(200)]
    assert 0.5 <= min(values) and max(values) <= 1.5
    assert max(values) - min(values) > 0.3
