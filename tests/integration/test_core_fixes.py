#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""
Tests for Core module P0/P1/P2 fixes
Validates all modifications made to crawlo.core module
"""

import asyncio
import warnings
import pytest
from unittest.mock import Mock, MagicMock, patch
from typing import Dict, Any


# Test P0-1: application.py print() -> logger.error()
class TestApplicationPrintFix:
    """Test P0-1: application.py uses logger instead of print()"""

    @pytest.mark.asyncio
    async def test_cleanup_uses_logger_not_print(self):
        """Verify cleanup() uses logger.error() instead of print()"""
        from crawlo.core.application import ApplicationContext
        from crawlo.logging import get_logger

        # Create context with a resource that raises exception
        ctx = ApplicationContext()

        # Mock resource that raises exception on close
        bad_resource = Mock()
        bad_resource.close = Mock(side_effect=RuntimeError("Test error"))
        ctx.runtime.resources.add(bad_resource)

        # Patch logger to verify it's called
        with patch('crawlo.core.application.get_logger') as mock_get_logger:
            mock_logger = MagicMock()
            mock_get_logger.return_value = mock_logger

            # Should not raise exception
            await ctx.cleanup()

            # Verify logger.error was called (not print)
            mock_logger.error.assert_called_once()
            call_args = mock_logger.error.call_args[0][0]
            assert "Error cleaning up resource" in call_args


# Test P0-2: error_types.py duplicate TimeoutError removal
class TestErrorTypesTimeoutFix:
    """Test P0-2: error_types.py removed duplicate TimeoutError"""

    def test_no_duplicate_timeout_error(self):
        """Verify asyncio.TimeoutError is not in NETWORK_EXCEPTIONS"""
        from crawlo.core.errors import ErrorClassifier
        import asyncio

        # In Python 3.11+, asyncio.TimeoutError is an alias of TimeoutError
        # Should only have TimeoutError once
        network_exceptions = ErrorClassifier.NETWORK_EXCEPTIONS

        # Count how many times TimeoutError appears
        timeout_count = sum(1 for exc in network_exceptions if exc is TimeoutError)
        assert timeout_count == 1, "TimeoutError should appear only once"

        # asyncio.TimeoutError 与 TimeoutError 在 3.11+ 才是同一对象，3.10 中是不同异常
        if hasattr(asyncio, 'TimeoutError'):
            import sys

            if sys.version_info >= (3, 11):
                assert asyncio.TimeoutError is TimeoutError

    def test_retryable_exceptions_no_duplicate(self):
        """Verify RETRYABLE_EXCEPTIONS has no duplicate TimeoutError"""
        from crawlo.core.errors import ErrorClassifier

        retryable_exceptions = ErrorClassifier.RETRYABLE_EXCEPTIONS
        timeout_count = sum(1 for exc in retryable_exceptions if exc is TimeoutError)
        assert timeout_count == 1


# Test P0-3: task_manager.py meaningless super().__init__()
class TestDynamicSemaphoreSuperFix:
    """Test P0-3: DynamicSemaphore removed meaningless super().__init__()"""

    def test_dynamic_semaphore_instantiation(self):
        """Verify DynamicSemaphore can be instantiated correctly"""
        from crawlo.core.scheduling.task_manager import DynamicSemaphore

        # Should work without errors
        semaphore = DynamicSemaphore(initial_value=5)
        assert semaphore._initial_value == 5
        assert semaphore._current_value == 5


# Test P1-2: engine.py config extraction
class TestEngineConfigExtraction:
    """Test P1-2: engine.py extracted config to _init_configs()"""

    def test_init_configs_method_exists(self):
        """Verify _init_configs() method exists"""
        from crawlo.core.engine import Engine

        assert hasattr(Engine, '_init_configs'), (
            "Engine should have _init_configs method"
        )

        # Check it's a method
        assert callable(getattr(Engine, '_init_configs'))


# Test P1-3: scheduler.py magic numbers
class TestSchedulerConstants:
    """Test P1-3: scheduler.py extracted magic numbers to constants"""

    def test_default_constants_exist(self):
        """Verify default constants are defined"""
        import crawlo.core.scheduling.task_scheduler as scheduler

        assert hasattr(scheduler, '_DEFAULT_QUEUE_TYPE')
        assert hasattr(scheduler, '_DEFAULT_FILTER_CLASS')
        assert hasattr(scheduler, '_DEFAULT_CONCURRENCY')
        assert hasattr(scheduler, '_DEFAULT_DELAY')
        assert hasattr(scheduler, '_DEFAULT_DEPTH_PRIORITY')

    def test_default_values_correct(self):
        """Verify constant values are correct"""
        from crawlo.core.scheduling.task_scheduler import (
            _DEFAULT_QUEUE_TYPE,
            _DEFAULT_FILTER_CLASS,
            _DEFAULT_CONCURRENCY,
            _DEFAULT_DELAY,
            _DEFAULT_DEPTH_PRIORITY,
        )

        assert _DEFAULT_QUEUE_TYPE == 'memory'
        assert _DEFAULT_FILTER_CLASS == 'crawlo.filters.MemoryFilter'
        assert _DEFAULT_CONCURRENCY == 8
        assert _DEFAULT_DELAY == 1.0
        assert _DEFAULT_DEPTH_PRIORITY == 0


# Test P1-4: processor.py safe_get_config
class TestProcessorSafeGetConfig:
    """Test P1-4: processor.py uses safe_get_config instead of getattr"""

    def test_processor_coerces_config_types(self):
        """Processor 读取的配置会转换成正确类型（字符串配置也可用）"""
        from crawlo.core.processor import Processor
        from crawlo.settings.setting_manager import SettingManager

        crawler = Mock()
        crawler.settings = SettingManager(
            {'PROCESSOR_BATCH_SIZE': '20', 'PROCESSOR_TIMEOUT': '2.5'}
        )
        processor = Processor(crawler)

        assert processor._batch_size == 20
        assert processor._timeout == 2.5

    def test_config_types_correct(self):
        """Verify config values have correct types"""
        from crawlo.utils.misc import safe_get_config

        # Test that safe_get_config works with type conversion
        mock_settings = Mock()
        mock_settings.get_int = Mock(return_value=20)
        mock_settings.get_float = Mock(return_value=2.5)

        batch_size = safe_get_config(mock_settings, 'PROCESSOR_BATCH_SIZE', 10, int)
        timeout = safe_get_config(mock_settings, 'PROCESSOR_TIMEOUT', 1.0, float)

        assert isinstance(batch_size, int)
        assert isinstance(timeout, float)


# Test P1-6: error_types.py documentation English
class TestErrorTypesDocumentation:
    """Test P1-6: error_types.py documentation is in English"""

    def test_module_docstring_english(self):
        """Verify module docstring references merged error components"""
        import crawlo.core.errors as module

        docstring = module.__doc__
        assert docstring is not None

        # 合并后的模块 docstring 应包含三个子模块的核心符号
        assert "ErrorClassifier" in docstring
        assert "CrawloException" in docstring
        assert "Failure" in docstring

    def test_class_docstring_english(self):
        """Verify ErrorClassifier docstring is in English"""
        from crawlo.core.errors import ErrorClassifier

        docstring = ErrorClassifier.__doc__
        assert docstring is not None
        assert "Error classifier" in docstring
        assert "错误分类器" not in docstring


# Test P1-7: application.py cleanup exception handling
class TestApplicationCleanupException:
    """Test P1-7: cleanup 对异常与取消的处理"""

    @staticmethod
    def _ctx_with(*resources):
        from crawlo.core.application import ApplicationContext

        ctx = ApplicationContext()
        for r in resources:
            ctx.runtime.resources.add(r)
        return ctx

    @pytest.mark.asyncio
    async def test_cancelled_close_stops_cleanup_without_raising(self):
        """某资源关闭时被取消：记录警告、停止后续关闭、不向外抛出"""

        class Cancelling:
            async def close(self):
                raise asyncio.CancelledError

        ctx = self._ctx_with(Cancelling())
        with patch('crawlo.core.application.get_logger') as get_logger:
            await ctx.cleanup()

        warning = get_logger.return_value.warning.call_args[0][0]
        assert "cancelled" in warning and "Cancelling" in warning
        assert not ctx.runtime.resources

    @pytest.mark.asyncio
    async def test_error_log_names_resource_type_with_traceback(self):
        """关闭失败：日志带资源类型名与 exc_info，其余资源照常关闭"""

        class Broken:
            def close(self):
                raise RuntimeError("boom")

        healthy = Mock()
        ctx = self._ctx_with(Broken(), healthy)
        with patch('crawlo.core.application.get_logger') as get_logger:
            await ctx.cleanup()

        args, kwargs = get_logger.return_value.error.call_args
        assert "Broken" in args[0] and "boom" in args[0]
        assert kwargs.get("exc_info") is True
        healthy.close.assert_called_once()


# Test P2-2: engine_helpers.py type annotations
class TestEngineHelpersTypeAnnotations:
    """Test P2-2: engine_helpers.py has proper type annotations"""

    def test_to_dict_return_type(self):
        """Verify to_dict() returns Dict[str, Any]"""
        from crawlo.core.engine_helpers import GenerationStats
        import inspect

        # Get the method
        method = GenerationStats.to_dict

        # Check return annotation
        if hasattr(method, '__annotations__'):
            return_annotation = method.__annotations__.get('return')
            # Should be Dict or dict
            assert return_annotation is not None, (
                "to_dict should have return type annotation"
            )


# Integration test: verify all imports work
class TestCoreModuleImports:
    """Integration test: verify all core modules can be imported"""

    def test_import_all_modified_modules(self):
        """Verify all modified modules can be imported"""
        # Should not raise any import errors
        from crawlo.core.application import ApplicationContext
        from crawlo.core.errors import ErrorClassifier
        from crawlo.core.scheduling.task_manager import DynamicSemaphore
        from crawlo.core.engine import Engine
        from crawlo.core.scheduling.task_scheduler import Scheduler
        from crawlo.core.processor import Processor
        from crawlo.core.engine_helpers import (
            GenerationStats,
            EngineBackpressureAdapter,
        )

        # All imports successful
        assert ApplicationContext is not None
        assert ErrorClassifier is not None
        assert DynamicSemaphore is not None
        assert Engine is not None
        assert Scheduler is not None
        assert Processor is not None
        assert GenerationStats is not None
        assert EngineBackpressureAdapter is not None


if __name__ == '__main__':
    pytest.main([__file__, '-v'])
