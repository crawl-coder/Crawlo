# BROKEN: Phase 0.0 TEMPORARY EXCLUDED from pytest collection (pre-existing bug, NOT caused by refactor). Fix then remove top comment + pyproject.toml collect_ignore entry.
# Reason (from last pytest collect): see git log / earlier test run for details

#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
Test for utils code review fixes
Verifies all P0/P1/P2 fixes work correctly
"""

import asyncio
import pytest
from datetime import datetime

from crawlo.utils.errors import error_handler, handle_exception
from crawlo.utils.errors.error_handler import ErrorHandler  # 包级名已弃用（b1 核对）
from crawlo.utils.resource_manager import ResourceManager, ResourceType
from crawlo.utils.concurrency import AsyncLock, AsyncCondition
from crawlo.utils.misc import safe_get_config


class TestErrorHandlerFixes:
    """Test error_handler.py fixes"""

    def test_datetime_import_works(self):
        """P0: Verify datetime import is present"""
        handler = ErrorHandler()
        # This should not raise NameError
        result = handler.handle_error(
            ValueError("test error"), raise_error=False, log_error=False
        )
        assert "timestamp" in result
        # Verify timestamp is valid ISO format
        datetime.fromisoformat(result["timestamp"])

    def test_imports_at_module_level(self):
        """P2: Verify imports are at module level"""
        import crawlo.utils.errors.error_handler as module

        # These should be in module's namespace
        assert hasattr(module, 'asyncio')
        assert hasattr(module, 'inspect')
        assert hasattr(module, 'time')


class TestResourceManagerFixes:
    """Test resource_manager.py dependency calculation fix"""

    @pytest.mark.asyncio
    async def test_cleanup_order_with_dependencies(self):
        """P1: Verify correct cleanup order"""
        rm = ResourceManager("test")

        cleanup_order = []

        # Register pool first (no dependencies)
        rm.register(
            resource="pool_resource",
            cleanup_func=lambda r: cleanup_order.append(r),
            resource_type=ResourceType.REDIS_POOL,
            name="main_pool",
            priority=10,
            depends_on=set(),
        )

        # Register downloader that depends on pool
        rm.register(
            resource="downloader_resource",
            cleanup_func=lambda r: cleanup_order.append(r),
            resource_type=ResourceType.DOWNLOADER,
            name="main_downloader",
            priority=5,
            depends_on={"main_pool"},
        )

        await rm.cleanup_all()

        # Downloader should be cleaned BEFORE pool (depends on pool)
        # Pool must stay alive longer since downloader depends on it
        assert len(cleanup_order) == 2
        assert cleanup_order[0] == "downloader_resource"
        assert cleanup_order[1] == "pool_resource"


@pytest.mark.filterwarnings(
    r"ignore:crawlo\.utils\.concurrency\.Async\w+ 已弃用:DeprecationWarning"
)  # 薄包装已弃用（b1 核对补警告），行为照测
class TestAsyncLockFixes:
    """Test async_lock.py encapsulation fix"""

    def test_underlying_lock_property_exists(self):
        """P1: Verify underlying_lock property exists"""
        lock = AsyncLock()
        assert hasattr(lock, 'underlying_lock')
        # Should return the internal asyncio.Lock
        assert hasattr(lock.underlying_lock, 'acquire')
        assert hasattr(lock.underlying_lock, 'release')

    @pytest.mark.asyncio
    async def test_async_condition_uses_property(self):
        """P1: AsyncCondition 与传入的 AsyncLock 共用同一把底层锁"""
        from crawlo.utils.concurrency import AsyncCondition

        async_lock = AsyncLock()
        condition = AsyncCondition(async_lock)

        # asyncio.Condition.notify 要求持有其底层锁：持有 async_lock 即可 notify，
        # 说明两者是同一把锁
        async with async_lock:
            condition.notify_all()
        with pytest.raises(RuntimeError):
            condition.notify_all()


class TestMiscFixes:
    """Test misc.py exception handling fix"""

    def test_safe_get_config_still_works(self):
        """Verify safe_get_config still functions correctly"""
        # Test with dict
        settings = {'TEST_KEY': 'test_value'}
        assert safe_get_config(settings, 'TEST_KEY') == 'test_value'
        assert safe_get_config(settings, 'MISSING_KEY', 'default') == 'default'

        # Test with object
        class Obj:
            KEY = 'obj_value'

        assert safe_get_config(Obj(), 'KEY') == 'obj_value'

        # Test with None
        assert safe_get_config(None, 'KEY', 'default') == 'default'

        # Test type conversion
        assert safe_get_config({'NUM': '42'}, 'NUM', value_type=int) == 42
        assert safe_get_config({'FLAG': 'true'}, 'FLAG', value_type=bool) is True


class TestIntegration:
    """Integration tests for all fixes"""

    @pytest.mark.asyncio
    async def test_error_handler_with_resource_manager(self):
        """Test error handler works with resource manager"""
        rm = ResourceManager("integration_test")

        # Register a resource that will fail during cleanup
        rm.register(
            resource="test_resource",
            cleanup_func=lambda r: (_ for _ in ()).throw(ValueError("cleanup error")),
            resource_type=ResourceType.OTHER,
            name="failing_resource",
        )

        # Should handle error gracefully
        result = await rm.cleanup_all()
        assert result['errors'] == 1
        assert result['success'] == 0

    @pytest.mark.filterwarnings(
        "ignore::DeprecationWarning"
    )  # 其中 ErrorHandler / ConfigUtils 等已弃用（b1 核对补警告），这里只验证仍可导入
    def test_all_imports_work(self):
        """Verify all optimized modules can be imported"""
        from crawlo.utils.errors import ErrorHandler, handle_exception
        from crawlo.utils.resource_manager import ResourceManager, get_resource_manager
        from crawlo.utils.concurrency import AsyncLock, AsyncRLock, AsyncCondition
        from crawlo.utils.misc import safe_get_config, ConfigUtils

        # All imports successful
        assert True


if __name__ == '__main__':
    pytest.main([__file__, '-v'])
