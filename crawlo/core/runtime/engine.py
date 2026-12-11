#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
RuntimeEngine — 新运行时的引擎（CORE-13 骨架，CORE-04 接入 Limiter）
====================================================================

``LEGACY_ENGINE = False`` 时由 :func:`crawlo.core.runtime.build_engine` 构造。
对外保持 ``Engine`` 的全部公开方法与属性（继承而来），因此用户代码、扩展与
``isinstance(engine, Engine)`` 判断都不需要修改。

已接入：

- **Limiter**（CORE-04）：全局 ``CONCURRENCY`` + ``CONCURRENCY_PER_DOMAIN`` + 槽外域名延迟
  （``DOWNLOAD_DELAY`` / ``DOWNLOAD_DELAY_OVERRIDES`` / ``RANDOMNESS``）是唯一限流点；
  每请求一个任务；TaskManager 只做在途登记（不再有自适应并发）；
  ``DownloadDelayMiddleware`` 检测到 Limiter 后直接放行。

尚未接入的部分（种子供给、输出处理、退出状态机、ClusterNode）沿用现有引擎的实现。
"""

import asyncio
import warnings
from inspect import isasyncgen, isawaitable
from collections import Counter
from typing import Optional

from crawlo.core.engine import Engine
from crawlo.core.runtime.dispatch import RuntimeDispatcher
from crawlo.core.runtime.limiter import DelayPolicy, Limiter
from crawlo.core.runtime.outputs import OutputHandler, iter_outputs
from crawlo.core.runtime.seeds import SeedFeeder
from crawlo.core.runtime.sink import RuntimeRequestSink
from crawlo.errors import Failure
from crawlo.event import CrawlerEvent
from crawlo.middleware.middleware_manager import pop_rescheduled_flag
from crawlo.utils.request.slot import request_slot


_IGNORED_GENERATION_SETTINGS = (
    "BACKPRESSURE_STRATEGY",
    "ENABLE_CONTROLLED_REQUEST_GENERATION",
    "REQUEST_GENERATION_BATCH_SIZE",
    "REQUEST_GENERATION_INTERVAL",
)


class RuntimeEngine(Engine):
    """新运行时（a2 进行中）"""

    #: 是否为新运行时（下层组件据此判断，见 :attr:`limiter`）
    is_runtime_engine = True

    def __init__(
        self,
        crawler,
        dispatcher=None,
        distributed=None,
        dispatcher_cls=None,
        distributed_cls=None,
    ):
        settings = crawler.settings
        # 用户经 ENGINE_DISPATCHER_CLASS 指定了派发器时尊重之，否则用新运行时的派发器
        if (
            dispatcher is None
            and dispatcher_cls is None
            and not settings.get("ENGINE_DISPATCHER_CLASS")
        ):
            dispatcher_cls = RuntimeDispatcher
        concurrency = max(1, settings.get_int("CONCURRENCY", 8))
        per_domain = settings.get_int("CONCURRENCY_PER_DOMAIN", 0) or concurrency
        self._unslotted = 0  # 已派发、尚未拿到 Limiter 槽的请求数
        # 已出队、尚未进入 Limiter.acquire 的请求数（按域名），计入饱和判断（CORE-11）
        self._pending_by_domain: Counter = Counter()
        self._saturated_skips = 0
        self._ready_window = 2 * concurrency
        self._max_waiting = max(
            self._ready_window, settings.get_int("LIMITER_MAX_WAITING", 1000)
        )
        self.delay_policy = DelayPolicy.from_settings(settings)
        # 唯一限流点。下层组件按"是否注入了 Limiter"切换行为：注入后 DownloadDelayMiddleware
        # 占槽睡眠等让位给 Limiter；未注入（现有引擎）时保持 1.7 行为
        self.limiter: Limiter = Limiter(
            concurrency,
            per_domain=per_domain,
            delay_fn=self.delay_policy,
            on_change=self._on_limiter_change,
        )
        super().__init__(
            crawler,
            dispatcher=dispatcher,
            distributed=distributed,
            dispatcher_cls=dispatcher_cls,
            distributed_cls=distributed_cls,
        )
        self.seed_feeder: Optional[SeedFeeder] = None
        #: 框架内部入队的唯一入口（CORE-12）：按 origin 决定去重、容量与是否阻塞
        self.request_sink = RuntimeRequestSink(self)
        self.output_handler = OutputHandler(self)
        self._warn_ignored_generation_settings(settings)

    # ------------------------------------------------------------------
    # 输出处理（CORE-06）：回调 / errback 输出当场处理，不经 Processor 队列
    # ------------------------------------------------------------------

    async def _fetch(self, request):
        if self.spider is None:
            self.logger.warning(
                f"_fetch called but engine.spider is None ({request.url if request else 'n/a'}), "
                "skip callback processing, return None"
            )
            return None
        if self.downloader is None:
            self.logger.error("Downloader is not initialized, cannot fetch request")
            return Failure(RuntimeError("Downloader not available"), request=request)
        response = await self.downloader.fetch(request)
        if response is None:
            if pop_rescheduled_flag(request):
                # 中间件已产出新请求并重新入队（如 Cloudflare 绕过、重定向）：原请求视为正常完成
                self.logger.debug(
                    "Request rescheduled by middleware, no response for %s", request.url
                )
                return None
            self.logger.warning(
                f"Downloader returned None for {request.url}, routing to errback"
            )
            return Failure(
                RuntimeError(f"Downloader returned empty response for {request.url}"),
                request=request,
            )
        callback = request.callback or self.spider.parse
        result = callback(response, **(request.cb_kwargs or {}))
        if isawaitable(result) and not isasyncgen(result):
            # 协程回调在这里求值：其异常与现有引擎一样直接走请求失败处理（不发 SPIDER_ERROR）
            result = await result
        if result is None:
            return None
        return iter_outputs(
            result,
            source=f"Callback {getattr(callback, '__name__', callback)}",
            logger=self.logger,
        )

    async def _crawl(self, request):
        """单个请求经 Limiter 派发（分布式空闲回收等路径直接调用；CORE-07）"""
        await self._dispatcher.dispatch_requests([request], 0)

    async def _handle_spider_output(self, outputs, parent_request=None):
        await self.output_handler.handle(outputs, parent_request)

    async def _handle_errback_output(self, result, parent_request=None):
        await self.output_handler.handle(
            iter_outputs(result, source="errback", logger=self.logger), parent_request
        )

    # ------------------------------------------------------------------
    # 种子供给与入队（CORE-05）
    # ------------------------------------------------------------------

    def _setup_generation(self):
        """种子由 SeedFeeder 供给（单一水位），取代传统 / 受控两种生成模式"""
        self.seed_feeder = SeedFeeder(
            self, self.settings.get_float("SEED_QUEUE_WATERMARK", 0.5)
        )
        return asyncio.create_task(self.seed_feeder.run())

    async def enqueue_request(self, request):
        """公开入队接口 = ``origin='seed'``（遵守队列上限与 ENQUEUE_FULL_POLICY，CORE-12）。

        框架内部的子请求、重新调度、重试经 :attr:`request_sink` 按各自的 origin 入队。
        """
        return await self.request_sink.enqueue(request, origin="seed")

    async def _schedule_request(self, request, block: bool = True) -> bool:
        scheduler = self.scheduler
        if scheduler is None:
            self.logger.warning("Scheduler 未初始化，无法入队请求")
            return False
        if not await scheduler.enqueue_request(request, block=block):
            return False
        self._request_available.set()
        if self.crawler is not None and self.crawler.spider is not None:
            self.crawler.subscriber.emit_nowait(
                CrawlerEvent.REQUEST_SCHEDULED,
                request,
                self.crawler.spider,
                _spawn=self._create_background_task,
            )
        return True

    @staticmethod
    def _warn_ignored_generation_settings(settings) -> None:
        """现有引擎的生成设置在新运行时下不生效（1.8 弃用，CORE-05）"""
        from crawlo.settings import default_settings

        ignored = [
            key
            for key in _IGNORED_GENERATION_SETTINGS
            if key in settings
            and settings.get(key) != getattr(default_settings, key, None)
        ]
        if ignored:
            warnings.warn(
                f"{', '.join(ignored)} 在新运行时（LEGACY_ENGINE=False）下不生效：种子生成只按 "
                "SEED_QUEUE_WATERMARK 控制。这些设置已弃用，计划 2.0 删除",
                DeprecationWarning,
                stacklevel=3,
            )

    def _on_limiter_change(self) -> None:
        dispatcher = getattr(self, "_dispatcher", None)
        notify = getattr(dispatcher, "_notify_slot_available", None)
        if notify is not None:
            notify()
        # 饱和域名的等待请求减少后，主循环需要重新出队（否则会按空闲节奏等待）
        if self._saturated_skips:
            self._saturated_skips = 0
            self._request_available.set()

    async def _get_next_request(self):
        """按域名感知地出队：跳过等待数已满的域名（CORE-11 / QUE-16）"""
        if self.scheduler is None:
            return None
        saturated = self.limiter.saturated_domains(self._pending_by_domain)
        if saturated:
            request = await self.scheduler.next_request(saturated=saturated)
            if request is None:
                self._saturated_skips += 1
        else:
            request = await self.scheduler.next_request()
        if request is not None:
            self._pending_by_domain[request_slot(request)] += 1
        return request

    def _request_entered_limiter(self, request) -> None:
        domain = request_slot(request)
        remaining = self._pending_by_domain[domain] - 1
        if remaining > 0:
            self._pending_by_domain[domain] = remaining
        else:
            self._pending_by_domain.pop(domain, None)


__all__ = ["RuntimeEngine"]
