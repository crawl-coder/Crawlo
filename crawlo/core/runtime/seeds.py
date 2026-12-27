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
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from crawlo.core.runtime.engine import RuntimeEngine

_FULL_POLL_SECONDS = 0.05


class SeedFeeder:
    def __init__(self, engine: "RuntimeEngine", watermark: float):
        self.engine = engine
        self.watermark = min(max(float(watermark), 0.0), 1.0)
        self.fed = 0
        self.paused = 0  # 因达到水位而暂停的次数

    def high_water(self) -> int:
        queue_manager = getattr(self.engine.scheduler, "queue_manager", None)
        max_size = getattr(queue_manager, "max_size", 0) or 0
        return max(1, int(max_size * self.watermark)) if max_size else 0

    async def _wait_below_water(self) -> None:
        engine = self.engine
        high = self.high_water()
        if not high or engine.scheduler is None:
            return
        if await engine.scheduler.async_size() < high:
            return
        self.paused += 1
        engine._generation_stats.increment_backpressure()
        while engine.running and await engine.scheduler.async_size() >= high:
            await asyncio.sleep(_FULL_POLL_SECONDS)

    async def run(self) -> None:
        engine = self.engine
        logger = engine.logger
        completed = False
        try:
            while engine.running and engine._start_requests_source is not None:
                try:
                    await self._wait_below_water()
                    if engine._start_requests_is_async:
                        request = await engine._start_requests_source.__anext__()
                    else:
                        request = next(engine._start_requests_source)
                    await engine.request_sink.enqueue(request, origin="seed")
                    self.fed += 1
                except (StopIteration, StopAsyncIteration):
                    logger.debug("所有起始请求处理完成，共 %s 个", self.fed)
                    completed = True
                    break
                except Exception as exc:
                    # 与现有引擎一致：start_requests 抛错后停止生成，关闭原因记为 error，
                    # 已入队的请求照常处理，不清除检查点（[01 B12]）
                    logger.error(
                        f"start_requests 抛出异常，停止生成种子: {exc}", exc_info=True
                    )
                    engine._mark_seed_error()
                    completed = True
                    break
                if self.fed % 64 == 0:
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
