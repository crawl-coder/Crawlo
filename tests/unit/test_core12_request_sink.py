"""
CORE-12：RequestSink 端口——四种 origin 的入队策略；现有引擎经适配器保持原行为；
框架内部（Processor、MiddlewareManager、SeedFeeder、公开 enqueue_request）统一经 sink 入队
"""

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from crawlo import Request
from crawlo.core.runtime.engine import RuntimeEngine
from crawlo.core.runtime.sink import RuntimeRequestSink
from crawlo.utils.request.sink import (
    EngineRequestSink,
    RequestSink,
    request_sink_of,
)


class _FakeRuntime:
    """只记录 _schedule_request 的调用（block 参数）"""

    def __init__(self, accept=True):
        self.calls = []
        self.accept = accept

    async def _schedule_request(self, request, block=True):
        self.calls.append((request, block))
        return self.accept


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "origin,block,forced_dont_filter",
    [
        ("seed", True, False),
        ("child", False, False),
        ("reschedule", False, True),
        ("retry", False, True),
    ],
)
async def test_runtime_sink_policy_per_origin(origin, block, forced_dont_filter):
    engine = _FakeRuntime()
    sink = RuntimeRequestSink(engine)
    request = Request("http://a.com/x")
    assert await sink.enqueue(request, origin=origin) is True
    assert engine.calls == [(request, block)]
    assert request.dont_filter is forced_dont_filter
    assert "_not_before" not in request.meta


@pytest.mark.asyncio
async def test_retry_delay_sets_wall_clock_not_before():
    sink = RuntimeRequestSink(_FakeRuntime())
    request = Request("http://a.com/x")
    before = time.time()
    await sink.enqueue(request, origin="retry", delay=2.0)
    assert before + 1.9 <= request.meta["_not_before"] <= time.time() + 2.1


@pytest.mark.asyncio
async def test_sink_reports_rejected_and_unknown_origin():
    sink = RuntimeRequestSink(_FakeRuntime(accept=False))
    assert await sink.enqueue(Request("http://a.com/x"), origin="child") is False
    with pytest.raises(ValueError):
        await sink.enqueue(Request("http://a.com/x"), origin="bogus")


@pytest.mark.asyncio
async def test_legacy_engine_adapter_forwards_unchanged():
    engine = SimpleNamespace(enqueue_request=AsyncMock(return_value=None))
    sink = request_sink_of(SimpleNamespace(engine=engine))
    assert isinstance(sink, EngineRequestSink)
    assert isinstance(sink, RequestSink)
    request = Request("http://a.com/x")
    for origin in ("seed", "child", "reschedule", "retry"):
        assert await sink.enqueue(request, origin=origin) is True
    assert engine.enqueue_request.await_count == 4
    assert request.dont_filter is False  # 适配器不改变请求（现有引擎行为不变）


def test_request_sink_of_prefers_engine_sink_and_ignores_mocks():
    engine = SimpleNamespace()
    engine.request_sink = RuntimeRequestSink(engine)
    assert request_sink_of(SimpleNamespace(engine=engine)) is engine.request_sink
    assert request_sink_of(engine) is engine.request_sink
    # Mock 引擎"凭空拥有"任意属性，不能被当作 sink
    assert isinstance(
        request_sink_of(SimpleNamespace(engine=MagicMock())), EngineRequestSink
    )


@pytest.mark.asyncio
async def test_public_enqueue_request_is_seed_origin():
    fake = _FakeRuntime()
    fake.request_sink = RuntimeRequestSink(fake)
    request = Request("http://a.com/x")
    assert await RuntimeEngine.enqueue_request(fake, request) is True
    assert fake.calls == [(request, True)]  # 遵守上限与满时策略


@pytest.mark.asyncio
async def test_processor_enqueues_children_via_sink():
    from crawlo.core.processor import Processor

    engine = SimpleNamespace()
    engine.calls = []

    async def schedule(request, block=True):
        engine.calls.append(block)
        return True

    engine._schedule_request = schedule
    engine.request_sink = RuntimeRequestSink(engine)
    crawler = MagicMock()
    crawler.engine = engine
    processor = Processor(crawler)
    await processor._handle_result(Request("http://a.com/child"))
    assert engine.calls == [False]  # child：不阻塞
