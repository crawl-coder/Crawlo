#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""SET-09：配置命名空间收敛

- 旧名别名（``alias=True``）：值转交给新名，读取旧名得到新名的值，设置时 DeprecationWarning；
- 弃用配置（``deprecated=True``）：不生成到 default_settings，设置时告警，旧路径仍按设置生效；
- 默认组件变化：不再默认启用 ConsolePipeline / CloudflareBypassMiddleware / 三个监控扩展，FILTER_DEBUG=False；
- 监控 ``*_ENABLED`` 并入 EXTENSIONS；``DB_*`` 复用 ``MYSQL_*``；``REDIS_URL`` 优先级只在一处定义。
"""

import sys
import types
from unittest.mock import Mock

import pytest

from crawlo.settings import default_settings
from crawlo.settings.schema import ALIASES, DEPRECATED, SCHEMA
from crawlo.settings.setting_manager import SettingManager, enabled_extensions

# ---------------------------------------------------------------------------
# schema / default_settings
# ---------------------------------------------------------------------------


def test_deprecated_and_ineffective_keys_not_generated():
    generated = {k for k in dir(default_settings) if k.isupper()}
    retired = {k for k, s in SCHEMA.items() if s.deprecated or s.ineffective}
    assert not generated & retired
    assert generated == {k for k, s in SCHEMA.items() if s.generated}


def test_aliases_point_to_effective_settings():
    for old, new in ALIASES.items():
        assert SCHEMA[old].deprecated
        assert SCHEMA[new].generated, f"{old} → {new}：新名必须是有效配置"
    for name, replacement in DEPRECATED.items():
        assert replacement is None or replacement in SCHEMA, name


@pytest.mark.parametrize(
    "old, new",
    [
        ("INTERVAL", "LOG_INTERVAL"),
        ("SCHEDULER_ENABLED", "CRON_ENABLED"),
        ("SCHEDULER_JOBS", "CRON_JOBS"),
        ("SCHEDULER_MAX_CONCURRENT", "CRON_MAX_CONCURRENT"),
        ("SCHEDULER_JOB_TIMEOUT", "CRON_JOB_TIMEOUT"),
        ("DB_DEDUP_TABLE", "MYSQL_DEDUP_TABLE"),
        ("MEMORY_SCHEDULER_MAX_QUEUE_SIZE", "SCHEDULER_MAX_QUEUE_SIZE"),
        ("REDIS_SCHEDULER_MAX_QUEUE_SIZE", "SCHEDULER_MAX_QUEUE_SIZE"),
        ("REDIS_USERNAME", "REDIS_USER"),
    ],
)
def test_rename_table(old, new):
    assert ALIASES[old] == new


def test_default_component_changes():
    assert 'crawlo.pipelines.ConsolePipeline' not in default_settings.PIPELINES
    assert (
        'crawlo.middleware.CloudflareBypassMiddleware'
        not in default_settings.MIDDLEWARES
    )
    assert default_settings.FILTER_DEBUG is False
    assert default_settings.REDIS_URL is None
    assert default_settings.EXTENSIONS == [
        'crawlo.extensions.LogIntervalExtension',
        'crawlo.extensions.LogStats',
        'crawlo.extensions.CustomLoggerExtension',
        'crawlo.extensions.HealthCheckExtension',
        'crawlo.extensions.EventloopLagProbe',
    ]


# ---------------------------------------------------------------------------
# SettingManager：别名与弃用告警
# ---------------------------------------------------------------------------


def test_alias_value_moves_to_new_name_with_warning():
    with pytest.warns(DeprecationWarning, match="INTERVAL 已更名为 LOG_INTERVAL"):
        settings = SettingManager({'INTERVAL': 5})
    assert settings.get('LOG_INTERVAL') == 5
    assert settings.get('INTERVAL') == 5  # 读取旧名得到新名的值
    assert 'INTERVAL' not in settings.attributes


def test_new_name_wins_when_both_set():
    with pytest.warns(DeprecationWarning):
        settings = SettingManager({'SCHEDULER_ENABLED': False, 'CRON_ENABLED': True})
    assert settings.get_bool('CRON_ENABLED') is True


def test_set_old_name_updates_new_name():
    settings = SettingManager()
    with pytest.warns(DeprecationWarning, match="CRON_JOB_TIMEOUT"):
        settings.set('SCHEDULER_JOB_TIMEOUT', 10)
    assert settings.get_int('CRON_JOB_TIMEOUT') == 10


def test_new_names_do_not_warn(recwarn):
    SettingManager({'LOG_INTERVAL': 5, 'CRON_ENABLED': True, 'REDIS_URL': None})
    assert not [w for w in recwarn if issubclass(w.category, DeprecationWarning)]


def test_deprecated_key_still_stored_with_warning():
    with pytest.warns(DeprecationWarning, match="LOG_RETENTION_DAYS 已弃用"):
        settings = SettingManager({'LOG_RETENTION_DAYS': 3})
    assert settings.get_int('LOG_RETENTION_DAYS') == 3


def test_unset_deprecated_key_falls_back_to_schema_default():
    settings = SettingManager()
    assert 'BACKPRESSURE_RATIO' not in settings
    assert settings.get('BACKPRESSURE_RATIO') == 0.75


# ---------------------------------------------------------------------------
# 监控开关并入 EXTENSIONS
# ---------------------------------------------------------------------------


def test_monitors_not_enabled_by_default():
    names = [p.rsplit('.', 1)[-1] for p in enabled_extensions(SettingManager())]
    assert 'MemoryMonitorExtension' not in names
    assert 'HealthCheckExtension' in names


def test_listing_extension_enables_it():
    settings = SettingManager(
        {'EXTENSIONS': ['crawlo.extensions.MemoryMonitorExtension']}
    )
    assert 'crawlo.extensions.MemoryMonitorExtension' in enabled_extensions(settings)


def test_legacy_enabled_switch_true_adds_extension():
    with pytest.warns(DeprecationWarning, match="MEMORY_MONITOR_ENABLED"):
        settings = SettingManager({'MEMORY_MONITOR_ENABLED': True})
    assert 'crawlo.extensions.MemoryMonitorExtension' in enabled_extensions(settings)


def test_legacy_enabled_switch_false_removes_extension():
    with pytest.warns(DeprecationWarning, match="HEALTH_CHECK_ENABLED"):
        settings = SettingManager({'HEALTH_CHECK_ENABLED': False})
    names = [p.rsplit('.', 1)[-1] for p in enabled_extensions(settings)]
    assert 'HealthCheckExtension' not in names


def test_listed_monitor_extension_is_created():
    from crawlo.extensions.monitor.memory import MemoryMonitorExtension

    crawler = Mock()
    crawler.settings = SettingManager()
    # 列入 EXTENSIONS 即启用：create_instance 不再看 *_ENABLED（SET-09）
    assert isinstance(
        MemoryMonitorExtension.create_instance(crawler), MemoryMonitorExtension
    )


# ---------------------------------------------------------------------------
# DB_* 复用 MYSQL_*
# ---------------------------------------------------------------------------


def _dedup_pipeline(monkeypatch, values):
    monkeypatch.setitem(sys.modules, "asyncmy", types.ModuleType("asyncmy"))
    monkeypatch.delitem(sys.modules, "crawlo.pipelines.dedup.mysql", raising=False)
    from crawlo.pipelines.dedup.mysql import MySQLDedupPipeline

    crawler = Mock()
    crawler.settings = SettingManager(values)
    crawler.spider = types.SimpleNamespace(name="probe", custom_settings={})
    return MySQLDedupPipeline.from_crawler(crawler)


def test_mysql_dedup_reuses_mysql_settings(monkeypatch):
    pipeline = _dedup_pipeline(
        monkeypatch, {'MYSQL_HOST': 'db.local', 'MYSQL_DB': 'items'}
    )
    assert pipeline.db_config['host'] == 'db.local'
    assert pipeline.db_config['db'] == 'items'
    assert pipeline.table_name == 'item_fingerprints'


def test_mysql_dedup_explicit_db_keys_still_win(monkeypatch):
    with pytest.warns(DeprecationWarning, match="DB_HOST"):
        pipeline = _dedup_pipeline(
            monkeypatch, {'MYSQL_HOST': 'db.local', 'DB_HOST': 'dedup.local'}
        )
    assert pipeline.db_config['host'] == 'dedup.local'


# ---------------------------------------------------------------------------
# REDIS_URL 为主
# ---------------------------------------------------------------------------


def test_redis_url_wins_over_parts():
    from crawlo.utils.redis.config import redis_url_from_settings

    settings = SettingManager(
        {'REDIS_URL': 'redis://r1:6380/2', 'REDIS_HOST': 'ignored'}
    )
    assert redis_url_from_settings(settings) == 'redis://r1:6380/2'


def test_redis_url_built_from_parts():
    from crawlo.utils.redis.config import redis_url_from_settings

    settings = SettingManager(
        {
            'REDIS_HOST': 'r2',
            'REDIS_PORT': 6390,
            'REDIS_PASSWORD': 'p@ss',
            'REDIS_DB': 3,
        }
    )
    assert redis_url_from_settings(settings) == 'redis://:p%40ss@r2:6390/3'
    assert redis_url_from_settings({}) == 'redis://127.0.0.1:6379/0'


# ---------------------------------------------------------------------------
# 队列上限只由 SCHEDULER_MAX_QUEUE_SIZE 决定
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("prefix", ["REDIS", "MEMORY", ""])
def test_queue_size_from_single_key(prefix):
    from crawlo.queue.config import backpressure_config

    settings = SettingManager({'SCHEDULER_MAX_QUEUE_SIZE': 1234})
    assert backpressure_config(settings, prefix)['max_queue_size'] == 1234


def test_redis_queue_size_alias():
    from crawlo.queue.config import backpressure_config

    with pytest.warns(DeprecationWarning, match="REDIS_SCHEDULER_MAX_QUEUE_SIZE"):
        settings = SettingManager({'REDIS_SCHEDULER_MAX_QUEUE_SIZE': 777})
    assert backpressure_config(settings, 'REDIS')['max_queue_size'] == 777


def test_legacy_backpressure_keys_keep_previous_defaults():
    from crawlo.queue.config import backpressure_config

    cfg = backpressure_config(SettingManager(), 'MEMORY')
    assert (
        cfg['backpressure_ratio'] == 0.5
    )  # MEMORY_BACKPRESSURE_RATIO 的 schema 默认值
    with pytest.warns(DeprecationWarning, match="BACKPRESSURE_RATIO"):
        settings = SettingManager({'BACKPRESSURE_RATIO': 0.9})
    assert backpressure_config(settings, 'MEMORY')['backpressure_ratio'] == 0.9
