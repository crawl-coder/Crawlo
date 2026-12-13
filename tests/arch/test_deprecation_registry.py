#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
架构守护：每个发 DeprecationWarning 的位置都登记在 docs/reference/DEPRECATION.md
（1.8.0b1 退出标准"弃用项登记 DEPRECATION.md"的反向核对）

1. 扫描 ``crawlo/`` 中所有 ``warnings.warn(..., DeprecationWarning, ...)`` 调用所在的源文件，
   必须与 ``REGISTERED`` 的键集合一致——新增弃用时须在本表与 DEPRECATION.md 同时登记；
2. ``REGISTERED`` 中每个文件的登记关键字都出现在 DEPRECATION.md 中；
3. DEPRECATION.md "守护测试"列引用的测试文件都存在；
4. schema 中 ``group='legacy'`` 的每个 ``LEGACY_*`` 开关都列在 DEPRECATION.md 的开关表中。
"""

import ast
import re
from pathlib import Path

from crawlo.settings.schema import SCHEMA

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "crawlo"
DOC = ROOT / "docs" / "reference" / "DEPRECATION.md"

# 发警告的源文件 -> DEPRECATION.md 中必须出现的登记关键字
REGISTERED = {
    "crawlo/cluster/coordinator.py": ["`crawlo.cluster.ClusterMixin`"],
    "crawlo/commands/registry.py": ["get_job_registry"],
    "crawlo/container.py": ["`crawlo.container`"],
    "crawlo/core/_module_deprecation.py": ["`crawlo.core.factories`"],
    "crawlo/core/application.py": ["default_container"],
    "crawlo/core/engine.py": [
        "crawlo.core.engine.RequestGenerationMixin",
        "Engine(dispatcher=",
    ],
    "crawlo/core/engine_distributed.py": ["DistributedCoordinator"],
    "crawlo/core/factories.py": ["`crawlo.core.factories`"],
    "crawlo/core/resource_scope.py": ["`crawlo.core.resource_scope`"],
    "crawlo/core/runtime/engine.py": ["ENABLE_CONTROLLED_REQUEST_GENERATION"],
    "crawlo/crawler_process.py": ["`crawlo.crawler_process`"],
    "crawlo/downloader/__init__.py": ["DownloaderBase.idle"],
    "crawlo/event.py": ["Subscriber(max_concurrency"],
    "crawlo/extensions/monitor/monitor_manager.py": ["get_monitor_manager"],
    "crawlo/extensions/monitor/performance_monitor.py": ["PerformanceMonitor"],
    "crawlo/extensions/monitor/redis.py": ["RedisMonitorExtension"],
    "crawlo/extensions/notifications/channels/sms.py": [
        "SmsChannel",
        "get_sms_channel",
    ],
    "crawlo/filters/interfaces.py": ["IFilter"],
    "crawlo/filters/memory_filter.py": ["MemoryFilter.requested", "MemoryFileFilter"],
    "crawlo/framework.py": ["`crawlo.framework`"],
    "crawlo/http/response.py": ["Response.xpath"],
    "crawlo/http/routing.py": ["HYBRID_DYNAMIC_URL_PATTERNS"],
    "crawlo/middleware/interfaces.py": ["`crawlo.middleware.interfaces`"],
    "crawlo/pipelines/base_pipeline.py": [
        "_on_spider_closed",
        "process_item_batched",
        "BasePipeline.create_instance",
    ],
    "crawlo/pipelines/interfaces.py": ["IPipeline"],
    "crawlo/pipelines/manager.py": ["get_dedup_pipeline_classes"],
    "crawlo/project.py": ["crawlo.project.load_class", "crawlo.project.merge_settings"],
    "crawlo/queue/backends/memory.py": ["MemoryQueue"],
    "crawlo/queue/backpressure/__init__.py": ["BackpressureMonitor"],
    "crawlo/queue/interfaces.py": ["IQueue"],
    "crawlo/queue/queue_helper.py": ["crawlo.queue.queue_helper"],
    "crawlo/queue/queue_types.py": ["QueuePriority"],
    "crawlo/settings/setting_manager.py": ["SET-09"],
    "crawlo/spider/spider.py": ["Spider.create_instance", "apply_pending_settings"],
    "crawlo/spider/stats.py": ["SpiderStatsTracker"],
    "crawlo/stats/interfaces.py": ["IStatsCollector"],
    "crawlo/utils/__init__.py": ["BatchProcessor"],
    "crawlo/utils/_compat/__init__.py": ["crawlo.utils._compat"],
    "crawlo/utils/app_state.py": ["RegistryContext.job_registry"],
    "crawlo/utils/batch/__init__.py": ["crawlo.utils.batch"],
    "crawlo/utils/concurrency/async_lock.py": ["AsyncLock"],
    "crawlo/utils/db/database_connection_pool.py": [
        "crawlo.utils.db.database_connection_pool"
    ],
    "crawlo/utils/db/mysql_helper.py": ["get_mysql_helper", "check_exists"],
    "crawlo/utils/db/pool_manager.py": ["BasePoolManager"],
    "crawlo/utils/decorators.py": ["crawlo.utils.decorators"],
    "crawlo/utils/errors/__init__.py": ["_get_global_error_handler"],
    "crawlo/utils/errors/error_handler.py": ["handle_exception"],
    "crawlo/utils/func_tools.py": ["crawlo.utils.func_tools.transform"],
    "crawlo/utils/misc.py": ["walk_modules", "ConfigUtils"],
    "crawlo/utils/redis/config.py": ["RedisConfig.get_instance"],
    "crawlo/utils/redis/keys.py": ["RedisKeyValidator"],
    "crawlo/utils/redis/pool.py": ["CrawloRedisManager", "connection_context"],
    "crawlo/utils/redis/stream_utils.py": ["crawlo.utils.redis.stream_utils"],
    "crawlo/utils/redis_cli.py": ["crawlo.utils.redis_cli"],
    "crawlo/utils/request/request.py": ["request_fingerprint"],
    "crawlo/utils/resource_manager.py": [
        "get_resource_manager",
        "cleanup_all_managers",
    ],
}


def _emitting_files():
    files = set()
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else getattr(func, "id", "")
            )
            if name != "warn":
                continue
            values = list(node.args) + [k.value for k in node.keywords]
            if any(
                isinstance(v, ast.Name) and v.id == "DeprecationWarning" for v in values
            ):
                files.add(path.relative_to(ROOT).as_posix())
    return files


def test_every_deprecation_site_is_registered():
    found = _emitting_files()
    unregistered = sorted(found - set(REGISTERED))
    stale = sorted(set(REGISTERED) - found)
    assert not unregistered, (
        "以下源文件发出 DeprecationWarning，但未在本测试 REGISTERED 与 DEPRECATION.md 中登记：\n"
        + "\n".join(unregistered)
    )
    assert not stale, (
        "以下文件已不再发 DeprecationWarning，请从 REGISTERED 删除，并核对 DEPRECATION.md：\n"
        + "\n".join(stale)
    )


def test_registered_keywords_appear_in_deprecation_doc():
    text = DOC.read_text(encoding="utf-8")
    missing = [
        f"{path}: {keyword}"
        for path, keywords in REGISTERED.items()
        for keyword in keywords
        if keyword not in text
    ]
    assert not missing, "DEPRECATION.md 缺少以下弃用项的登记：\n" + "\n".join(missing)


def test_guard_tests_referenced_in_doc_exist():
    text = DOC.read_text(encoding="utf-8")
    paths = set(re.findall(r"`(tests/[\w/]+\.py)", text))
    assert paths, "DEPRECATION.md 未引用任何守护测试，解析规则可能失效"
    missing = sorted(p for p in paths if not (ROOT / p).exists())
    assert not missing, "DEPRECATION.md 引用的测试文件不存在：\n" + "\n".join(missing)


def test_every_legacy_switch_listed():
    text = DOC.read_text(encoding="utf-8")
    switches = [name for name, s in SCHEMA.items() if s.group == "legacy"]
    assert switches
    missing = [name for name in switches if f"`{name}`" not in text]
    assert not missing, "DEPRECATION.md 的 LEGACY_* 开关表缺少：\n" + "\n".join(missing)
