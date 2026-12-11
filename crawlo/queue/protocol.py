#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
队列后端协议（QUE-02，方案 3.4）
================================

``QueueManager`` 通过本模块的协议使用后端，不再按后端类名分支：

- :class:`QueueBackend`：所有后端都提供的基本操作（put / get / size / empty / close）；
- 可选能力（``runtime_checkable``，后端创建时判断一次）：

  - :class:`SupportsReceipt`：带回执出队与 ``ack`` / ``nack``（Redis Stream）；
  - :class:`SupportsRecovery`：回收崩溃 worker 的未确认消息（Redis Stream 的 XCLAIM）；
  - :class:`SupportsPendingInfo`：已取走未确认的消息数；
  - :class:`SupportsBacklog`：未被取走的消息数（Stream 的 ``size()`` 是历史总长，需用它）；
  - :class:`SupportsBlockingGet`：阻塞出队；
  - :class:`SupportsDomainAwareGet`：按域名感知出队，``get(timeout, saturated=...)`` 跳过已饱和域名
    （内存队列实现，QUE-16；Redis 后端无法跳读，是已知局限）；
  - :class:`SupportsSnapshot`：不出队地导出 / 放回全部元素（``snapshot()`` / ``restore()``，CKPT-02，
    检查点使用；此前检查点逐个 get 再 put 回去）；
  - :class:`SupportsTryGet`：不等待的出队 ``try_get()``（QUE-10）。引擎在队列为空时自己等待唤醒事件，
    出队本身不应再等待；未实现的后端退回 ``get(timeout=0.01)``。

内置后端（``SpiderPriorityQueue`` / ``RedisPriorityQueue`` / ``RedisStreamQueue``）与经
``register_queue_backend`` 注册的用户后端都按能力适配，不需要继承任何基类。

各后端的语义差异（如 ZSET 出队即视为完成、没有 ack）由能力是否存在体现，
详见 ``docs/reference/api-surface.md``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import (
    TYPE_CHECKING,
    Any,
    Dict,
    Optional,
    Protocol,
    Tuple,
    runtime_checkable,
)

if TYPE_CHECKING:  # pragma: no cover
    from crawlo.http.request import Request

#: 回执：由后端决定内容（Redis Stream 为消息 ID），调用方只原样传回 ack / nack
Receipt = Any


@runtime_checkable
class QueueBackend(Protocol):
    """队列后端的基本操作"""

    async def put(self, request: "Request", priority: int = 0) -> Any:
        """入队；返回 False 表示未入队（返回 None 视为成功）"""

    async def get(self, timeout: float = ...) -> Any:
        """出队；队列空时至多等待 ``timeout`` 秒后返回 None"""

    async def size(self) -> int:
        """队列长度"""

    async def close(self) -> None:
        """关闭并释放资源"""


@runtime_checkable
class SupportsReceipt(Protocol):
    async def get_with_receipt(self, timeout: float = ...) -> Any:
        """返回 ``(request, receipt)`` 或 None"""

    async def ack(self, receipt: Receipt) -> Any: ...

    async def nack(
        self, receipt: Receipt, error: Optional[str] = ..., result: Any = ...
    ) -> Any: ...


@runtime_checkable
class SupportsRecovery(Protocol):
    async def claim_stale_pending(self, min_idle_sec: int, count: int = ...) -> int:
        """回收空闲超过 ``min_idle_sec`` 的未确认消息并重新入队，返回回收数"""


@runtime_checkable
class SupportsPendingInfo(Protocol):
    async def pending_info(self) -> Dict[str, Any]:
        """至少包含 ``pending``（已取走未确认的消息数）"""


@runtime_checkable
class SupportsBacklog(Protocol):
    async def backlog(self) -> int:
        """未被取走的消息数"""


@runtime_checkable
class SupportsBlockingGet(Protocol):
    async def get_blocking(self, timeout: float = ...) -> Any: ...


@runtime_checkable
class SupportsDomainAwareGet(Protocol):
    """``get(timeout, saturated)`` 跳过 ``saturated`` 中的域名；以类属性声明该能力"""

    supports_domain_aware_get: bool

    async def get(self, timeout: float = ..., saturated: Any = ...) -> Any: ...


@runtime_checkable
class SupportsSnapshot(Protocol):
    """``snapshot()`` 返回按出队顺序的 ``[(priority, request), ...]``（不出队）；``restore(items)`` 放回"""

    def snapshot(self) -> Any: ...

    async def restore(self, items: Any) -> Any: ...


@runtime_checkable
class SupportsTryGet(Protocol):
    """``try_get()``：立即返回一个元素或 None，不等待（QUE-10）"""

    async def try_get(self) -> Any: ...


@dataclass(frozen=True)
class QueueSnapshot:
    """``QueueManager.snapshot()`` 的返回值：一次读取的队列状态（供监控 / 日志使用）"""

    queue_type: str
    size: int
    max_size: int
    pending: int
    pending_enqueue: int
    backpressure_active: bool

    @property
    def utilization(self) -> float:
        return self.size / self.max_size if self.max_size > 0 else 0.0


def _is_async(obj: Any, name: str) -> bool:
    import inspect

    attr = getattr(obj, name, None)
    return attr is not None and (
        inspect.iscoroutinefunction(attr)
        or inspect.iscoroutinefunction(getattr(attr, "__call__", None))
    )


