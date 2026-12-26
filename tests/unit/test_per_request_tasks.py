#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""每请求任务数优化：绝对超时不另建任务；并发调整只在到期时创建任务"""

import asyncio
import time

import pytest

from crawlo.core.scheduling.task_manager import DynamicSemaphore
from crawlo.downloader.aiohttp_downloader import AioHttpDownloader


@pytest.mark.asyncio
async def test_absolute_timeout_cancels_and_raises():
    cancelled = asyncio.Event()

    async def hang():
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    started = time.monotonic()
    with pytest.raises(asyncio.TimeoutError):
        await AioHttpDownloader._run_with_absolute_timeout(hang(), 0.1)
    assert time.monotonic() - started < 1
    assert cancelled.is_set()


@pytest.mark.asyncio
async def test_absolute_timeout_passes_result_and_inner_errors():
    async def ok():
        return "resp"

    async def boom():
        raise ValueError("inner")

    assert await AioHttpDownloader._run_with_absolute_timeout(ok(), 1) == "resp"
    with pytest.raises(ValueError):
        await AioHttpDownloader._run_with_absolute_timeout(boom(), 1)


def test_adjust_due():
    sem = DynamicSemaphore(initial_value=4)
    sem._last_adjust_time = time.time()
    sem.record_response_time(0.1)
    sem.record_response_time(0.1)
    assert sem.adjust_due() is False  # 距上次调整不足 1 秒
    sem._last_adjust_time = time.time() - 2
    assert sem.adjust_due() is True
    sem._response_times.clear()
    assert sem.adjust_due() is False  # 样本不足
