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
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING

from crawlo.cluster.coordinator import _ack_message
from crawlo.core.engine_dispatch import RequestDispatcher
from crawlo.errors import ErrorClassifier, Failure

if TYPE_CHECKING:  # pragma: no cover
    from crawlo.core.runtime.engine import RuntimeEngine


class RuntimeDispatcher(RequestDispatcher):
    """新运行时的派发器：主循环与退出判断沿用现有实现，派发与单请求执行替换"""

    engine: "RuntimeEngine"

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
        self._request_available().clear()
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
