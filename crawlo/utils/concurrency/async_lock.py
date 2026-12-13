#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
异步锁工具模块
=============
提供线程安全的异步锁实现，替代 threading.Lock/RLock

问题背景：
在异步爬虫框架中使用 threading.Lock 或 threading.RLock 会导致：
1. 死锁风险: 当协程 A 持有线程锁并执行 await 时，协程 B 如果也需要该锁，会永久阻塞
2. 性能问题: 线程锁会阻塞整个线程，而非单个协程
3. 不可预测行为: 在高并发场景下可能出现竞态条件

解决方案：
提供 AsyncRLock（可重入）和 AsyncLock（不可重入），
使用 asyncio.Lock 替代 threading.Lock，支持协程级别的锁操作

``AsyncLock`` / ``AsyncSemaphore`` / ``AsyncEvent`` / ``AsyncCondition`` 只是 asyncio 原语的薄包装，
1.8 起弃用（方案 5.5，b1 核对补警告；构造时发 DeprecationWarning），计划 2.0 删除，
请直接使用 ``asyncio.Lock`` / ``asyncio.Semaphore`` / ``asyncio.Event`` / ``asyncio.Condition``。
``AsyncRLock`` 与 ``PerLoopLock`` 不受影响。
"""

import asyncio
import warnings
import weakref
from contextlib import asynccontextmanager
from typing import Optional
from collections import deque


def _warn_wrapper_deprecated(name: str) -> None:
    """AsyncLock 等薄包装的弃用警告（stacklevel 指向构造它的用户代码）"""
    warnings.warn(
        f"crawlo.utils.concurrency.{name} 已弃用（计划 2.0 删除）：请直接使用 asyncio.{name[5:]}",
        DeprecationWarning,
        stacklevel=3,
    )


class AsyncRLock:
    """
    异步可重入锁

    特性：
    - 支持同一协程多次获取（可重入）
    - 非阻塞协程切换
    - 死锁保护

    使用示例：
        lock = AsyncRLock()

        async def task():
            async with lock:
                # 临界区代码
                await do_something()

    或：
        lock = AsyncRLock()
        await lock.acquire()
        try:
            # 临界区代码
            await do_something()
        finally:
            lock.release()
    """

    def __init__(self):
        self._lock: asyncio.Lock = asyncio.Lock()
        self._owner: Optional[asyncio.Task] = None
        self._count: int = 0
        self._waiters: deque = deque()

    async def acquire(self) -> bool:
        """
        获取锁

        Returns:
            bool: 是否成功获取
        """
        current_task = asyncio.current_task()

        # 同一协程重入（current_task 为 None 时不视为重入，否则会跳过底层锁）
        if current_task is not None and current_task == self._owner:
            self._count += 1
            return True

        # 新协程获取锁
        await self._lock.acquire()
        self._owner = current_task
        self._count = 1
        return True

    def release(self) -> None:
        """
        释放锁

        Raises:
            RuntimeError: 如果尝试释放未持有的锁
        """
        if self._owner is None or self._owner != asyncio.current_task():
            raise RuntimeError("Cannot release unheld lock")

        self._count -= 1
        if self._count == 0:
            self._owner = None
            self._lock.release()

    async def __aenter__(self):
        """异步上下文管理器入口"""
        await self.acquire()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """异步上下文管理器出口"""
        self.release()
        return False

    def locked(self) -> bool:
        """检查锁是否被持有"""
        return self._lock.locked()


class AsyncLock:
    """
    异步互斥锁（不可重入）

    特性：
    - 简单的互斥锁，不支持重入
    - 非阻塞协程切换

    使用示例：
        lock = AsyncLock()

        async def task():
            async with lock:
                await do_something()
    """

    def __init__(self):
        _warn_wrapper_deprecated('AsyncLock')
        self._lock = asyncio.Lock()

    @property
    def underlying_lock(self):
        """Expose underlying asyncio.Lock for interop"""
        return self._lock

    async def acquire(self) -> bool:
        """获取锁"""
        await self._lock.acquire()
        return True

    def release(self) -> None:
        """释放锁"""
        self._lock.release()

    async def __aenter__(self):
        """异步上下文管理器入口"""
        await self.acquire()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """异步上下文管理器出口"""
        self.release()
        return False

    def locked(self) -> bool:
        """检查锁是否被持有"""
        return self._lock.locked()


class PerLoopLock:
    """
    按事件循环惰性创建的 asyncio.Lock（用于类级/模块级锁）

    类属性 ``_lock = asyncio.Lock()`` 在首次争用时绑定到当时的事件循环，
    进程内第二次 ``asyncio.run`` 再争用会抛 "bound to a different event loop"。
    本类为每个运行中的事件循环各建一把锁（弱引用，循环销毁后自动回收），
    用法与 asyncio.Lock 相同：``async with cls._lock: ...``
    """

    def __init__(self) -> None:
        self._locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()

    def _current(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[loop] = lock
        return lock

    async def acquire(self) -> bool:
        return await self._current().acquire()

    def release(self) -> None:
        self._current().release()

    def locked(self) -> bool:
        try:
            return self._current().locked()
        except RuntimeError:  # 无运行中的事件循环
            return False

    async def __aenter__(self):
        await self.acquire()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        self.release()
        return False


class AsyncSemaphore:
    """
    异步信号量

    特性：
    - 控制并发数量
    - 支持获取和释放

    使用示例：
        sem = AsyncSemaphore(3)  # 最多3个并发

        async def task():
            async with sem:
                await do_something()
    """

    def __init__(self, value: int = 1):
        """
        初始化信号量

        Args:
            value: 最大并发数
        """
        _warn_wrapper_deprecated('AsyncSemaphore')
        if value < 1:
            raise ValueError("Semaphore value must be >= 1")
        self._semaphore = asyncio.Semaphore(value)

    async def acquire(self) -> bool:
        """获取信号量"""
        await self._semaphore.acquire()
        return True

    def release(self) -> None:
        """释放信号量"""
        self._semaphore.release()

    async def __aenter__(self):
        """异步上下文管理器入口"""
        await self.acquire()
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """异步上下文管理器出口"""
        self.release()
        return False

    @property
    def value(self) -> int:
        """获取当前可用信号量数量"""
        return self._semaphore._value


class AsyncEvent:
    """
    异步事件

    特性：
    - 支持等待和触发
    - 可重置

    使用示例：
        event = AsyncEvent()

        async def waiter():
            await event.wait()
            print("Event triggered!")

        async def setter():
            event.set()
    """

    def __init__(self):
        _warn_wrapper_deprecated('AsyncEvent')
        self._event = asyncio.Event()

    async def wait(self) -> None:
        """等待事件触发"""
        await self._event.wait()

    def set(self) -> None:
        """触发事件"""
        self._event.set()

    def clear(self) -> None:
        """清除事件（重置为未触发状态）"""
        self._event.clear()

    def is_set(self) -> bool:
        """检查事件是否已触发"""
        return self._event.is_set()


class AsyncCondition:
    """
    异步条件变量

    特性：
    - 支持等待直到条件满足
    - 支持通知

    使用示例：
        condition = AsyncCondition()

        async def waiter():
            async with condition:
                await condition.wait()
                print("Condition met!")

        async def notifier():
            async with condition:
                condition.notify()
    """

    def __init__(self, lock: AsyncLock = None):
        _warn_wrapper_deprecated('AsyncCondition')
        if lock is None:
            # 内部创建的锁不再重复告警
            lock = AsyncLock.__new__(AsyncLock)
            lock._lock = asyncio.Lock()
        self._lock = lock
        # Use the underlying_lock property to maintain encapsulation
        self._condition = asyncio.Condition(self._lock.underlying_lock)

    async def wait(self) -> bool:
        """等待条件满足"""
        await self._condition.wait()
        return True

    def notify(self, n: int = 1) -> None:
        """通知等待者"""
        self._condition.notify(n)

    def notify_all(self) -> None:
        """通知所有等待者"""
        self._condition.notify_all()

    @asynccontextmanager
    async def __call__(self):
        """上下文管理器支持"""
        async with self._condition:
            yield
