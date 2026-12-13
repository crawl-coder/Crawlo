#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
OutputHandler — 新运行时的输出处理（CORE-06，方案 3.6）
=====================================================

回调 / errback 的输出在请求任务内**当场处理**：

- Request → 注入 depth（父请求 depth + 1，已设置则不改）→ ``RequestSink.enqueue(origin='child')``；
- Item（含裸 dict，自动包装为 Item）→ ``pipelines.process_item``（``ItemDiscard`` 为正常丢弃）；
- 其他类型 → ``OutputError``；回调迭代中抛出的异常 → 发 ``SPIDER_ERROR`` 事件后向上抛出。

不再经过 Processor 的共享队列与每条输出 4 次 ``AsyncRLock``。现有引擎有两份输出归一化
（``engine_helpers.process_callback_output`` 与 ``_handle_errback_output``，各自再经
``utils.func_tools.transform``），这里合为一个 :func:`iter_outputs`，回调与 errback 共用；
接受的返回形态与现有实现一致：生成器 / 异步生成器 / 协程 / 单个 Request 或 Item / dict /
list 或 tuple（其中非 Request、非 Item 的元素忽略）/ None。
"""

from __future__ import annotations

from inspect import isasyncgen, isawaitable, isgenerator
from typing import TYPE_CHECKING, Any, AsyncIterator, Optional

from crawlo.core.engine_helpers import _as_item
from crawlo.errors import OutputError
from crawlo.event import CrawlerEvent
from crawlo.http.request import Request
from crawlo.items import Item
from crawlo.items.exceptions import ItemDiscard
from crawlo.utils.request.request import _DEPTH_PRIORITY_APPLIED
from crawlo.utils.request.sink import request_sink_of

if TYPE_CHECKING:  # pragma: no cover
    from crawlo.core.runtime.engine import RuntimeEngine


async def iter_outputs(
    result: Any, *, source: str = "callback", logger=None
) -> AsyncIterator[Any]:
    """把回调 / errback 的返回值归一化为逐个产出的 Request / Item（dict 包装为 Item）"""
    if result is None:
        return
    if isawaitable(result) and not isasyncgen(result):
        result = await result
        if result is None:
            return
    if isasyncgen(result):
        async for output in result:
            yield _as_item(output)
        return
    if isgenerator(result):
        for output in result:
            yield _as_item(output)
        return
    result = _as_item(result)
    if isinstance(result, (Request, Item)):
        yield result
        return
    if isinstance(result, (list, tuple)):
        for output in result:
            output = _as_item(output)
            if isinstance(output, (Request, Item)):
                yield output
        return
    if logger is not None:
        logger.warning(
            f"{source} returned unexpected type {type(result).__name__}. Expected generator, "
            "async generator, Request, Item, or list/tuple of them."
        )


class OutputHandler:
    """当场处理一个请求的全部输出（无共享队列、无锁）"""

    __slots__ = ("engine", "requests", "items", "discarded", "errors")

    def __init__(self, engine: "RuntimeEngine"):
        self.engine = engine
        self.requests = 0
        self.items = 0
        self.discarded = 0
        self.errors = 0

    async def handle(
        self, outputs: AsyncIterator[Any], parent_request: Optional[Request] = None
    ) -> None:
        engine = self.engine
        parent_depth = 0
        if parent_request is not None:
            parent_depth = (getattr(parent_request, "meta", None) or {}).get("depth", 0)
        sink = request_sink_of(engine)
        try:
            async for output in outputs:
                if isinstance(output, Request):
                    if "depth" not in output.meta:
                        output.meta["depth"] = parent_depth + 1
                    # 子请求是新请求：复制自父请求 meta 的"已按深度调整优先级"标记不适用
                    output.meta.pop(_DEPTH_PRIORITY_APPLIED, None)
                    await self._guarded(sink.enqueue(output, origin="child"), output)
                    self.requests += 1
                elif isinstance(output, Item):
                    await self._guarded(self._process_item(output), output)
                elif isinstance(output, Exception):
                    raise output
                else:
                    raise OutputError(
                        f"{type(engine.spider)} must return `Request` or `Item`."
                    )
        except OutputError:
            raise
        except Exception as exc:
            # 与现有引擎一致：回调出错先发 SPIDER_ERROR，再交给请求失败处理（errback / 统计）
            if engine.crawler is not None and engine.spider is not None:
                engine.crawler.subscriber.emit_nowait(
                    CrawlerEvent.SPIDER_ERROR,
                    exc,
                    engine.spider,
                    _spawn=engine._create_background_task,
                )
            raise

    async def _guarded(self, coro, output) -> None:
        """单个输出的入队 / 管道出错只记录并继续（与现有引擎的 Processor 一致），不算回调失败"""
        try:
            await coro
        except Exception as exc:
            self.errors += 1
            self.engine.logger.error(f"Error processing {output}: {exc}")

    async def _process_item(self, item: Item) -> None:
        processor = self.engine.processor
        pipelines = getattr(processor, "pipelines", None)
        if pipelines is None:
            return
        self.items += 1
        try:
            await pipelines.process_item(item=item)
        except ItemDiscard:
            self.discarded += 1


__all__ = ["OutputHandler", "iter_outputs"]
