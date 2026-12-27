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

分布式协调由 ``ClusterNode``（``self._cluster_node``，CLU-03）承担，与现有引擎共用。
"""

import asyncio
import time
import warnings
from collections import Counter
from typing import Optional

from crawlo.core.engine import Engine
from crawlo.core.runtime.dispatch import RuntimeDispatcher
from crawlo.core.runtime.limiter import DelayPolicy, Limiter
from crawlo.core.runtime.outputs import OutputHandler, iter_outputs
from crawlo.core.runtime.builder import RuntimeBuilder
from crawlo.core.runtime.dispatch import current_slot
from crawlo.core.runtime.lifecycle import LifecycleStack
from crawlo.core.runtime.runner import RequestRunner
from crawlo.core.runtime.seeds import SeedFeeder
from crawlo.core.runtime.sink import RuntimeRequestSink
from crawlo.core.engine_helpers import (
    refresh_queue_gauges,
    resolve_start_requests,
    wait_inflight_tasks,
)
from crawlo.errors import Failure
from crawlo.event import CrawlerEvent
from crawlo.http.exceptions import HttpError, IgnoreRequestError
from crawlo.utils.aio import common_call
from crawlo.utils.misc import safe_get_config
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
        self.runner = RequestRunner(self)
        self._warn_ignored_generation_settings(settings)

    # ------------------------------------------------------------------
    # 组件构造与生命周期（BOOT-13 / CORE-08）：唯一组合根 + LifecycleStack
    # ------------------------------------------------------------------

    async def start_spider(self, spider, resume=None):
        self.spider = spider
        if resume is None:
            resume = bool(
                safe_get_config(self.settings, "CHECKPOINT_ENABLED", False, bool)
            )
        self.lifecycle = LifecycleStack(self.logger)
        try:
            await RuntimeBuilder(self).open_components(self.lifecycle)

            self.engine_start()
            await self._cluster_node.start()
            # 分布式全局限速（DISTRIBUTED_RATE_LIMIT_ENABLED=True 时集群节点创建限流器）：
            # 接入 Limiter，占槽之前先取令牌（CLU-07，修 [08 B19]：此前限流器创建后从未被调用）
            rate_limiter = self._cluster_node.state.rate_limiter
            if rate_limiter is not None:
                from crawlo.cluster.rate_limiter import DistributedTokenSource

                self.limiter.set_token_source(DistributedTokenSource(rate_limiter))
            # 集群组件在下载器之后、调度器之前关闭（与现有引擎相同）
            self.lifecycle.push("cluster", self._cluster_node.stop, after="scheduler")
            await self._prepare_seeds(spider, resume)
            await self._open_spider()
        except BaseException:
            # start_requests 等早期失败还没进入 Engine.crawl() 的 finally，
            # 须在这里关闭 LifecycleStack，否则已打开的下载器 session 泄漏
            await self.close_spider(reason="error")
            raise

    async def _prepare_seeds(self, spider, resume) -> None:
        """断点恢复 / 分布式种子锁 / 解析 start_requests（与现有引擎相同的规则）"""
        if resume and await self._checkpoint.resume_from_checkpoint(
            spider, self.scheduler
        ):
            self._start_requests_source = None
            return
        # 分布式下抢种子锁（抢到后 ClusterNode 自行续期）；非分布式恒为 True
        if not await self._cluster_node.acquire_seed_role():
            self._start_requests_source = None
            return
        try:
            source, is_async = await resolve_start_requests(spider, self.logger)
        except Exception as e:
            self.logger.error(f"解析 start_requests 失败: {e}", exc_info=True)
            await self._cluster_node.cancel_seed_renewal()
            self._close_reason = "shutdown"
            raise
        # SCN-B-06：登记种子是否耗尽（检查点 seeds_pending）
        self._start_requests_source = self._checkpoint.track_seeds(source, is_async)
        self._start_requests_is_async = is_async

    async def _cleanup_crawl(self, generation_task):
        """crawl() 退出后的清理；关闭原因只来自 request_stop / 运行结果，
        不再读取 CrawlerProcess 的私有信号标志（信号处理器直接调用 request_stop('shutdown')）"""
        self.running = False
        await self._cluster_node.cancel_seed_renewal()
        if generation_task and not generation_task.done():
            generation_task.cancel()
            try:
                await generation_task
            except asyncio.CancelledError:
                pass
            except Exception as e:
                self.logger.debug("Background task completed with error: %s", e)
        try:
            await self.close_spider(reason=self._close_reason)
        except asyncio.CancelledError:
            self.logger.debug("close_spider cancelled")

    async def close_spider(self, reason="finished"):
        """固定关闭顺序：停派发 → 等在途 → 检查点 / spider_closed 钩子 →
        LIFO 关闭组件（中间件 → 管道 → 下载器 → 集群 → 调度器），每步独立超时与异常隔离"""
        if self._spider_closed:
            self.logger.debug("close_spider already called, skipping")
            return
        self._spider_closed = True
        if reason == "finished" and self._close_reason != "finished":
            reason = self._close_reason
        self._close_reason = reason
        self.running = False  # 停派发

        try:
            # shutdown / 被取消时先取消在途任务再等待（CRON-02），否则等其完成
            await wait_inflight_tasks(self, reason)
            # 结束统计的队列 gauge 在调度器关闭前刷新一次（STAB-12）
            await refresh_queue_gauges(self)
            if reason == "shutdown":
                await self._checkpoint.save_checkpoint(
                    self.scheduler,
                    self.spider,
                    getattr(self.crawler, "stats", None),
                    self.checkpoint_save_on_signal,
                )
            if reason == "finished":
                await self._checkpoint.clear_checkpoint(self.spider)
            if self.spider is not None and callable(
                getattr(self.spider, "spider_closed", None)
            ):
                try:
                    await common_call(self.spider.spider_closed)
                except Exception as e:
                    self.logger.warning(f"spider_closed hook failed: {e}")
        except (Exception, asyncio.CancelledError):
            self._spider_closed = False
            if self.crawler is not None and self.crawler.subscriber is not None:
                self.crawler.subscriber.emit_nowait(
                    CrawlerEvent.SPIDER_CLOSED, reason="error"
                )
            raise
        finally:
            lifecycle = getattr(self, "lifecycle", None)
            if lifecycle is not None and self._spider_closed:
                await lifecycle.aclose()
        if self.days is not None:  # 只在显式设置 LOG_RETENTION_DAYS 时清理（SET-09）
            try:
                from crawlo.logging import LogManager

                LogManager().cleanup_old_logs(days=self.days)
            except Exception as e:
                self.logger.error(f"Failed to clean up expired log files: {e}")

    # ------------------------------------------------------------------
    # 输出处理（CORE-06）：回调 / errback 输出当场处理，不经 Processor 队列
    # ------------------------------------------------------------------

    async def _fetch(self, request):
        """下载并调用回调，返回输出流 / Failure / None（由 RequestRunner 实现，CORE-08）"""
        return await self.runner.fetch(request)

    async def _crawl(self, request):
        """单个请求经 Limiter 派发（分布式空闲回收等路径直接调用；CORE-07）"""
        # 等待派发窗口期间计入集群在途（[01 B4]）
        self._crawl_pending += 1
        try:
            await self._dispatcher.dispatch_requests([request], 0)
        finally:
            self._crawl_pending -= 1

    async def retry_backoff(self, request, delay: float) -> None:
        """inline 重试的退避（MW-04）：先释放并发槽再等待，到点后按 ``_not_before`` 重新占槽，
        退避期间其他请求可以使用该槽（此前在槽内 sleep，[05 W10]）"""
        slot = current_slot.get()
        if slot is None:
            await asyncio.sleep(delay)
            return
        self.limiter.release(slot)
        current_slot.set(None)
        request.meta["_not_before"] = time.time() + delay
        current_slot.set(await self.limiter.acquire(request))

    async def _handle_request_failure(
        self, request, error: Exception, failure=None, *, phase: str = "download"
    ) -> None:
        """失败路由（MW-03，方案 3.3 表）：

        - ``IgnoreRequestError``（含 Offsite、``HttpError``）：errback，只记 DEBUG 日志，
          不计下载异常；``HttpError`` 计 ``response_filtered/<状态码>``；
        - 回调 / 输出处理抛出的异常（``phase='callback'``）：errback，计 ``spider_exceptions/<类型>``；
        - 下载异常：与现有引擎相同（ERROR 日志 + ``downloader/exception_*``）。
        """
        url = getattr(request, "url", "Unknown URL")
        stats = getattr(self.crawler, "stats", None)
        if isinstance(error, IgnoreRequestError):
            self.logger.debug("请求被忽略: %s - %s", url, error)
            if (
                isinstance(error, HttpError)
                and stats is not None
                and error.status is not None
            ):
                stats.inc_value(f"response_filtered/{error.status}")
        elif phase == "callback":
            self.logger.error(
                f"回调处理失败: {url} - {type(error).__name__}: {error}", exc_info=error
            )
            if stats is not None:
                stats.inc_value("spider_exceptions/count")
                stats.inc_value(f"spider_exceptions/{type(error).__name__}")
        else:
            self.logger.error(
                f"处理请求失败: {url} - {type(error).__name__}: {error}", exc_info=error
            )
            if stats is not None:
                stats.inc_value("downloader/exception_count")
                stats.inc_value(
                    f"downloader/exception_type_count/{type(error).__name__}"
                )
                stats.inc_value("downloader/failed_urls_count")

        errback = getattr(request, "errback", None)
        if errback and callable(errback):
            try:
                result = await common_call(
                    errback, failure or Failure(error, request=request)
                )
                if result is not None:
                    await self._handle_errback_output(result, request)
            except Exception as errback_error:
                self.logger.error(
                    f"errback 执行失败 [{url}]: {type(errback_error).__name__}: {errback_error}"
                )
        # 回调 / 输出处理的异常是爬虫自身的确定性错误，重投只会重复下载并再次调用 errback：
        # 直接确认（Stream 下 ACK，不再 NACK 重投到 STREAM_DELIVERY_COUNT_LIMIT 后进死信）
        result = None
        if phase == "callback" and not isinstance(error, IgnoreRequestError):
            from crawlo.queue.task_tracker import TaskResult

            result = TaskResult.ACK
        await self._cluster_node.ack(request, success=False, error=error, result=result)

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

    def _seed_batch_supported(self) -> bool:
        """调度器能否按批入队种子（PERF-02，见 ``Scheduler._supports_seed_batch``）"""
        supports = getattr(self.scheduler, "_supports_seed_batch", None)
        return callable(supports) and supports() is True

    async def _schedule_seed_batch(self, requests) -> int:
        """一批种子入队（等价于逐个 ``request_sink.enqueue(request, origin='seed')``），返回入队数"""
        scheduler = self.scheduler
        if scheduler is None:
            self.logger.warning("Scheduler 未初始化，无法入队请求")
            return 0
        results = await scheduler._enqueue_seed_batch(requests)
        enqueued = 0
        for request, ok in zip(requests, results):
            if not ok:
                continue
            enqueued += 1
            if self.crawler is not None and self.crawler.spider is not None:
                self.crawler.subscriber.emit_nowait(
                    CrawlerEvent.REQUEST_SCHEDULED,
                    request,
                    self.crawler.spider,
                    _spawn=self._create_background_task,
                )
        if enqueued:
            self._request_available.set()
        return enqueued

    @staticmethod
    def _warn_ignored_generation_settings(settings) -> None:
        """现有引擎的生成设置在新运行时下不生效（1.8 弃用，CORE-05）"""
        # 这些键已弃用、不再生成到 default_settings（SET-09），与 schema 默认值比较
        from crawlo.settings.schema import default_of

        ignored = [
            key
            for key in _IGNORED_GENERATION_SETTINGS
            if key in settings and settings.get(key) != default_of(key)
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
        # SCN-B-06：dequeue 登记已出队请求，关闭时未完成的（在途 / 预取 / 出队中途被取消）写回检查点
        if saturated:
            request = await self._checkpoint.dequeue(
                self.scheduler.next_request(saturated=saturated)
            )
            if request is None:
                self._saturated_skips += 1
        else:
            request = await self._checkpoint.dequeue(self.scheduler.next_request())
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
