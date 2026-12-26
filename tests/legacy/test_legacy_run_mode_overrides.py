#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
TEST-11 开关矩阵：LEGACY_RUN_MODE_OVERRIDES 新旧两种取值的行为用例（BOOT-B8）

settings.py 中 ``RUN_MODE = 'distributed'`` 并显式写出 FILTER_CLASS / QUEUE_TYPE：

- False（1.8 默认）：预设只填补未显式设置的键，用户值保留；
- True（1.7 行为）：预设无条件覆盖 QUEUE_TYPE / FILTER_CLASS / DEFAULT_DEDUP_PIPELINE。
"""

import sys
import uuid

import pytest

from crawlo.settings import loader

BODY = (
    "RUN_MODE = 'distributed'\n"
    "QUEUE_TYPE = 'redis'\n"
    "FILTER_CLASS = 'myproj.filters.MyFilter'\n"
)


@pytest.fixture
def load(tmp_path, monkeypatch):
    monkeypatch.delenv(loader.ENV_SETTINGS_MODULE, raising=False)
    monkeypatch.delenv(loader.ENV_LEGACY_ROOT_SEARCH, raising=False)
    script_dir = tmp_path / 'bin'
    script_dir.mkdir()
    monkeypatch.setattr(sys, 'argv', [str(script_dir / 'run.py')])
    monkeypatch.chdir(tmp_path)

    def _load(legacy):
        pkg = f'legacy_rmo_{uuid.uuid4().hex[:8]}'
        (tmp_path / pkg).mkdir()
        (tmp_path / pkg / '__init__.py').write_text('')
        (tmp_path / pkg / 'settings.py').write_text(
            f"PROJECT_NAME = '{pkg}'\nLOG_LEVEL = 'ERROR'\n"
            f"LEGACY_RUN_MODE_OVERRIDES = {legacy!r}\n" + BODY
        )
        (tmp_path / 'crawlo.cfg').write_text(f'[settings]\ndefault = {pkg}.settings\n')

        from crawlo.project import _load_project_settings

        return _load_project_settings()

    return _load


def test_default_false_keeps_explicit_settings(load):
    settings = load(False)

    assert settings.get('QUEUE_TYPE') == 'redis'
    assert settings.get('FILTER_CLASS') == 'myproj.filters.MyFilter'
    # 未显式设置的键仍取预设（与实际队列类型匹配）
    assert (
        settings.get('DEFAULT_DEDUP_PIPELINE') == 'crawlo.pipelines.RedisDedupPipeline'
    )


def test_legacy_true_preset_overrides_explicit_settings(load):
    settings = load(True)

    assert settings.get('QUEUE_TYPE') == 'redis_stream'
    assert settings.get('FILTER_CLASS') == 'crawlo.filters.AioRedisFilter'
    assert (
        settings.get('DEFAULT_DEDUP_PIPELINE') == 'crawlo.pipelines.RedisDedupPipeline'
    )


def test_legacy_true_runtime_switch_keeps_only_runtime_keys():
    """True 时运行时切换 RUN_MODE 也按旧语义：只有 crawl(settings=) 中的键保留"""
    from crawlo.crawler import CrawlerProcess
    from crawlo.settings.setting_manager import SettingManager

    base = SettingManager({'FILTER_CLASS': 'my.F', 'LEGACY_RUN_MODE_OVERRIDES': True})
    merged = CrawlerProcess(base)._merge_settings(
        {'RUN_MODE': 'distributed', 'DEFAULT_DEDUP_PIPELINE': 'my.D'}
    )
    assert merged.get('QUEUE_TYPE') == 'redis_stream'
    assert merged.get('FILTER_CLASS') == 'crawlo.filters.AioRedisFilter'
    assert merged.get('DEFAULT_DEDUP_PIPELINE') == 'my.D'
