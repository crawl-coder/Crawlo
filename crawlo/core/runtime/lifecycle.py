#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
LifecycleStack — 组件打开 / 关闭的统一栈（BOOT-13，方案 3.14.3）
================================================================

组件按依赖顺序打开并登记关闭函数，关闭时后进先出（LIFO）。每一步关闭有独立超时，
一步失败或超时只记录，不影响其余步骤（异常隔离）。

取代现有引擎 close_spider 中逐个手写的关闭顺序、超时与 try/except。
"""

from __future__ import annotations

import asyncio
import inspect
from typing import Any, Callable, List, Optional, Tuple


async def _maybe_await(result: Any) -> Any:
    if inspect.isawaitable(result):
        return await result
    return result


class LifecycleStack:
    def __init__(self, logger, default_timeout: float = 30.0):
        self.logger = logger
        self.default_timeout = default_timeout
        self._closers: List[Tuple[str, Callable[[], Any], float]] = []
        self.opened: List[str] = []
        self.closed: List[str] = []
        self.errors: List[Tuple[str, BaseException]] = []

    async def enter(
        self,
        name: str,
        open_fn: Optional[Callable[[], Any]],
        close_fn: Optional[Callable[[], Any]],
        *,
        timeout: Optional[float] = None,
    ) -> None:
        """打开一个组件（打开失败时向上抛出，已打开的组件由调用方 aclose 关闭）"""
        if open_fn is not None:
            await _maybe_await(open_fn())
        self.opened.append(name)
        if close_fn is not None:
            self.push(name, close_fn, timeout=timeout)

    def push(
        self,
        name: str,
        close_fn: Callable[[], Any],
        *,
        timeout: Optional[float] = None,
        after: Optional[str] = None,
    ) -> None:
        """登记关闭函数。``after`` 指定时插在该组件之后（即关闭时紧挨在它之前关闭），
        用于晚于其他组件初始化、却需要更早关闭的部分（如集群组件）"""
        entry = (name, close_fn, self.default_timeout if timeout is None else timeout)
        if after is not None:
            for index, (existing, _, _) in enumerate(self._closers):
                if existing == after:
                    self._closers.insert(index + 1, entry)
                    return
        self._closers.append(entry)

    @property
    def close_order(self) -> List[str]:
        return [name for name, _, _ in reversed(self._closers)]

    async def aclose(self) -> List[Tuple[str, BaseException]]:
        """后进先出关闭全部已登记组件；返回 (组件名, 异常) 列表"""
        while self._closers:
            name, close_fn, timeout = self._closers.pop()
            try:
                result = close_fn()
                if inspect.isawaitable(result):
                    task = asyncio.ensure_future(result)
                    try:
                        await asyncio.wait_for(task, timeout=timeout)
                    except asyncio.TimeoutError:
                        task.cancel()
                        raise
                self.closed.append(name)
            except asyncio.TimeoutError as exc:
                self.logger.warning(f"关闭 {name} 超时（{timeout}s），继续关闭其他组件")
                self.errors.append((name, exc))
            except Exception as exc:
                self.logger.warning(f"关闭 {name} 出错，继续关闭其他组件: {exc}")
                self.errors.append((name, exc))
        return self.errors


__all__ = ["LifecycleStack"]
