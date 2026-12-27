#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
新运行时的派发（CORE-04，方案 3.2）
==================================

- **每请求一个任务**：出队后立即 ``spawn run_one(request)``，任务内先 ``await limiter.acquire()``；
  不再经过 TaskManager 的动态信号量（``create_task(..., acquire=False)`` 只做在途登记），
  也不再有派发在途上限——并发只由 Limiter 决定。
- **预取预算**：派发循环只在下面两个数都未超限时继续出队：

  - 就绪窗口：已出队、域名延迟已到、只差并发槽的请求数 ≤ ``2 × CONCURRENCY``
    （等待域名延迟的请求不占窗口，避免多域名时被慢域名堵住）；
  - 等待总量：已出队未开始下载的请求数 ≤ ``LIMITER_MAX_WAITING``（默认 1000，防止把队列拉进内存）。

按域名感知的出队（内存队列跳过已饱和域名）在 CORE-11 / QUE-16 接入。

**退出状态机**（CORE-07，方案 3.2）：``RUNNING → DRAINING → STOPPED``。主循环没有请求可取时
等待唤醒事件（入队成功、请求任务结束、种子耗尽、``request_stop()``、Limiter 状态变化都会唤醒），
不再轮询；单机模式的结束条件只有一条：``种子已耗尽 and 在途 == 0 and 调度器空闲``，
取代现有引擎的"5 个组件空闲 + 二次确认 + 0.1s/0.5s 轮询"。分布式模式的空闲 / 退出由
``ClusterNode``（``engine._cluster_node``，CLU-03）处理。
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from typing import TYPE_CHECKING

from crawlo.core.engine_dispatch import RequestDispatcher
from crawlo.utils.misc import safe_get_config

if TYPE_CHECKING:  # pragma: no cover
    from crawlo.core.runtime.engine import RuntimeEngine


#: 当前请求任务持有的 Limiter 槽（每个请求任务一个上下文；重试退避时会被替换）
current_slot: ContextVar = ContextVar("crawlo_current_slot", default=None)

RUNNING = "running"
DRAINING = "draining"  # 种子已耗尽，等待在途请求与队列清空
STOPPED = "stopped"

# 兜底唤醒间隔：所有状态变化都会主动唤醒主循环，这里只防遗漏（不影响正常退出延迟）
_SAFETY_WAKE_SECONDS = 1.0


