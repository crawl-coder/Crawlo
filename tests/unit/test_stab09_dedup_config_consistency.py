# -*- coding: UTF-8 -*-
"""STAB-09：去重配置一致性。

- 只设 ``DEFAULT_DEDUP_PIPELINE = None`` 即关闭数据项去重（此前内置去重管道以优先级 400 留在管道链）；
- ``crawlo run --mode M -s QUEUE_TYPE=Q`` 与 settings.py 中 ``RUN_MODE = M`` / ``QUEUE_TYPE = Q`` 得到相同的
  队列 / 去重组件与告警（此前 ``--mode standalone -s QUEUE_TYPE=redis`` 得到 MemoryFilter；
  ``--mode distributed`` 误报 "FILTER_CLASS, DEFAULT_DEDUP_PIPELINE explicitly set to in-memory"，SCN-C-10）；
- 调度器兜底纠正 ``_detect_mode_mismatch``：此前用小写模块名匹配类名路径、永远不生效；现在只在
  Redis 不可用回退为内存队列时把 Redis 去重组件换成内存组件，其余组合按配置保留。
"""

import sys
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from crawlo.settings import loader
from crawlo.settings.setting_manager import SettingManager

REDIS_FILTER = 'crawlo.filters.AioRedisFilter'
MEMORY_FILTER = 'crawlo.filters.MemoryFilter'
REDIS_DEDUP = 'crawlo.pipelines.RedisDedupPipeline'
MEMORY_DEDUP = 'crawlo.pipelines.MemoryDedupPipeline'
BUILTIN_DEDUP = {REDIS_DEDUP, MEMORY_DEDUP}


def _effective_dedup_pipelines(settings):
    """PipelineManager 实际加载的内置去重管道（DEFAULT_DEDUP_PIPELINE 设置时替换 PIPELINES 中的内置项）"""
    from crawlo.pipelines.manager import normalize_pipelines_config

    dedup = settings.get('DEFAULT_DEDUP_PIPELINE')
    if dedup:
        return (dedup,)
    pipelines = normalize_pipelines_config(settings.get('PIPELINES') or {})
    return tuple(sorted(p for p, _ in pipelines if p in BUILTIN_DEDUP))


def _components(settings):
    return (
        settings.get('RUN_MODE'),
        str(settings.get('QUEUE_TYPE')).lower(),
        settings.get('FILTER_CLASS'),
        settings.get('DEFAULT_DEDUP_PIPELINE'),
        _effective_dedup_pipelines(settings),
    )


# ----------------------------------------------------------------------
# DEFAULT_DEDUP_PIPELINE = None
# ----------------------------------------------------------------------


class TestDisableItemDedup:
    def test_none_removes_builtin_dedup_from_pipelines(self):
        assert SettingManager().get('PIPELINES') == {MEMORY_DEDUP: 400}
        settings = SettingManager({'DEFAULT_DEDUP_PIPELINE': None})
        assert not (set(settings.get('PIPELINES')) & BUILTIN_DEDUP)

    def test_none_keeps_user_pipelines_and_manual_dedup(self):
        settings = SettingManager(
            {
                'DEFAULT_DEDUP_PIPELINE': None,
                'PIPELINES': {
                    'crawlo.pipelines.JsonLinesPipeline': 300,
                    'crawlo.pipelines.BloomDedupPipeline': 200,
                },
            }
        )
        assert settings.get('PIPELINES') == {
            'crawlo.pipelines.JsonLinesPipeline': 300,
            'crawlo.pipelines.BloomDedupPipeline': 200,
        }

    def test_none_in_spider_custom_settings(self):
        """进程层合并 Spider.custom_settings（SettingsUtils.merge_settings 从默认值重建）"""
        from crawlo.utils.concurrency.process_utils import SettingsUtils

        base = SettingManager(
            {'PIPELINES': {'crawlo.pipelines.JsonLinesPipeline': 300}}
        )
        merged = SettingsUtils.merge_settings(base, {'DEFAULT_DEDUP_PIPELINE': None})
        assert merged.get('PIPELINES') == {'crawlo.pipelines.JsonLinesPipeline': 300}

    def test_none_in_project_settings_survives_merge(self):
        from crawlo.utils.concurrency.process_utils import SettingsUtils

        base = SettingManager({'DEFAULT_DEDUP_PIPELINE': None})
        merged = SettingsUtils.merge_settings(base, {'CONCURRENCY': 4})
        assert not (set(merged.get('PIPELINES')) & BUILTIN_DEDUP)

    @pytest.mark.asyncio
    async def test_pipeline_manager_loads_no_dedup(self):
        from crawlo.pipelines.manager import PipelineManager

        crawler = MagicMock()
        crawler.settings = SettingManager({'DEFAULT_DEDUP_PIPELINE': None})
        manager = await PipelineManager.from_crawler(crawler)
        assert manager.pipelines == []

    def test_dedup_pipeline_still_inserted_when_set(self):
        settings = SettingManager({'DEFAULT_DEDUP_PIPELINE': REDIS_DEDUP})
        assert set(settings.get('PIPELINES')) & BUILTIN_DEDUP == {REDIS_DEDUP}


