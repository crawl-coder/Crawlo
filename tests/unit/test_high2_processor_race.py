#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
测试 HIGH-2: Processor 非原子状态检查竞态条件的修复

验证点：
1. Engine._exit() 使用 processor.idle_async() 而非 processor.idle()
2. Engine._should_exit() 使用 processor.idle_async() 而非 processor.idle()
3. Processor.idle_async() 使用锁保证原子性
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch


def _engine_with_processor_racing():
    """组件全部空闲，但 processor 同步 idle() 与加锁 idle_async() 结论不同：
    idle() 说空闲（竞态下读到的过期状态），idle_async() 说忙"""
    from tests.unit.test_engine_phase4 import _make_minimal_engine

    engine = _make_minimal_engine(settings={'RUN_MODE': 'standalone'})
    engine.scheduler = MagicMock()
    engine.scheduler.async_idle = AsyncMock(return_value=True)
    engine.scheduler.pending_enqueue_count = 0
    engine.downloader = MagicMock()
    engine.downloader.idle = MagicMock(return_value=True)
    engine.task_manager = MagicMock()
    engine.task_manager.all_done = MagicMock(return_value=True)
    engine.processor = MagicMock()
    engine.processor.idle = MagicMock(return_value=True)
    engine.processor.idle_async = AsyncMock(return_value=False)
    return engine


class TestEngineUsesIdleAsync:
    """Engine 的退出判定以 processor.idle_async() 为准，而不是无锁的 idle()"""

    @pytest.mark.asyncio
    async def test_exit_uses_idle_async(self):
        engine = _engine_with_processor_racing()

        assert await engine._exit() is False
        engine.processor.idle_async.assert_awaited()

    @pytest.mark.asyncio
    async def test_should_exit_uses_idle_async(self):
        engine = _engine_with_processor_racing()

        should, _ = await engine._should_exit(last_component_states=None)
        assert should is False
        engine.processor.idle_async.assert_awaited()


class TestProcessorIdleAsyncAtomic:
    """测试 Processor.idle_async() 的原子性"""

    @pytest.mark.asyncio
    async def test_idle_async_uses_lock(self):
        """idle_async() 在锁内执行检查"""
        from crawlo.core.processor import Processor

        with patch.object(Processor, '__init__', lambda self, crawler: None):
            proc = Processor.__new__(Processor)
            proc._lock = MagicMock()
            proc._lock.__aenter__ = AsyncMock(return_value=None)
            proc._lock.__aexit__ = AsyncMock(return_value=None)
            proc._processing = {}
            proc.queue = MagicMock()
            proc.queue.empty = MagicMock(return_value=True)

            result = await proc.idle_async()

            # 验证锁被获取
            proc._lock.__aenter__.assert_called_once()
            proc._lock.__aexit__.assert_called_once()
            assert result is True

    @pytest.mark.asyncio
    async def test_idle_async_not_idle_when_processing(self):
        """正在处理项时 idle_async() 返回 False"""
        from crawlo.core.processor import Processor

        with patch.object(Processor, '__init__', lambda self, crawler: None):
            proc = Processor.__new__(Processor)
            proc._lock = MagicMock()
            proc._lock.__aenter__ = AsyncMock(return_value=None)
            proc._lock.__aexit__ = AsyncMock(return_value=None)
            proc._processing = {0: "some_item"}  # 有正在处理的项
            proc.queue = MagicMock()
            proc.queue.empty = MagicMock(return_value=True)

            result = await proc.idle_async()
            assert result is False

    @pytest.mark.asyncio
    async def test_idle_async_not_idle_when_queue_has_items(self):
        """队列非空时 idle_async() 返回 False"""
        from crawlo.core.processor import Processor

        with patch.object(Processor, '__init__', lambda self, crawler: None):
            proc = Processor.__new__(Processor)
            proc._lock = MagicMock()
            proc._lock.__aenter__ = AsyncMock(return_value=None)
            proc._lock.__aexit__ = AsyncMock(return_value=None)
            proc._processing = {}
            proc.queue = MagicMock()
            proc.queue.empty = MagicMock(return_value=False)

            result = await proc.idle_async()
            assert result is False
