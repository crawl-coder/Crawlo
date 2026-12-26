# -*- coding: utf-8 -*-
"""
文件管道的组提交（STAB-04）
==========================

新运行时在一个请求的输出全部经过管道后才 ACK 该请求（分布式）/ 记为已完成（检查点）。
文件管道若把数据攒在内存里批量落盘，进程被 kill -9 时已 ACK 的数据会随缓冲丢失。

组提交：数据先进内存缓冲（与当前的 :class:`FlushTicket` 绑定），随后 ``process_item`` 等待
"包含这条数据的那次写入"完成才返回。写入在持有 ``_file_lock`` 时进行，期间到达的数据进入下一批，
由下一个拿到锁的调用方一次写入；写入失败时同一批的每条数据都按失败处理。
写入以 ``flush()`` 交给操作系统为准（进程被杀不丢），不做 ``fsync``（不覆盖整机掉电）。

小批量（不超过 :data:`INLINE_WRITE_LIMIT`）直接在事件循环中写：写入页缓存只需微秒级，
而每次 ``asyncio.to_thread`` 的线程切换约 25 微秒，逐条提交时会让单机吞吐下降约 10%
（与日志文件处理器在事件循环中同步写日志同理）；超过上限的批量仍放到工作线程（PIPE-05）。
"""

import asyncio
from typing import Any, Awaitable, Callable, Optional

#: 单次写入不超过该大小（字符数 / 行数按调用方估算）时在事件循环中直接写
INLINE_WRITE_LIMIT = 64 * 1024


class FlushTicket:
    """一批待写数据的完成状态（同一批数据共用一个实例）"""

    __slots__ = ("done", "error")

    def __init__(self) -> None:
        self.done = False
        self.error: Optional[BaseException] = None


async def wait_flushed(
    pipeline, ticket: FlushTicket, flush: Callable[[], Awaitable[None]]
) -> None:
    """等待 ``ticket`` 对应的数据写入完成；那次写入失败时抛出其异常。

    ``flush`` 须经 :func:`run_flush` 写入（写前换新 ticket、写完标记旧 ticket），
    并且缓冲非空时一定会写。
    """
    async with pipeline._file_lock:
        if not ticket.done:
            await flush()
    if ticket.error is not None:
        raise ticket.error


async def run_flush(pipeline, size: int, func: Callable[..., Any], *args: Any) -> None:
    """执行一次写入 ``func(*args)`` 并标记本批的 ticket。

    调用方需持有 ``_file_lock``，且已取走缓冲内容；``size`` 超过 :data:`INLINE_WRITE_LIMIT`
    时在工作线程中写。
    """
    ticket = pipeline._ticket
    pipeline._ticket = FlushTicket()
    try:
        if size > INLINE_WRITE_LIMIT:
            await asyncio.to_thread(func, *args)
        else:
            func(*args)
    except Exception as exc:
        ticket.error = exc
        raise
    finally:
        ticket.done = True
