#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
Limiter — 新运行时的唯一限流点（CORE-04，方案 3.2）
==================================================

取代现有引擎的多层限流（TaskManager 动态信号量、派发在途上限、下载器信号量、
DownloadDelayMiddleware 占槽睡眠）：

1. 取域名 d；``wait_until = max(next_allowed[d], request.meta['_not_before'])``
   （``_not_before`` 为墙钟时间 ``time.time()``，可随请求跨进程传递），
   未到时间则**不占槽**睡眠，醒来重查（等待域名延迟的请求不占全局并发槽）；
2. 全局槽（``CONCURRENCY``）或域名槽（``CONCURRENCY_PER_DOMAIN``）已满 → 等待释放；
3. 占槽：计数 +1，``next_allowed[d] = now + delay_fn(d)``——语义与 1.7 的
   ``DOWNLOAD_DELAY`` 相同："同域名两次请求开始的最小间隔"；
4. 可选 ``token_source``（分布式全局限速）在占槽之前等待令牌；等令牌期间与等域名延迟一样
   计入 ``waiting`` / ``delayed`` 与该域名的等待数（不占就绪窗口，域名饱和时出队跳过它）。

"域名"= ``request.meta['download_slot']``（若设置），否则 URL 主机名（小写，不含端口），
与 1.7 ``DownloadDelayMiddleware`` 的取法一致。
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Callable, Deque, Dict, Mapping, Optional, Protocol, Tuple

from crawlo.utils.request.delay import DelayPolicy  # noqa: F401  延迟规则与 DownloadDelayMiddleware 共用
from crawlo.utils.request.slot import request_slot


class TokenSource(Protocol):
    """全局令牌来源（如分布式限速器）：占槽前等待该域名的令牌"""

    async def acquire(self, domain: str) -> None: ...


class Slot:
    """已占用的并发槽；``Limiter.release`` 时归还"""

    __slots__ = ("domain", "released")

    def __init__(self, domain: str):
        self.domain = domain
        self.released = False


#: 限流用的域名（与按域名出队共用同一定义，见 crawlo.utils.request.slot）
request_domain = request_slot


class _DomainState:
    __slots__ = ("active", "next_allowed", "waiting")

    def __init__(self):
        self.active = 0
        self.next_allowed = 0.0
        self.waiting = 0  # 正在 acquire 中（等延迟或等槽）的请求数


