"""
BOOT-13：LifecycleStack——按顺序打开、后进先出关闭、每步超时与异常隔离；
组件构造点只在组合根（新运行时）
"""

import asyncio
import logging
import pathlib
import re

import pytest

from crawlo.core.runtime.lifecycle import LifecycleStack


@pytest.mark.asyncio
async def test_lifo_close_with_isolation_and_timeout():
    log = []
    stack = LifecycleStack(logging.getLogger("t"), default_timeout=0.05)

    async def slow_close():
        await asyncio.sleep(1)

    def bad_close():
        raise RuntimeError("boom")

    await stack.enter("a", lambda: log.append("open a"), lambda: log.append("close a"))
    await stack.enter("slow", None, slow_close)
    await stack.enter("bad", None, bad_close)

    async def open_c():
        log.append("open c")

    async def close_c():
        log.append("close c")

    await stack.enter("c", open_c, close_c)
    stack.push("late", lambda: log.append("close late"), after="a")
    assert stack.opened == ["a", "slow", "bad", "c"]
    assert stack.close_order == ["c", "bad", "slow", "late", "a"]

    errors = await stack.aclose()
    assert log == ["open a", "open c", "close c", "close late", "close a"]
    assert [name for name, _ in errors] == ["bad", "slow"]
    assert isinstance(errors[1][1], asyncio.TimeoutError)
    assert stack.closed == ["c", "late", "a"]
    assert await stack.aclose() == errors  # 再次关闭无副作用


def test_runtime_components_constructed_only_in_builder():
    """新运行时中，Scheduler / MiddlewareManager / PipelineManager / Processor 只在组合根构造"""
    root = pathlib.Path(__file__).resolve().parents[2] / "crawlo" / "core" / "runtime"
    pattern = re.compile(
        r"Scheduler\.create_instance\(|MiddlewareManager\.create_instance\(|"
        r"PipelineManager\.from_crawler\(|Processor\(|_get_downloader_cls\(\)\("
    )
    offenders = [
        p.name
        for p in root.glob("*.py")
        if p.name != "builder.py" and pattern.search(p.read_text(encoding="utf-8"))
    ]
    assert offenders == []