# ----------------------------------------------------------------------
# 命令行 vs settings.py：两种写法组件与告警一致
# ----------------------------------------------------------------------


@pytest.fixture
def project(tmp_path, monkeypatch):
    """临时项目：``load(body, custom)`` 返回 ``_load_project_settings(custom)``"""
    monkeypatch.delenv(loader.ENV_SETTINGS_MODULE, raising=False)
    monkeypatch.delenv(loader.ENV_LEGACY_ROOT_SEARCH, raising=False)
    script_dir = tmp_path / 'bin'
    script_dir.mkdir()
    monkeypatch.setattr(sys, 'argv', [str(script_dir / 'run.py')])
    monkeypatch.chdir(tmp_path)

    def _load(body, custom=None):
        pkg = f'stab09_{uuid.uuid4().hex[:8]}'
        (tmp_path / pkg).mkdir()
        (tmp_path / pkg / '__init__.py').write_text('')
        (tmp_path / pkg / 'settings.py').write_text(
            f"PROJECT_NAME = '{pkg}'\nLOG_LEVEL = 'ERROR'\n" + body
        )
        (tmp_path / 'crawlo.cfg').write_text(f'[settings]\ndefault = {pkg}.settings\n')

        from crawlo.project import _load_project_settings

        return _load_project_settings(custom)

    return _load


@pytest.fixture
def warnings(monkeypatch):
    import crawlo.project as project_mod

    collected = []
    monkeypatch.setattr(
        project_mod,
        '_logger',
        SimpleNamespace(
            warning=lambda msg, *a, **k: collected.append(str(msg)),
            debug=lambda *a, **k: None,
            info=lambda *a, **k: None,
        ),
    )
    return collected


def _via_cli(project, mode, overrides, body=''):
    """按 ``crawlo run`` 的顺序：模式覆盖项 + -s → 加载项目配置 → _apply_run_mode"""
    from crawlo.commands import run

    custom = dict(run._mode_priority_overrides(mode, overrides))
    custom.update(overrides)
    settings = project(body, custom)
    run._apply_run_mode(settings, mode, overrides)
    return settings


def _via_settings_py(project, mode, queue_type):
    body = f"RUN_MODE = '{mode}'\n"
    if queue_type:
        body += f"QUEUE_TYPE = '{queue_type}'\n"
    return project(body)


@pytest.mark.parametrize('redis_up', [True, False])
@pytest.mark.parametrize('queue_type', [None, 'redis', 'memory', 'redis_stream'])
@pytest.mark.parametrize('mode', ['standalone', 'auto', 'distributed'])
def test_cli_and_settings_py_resolve_same_components(
    project, warnings, monkeypatch, mode, queue_type, redis_up
):
    import crawlo.project as project_mod

    monkeypatch.setattr(project_mod, '_is_redis_available', lambda s: redis_up)
    # auto 预设（命令行 --mode auto）经 factories._probe_redis 探测；同样固定，避免受本机 / CI 上真实 Redis 影响
    import crawlo.core.config.factories as factories_mod

    monkeypatch.setattr(factories_mod, '_probe_redis', lambda *a, **k: redis_up)
    overrides = {'QUEUE_TYPE': queue_type} if queue_type else {}

    from_file = _via_settings_py(project, mode, queue_type)
    file_warnings = list(warnings)
    warnings.clear()
    from_cli = _via_cli(project, mode, overrides)
    cli_warnings = list(warnings)

    assert _components(from_cli) == _components(from_file)
    assert cli_warnings == file_warnings

    # 去重组件与实际生效的队列类型匹配
    _, effective_queue, filter_cls, dedup, in_pipelines = _components(from_cli)
    redis_queue = effective_queue in ('redis', 'redis_stream') or (
        effective_queue == 'auto' and redis_up
    )
    assert filter_cls == (REDIS_FILTER if redis_queue else MEMORY_FILTER)
    assert dedup == (REDIS_DEDUP if redis_queue else MEMORY_DEDUP)
    assert in_pipelines == (dedup,)


def test_cli_standalone_with_redis_queue_uses_redis_dedup(project, warnings):
    settings = _via_cli(project, 'standalone', {'QUEUE_TYPE': 'redis'})
    assert _components(settings)[:4] == (
        'standalone',
        'redis',
        REDIS_FILTER,
        REDIS_DEDUP,
    )


def test_cli_distributed_no_false_in_memory_warning(project, warnings):
    """SCN-C-10：此前必出 "FILTER_CLASS, DEFAULT_DEDUP_PIPELINE explicitly set to in-memory ..." """
    settings = _via_cli(project, 'distributed', {})
    assert _components(settings)[:4] == (
        'distributed',
        'redis_stream',
        REDIS_FILTER,
        REDIS_DEDUP,
    )
    assert warnings == []