class Limiter:
    """全局 + 按域名并发与域名间隔的唯一限流点"""

    def __init__(
        self,
        concurrency: int,
        per_domain: Optional[int] = None,
        delay_fn: Optional[Callable[[str], float]] = None,
        token_source: Optional[TokenSource] = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        on_change: Optional[Callable[[], None]] = None,
        max_domains: int = 10000,
    ):
        self.capacity = max(1, int(concurrency))
        self.per_domain = max(1, int(per_domain)) if per_domain else self.capacity
        self._delay_fn = delay_fn or (lambda _domain: 0.0)
        self._token_source = token_source
        self._clock = clock
        self._on_change = on_change
        self._max_domains = max_domains
        self._domains: Dict[str, _DomainState] = {}
        self._waiters: Deque[Tuple[str, asyncio.Future]] = deque()
        self.in_use = 0
        #: 运行期间同时占用的下载槽峰值（结束统计 ``max_concurrent_seen``，STAB-12）
        self.max_in_use = 0
        #: 正在 acquire 中的请求数（等域名延迟 + 等槽）
        self.waiting = 0
        #: 其中正在等待域名延迟或分布式令牌（不占就绪窗口）的请求数
        self.delayed = 0

    @property
    def ready_waiting(self) -> int:
        """域名延迟已到、只差并发槽的等待请求数"""
        return self.waiting - self.delayed

    def _state(self, domain: str) -> _DomainState:
        state = self._domains.get(domain)
        if state is None:
            if len(self._domains) >= self._max_domains:
                self._evict()
            state = self._domains[domain] = _DomainState()
        return state

    def _evict(self) -> None:
        """域名表过大时清掉空闲且间隔已过的条目（不影响限流语义）"""
        now = self._clock()
        for domain in [
            d
            for d, s in self._domains.items()
            if s.active == 0 and s.waiting == 0 and s.next_allowed <= now
        ]:
            del self._domains[domain]

    def _changed(self) -> None:
        if self._on_change is not None:
            self._on_change()

    def set_token_source(self, token_source: Optional[TokenSource]) -> None:
        """设置全局限速的令牌来源（分布式模式在集群节点启动后接入，CLU-07）"""
        self._token_source = token_source

    async def acquire(self, request) -> Slot:
        """等到可以开始下载为止并占槽；可取消（取消时不占槽）"""
        domain = request_domain(request)
        not_before = 0.0
        meta = getattr(request, "meta", None)
        if meta:
            wall = float(meta.get("_not_before", 0) or 0)
            if wall:
                # _not_before 是墙钟时间（可随请求跨进程传递），换算到本 Limiter 的时钟
                not_before = self._clock() + (wall - time.time())
        self.waiting += 1
        domain_state = self._state(domain)
        domain_state.waiting += 1
        woken = False  # 被 release 唤醒、尚未用掉这次机会
        try:
            token_source = self._token_source
            if token_source is not None:
                # 等分布式令牌与等域名延迟同样按"延迟"计：不占就绪窗口、计入域名等待数，
                # 派发器据此继续为其他域名出队（此前等令牌的请求被当成就绪，热点域名被限速时
                # 会占满 2×CONCURRENCY 窗口、堵住其他域名的派发）
                self.delayed += 1
                self._changed()
                try:
                    await token_source.acquire(domain)
                finally:
                    self.delayed -= 1
            while True:
                state = self._state(domain)
                now = self._clock()
                wait_until = max(state.next_allowed, not_before)
                if wait_until > now:
                    if woken:  # 槽空着但自己要等域名延迟：把机会交给下一个
                        woken = False
                        self._wake_next()
                    self.delayed += 1
                    self._changed()
                    try:
                        await asyncio.sleep(wait_until - now)
                    finally:
                        self.delayed -= 1
                    continue
                if self.in_use < self.capacity and state.active < self.per_domain:
                    woken = False
                    self.in_use += 1
                    if self.in_use > self.max_in_use:
                        self.max_in_use = self.in_use
                    state.active += 1
                    state.next_allowed = now + self._delay_fn(domain)
                    return Slot(domain)
                if woken:  # 被唤醒但本域名槽仍满：交给下一个
                    woken = False
                    self._wake_next()
                waiter = asyncio.get_running_loop().create_future()
                entry = (domain, waiter)
                self._waiters.append(entry)
                try:
                    await waiter
                    woken = True
                finally:
                    if not waiter.done():
                        waiter.cancel()
                        try:
                            self._waiters.remove(entry)
                        except ValueError:
                            pass
        finally:
            self.waiting -= 1
            domain_state.waiting -= 1
            if woken:  # 被唤醒后取消：机会不能丢
                self._wake_next()
            self._changed()

    def _resize(self, concurrency: int, per_domain: Optional[int] = None) -> None:
        """运行中调整全局并发（与按域名并发）上限（集群 ``set_concurrency`` 下发，内部使用）

        调大时立即唤醒可运行的等待者；调小时已占用的槽不回收，随请求结束自然收敛。
        """
        self.capacity = max(1, int(concurrency))
        self.per_domain = max(1, int(per_domain)) if per_domain else self.capacity
        for _ in range(min(len(self._waiters), max(0, self.capacity - self.in_use))):
            self._wake_next()
        self._changed()

    def _wake_next(self) -> None:
        """有空闲全局槽时，唤醒第一个域名槽未满的等待者（FIFO）"""
        if self.in_use >= self.capacity:
            return
        for entry in self._waiters:
            domain, waiter = entry
            state = self._domains.get(domain)
            if waiter.done() or (state is not None and state.active >= self.per_domain):
                continue
            self._waiters.remove(entry)
            waiter.set_result(None)
            return

    def release(self, slot: Optional[Slot]) -> None:
        """归还槽并唤醒一个可运行的等待者（重复释放无效）"""
        if slot is None or slot.released:
            return
        slot.released = True
        self.in_use -= 1
        state = self._domains.get(slot.domain)
        if state is not None:
            state.active -= 1
        self._wake_next()
        self._changed()

    def saturated_domains(self, pending: Optional[Mapping[str, int]] = None) -> set:
        """等待数（含 ``pending``：已出队、尚未开始 acquire 的请求）已达 ``CONCURRENCY_PER_DOMAIN + 1`` 的域名

        新运行时出队时把它们传给支持按域名出队的后端，跳过这些域名（CORE-11）
        """
        limit = self.per_domain + 1
        counts: Dict[str, int] = {
            d: s.waiting for d, s in self._domains.items() if s.waiting
        }
        if pending:
            for d, n in pending.items():
                if n:
                    counts[d] = counts.get(d, 0) + n
        return {d for d, n in counts.items() if n >= limit}

    def stats(self) -> Dict[str, int]:
        return {
            "in_use": self.in_use,
            "capacity": self.capacity,
            "waiting": self.waiting,
            "delayed": self.delayed,
            "domains": len(self._domains),
        }


__all__ = ["DelayPolicy", "Limiter", "Slot", "TokenSource", "request_domain"]
