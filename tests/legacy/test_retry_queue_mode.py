"""
TEST-11 开关矩阵：RETRY_QUEUE_MODE 两种取值的行为用例

'inline'（1.8 默认，旧行为）：在原任务内退避后重新下载；
'requeue'（新行为，需新运行时注入 backoff_hook）：副本带退避经 RequestSink 以 origin='retry'
重新入队，原任务静默结束；现有引擎（无 backoff_hook）告警并按 inline 执行（MW-04）。
"""

import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from crawlo import Request
from crawlo.middleware.middleware_manager import _RESCHEDULED, MiddlewareManager
from crawlo.settings.setting_manager import SettingManager


def _manager(mode, *, with_hook):
    crawler = MagicMock()
    crawler.settings = SettingManager()
    crawler.settings.set("RETRY_QUEUE_MODE", mode)
    crawler.settings.set("MIDDLEWARES", [])
    sink = SimpleNamespace(enqueue=AsyncMock())
    engine = SimpleNamespace()
    engine.request_sink = sink
    crawler.engine = engine
    manager = MiddlewareManager(crawler)
    if with_hook:
        manager.backoff_hook = AsyncMock()
    manager._download = AsyncMock(return_value="response")
    return manager, sink


def _retry_request():
    return Request("http://a.com/x", meta={"retry_times": 1, "retry_backoff": 0.25})


async def test_inline_old_value_redownloads_in_same_task():
    manager, sink = _manager("inline", with_hook=True)
    request = _retry_request()
    assert await manager._handle_request_result(request) == "response"
    manager.backoff_hook.assert_awaited_once_with(request, 0.25)
    manager._download.assert_awaited_once_with(request)
    sink.enqueue.assert_not_awaited()


async def test_requeue_new_value_enqueues_retry_copy():
    manager, sink = _manager("requeue", with_hook=True)
    request = _retry_request()
    assert await manager._handle_request_result(request) is _RESCHEDULED
    sink.enqueue.assert_awaited_once_with(request, origin="retry", delay=0.25)
    manager._download.assert_not_awaited()
    manager.backoff_hook.assert_not_awaited()


async def test_requeue_without_runtime_falls_back_to_inline(caplog, monkeypatch):
    """现有引擎（无 backoff_hook）：告警一次并按 inline 重新下载"""
    sleeps = []

    async def _fake_sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(
        "crawlo.middleware.middleware_manager.asyncio.sleep", _fake_sleep
    )
    manager, sink = _manager("requeue", with_hook=False)
    request = _retry_request()
    with caplog.at_level(logging.WARNING):
        assert await manager._handle_request_result(request) == "response"
    assert sleeps == [0.25]
    sink.enqueue.assert_not_awaited()
    assert manager._requeue_warned is True