class RuntimeDispatcher(RequestDispatcher):
    """新运行时的派发器：事件驱动主循环 + 退出状态机 + 每请求一个任务"""

    engine: "RuntimeEngine"
    state: str = RUNNING

    def _inflight(self) -> int:
        """已派发、尚未结束的请求任务数"""
        return len(self.engine._background_tasks)

    async def _standalone_done(self) -> bool:
        engine = self.engine
        if engine._start_requests_source is not None:
            return False
        if self.state == RUNNING:
            self.state = DRAINING
        if self._inflight() or engine._unslotted:
            return False
        scheduler = engine.scheduler
        return scheduler is None or await scheduler.async_idle()

    async def run_main_loop(self):
        engine = self.engine
        wake = self._request_available()
        batch_size = max(engine.task_manager._concurrency_limit, 10)
        distributed = (
            safe_get_config(self._settings, "RUN_MODE", "standalone") == "distributed"
        )
        idle_count = 0
        node = engine._cluster_node
        self.state = RUNNING
        while self._running():
            if node.control_enabled:
                if not await node.check_control_state():
                    break
                if node.paused:
                    await asyncio.sleep(0.5)
                    continue

            wake.clear()  # 先清再取：取请求期间发生的唤醒不会丢失
            limit = batch_size
            if distributed:
                # SCN-C-02：分布式出队即进入本 Worker 的 PEL，按"在途 + 本地等待 ≤ 窗口"限额出队；
                # 没有余量时不出队（含空闲阻塞出队），等槽释放 / 暂停 / 停止后再看
                limit = min(batch_size, self._distributed_room())
                if limit <= 0:
                    await self._wait_slot_change()
                    continue
            requests = []
            for _ in range(limit):
                request = await engine._get_next_request()
                if request is None:
                    break
                requests.append(request)
            if requests:
                idle_count = 0
                if distributed:
                    node.mark_active()  # 结束空闲期（STAB-02）
                await self.dispatch_requests(requests, 0)
                continue

            idle_count += 1
            if distributed and engine._start_requests_source is None:
                if await node.on_idle(idle_count):
                    break
                # on_idle 读到请求时以后台任务派发（EngineClusterHooks.dispatch）：让出一次事件循环，
                # 使该任务先计入 _crawl_pending，下一轮的出队余量才准确
                await asyncio.sleep(0)
                continue
            if not distributed and await self._standalone_done():
                self._logger.info("All requests finished, preparing to exit")
                break
            try:
                await asyncio.wait_for(wake.wait(), timeout=_SAFETY_WAKE_SECONDS)
            except asyncio.TimeoutError:
                pass
        self.state = STOPPED

    def _wake_main_loop(self, _task=None) -> None:
        self.engine._request_available.set()

    def _current_max_inflight(self) -> int:
        # 主循环把它作为参数传给 dispatch_requests；新运行时不使用在途上限
        return 0

    def _distributed_room(self) -> int:
        """分布式模式还能出队的请求数（SCN-C-02）。

        分布式出队的消息在本 Worker 处理完之前一直留在它的 PEL 中：囤积会让暂停 / 动态限速
        不生效、其他 Worker 拿不到活、kill -9 后大量消息等心跳超时才回收。因此按
        ``在途（占槽）+ 已出队未占槽（含等域名延迟 / 等令牌）+ 等待派发的空闲出队请求 ≤ 就绪窗口``
        限额；单机模式不受影响（仍只按 :meth:`_can_dispatch` 的就绪窗口）。
        """
        engine = self.engine
        held = (
            engine.limiter.in_use
            + engine._unslotted
            + int(getattr(engine, "_crawl_pending", 0) or 0)
        )
        return min(engine._ready_window - held, engine._max_waiting - engine._unslotted)

    async def _wait_slot_change(self) -> None:
        """等待槽释放 / Limiter 状态变化（兜底超时后返回，由主循环复查暂停与停止）"""
        self._slot_available.clear()
        if self._distributed_room() > 0:
            return
        try:
            await asyncio.wait_for(
                self._slot_available.wait(), timeout=_SAFETY_WAKE_SECONDS
            )
        except asyncio.TimeoutError:
            pass

    def _can_dispatch(self) -> bool:
        engine = self.engine
        limiter = engine.limiter
        unslotted = engine._unslotted
        ready = unslotted - limiter.delayed
        return ready < engine._ready_window and unslotted < engine._max_waiting

    async def dispatch_requests(self, requests, max_inflight):
        engine = self.engine
        for request in requests:
            while not self._can_dispatch():
                # 先清事件再复核，避免状态变化通知落在检查与等待之间
                self._slot_available.clear()
                if self._can_dispatch():
                    break
                await self._slot_available.wait()
            engine._unslotted += 1
            try:
                task = await engine.task_manager.create_task(
                    self.run_one(request), acquire=False
                )
            except BaseException:
                engine._unslotted -= 1
                raise
            engine._background_tasks.add(task)
            task.add_done_callback(engine._background_tasks.discard)
            task.add_done_callback(self._notify_slot_available)
            # 移出在途集合之后再唤醒主循环：run_one 的 finally 里唤醒时任务仍在集合中，
            # 主循环若此时判定退出条件会看到"仍有在途"而进入等待（QUE-10 去掉出队空等后暴露）
            task.add_done_callback(self._wake_main_loop)

    async def run_one(self, request):
        """单个请求：等 Limiter 占槽 → 下载 → 回调 → 释放槽"""
        engine = self.engine
        limiter = engine.limiter
        slot = None
        engine._request_entered_limiter(request)
        try:
            try:
                slot = await limiter.acquire(request)
            finally:
                engine._unslotted -= 1
            current_slot.set(slot)
            await engine.runner.run(request)
        except asyncio.CancelledError:
            if slot is None:
                # 尚未开始下载即被取消：与现有引擎一致地交回队列语义（Stream 不 ACK）
                await engine._cluster_node.ack(request, success=False)
            raise
        finally:
            # 重试退避期间槽可能被换过（见 RuntimeEngine.retry_backoff），释放当前持有的那个
            limiter.release(current_slot.get() or slot)
            # 请求结束：唤醒主循环（可能已满足退出条件，或有子请求待取）
            engine._request_available.set()


__all__ = ["RuntimeDispatcher"]
