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
取代现有引擎的"5 个组件空闲 + 二次确认 + 0.1s/0.5s 轮询"。分布式模式的空闲 / 退出仍沿用
现有的协调逻辑（b1 由 ClusterNode 接管）。
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

from crawlo.cluster.coordinator import _ack_message
from crawlo.core.engine_dispatch import RequestDispatcher
from crawlo.errors import ErrorClassifier, Failure
from crawlo.utils.misc import safe_get_config

if TYPE_CHECKING:  # pragma: no cover
    from crawlo.core.runtime.engine import RuntimeEngine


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
        self.state = RUNNING
        while self._running():
            if self._cluster_state.messenger and self._cluster_state.dynamic_config:
                if not await engine._check_control_state():
                    break
                if self._cluster_state.paused:
                    await asyncio.sleep(0.5)
                    continue

            wake.clear()  # 先清再取：取请求期间发生的唤醒不会丢失
            requests = []
            for _ in range(batch_size):
                request = await engine._get_next_request()
                if request is None:
                    break
                requests.append(request)
            if requests:
                idle_count = 0
                await self.dispatch_requests(requests, 0)
                continue

            idle_count += 1
            if distributed and engine._start_requests_source is None:
                if await engine._handle_distributed_idle(idle_count):
                    break
                continue
            if not distributed and await self._standalone_done():
                self._logger.info("All requests finished, preparing to exit")
                break
            try:
                await asyncio.wait_for(wake.wait(), timeout=_SAFETY_WAKE_SECONDS)
            except asyncio.TimeoutError:
                pass
        self.state = STOPPED

    def _current_max_inflight(self) -> int:
        # 主循环把它作为参数传给 dispatch_requests；新运行时不使用在途上限
        return 0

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
            await self._execute(request)
        except asyncio.CancelledError:
            if slot is None:
                # 尚未开始下载即被取消：与现有引擎一致地交回队列语义（Stream 不 ACK）
                await _ack_message(request, engine, success=False)
            raise
        finally:
            limiter.release(slot)
            # 请求结束：唤醒主循环（可能已满足退出条件，或有子请求待取）
            engine._request_available.set()

    async def _execute(self, request):
        """与现有引擎 ``Engine._crawl`` 内 crawl_task 相同的处理（失败处理、关键错误停止、ACK）"""
        engine = self.engine
        start_time = time.time()
        handled_error = None
        try:
            outputs = await engine._fetch(request)
            if isinstance(outputs, Failure):
                handled_error = outputs.value
                await engine._handle_request_failure(request, handled_error, outputs)
                if ErrorClassifier.is_critical(handled_error):
                    engine.logger.critical(
                        f"遇到关键错误，停止爬虫: {type(handled_error).__name__}: {handled_error}"
                    )
                    engine.request_stop('error')
                return None

            response_time = time.time() - start_time
            engine.logger.debug("%s (%.2fs)", request.url, response_time)
            if outputs:
                await engine._handle_spider_output(outputs, request)

            await _ack_message(request, engine, success=True)

        except asyncio.CancelledError:
            await _ack_message(request, engine, success=False)
            raise
        except Exception as e:
            if e is not handled_error:
                await engine._handle_request_failure(request, e)
            if ErrorClassifier.is_critical(e):
                engine.logger.critical(
                    f"遇到关键错误，停止爬虫: {type(e).__name__}: {e}"
                )
                engine.request_stop('error')
            return None


__all__ = ["RuntimeDispatcher"]
