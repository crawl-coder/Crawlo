#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
1.8.0b1 退出核对：方案第 5 节"未实施 / 部分完成"行补发的弃用警告

每项两条断言：旧接口照常可用并发出 ``DeprecationWarning``；替代接口（或框架内部路径）不告警
（``pyproject.toml`` 全局 ``error::DeprecationWarning``，未预期的警告会直接让用例失败）。
登记见 docs/reference/DEPRECATION.md 第 1 节，发警告的源文件由
``tests/arch/test_deprecation_registry.py`` 守护。
"""

import asyncio
import importlib
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest


def _fresh_import(name):
    sys.modules.pop(name, None)
    return importlib.import_module(name)


# ---------------------------------------------------------------- 5.1 核心


@pytest.mark.parametrize(
    "name, module",
    [
        ("RequestGenerationMixin", "crawlo.core.engine_generation"),
        ("RequestDispatcher", "crawlo.core.engine_dispatch"),
        ("DistributedCoordinator", "crawlo.core.engine_distributed"),
        ("EngineBackpressureAdapter", "crawlo.core.engine_helpers"),
        ("GenerationStats", "crawlo.core.engine_helpers"),
        ("safe_queue_size", "crawlo.core.engine_helpers"),
        ("has_pending_enqueues", "crawlo.core.engine_helpers"),
    ],
)
def test_core_engine_internal_names_warn_and_forward(name, module):
    import crawlo.core.engine as engine_mod

    with pytest.warns(DeprecationWarning, match=f"crawlo.core.engine.{name}"):
        obj = getattr(engine_mod, name)
    assert obj is getattr(importlib.import_module(module), name)
    # 替代：引擎本身与 resolve_start_requests 等仍是普通模块属性，不告警
    assert engine_mod.Engine.__name__ == "Engine"
    assert callable(engine_mod.resolve_start_requests)


def test_core_engine_star_import_does_not_warn():
    namespace = {}
    exec("from crawlo.core.engine import *", namespace)  # noqa: S102
    assert "Engine" in namespace and "RequestGenerationMixin" not in namespace


def _engine_crawler():
    crawler = Mock()
    crawler.settings = Mock()
    crawler.settings.get = Mock(side_effect=lambda key, default=None: default)
    crawler.settings.get_int = Mock(side_effect=lambda key, default=0: default)
    crawler.settings.get_float = Mock(side_effect=lambda key, default=0.0: default)
    crawler.settings.get_bool = Mock(side_effect=lambda key, default=False: default)
    return crawler


def test_engine_dispatcher_and_distributed_params_warn_but_still_apply():
    from crawlo.core.engine import Engine
    from tests.fixtures.engine_components import DummyDispatcher, DummyDistributed

    crawler = _engine_crawler()
    dispatcher = DummyDispatcher(crawler)
    with pytest.warns(DeprecationWarning, match="dispatcher=") as record:
        engine = Engine(crawler, dispatcher=dispatcher)
    assert engine._dispatcher is dispatcher  # 行为不变
    assert record[0].filename == __file__  # stacklevel 指向调用方

    distributed = DummyDistributed(crawler)
    with pytest.warns(DeprecationWarning, match="distributed="):
        engine = Engine(crawler, distributed=distributed)
    assert engine._cluster_node.legacy_coordinator is distributed


def test_engine_dispatcher_cls_does_not_warn():
    from crawlo.core.engine import Engine
    from tests.fixtures.engine_components import DummyDispatcher

    engine = Engine(_engine_crawler(), dispatcher_cls=DummyDispatcher)
    assert isinstance(engine._dispatcher, DummyDispatcher)


def test_resource_scope_module_warns_and_forwards():
    import crawlo.core._resource_scope as impl
    import crawlo.core.resource_scope as shim

    for name in ("ResourceScope", "WeakBound", "shared_resource_scope"):
        with pytest.warns(DeprecationWarning, match="crawlo.core.resource_scope"):
            assert getattr(shim, name) is getattr(impl, name)
    with pytest.raises(AttributeError):
        shim.no_such_name  # noqa: B018


def test_registry_context_job_registry_warns():
    from crawlo.utils.app_state import RegistryContext

    ctx = RegistryContext()  # 构造不告警（默认 None）
    repr(ctx)  # repr / == 不读取弃用字段
    assert ctx == RegistryContext()
    with pytest.warns(DeprecationWarning, match="job_registry"):
        assert ctx.job_registry is None
    with pytest.warns(DeprecationWarning, match="job_registry"):
        ctx.job_registry = object()


def test_default_job_registry_does_not_warn():
    from crawlo.commands.registry import default_job_registry

    assert default_job_registry() is default_job_registry()


# ---------------------------------------------------------------- 5.2 爬虫 / 中间件


def test_spider_create_instance_and_apply_pending_settings_warn():
    from crawlo.settings.setting_manager import SettingManager
    from crawlo.spider import Spider

    class _S(Spider):
        name = "b1_backfill_spider"
        custom_settings = {"CONCURRENCY": 3}

    crawler = SimpleNamespace(settings=SettingManager(), stats=None)
    with pytest.warns(DeprecationWarning, match="create_instance"):
        spider = _S.create_instance(crawler)
    assert spider.crawler is crawler
    with pytest.warns(DeprecationWarning, match="apply_pending_settings"):
        spider.apply_pending_settings()
    assert crawler.settings.get_int("CONCURRENCY") == 3
    # 替代：直接构造不告警
    assert isinstance(_S(), _S)


def test_spider_stats_tracker_warns():
    from crawlo.spider import SpiderStatsTracker

    with pytest.warns(DeprecationWarning, match="SpiderStatsTracker"):
        tracker = SpiderStatsTracker("s")
    assert tracker.spider_name == "s"


def test_middleware_interfaces_module_warns():
    with pytest.warns(DeprecationWarning, match="crawlo.middleware.interfaces"):
        module = _fresh_import("crawlo.middleware.interfaces")
    assert hasattr(module, "IMiddleware")
    from crawlo.middleware import BaseMiddleware  # 替代，不告警

    assert BaseMiddleware is not None


# ---------------------------------------------------------------- 5.3 管道


def test_ipipeline_warns_on_access():
    import crawlo.pipelines.interfaces as interfaces

    with pytest.warns(DeprecationWarning, match="IPipeline"):
        cls = interfaces.IPipeline
    assert cls is interfaces._IPipeline
    assert "IPipeline" not in interfaces.__all__


def test_pipeline_create_instance_warns_and_delegates():
    from crawlo.pipelines.base_pipeline import BasePipeline

    class _P(BasePipeline):
        @classmethod
        def from_crawler(cls, crawler):
            obj = cls()
            obj.crawler = crawler
            return obj

        async def process_item(self, item, spider, **kwargs):
            return item

    with pytest.warns(DeprecationWarning, match="create_instance"):
        pipe = _P.create_instance("c")
    assert pipe.crawler == "c"
    assert _P.from_crawler("c").crawler == "c"  # 替代不告警


def test_get_dedup_pipeline_classes_alias_warns():
    import crawlo.pipelines.manager as manager

    with pytest.warns(DeprecationWarning, match="get_dedup_pipeline_classes"):
        alias = manager.get_dedup_pipeline_classes
    assert alias is manager.get_all_dedup_pipeline_classes
    assert manager.get_all_dedup_pipeline_classes()  # 替代不告警


# ---------------------------------------------------------------- 5.4 扩展与通知


def test_redis_monitor_extension_warns_on_construction():
    from crawlo.extensions.monitor.redis import RedisMonitorExtension
    from crawlo.settings.setting_manager import SettingManager

    crawler = MagicMock()
    crawler.settings = SettingManager()
    with pytest.warns(DeprecationWarning, match="RedisMonitorExtension"):
        RedisMonitorExtension(crawler)


def test_memory_monitor_extension_does_not_warn():
    from crawlo.extensions.monitor.memory import MemoryMonitorExtension
    from crawlo.settings.setting_manager import SettingManager

    crawler = MagicMock()
    crawler.settings = SettingManager()
    MemoryMonitorExtension(crawler)


def test_performance_monitor_warns_on_construction():
    from crawlo.extensions.monitor.performance_monitor import PerformanceMonitor

    with pytest.warns(DeprecationWarning, match="PerformanceMonitor"):
        monitor = PerformanceMonitor("b1")
    assert monitor.metrics["cpu_usage"] == []


def test_sms_channel_send_and_getter_warn_but_internal_registration_does_not():
    from crawlo.core.application import reset_global_context
    from crawlo.extensions.notifications.channels import sms
    from crawlo.extensions.notifications.core.models import (
        NotificationMessage,
        NotificationType,
    )
    from crawlo.extensions.notifications.core.notifier import get_notifier

    reset_global_context()
    try:
        get_notifier()  # 框架内部注册短信渠道，不告警
        with pytest.warns(DeprecationWarning, match="get_sms_channel"):
            channel = sms.get_sms_channel()
        assert channel is sms._sms_channel()
        message = NotificationMessage(
            channel="sms",
            notification_type=NotificationType.ALERT,
            title="t",
            content="c",
        )
        with pytest.warns(DeprecationWarning, match="SmsChannel"):
            response = channel.send(message)
        assert not response.success
    finally:
        reset_global_context()


# ---------------------------------------------------------------- 5.5 工具库


@pytest.mark.parametrize(
    "factory, name",
    [
        (lambda m: m.AsyncLock(), "AsyncLock"),
        (lambda m: m.AsyncSemaphore(2), "AsyncSemaphore"),
        (lambda m: m.AsyncEvent(), "AsyncEvent"),
        (lambda m: m.AsyncCondition(), "AsyncCondition"),
    ],
)
def test_async_wrappers_warn_once(factory, name):
    import crawlo.utils.concurrency as conc

    with pytest.warns(DeprecationWarning, match=name) as record:
        factory(conc)
    assert len(record) == 1  # AsyncCondition 内部建锁不重复告警
    assert record[0].filename == __file__


def test_async_rlock_does_not_warn():
    from crawlo.utils.concurrency import AsyncRLock

    AsyncRLock()


def test_redis_pool_legacy_entrypoints_warn():
    from crawlo.core.application import reset_global_context
    from crawlo.utils.redis import pool

    reset_global_context()
    try:
        with pytest.warns(DeprecationWarning, match="CrawloRedisManager"):
            pool.CrawloRedisManager("c1")
        with pytest.warns(DeprecationWarning, match="get_isolated_redis_pool"):
            isolated = pool.get_isolated_redis_pool("c1", "redis://127.0.0.1:1/0")
        assert isinstance(isolated, pool.RedisConnectionPool)
        with pytest.warns(DeprecationWarning, match="get_redis_manager"):
            manager = pool.get_redis_manager()
        assert isinstance(manager, pool.GlobalRedisManager)
        # 替代不告警
        assert isinstance(
            pool.get_redis_pool("redis://127.0.0.1:1/0", shared=False),
            pool.RedisConnectionPool,
        )
    finally:
        reset_global_context()


async def test_redis_connection_context_warns():
    from crawlo.utils.redis.pool import RedisConnectionPool

    redis_pool = RedisConnectionPool("redis://127.0.0.1:1/0")
    sentinel = object()

    async def _fake_get_connection():
        return sentinel

    redis_pool.get_connection = _fake_get_connection
    with pytest.warns(DeprecationWarning, match="connection_context") as record:
        async with redis_pool.connection_context() as conn:
            assert conn is sentinel
    assert record[0].filename == __file__


def test_redis_key_validator_series_warn_and_key_manager_does_not():
    from crawlo.utils.redis import keys

    key = "crawlo:p:queue:requests"
    with pytest.warns(DeprecationWarning, match="RedisKeyValidator"):
        assert keys.RedisKeyValidator().validate_key_naming(key, "p")
    with pytest.warns(DeprecationWarning, match="validate_redis_key_naming"):
        assert keys.validate_redis_key_naming(key, "p")
    with pytest.warns(DeprecationWarning, match="validate_multiple_redis_keys"):
        assert keys.validate_multiple_redis_keys([key], "p") == (True, [])
    with pytest.warns(DeprecationWarning, match="print_validation_report"):
        keys.print_validation_report([key], "p")
    # 替代：RedisKeyManager 生成键（内部校验不告警）；get_redis_key_info 未弃用
    manager = keys.RedisKeyManager("p", "s")
    assert manager.get_requests_queue_key().startswith("crawlo:p:s:")
    assert keys.get_redis_key_info(key)["valid"]


def test_redis_config_singletons_warn_but_keep_caching():
    from crawlo.utils.redis import config

    config.RedisConfig.clear_instances()
    try:
        with pytest.warns(DeprecationWarning, match="get_instance"):
            first = config.RedisConfig.get_instance(host="h1")
        with pytest.warns(DeprecationWarning, match="create_redis_config"):
            assert config.create_redis_config(host="h1") is first  # 缓存行为不变
        with pytest.warns(DeprecationWarning, match="redis_url_to_config"):
            assert config.redis_url_to_config("redis://h1:6379/0") is first
        # 替代不告警
        assert config.RedisConfig.from_url("redis://h1:6379/0").host == "h1"
        assert config.RedisConfig(host="h1") is not first
    finally:
        config.RedisConfig.clear_instances()


def test_stream_utils_shim_warns_and_forwards():
    from crawlo.utils.redis import _stream

    shim = _fresh_import("crawlo.utils.redis.stream_utils")  # 导入本身不告警
    with pytest.warns(DeprecationWarning, match="stream_utils.stream_read"):
        assert shim.stream_read is _stream.stream_read
    with pytest.raises(AttributeError):
        shim._private_helper  # noqa: B018


def test_base_pool_manager_subclass_warns():
    from crawlo.utils.db import BasePoolManager

    with pytest.warns(DeprecationWarning, match="BasePoolManager") as record:

        class _Mgr(BasePoolManager):
            _POOL_TYPE = "b1"

    assert record[0].filename == __file__


def test_database_connection_pool_module_warns():
    with pytest.warns(DeprecationWarning, match="database_connection_pool"):
        module = _fresh_import("crawlo.utils.db.database_connection_pool")
    assert callable(module.get_database_pool_stats)


def test_config_utils_warns_and_internal_alias_does_not():
    import crawlo.utils.misc as misc

    with pytest.warns(DeprecationWarning, match="ConfigUtils"):
        cls = misc.ConfigUtils
    assert cls is misc._ConfigUtils
    assert misc.safe_get_config({"A": "1"}, "A", 0, int) == 1  # 1.8 不弃用


def test_walk_modules_and_misc_iter_spider_classes_warn():
    import crawlo.utils.misc as misc
    from crawlo.spider.loader import iter_spider_classes

    with pytest.warns(DeprecationWarning, match="walk_modules"):
        modules = misc.walk_modules("crawlo.utils.errors")
    assert next(iter(modules)).__name__ == "crawlo.utils.errors"
    with pytest.warns(DeprecationWarning, match="iter_spider_classes"):
        assert misc.iter_spider_classes is iter_spider_classes


async def test_func_tools_transform_warns_at_call():
    from crawlo.utils.func_tools import transform

    def _gen():
        yield 1

    with pytest.warns(DeprecationWarning, match="transform"):
        agen = transform(_gen(), None)
    assert [x async for x in agen] == [1]


def test_resource_manager_getters_warn():
    from crawlo.core.application import reset_global_context
    from crawlo.utils import resource_manager as rm

    reset_global_context()
    try:
        with pytest.warns(DeprecationWarning, match="get_resource_manager"):
            manager = rm.get_resource_manager("b1")
        assert isinstance(manager, rm.ResourceManager)
        with pytest.warns(DeprecationWarning, match="cleanup_all_managers"):
            asyncio.run(rm.cleanup_all_managers())
        rm.ResourceManager("own")  # 替代不告警
    finally:
        reset_global_context()


def test_error_handler_package_names_warn():
    import crawlo.utils.errors as errors
    from crawlo.utils.errors import error_handler

    with pytest.warns(DeprecationWarning, match="crawlo.utils.errors.ErrorHandler"):
        assert errors.ErrorHandler is error_handler.ErrorHandler
    with pytest.warns(DeprecationWarning, match="_get_global_error_handler"):
        assert (
            errors._get_global_error_handler is error_handler._get_global_error_handler
        )
    # ErrorContext / DetailedException 未弃用
    assert errors.ErrorContext is not None and errors.DetailedException is not None


# ---------------------------------------------------------------- 5.6 命令行


def test_dead_letter_omitted_target_prints_notice(capsys):
    from crawlo.commands.dead_letter import _resolve_target

    assert _resolve_target(None, None) == ("default", "default")
    assert "省略 <project> <spider> 已弃用" in capsys.readouterr().err
    assert _resolve_target("p", "s") == ("p", "s")
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize(
    "module, name",
    [
        ("crawlo.core.resource_scope", "ResourceScope"),
        ("crawlo.utils.redis.stream_utils", "stream_read"),
    ],
)
def test_star_import_of_forwarding_modules_keeps_names(module, name):
    """转发模块保留 __all__：星号导入仍拿到 1.7 的名字（并告警），而不是静默为空"""
    namespace: dict = {}
    with pytest.warns(DeprecationWarning):
        exec(f"from {module} import *", namespace)
    assert name in namespace
