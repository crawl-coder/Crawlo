#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
RequestSink 端口（CORE-12，方案 3.14.4）
=======================================

框架内部组件把请求送回调度器时只通过本端口，按 ``origin`` 由 core 集中决定入队策略：

========== ======= ============================== =====================================
origin     去重     容量 / ``ENQUEUE_FULL_POLICY``  其他
========== ======= ============================== =====================================
seed       是       遵守（种子水位 + 满时策略）       ``engine.enqueue_request()`` 即此类
child      是       不阻塞                          回调产出的子请求（depth 由调用方注入）
reschedule 否       不阻塞                          中间件返回的 Request（强制 dont_filter）
retry      否       不阻塞                          requeue 模式重试；``delay`` 写入 ``_not_before``
========== ======= ============================== =====================================

端口定义在低层（utils），中间件、Processor 等都能使用；实现由 core 提供：
新运行时为 ``crawlo.core.runtime.sink.RuntimeRequestSink``；现有引擎没有 ``request_sink``，
:func:`request_sink_of` 返回 :class:`EngineRequestSink`，原样转调 ``engine.enqueue_request``（行为不变）。
"""

from typing import Any, Literal, Protocol, runtime_checkable

Origin = Literal["seed", "child", "reschedule", "retry"]
ORIGINS = ("seed", "child", "reschedule", "retry")


@runtime_checkable
class RequestSink(Protocol):
    async def enqueue(
        self, request: Any, *, origin: Origin = "seed", delay: float = 0.0
    ) -> bool:
        """按 origin 的策略入队；返回是否入队（被去重或满时丢弃时为 False）"""


class EngineRequestSink:
    """现有引擎的适配器：所有 origin 都转调 ``engine.enqueue_request``，保持 1.7 行为"""

    __slots__ = ("engine",)

    def __init__(self, engine: Any):
        self.engine = engine

    async def enqueue(
        self, request: Any, *, origin: Origin = "seed", delay: float = 0.0
    ) -> bool:
        if origin not in ORIGINS:
            raise ValueError(f"未知的 origin: {origin!r}（可选 {ORIGINS}）")
        result = await self.engine.enqueue_request(request)
        return True if result is None else bool(result)


def request_sink_of(crawler_or_engine: Any) -> RequestSink:
    """取 crawler（或 engine）对应的 RequestSink：引擎提供 ``request_sink`` 时用它，否则用适配器"""
    engine = getattr(crawler_or_engine, "engine", crawler_or_engine)
    # 只认实例上显式设置的 request_sink（新运行时在构造时设置）；不用 getattr，
    # 避免 Mock 等对象凭空"拥有"该属性
    sink = getattr(engine, "__dict__", {}).get("request_sink")
    if sink is not None:
        return sink
    return EngineRequestSink(engine)


__all__ = ["ORIGINS", "EngineRequestSink", "Origin", "RequestSink", "request_sink_of"]
