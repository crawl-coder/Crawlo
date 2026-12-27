#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
SeedFeeder — 新运行时的种子供给（CORE-05，方案 3.2）
==================================================

生成侧背压只留一处：队列长度低于 ``队列上限 × SEED_QUEUE_WATERMARK`` 时才从
``start_requests`` 拉取下一个种子，种子入队遵守 ``ENQUEUE_FULL_POLICY``。

取代现有引擎的三份实现：``_traditional_request_generation`` 自带的高低水位、
受控生成模式（``ENABLE_CONTROLLED_REQUEST_GENERATION``）、``EngineBackpressureAdapter``。
回调产出的子请求不经这里，直接非阻塞入队。

``DEPTH_PRIORITY``（默认 1）让子请求先于更多种子出队，因此水位可以比现有引擎的
"约 3×CONCURRENCY"大得多：队列里同时有更多不同域名的种子，按域名出队（QUE-16）才能发挥作用。

分布式性能（1.8.2）：队列长度按批检查（PERF-01，缓存并本地累加）；Redis 去重 + Redis 队列时
种子按批（≤ 64，且不超过到水位的余量）一次 pipeline 去重与入队（PERF-02）；每批让出一次事件循环，
持种子锁的 worker 生成与出队交替进行（PERF-03）。启用检查点或其他组合时逐个入队。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, List, Optional

if TYPE_CHECKING:  # pragma: no cover
    from crawlo.core.runtime.engine import RuntimeEngine

_FULL_POLL_SECONDS = 0.05
# 每批种子数（PERF-02 / PERF-03）：调度器支持按批入队（Redis 去重 + Redis 队列）时一批一次 pipeline；
# 每产出这么多种子让出一次事件循环
_SEED_BATCH = 64
# 背压按批检查（PERF-01）：缓存队列长度、按已入队数本地累加，累加这么多个种子后重新查询一次；
# 估计值加上下一批会达到水位时也重新查询
_SIZE_REFRESH_EVERY = 256


class SeedFeeder:
    def __init__(self, engine: "RuntimeEngine", watermark: float):
        self.engine = engine
        self.watermark = min(max(float(watermark), 0.0), 1.0)
        self.fed = 0
        self.paused = 0  # 因达到水位而暂停的次数
        self.size_queries = 0  # 查询队列长度（async_size）的次数
        # 最近一次查询的队列长度 + 之后本 worker 入队的种子数（上界：期间的出队不扣减）
        self._size_estimate: Optional[int] = None
        self._since_refresh = 0

    def high_water(self) -> int:
        queue_manager = getattr(self.engine.scheduler, "queue_manager", None)
        max_size = getattr(queue_manager, "max_size", 0) or 0
        return max(1, int(max_size * self.watermark)) if max_size else 0

    def _batch_limit(self) -> int:
        supported = getattr(self.engine, "_seed_batch_supported", None)
        return _SEED_BATCH if callable(supported) and supported() is True else 1

    async def _query_size(self) -> int:
        self.size_queries += 1
        scheduler = self.engine.scheduler
        size = await scheduler.async_size() if scheduler is not None else 0
        self._size_estimate = size
        self._since_refresh = 0
        return size

    async def _room(self, want: int) -> int:
        """本次最多可产出的种子数（≤ ``want``）：队列长度低于水位时为到水位的余量；
        达到水位时等待（每 ``_FULL_POLL_SECONDS`` 查询一次），引擎停止时返回 0。

        队列长度不再每个种子查询一次（PERF-01）：估计值为上次查询结果加上之后入队的种子数，
        每 ``_SIZE_REFRESH_EVERY`` 个种子、或估计值加上本批会达到水位时才重新查询。
        水位语义不变：只在队列长度低于水位时产出，入队后不超过水位。
        """
        engine = self.engine
        high = self.high_water()
        if not high or engine.scheduler is None:
            return want
        size = self._size_estimate
        if (
            size is None
            or self._since_refresh >= _SIZE_REFRESH_EVERY
            or size + want > high
        ):
            size = await self._query_size()
        if size >= high:
            self.paused += 1
            engine._generation_stats.increment_backpressure()
            while size >= high:
                if not engine.running:
                    return 0
                await asyncio.sleep(_FULL_POLL_SECONDS)
                size = await self._query_size()
        return min(want, high - size)

    async def _enqueue(self, batch: List) -> None:
        engine = self.engine
        if len(batch) > 1:
            # 一批一次 pipeline 去重与写入（PERF-02，见 Scheduler._enqueue_seed_batch）
            await engine._schedule_seed_batch(batch)
        else:
            await engine.request_sink.enqueue(batch[0], origin="seed")

    async def _pull(self, limit: int) -> tuple:
        """从 start_requests 取最多 ``limit`` 个种子：返回 ``(种子列表, 是否耗尽, 异常)``"""
        engine = self.engine
        batch: List = []
        try:
            while len(batch) < limit:
                if engine._start_requests_is_async:
                    batch.append(await engine._start_requests_source.__anext__())
                else:
                    batch.append(next(engine._start_requests_source))
        except (StopIteration, StopAsyncIteration):
            return batch, True, None
        except Exception as exc:
            return batch, False, exc
        return batch, False, None

    async def run(self) -> None:
        engine = self.engine
        logger = engine.logger
        completed = False
        batch_limit = self._batch_limit()
        since_yield = 0
        try:
            while engine.running and engine._start_requests_source is not None:
                error: Optional[BaseException] = None
                exhausted = False
                try:
                    room = await self._room(batch_limit)
                    if room <= 0:
                        continue
                    batch, exhausted, error = await self._pull(room)
                    if batch:
                        # 已取出的种子先入队，再处理生成器的结束 / 异常
                        await self._enqueue(batch)
                        self.fed += len(batch)
                        since_yield += len(batch)
                        self._since_refresh += len(batch)
                        if self._size_estimate is not None:
                            self._size_estimate += len(batch)
                except Exception as exc:
                    error = exc
                if error is not None:
                    # 与现有引擎一致：start_requests 抛错后停止生成，关闭原因记为 error，
                    # 已入队的请求照常处理，不清除检查点（[01 B12]）
                    logger.error(
                        f"start_requests 抛出异常，停止生成种子: {error}",
                        exc_info=error,
                    )
                    engine._mark_seed_error()
                    completed = True
                    break
                if exhausted:
                    logger.debug("所有起始请求处理完成，共 %s 个", self.fed)
                    completed = True
                    break
                if since_yield >= _SEED_BATCH:
                    # 让出事件循环，生成与出队交替进行（PERF-03）
                    since_yield = 0
                    await asyncio.sleep(0)
        finally:
            source = engine._start_requests_source
            if engine._start_requests_is_async and source is not None:
                try:
                    await source.aclose()
                except Exception as e:
                    logger.debug("Suppressed exception: %s", e)
            engine._start_requests_source = None
            engine._request_available.set()
        # start_requests 已跑完（耗尽或抛错）：分布式下写入集群种子完成标记（STAB-15）；
        # 被停止中断的生成不写，剩余种子由其他 worker 接手
        node = getattr(engine, "_cluster_node", None)
        if completed and engine.running and node is not None:
            await node.mark_seeds_done()


__all__ = ["SeedFeeder"]
