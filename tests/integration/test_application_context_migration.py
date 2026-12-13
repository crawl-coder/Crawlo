#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
ApplicationContext 完整迁移验证测试
验证 Phase 0-4 所有改动
"""

import dataclasses
import threading
import pytest
from crawlo.core.application import (
    get_global_context,
    reset_global_context,
    set_global_context,
    ApplicationContext,
)

pytestmark = pytest.mark.filterwarnings(
    "ignore:crawlo\\.core\\..*已弃用:DeprecationWarning"
)  # 本文件测试的就是已弃用的组件注册表（BOOT-04）


class TestPhase0_Infrastructure:
    """Phase 0: 基础设施加固"""

    def test_dcl_thread_safety(self):
        """测试 DCL 线程安全（风险 R2）"""
        contexts = []

        def create_in_thread():
            contexts.append(get_global_context())

        threads = [threading.Thread(target=create_in_thread) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        # 所有线程应获取到同一个实例
        assert all(c is contexts[0] for c in contexts), (
            "DCL failed: multiple instances created"
        )

    def test_reset_isolation(self):
        """测试 reset 隔离"""
        ctx1 = get_global_context()
        reset_global_context()
        ctx2 = get_global_context()
        assert ctx1 is not ctx2, "reset should create new instance"

    def test_spider_registry_sync(self):
        """测试 SpiderMeta 方案 A（风险 R1）"""
        from crawlo.spider.spider import (
            _DEFAULT_SPIDER_REGISTRY,
            get_global_spider_registry,
        )

        reset_global_context()

        # 首次调用同步到 ctx（返回副本，内容应与模块 dict 一致）
        ctx_registry = get_global_spider_registry()
        assert sorted(ctx_registry.keys()) == sorted(_DEFAULT_SPIDER_REGISTRY.keys()), (
            "Should contain same spider names"
        )

    def test_context_fields_complete(self):
        """测试 ApplicationContext 字段完整性"""
        ctx = get_global_context()

        # Phase 1: 核心注册表（RegistryContext）
        assert hasattr(ctx.registries, 'component_registry')
        assert hasattr(ctx.registries, 'initializer_registry')
        assert hasattr(ctx.registries, 'spider_registry')
        # job_registry 字段保留但已弃用（b1 核对补警告），只核对字段存在、不读取
        assert 'job_registry' in {f.name for f in dataclasses.fields(ctx.registries)}
        assert hasattr(ctx.registries, 'framework')

        # Phase 2: 框架管理器（RuntimeContext）
        # 注：LogManager 按 Phase 4 计划保持 SingletonMeta 独立（进程级资源），
        # 不迁入 ctx，故不在此断言。
        assert hasattr(ctx.runtime, 'error_handler_instance')
        assert hasattr(ctx.runtime, 'performance_monitor')
        assert hasattr(ctx.runtime, 'resource_managers')
        assert hasattr(ctx.runtime, '_monitor_manager')

        # Phase 3: Bot 通知（NotificationContext）
        assert hasattr(ctx.notifications, 'notifier')
        assert hasattr(ctx.notifications, 'notifier_lock')
        assert hasattr(ctx.notifications, 'notification_handler')
        assert hasattr(ctx.notifications, 'template_manager')
        assert hasattr(ctx.notifications, 'deduplicator')
        assert hasattr(ctx.notifications, 'dingtalk_channel')
        assert hasattr(ctx.notifications, 'feishu_channel')

        # Phase 4: MCP/工具（RuntimeContext）
        assert hasattr(ctx.runtime, 'quick_fetcher')
        assert hasattr(ctx.runtime, 'mcp_fetcher')
        assert hasattr(ctx.runtime, 'redis_manager')
        assert hasattr(ctx.runtime, 'connection_pools')


class TestPhase1_CoreRegistries:
    """Phase 1: 核心注册表"""

    def test_component_registry(self):
        """测试 ComponentRegistry 迁移"""
        from crawlo.core.component_registry import get_component_registry

        reset_global_context()
        registry = get_component_registry()
        assert registry is not None
        assert hasattr(registry, 'register')

    def test_initializer_registry(self):
        """测试 InitializerRegistry 迁移"""
        from crawlo.core.application import get_global_registry

        reset_global_context()
        registry = get_global_registry()
        assert registry is not None

    def test_job_registry(self):
        """测试 JobRegistry 迁移"""
        from crawlo.commands.registry import default_job_registry

        reset_global_context()
        registry = default_job_registry()
        assert registry is not None

    def test_framework(self):
        """测试 CrawloFramework 迁移"""
        from crawlo.crawler import get_framework

        reset_global_context()
        framework = get_framework()
        assert framework is not None


class TestPhase2_FrameworkManagers:
    """Phase 2: 框架管理器"""

    def test_log_manager(self):
        """测试 LogManager 迁移"""
        from crawlo.logging.manager import configure

        reset_global_context()
        # configure 应该能正常调用
        assert callable(configure)

    def test_monitor_manager(self):
        """测试 MonitorManager 迁移"""
        from crawlo.extensions.monitor.monitor_manager import get_monitor_manager

        reset_global_context()
        with pytest.warns(DeprecationWarning, match="MonitorManager"):  # EXT-03 起弃用
            manager = get_monitor_manager()
        assert manager is not None

    def test_error_handler(self):
        """测试 ErrorHandler 迁移"""
        from crawlo.utils.errors.error_handler import _get_global_error_handler

        reset_global_context()
        handler = _get_global_error_handler()
        assert handler is not None
        assert hasattr(handler, 'handle_error')

    @pytest.mark.filterwarnings(
        r"ignore:PerformanceMonitor 已弃用:DeprecationWarning"
    )  # PerformanceMonitor 已弃用（b1 核对补警告），状态落点照测
    def test_performance_monitor(self):
        """测试 PerformanceMonitor 迁移"""
        from crawlo.extensions.monitor.performance_monitor import (
            _get_performance_monitor,
        )

        reset_global_context()
        monitor = _get_performance_monitor()
        assert monitor is not None


class TestPhase3_BotNotification:
    """Phase 3: Bot 通知模块"""

    def test_notifier(self):
        """测试 NotificationDispatcher 迁移"""
        from crawlo.extensions.notifications.core.notifier import get_notifier

        reset_global_context()
        notifier = get_notifier()
        assert notifier is not None

    def test_deduplicator(self):
        """测试 MessageDeduplicator 迁移"""
        from crawlo.extensions.notifications.utils.deduplicator import get_deduplicator

        reset_global_context()
        dedup = get_deduplicator()
        assert dedup is not None

    def test_template_manager(self):
        """测试 MessageTemplateManager 迁移"""
        from crawlo.extensions.notifications.templates.manager import (
            get_template_manager,
        )

        reset_global_context()
        manager = get_template_manager()
        assert manager is not None

    def test_notification_handler(self):
        """测试 CrawlerNotificationHandler 迁移"""
        from crawlo.extensions.notifications.core.handlers import (
            get_notification_handler,
        )

        reset_global_context()
        handler = get_notification_handler()
        assert handler is not None


class TestPhase4_MCPTools:
    """Phase 4: MCP/工具类"""

    def test_quick_fetcher(self):
        """测试 QuickFetcher 迁移"""
        from crawlo.mcp.quick_fetcher import get_fetcher

        reset_global_context()
        fetcher = get_fetcher()
        assert fetcher is not None

    def test_redis_manager(self):
        """测试 GlobalRedisManager 迁移"""
        from crawlo.utils.redis.pool import get_redis_manager

        reset_global_context()
        # get_redis_manager 已弃用（b1 核对补警告），状态仍存于 RuntimeContext
        with pytest.warns(DeprecationWarning, match='get_redis_manager'):
            manager = get_redis_manager()
        assert manager is not None


class TestIntegration:
    """集成测试"""

    def test_full_import(self):
        """测试完整导入链"""
        import crawlo.crawler

        assert crawlo.crawler is not None

    def test_multiple_reset_cycles(self):
        """测试多次 reset 循环"""
        for i in range(5):
            reset_global_context()
            ctx = get_global_context()
            assert ctx is not None
            assert ctx.id is not None

    def test_context_cleanup(self):
        """测试上下文清理"""
        ctx = get_global_context()
        ctx.add_resource("test_resource")
        assert "test_resource" in ctx.runtime.resources

        ctx.remove_resource("test_resource")
        assert "test_resource" not in ctx.runtime.resources


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
