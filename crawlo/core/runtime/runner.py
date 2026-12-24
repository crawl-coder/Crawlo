#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
RequestRunner — 新运行时的单请求执行（CORE-08，方案 3.2）
========================================================

取代现有引擎的 ``Engine._crawl`` / ``_fetch``：在 Limiter 占槽之后执行一个请求——
经唯一的 MiddlewareManager 下载、调用回调、把输出交给 OutputHandler、完成后 ACK；
失败时统一走 ``_handle_request_failure``（统计、errback、NACK），关键错误停止爬取。
"""

from __future__ import annotations

import asyncio
import time
from contextvars import ContextVar
from inspect import isasyncgen, isawaitable
from typing import TYPE_CHECKING

from crawlo.core.runtime.outputs import iter_outputs
from crawlo.errors import ErrorClassifier, Failure
from crawlo.middleware.middleware_manager import pop_rescheduled_flag

if TYPE_CHECKING:  # pragma: no cover
    from crawlo.core.runtime.engine import RuntimeEngine


class RequestRunner:
    __slots__ = ("engine", "_phase")

    def __init__(self, engine: "RuntimeEngine"):
        self.engine = engine
        # 当前请求所处阶段（每个请求在自己的任务里执行，用 contextvars 区分并发请求）
        self._phase: ContextVar[str] = ContextVar(
            "crawlo_request_phase", default="download"
        )

    async def fetch(self, request):
        """下载 + 调用回调：返回输出流（交给 OutputHandler）、Failure 或 None"""
        engine = self.engine
        if engine.spider is None:
            engine.logger.warning(
                f"_fetch called but engine.spider is None ({request.url if request else 'n/a'}), "
                "skip callback processing, return None"
            )
            return None
        if engine.downloader is None:
            engine.logger.error("Downloader is not initialized, cannot fetch request")
            return Failure(RuntimeError("Downloader not available"), request=request)
        response = await engine.downloader.fetch(request)
        if response is None:
            if pop_rescheduled_flag(request):
                # 中间件已产出新请求并重新入队（如 Cloudflare 绕过、重定向）：原请求视为正常完成
                engine.logger.debug(
                    "Request rescheduled by middleware, no response for %s", request.url
                )
                return None
            engine.logger.warning(
                f"Downloader returned None for {request.url}, routing to errback"
            )
            return Failure(
                RuntimeError(f"Downloader returned empty response for {request.url}"),
                request=request,
            )
        # 拿到响应之后的异常（回调、输出处理）计为爬虫异常而非下载异常（MW-03）
        self._phase.set("callback")
        callback = request.callback or engine.spider.parse
        result = callback(response, **(request.cb_kwargs or {}))
        if isawaitable(result) and not isasyncgen(result):
            # 协程回调在这里求值：其异常与现有引擎一样直接走请求失败处理（不发 SPIDER_ERROR）
            result = await result
        if result is None:
            return None
        return iter_outputs(
            result,
            source=f"Callback {getattr(callback, '__name__', callback)}",
            logger=engine.logger,
        )

    async def run(self, request):
        """执行一个请求：下载 → 回调输出处理 → ACK；失败走 errback / 统计，关键错误停止爬取"""
        engine = self.engine
        start_time = time.time()
        handled_error = None
        finished = True  # SCN-B-06：被取消时为 False，请求留待写回检查点
        self._phase.set("download")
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

            await engine._cluster_node.ack(request, success=True)

        except asyncio.CancelledError:
            finished = False
            await engine._cluster_node.ack(request, success=False)
            raise
        except Exception as e:
            if e is not handled_error:
                await engine._handle_request_failure(
                    request, e, phase=self._phase.get()
                )
            if ErrorClassifier.is_critical(e):
                engine.logger.critical(
                    f"遇到关键错误，停止爬虫: {type(e).__name__}: {e}"
                )
                engine.request_stop('error')
            return None
        finally:
            if finished:
                engine._checkpoint.request_finished(request)


__all__ = ["RequestRunner"]
