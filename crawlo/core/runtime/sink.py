#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
新运行时的 RequestSink 实现（CORE-12，方案 3.14.4）
==================================================
按 ``origin`` 集中决定入队策略，策略表见 :mod:`crawlo.utils.request.sink`。
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from crawlo.utils.request.sink import ORIGINS, Origin

if TYPE_CHECKING:  # pragma: no cover
    from crawlo.core.runtime.engine import RuntimeEngine


class RuntimeRequestSink:
    __slots__ = ("engine",)

    def __init__(self, engine: "RuntimeEngine"):
        self.engine = engine

    async def enqueue(
        self, request: Any, *, origin: Origin = "seed", delay: float = 0.0
    ) -> bool:
        if origin not in ORIGINS:
            raise ValueError(f"未知的 origin: {origin!r}（可选 {ORIGINS}）")
        if origin in ("reschedule", "retry"):
            # 重新调度 / 重试的请求通常与原请求指纹相同，必须跳过去重（MW-B2）
            request.dont_filter = True
        if delay and delay > 0:
            # 墙钟时间：请求可能经 Redis 队列交给其他 worker，单调时钟跨进程无意义
            request.meta["_not_before"] = time.time() + delay
        return await self.engine._schedule_request(request, block=origin == "seed")


__all__ = ["RuntimeRequestSink"]
