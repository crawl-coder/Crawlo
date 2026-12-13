#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""BOOT-B8 / BOOT-B19：RUN_MODE 预设只填补未显式设置的键；运行时改写 RUN_MODE 时补齐该模式预设

- BOOT-B8：standalone / distributed 预设不再覆盖 settings.py 中显式写出的
  QUEUE_TYPE / FILTER_CLASS / DEFAULT_DEDUP_PIPELINE（与 auto 一致）；
- BOOT-B19：``crawl(settings={'RUN_MODE': 'distributed'})`` / ``Spider.custom_settings``
  写 RUN_MODE 时，进程层合并后按同样规则套用该模式预设。
"""

import sys
import uuid

import pytest

from crawlo.settings import loader
from crawlo.settings.setting_manager import SettingManager

REDIS_FILTER = 'crawlo.filters.AioRedisFilter'
MEMORY_FILTER = 'crawlo.filters.MemoryFilter'
REDIS_DEDUP = 'crawlo.pipelines.RedisDedupPipeline'
MEMORY_DEDUP = 'crawlo.pipelines.MemoryDedupPipeline'


def _keys(settings):
    return tuple(
        settings.get(k)
        for k in ('QUEUE_TYPE', 'FILTER_CLASS', 'DEFAULT_DEDUP_PIPELINE')
    )


@pytest.fixture
def project(tmp_path, monkeypatch):
    """在临时目录生成项目，返回 ``_load_project_settings(custom)`` 的结果"""
    monkeypatch.delenv(loader.ENV_SETTINGS_MODULE, raising=False)
    monkeypatch.delenv(loader.ENV_LEGACY_ROOT_SEARCH, raising=False)
    script_dir = tmp_path / 'bin'
    script_dir.mkdir()
    monkeypatch.setattr(sys, 'argv', [str(script_dir / 'run.py')])
    monkeypatch.chdir(tmp_path)

    def _load(body, custom=None):
        pkg = f'bootb8_{uuid.uuid4().hex[:8]}'
        (tmp_path / pkg).mkdir()
        (tmp_path / pkg / '__init__.py').write_text('')
        (tmp_path / pkg / 'settings.py').write_text(
            f"PROJECT_NAME = '{pkg}'\nLOG_LEVEL = 'ERROR'\n" + body
        )
        (tmp_path / 'crawlo.cfg').write_text(f'[settings]\ndefault = {pkg}.settings\n')

        from crawlo.project import _load_project_settings

        return _load_project_settings(custom)

    return _load


class TestProjectLoadKeepsExplicit:
    def test_distributed_keeps_user_filter_and_dedup(self, project):
        settings = project(
            "RUN_MODE = 'distributed'\n"
            "FILTER_CLASS = 'myproj.filters.MyFilter'\n"
            "DEFAULT_DEDUP_PIPELINE = 'myproj.pipelines.MyDedup'\n"
        )
        # 未写 QUEUE_TYPE：取分布式预设
        assert _keys(settings) == (
            'redis_stream',
            'myproj.filters.MyFilter',
            'myproj.pipelines.MyDedup',
        )

    def test_distributed_keeps_user_queue_type(self, project):
        settings = project("RUN_MODE = 'distributed'\nQUEUE_TYPE = 'redis'\n")
        assert _keys(settings) == ('redis', REDIS_FILTER, REDIS_DEDUP)

    def test_standalone_keeps_user_values(self, project):
        settings = project(
            "RUN_MODE = 'standalone'\nQUEUE_TYPE = 'redis'\n"
            f"FILTER_CLASS = '{REDIS_FILTER}'\n"
        )
        # 去重管道未写：按实际生效的 QUEUE_TYPE（redis）推导
        assert _keys(settings) == ('redis', REDIS_FILTER, REDIS_DEDUP)

    def test_explicit_value_equal_to_default_is_kept(self, project):
        """显式写出的值即使等于框架默认值也保留（判定来源是 settings 模块，不比较值）"""
        settings = project(
            f"RUN_MODE = 'distributed'\nFILTER_CLASS = '{MEMORY_FILTER}'\n"
        )
        assert settings.get('FILTER_CLASS') == MEMORY_FILTER
        assert settings.get('QUEUE_TYPE') == 'redis_stream'

    def test_unset_keys_take_preset(self, project):
        assert _keys(project("RUN_MODE = 'distributed'\n")) == (
            'redis_stream',
            REDIS_FILTER,
            REDIS_DEDUP,
        )
        assert _keys(project("RUN_MODE = 'standalone'\n")) == (
            'memory',
            MEMORY_FILTER,
            MEMORY_DEDUP,
        )

    def test_custom_settings_run_mode_selects_preset(self, project):
        settings = project("RUN_MODE = 'standalone'\n", {'RUN_MODE': 'distributed'})
        assert settings.get('RUN_MODE') == 'distributed'
        assert _keys(settings) == ('redis_stream', REDIS_FILTER, REDIS_DEDUP)

    def test_custom_settings_queue_type_drives_dedup(self, project):
        """custom_settings 中的 QUEUE_TYPE 同样是显式设置，去重组件按它推导"""
        settings = project("RUN_MODE = 'standalone'\n", {'QUEUE_TYPE': 'redis'})
        assert _keys(settings) == ('redis', REDIS_FILTER, REDIS_DEDUP)


class TestRuntimeRunMode:
    @staticmethod
    def _process(base=None):
        from crawlo.crawler import CrawlerProcess

        return CrawlerProcess(base if base is not None else SettingManager())

    def test_crawl_settings_run_mode_applies_distributed_preset(self):
        merged = self._process()._merge_settings(
            {'RUN_MODE': 'distributed', 'PROJECT_NAME': 'rt'}
        )
        assert _keys(merged) == ('redis_stream', REDIS_FILTER, REDIS_DEDUP)
        assert merged.get('SCHEDULER_QUEUE_NAME') == 'crawlo:rt:queue:requests'

    def test_spider_custom_settings_run_mode(self):
        from crawlo import Spider

        class DistSpider(Spider):
            name = 'boot_b19_dist'
            custom_settings = {'RUN_MODE': 'distributed'}

        merged = self._process()._merge_settings(None, DistSpider)
        assert _keys(merged) == ('redis_stream', REDIS_FILTER, REDIS_DEDUP)

    def test_runtime_explicit_keys_win(self):
        merged = self._process()._merge_settings(
            {'RUN_MODE': 'distributed', 'QUEUE_TYPE': 'redis', 'FILTER_CLASS': 'x.F'}
        )
        assert _keys(merged) == ('redis', 'x.F', REDIS_DEDUP)

    def test_switch_from_loaded_standalone_project(self, project):
        """项目以 standalone 加载（QUEUE_TYPE 等来自预设），运行时切到 distributed：预设值被替换，
        settings.py 中显式写出的值保留"""
        base = project("RUN_MODE = 'standalone'\nDEFAULT_DEDUP_PIPELINE = 'my.Dedup'\n")
        assert _keys(base) == ('memory', MEMORY_FILTER, 'my.Dedup')

        merged = self._process(base)._merge_settings({'RUN_MODE': 'distributed'})
        assert _keys(merged) == ('redis_stream', REDIS_FILTER, 'my.Dedup')
        # 基础配置不受影响
        assert _keys(base) == ('memory', MEMORY_FILTER, 'my.Dedup')

    def test_same_run_mode_untouched(self):
        base = SettingManager({'QUEUE_TYPE': 'memory'})
        merged = self._process(base)._merge_settings({'CONCURRENCY': 2})
        assert merged.get('QUEUE_TYPE') == 'memory'

    @pytest.mark.asyncio
    async def test_crawl_passes_distributed_preset_to_crawler(self, monkeypatch):
        """crawl(settings={'RUN_MODE': 'distributed'}) 创建的 Crawler 拿到分布式预设"""
        from crawlo import Spider
        from crawlo.crawler import _process

        captured = {}

        class FakeCrawler:
            def __init__(self, spider_cls, settings):
                captured['settings'] = settings
                self.spider = None

            async def crawl(self):
                return None

        class ProbeSpider(Spider):
            name = 'boot_b19_probe'

        monkeypatch.setattr(_process, 'Crawler', FakeCrawler)
        await self._process().crawl(ProbeSpider, settings={'RUN_MODE': 'distributed'})
        assert _keys(captured['settings']) == (
            'redis_stream',
            REDIS_FILTER,
            REDIS_DEDUP,
        )