def test_cli_distributed_with_memory_queue_warns_accurately(project, warnings):
    settings = _via_cli(project, 'distributed', {'QUEUE_TYPE': 'memory'})
    assert _components(settings)[:4] == (
        'distributed',
        'memory',
        MEMORY_FILTER,
        MEMORY_DEDUP,
    )
    assert len(warnings) == 1
    assert 'QUEUE_TYPE explicitly' in warnings[0]
    assert 'FILTER_CLASS' not in warnings[0]


def test_cli_explicit_filter_override_kept(project, warnings):
    settings = _via_cli(
        project,
        'standalone',
        {'QUEUE_TYPE': 'redis', 'FILTER_CLASS': 'myproj.filters.MyFilter'},
    )
    assert settings.get('FILTER_CLASS') == 'myproj.filters.MyFilter'
    assert settings.get('DEFAULT_DEDUP_PIPELINE') == REDIS_DEDUP


def test_mode_priority_overrides_follow_queue_type():
    from crawlo.commands import run

    # -s QUEUE_TYPE 给出时去重组件由配置加载按它推导（-s 覆盖项随后由调用方合并）
    for queue_type in ('redis', 'auto', 'memory'):
        assert run._mode_priority_overrides(
            'standalone', {'QUEUE_TYPE': queue_type}
        ) == {'RUN_MODE': 'standalone', 'QUEUE_TYPE': 'memory'}
    assert run._mode_priority_overrides('distributed')['FILTER_CLASS'] == REDIS_FILTER


# ----------------------------------------------------------------------
# 调度器兜底纠正（_detect_mode_mismatch）
# ----------------------------------------------------------------------


def _scheduler(settings_values, actual_queue):
    from crawlo.core.scheduling.task_scheduler import Scheduler

    crawler = MagicMock()
    crawler.settings = SettingManager(settings_values)
    scheduler = Scheduler(crawler, MagicMock(), None, 0)
    scheduler.queue_manager = SimpleNamespace(_queue_type=actual_queue)
    return scheduler, crawler.settings


@pytest.mark.asyncio
async def test_redis_fallback_to_memory_switches_dedup_components(monkeypatch):
    from crawlo.queue.queue_types import QueueType

    scheduler, settings = _scheduler(
        {
            'QUEUE_TYPE': 'redis',
            'FILTER_CLASS': REDIS_FILTER,
            'DEFAULT_DEDUP_PIPELINE': REDIS_DEDUP,
        },
        QueueType.MEMORY,
    )
    assert scheduler._detect_mode_mismatch(REDIS_FILTER) is True
    await scheduler._resolve_and_apply_config(False, 'redis')
    assert settings.get('FILTER_CLASS') == MEMORY_FILTER
    assert settings.get('DEFAULT_DEDUP_PIPELINE') == MEMORY_DEDUP
    assert set(settings.get('PIPELINES')) & BUILTIN_DEDUP == {MEMORY_DEDUP}
    from crawlo.filters.memory_filter import MemoryFilter

    assert isinstance(scheduler.dupe_filter, MemoryFilter)


@pytest.mark.parametrize(
    'path',
    [
        'crawlo.filters.AioRedisFilter',
        'crawlo.filters.aioredis_filter.AioRedisFilter',
    ],
)
def test_mismatch_matches_class_paths(path):
    from crawlo.queue.queue_types import QueueType

    scheduler, _ = _scheduler({'QUEUE_TYPE': 'auto'}, QueueType.MEMORY)
    assert scheduler._detect_mode_mismatch(path) is True


@pytest.mark.parametrize(
    'values, actual',
    [
        # 显式"内存队列 + Redis 去重"（跨运行去重，dedup-queue.md）：保留
        (
            {
                'QUEUE_TYPE': 'memory',
                'FILTER_CLASS': REDIS_FILTER,
                'DEFAULT_DEDUP_PIPELINE': REDIS_DEDUP,
            },
            'MEMORY',
        ),
        # 显式 Redis 队列 + 内存过滤器：保留
        ({'QUEUE_TYPE': 'redis', 'FILTER_CLASS': MEMORY_FILTER}, 'REDIS'),
        ({'QUEUE_TYPE': 'redis_stream', 'FILTER_CLASS': MEMORY_FILTER}, 'REDIS_STREAM'),
        # 组件已匹配
        ({'QUEUE_TYPE': 'redis', 'FILTER_CLASS': MEMORY_FILTER}, 'MEMORY'),
    ],
)
def test_no_switch_when_configured_components_stand(values, actual):
    from crawlo.queue.queue_types import QueueType

    values.setdefault('DEFAULT_DEDUP_PIPELINE', MEMORY_DEDUP)
    scheduler, _ = _scheduler(values, getattr(QueueType, actual))
    assert scheduler._detect_mode_mismatch(values['FILTER_CLASS']) is False
