#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
TEST-11 开关矩阵：LEGACY_STATS_PREFIXED_KEYS 新旧两种取值的行为用例（STAT-01）

- False（默认）：``get_stats()`` 返回原始键名（``item_successful_count``）；
- True（1.7.4 行为）：返回带 ``STATS_PREFIX`` 前缀的键名（``crawlo:item_successful_count``）。
"""

from crawlo.settings.setting_manager import SettingManager
from crawlo.stats.backends import StatsBackendFactory


def _stats(**overrides):
    settings = SettingManager(
        {'STATS_BACKEND': 'memory', 'STATS_PREFIX': 'crawlo', **overrides}
    )
    backend = StatsBackendFactory.from_settings(settings)
    backend.inc_value('item_successful_count')
    backend.inc_value('item_successful_count')
    return backend.get_stats()


def test_new_false_returns_raw_keys():
    assert _stats(LEGACY_STATS_PREFIXED_KEYS=False) == {'item_successful_count': 2}


def test_old_true_returns_prefixed_keys():
    assert _stats(LEGACY_STATS_PREFIXED_KEYS=True) == {
        'crawlo:item_successful_count': 2
    }