class _BackendAdapter:
    """把任意后端适配为统一调用方式；能力在构造时判断一次（QueueManager 内部使用）"""

    __slots__ = (
        "backend",
        "has_receipt",
        "has_recovery",
        "has_pending_info",
        "has_backlog",
        "has_blocking_get",
        "has_domain_aware_get",
        "has_try_get",
        "has_snapshot",
        "_size_kind",
    )

    def __init__(self, backend: Any):
        self.backend = backend
        self.has_receipt = all(
            _is_async(backend, n) for n in ("get_with_receipt", "ack", "nack")
        )
        self.has_recovery = _is_async(backend, "claim_stale_pending")
        self.has_pending_info = _is_async(backend, "pending_info")
        self.has_backlog = _is_async(backend, "backlog")
        self.has_blocking_get = hasattr(backend, "get_blocking")
        self.has_domain_aware_get = (
            getattr(backend, "supports_domain_aware_get", False) is True
        )
        self.has_try_get = _is_async(backend, "try_get")
        self.has_snapshot = callable(getattr(backend, "snapshot", None)) and _is_async(
            backend, "restore"
        )
        # 长度来源：Stream 用 backlog（size 为历史总长）；asyncio 队列用同步 qsize；其余用 size()
        self._size_kind: Optional[str]
        if self.has_backlog:
            self._size_kind = "backlog"
        elif hasattr(backend, "qsize"):
            self._size_kind = "qsize"
        elif hasattr(backend, "size"):
            self._size_kind = "size"
        else:
            self._size_kind = None

    # ---- 基本操作 ----

    async def put(self, request: "Request", priority: int) -> bool:
        result = await self.backend.put(request, priority)
        return True if result is None else bool(result)

    async def get(self, timeout: float, saturated: Any = None) -> Any:
        if saturated and self.has_domain_aware_get:
            return await self.backend.get(timeout=timeout, saturated=saturated)
        return await self.backend.get(timeout=timeout)

    async def try_get(self, saturated: Any = None) -> Any:
        """不等待的出队（QUE-10）：后端不支持时退回 ``get(timeout=0.01)``（旧行为）"""
        if saturated and self.has_domain_aware_get:
            return await self.backend.get(timeout=0, saturated=saturated)
        if self.has_try_get:
            return await self.backend.try_get()
        return await self.backend.get(timeout=0.01)

    async def get_blocking(self, timeout: float) -> Any:
        if self.has_blocking_get:
            return await self.backend.get_blocking(timeout=timeout)
        return await self.backend.get(timeout=timeout)

    async def size(self) -> int:
        kind = self._size_kind
        if kind == "backlog":
            return int(await self.backend.backlog())
        if kind == "qsize":
            result = self.backend.qsize()
        elif kind == "size":
            result = self.backend.size()
        else:
            return 0
        if hasattr(result, "__await__"):
            result = await result
        return int(result or 0)

    def size_nowait(self) -> Optional[int]:
        """同步长度：只有提供同步 ``qsize()`` 的后端（内存队列）可用，否则 None"""
        if self._size_kind != "qsize":
            return None
        result = self.backend.qsize()
        return None if hasattr(result, "__await__") else int(result)

    async def empty(self) -> Optional[bool]:
        """后端自带 ``empty()`` 时返回其结果，否则 None（由调用方按 size 判断）"""
        empty = getattr(self.backend, "empty", None)
        if not callable(empty):
            return None
        result = empty()
        if hasattr(result, "__await__"):
            result = await result
        return bool(result)

    async def close(self) -> None:
        close = getattr(self.backend, "close", None)
        if close is not None:
            result = close()
            if hasattr(result, "__await__"):
                await result

    # ---- 可选能力（不支持时为安全的空操作） ----

    async def get_with_receipt(self, timeout: float) -> Optional[Tuple[Any, Receipt]]:
        if self.has_receipt:
            if getattr(self.backend, "supports_qualified_receipt", False) is True:
                # 回执带流名（Redis Stream，QUE-05）
                return await self.backend.get_with_receipt(
                    timeout=timeout, qualified=True
                )
            return await self.backend.get_with_receipt(timeout=timeout)
        request = await self.backend.get(timeout=timeout)
        return None if request is None else (request, None)

    async def ack(self, receipt: Receipt) -> None:
        if receipt is not None and self.has_receipt:
            await self.backend.ack(receipt)

    async def nack(self, receipt: Receipt, error: Optional[str], result: Any) -> None:
        if receipt is None or not self.has_receipt:
            return
        if result is None:  # 未指定时用后端的默认处理（Stream：重试）
            await self.backend.nack(receipt, error=error)
        else:
            await self.backend.nack(receipt, error=error, result=result)

    async def recover_stale(self, min_idle_sec: int, count: int) -> int:
        if not self.has_recovery:
            return 0
        return int(
            await self.backend.claim_stale_pending(
                min_idle_sec=min_idle_sec, count=count
            )
            or 0
        )

    async def pending_count(self) -> int:
        if not self.has_pending_info:
            return 0
        info = await self.backend.pending_info()
        return int((info or {}).get("pending", 0) or 0)


__all__ = [
    "QueueBackend",
    "QueueSnapshot",
    "Receipt",
    "SupportsBacklog",
    "SupportsBlockingGet",
    "SupportsDomainAwareGet",
    "SupportsPendingInfo",
    "SupportsReceipt",
    "SupportsRecovery",
    "SupportsSnapshot",
    "SupportsTryGet",
]
