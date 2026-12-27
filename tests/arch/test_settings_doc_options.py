#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
配置参考页（docs/reference/settings.md）的结构守护（DOC-06）：

1. 类路径 / 短名类配置的"可选值"与框架注册表一致：由注册表生成的来源（``options_from``）
   与代码对得上；没有注册表、在 schema 中声明的可选值（``options``）与代码分支一致；
2. 常用配置（``common``）数量适中，顶部索引表与正文加粗一致；
3. 已弃用 / 不生效的配置只出现在页末附录，正文只列有效配置。
"""

import asyncio
import importlib.util
import inspect
import re
from pathlib import Path

import pytest

from crawlo.settings.schema import COMMON_SETTINGS, OPTION_SOURCES, SCHEMA

ROOT = Path(__file__).resolve().parents[2]
RETIRED_HEADING = '## 附录：已弃用与不生效的配置'
COMMON_HEADING = '## 常用配置'


def _load_generator():
    path = ROOT / 'scripts' / 'gen_settings_doc.py'
    spec = importlib.util.spec_from_file_location('_crawlo_script_settings_doc', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


GEN = _load_generator()
PAGE = GEN.render()


def _options(name):
    return GEN.option_values(SCHEMA[name])


def _row(name):
    for line in PAGE.splitlines():
        if line.startswith(f'| <a id="{name.lower()}"></a>'):
            return line
    raise AssertionError(f"参考页中没有 {name} 的行")


# ---------------------------------------------------------------------------
# 1. 可选值与注册表一致
# ---------------------------------------------------------------------------


def test_downloader_options_match_registry():
    from crawlo.downloader import _BUILTIN_DOWNLOADERS, _SHORT_NAMES, DOWNLOADER_MAP

    values = _options('DOWNLOADER')
    shorts = [v for v in values if '.' not in v]
    paths = [v for v in values if '.' in v]
    assert set(shorts) == set(_SHORT_NAMES)
    # 短名称都在统一注册表的 downloader 分区（load_object 可解析裸名）
    assert set(shorts) <= set(dict.keys(DOWNLOADER_MAP))
    assert {p.rsplit('.', 1)[1] for p in paths} == set(_BUILTIN_DOWNLOADERS)
    assert all(p.startswith('crawlo.downloader.') for p in paths)
    assert set(_options('DOWNLOADER_TYPE')) == set(_SHORT_NAMES)


def test_hybrid_downloader_options_split_by_javascript_capability():
    from crawlo.downloader import _SHORT_NAMES

    protocol = set(_options('HYBRID_DEFAULT_PROTOCOL_DOWNLOADER'))
    dynamic = set(_options('HYBRID_DEFAULT_DYNAMIC_DOWNLOADER'))
    assert protocol and dynamic and not protocol & dynamic
    hybrid_names = {s for s, c in _SHORT_NAMES.items() if c == 'HybridDownloader'}
    assert protocol | dynamic == set(_SHORT_NAMES) - hybrid_names
    assert SCHEMA['HYBRID_DEFAULT_PROTOCOL_DOWNLOADER'].default in protocol
    assert SCHEMA['HYBRID_DEFAULT_DYNAMIC_DOWNLOADER'].default in dynamic
    assert {'aiohttp', 'httpx'} <= protocol
    assert {'playwright', 'cloakbrowser'} <= dynamic


def test_filter_options_match_builtin_filters():
    import crawlo.filters as filters

    values = _options('FILTER_CLASS')
    assert SCHEMA['FILTER_CLASS'].default in values
    names = {v.rsplit('.', 1)[1] for v in values}
    exported = {
        n
        for n in filters.__all__
        if inspect.isclass(getattr(filters, n))
        and issubclass(getattr(filters, n), filters.BaseFilter)
        and getattr(filters, n) is not filters.BaseFilter
    }
    # AioRedisFilter 依赖 redis：测试环境装有 redis，导出集合应完全一致
    assert names == exported
    for value in values:
        module, attr = value.rsplit('.', 1)
        assert module == 'crawlo.filters' and hasattr(filters, attr)


def test_dedup_pipeline_options_match_dedup_package():
    import crawlo.pipelines as pipelines
    from crawlo.pipelines import dedup

    values = _options('DEFAULT_DEDUP_PIPELINE')
    assert SCHEMA['DEFAULT_DEDUP_PIPELINE'].default in values
    assert [v.rsplit('.', 1)[1] for v in values] == list(dedup.__all__)
    for value in values:
        attr = value.rsplit('.', 1)[1]
        try:
            getattr(pipelines, attr)
        except ImportError:
            pass  # 有可选依赖的管道（延迟导入）：名字可解析即可
        except AttributeError:  # pragma: no cover - 失败分支
            pytest.fail(f"crawlo.pipelines 无法解析 {attr}")


def test_queue_type_declared_options_match_queue_manager():
    from crawlo.queue.config import QueueConfig
    from crawlo.queue.queue_manager import QueueManager
    from crawlo.queue.queue_types import QueueType

    declared = SCHEMA['QUEUE_TYPE'].options
    assert set(declared) <= {m.value for m in QueueType}

    def supported(value):
        # 不可达的 Redis 地址：Redis 类队列回退内存或报连接错误，都说明框架支持该类型；
        # 只有框架不支持的类型抛 ValueError（"不支持的队列类型"）
        manager = QueueManager(
            QueueConfig(queue_type=value, redis_url='redis://127.0.0.1:1/0')
        )
        try:
            asyncio.run(manager._determine_queue_type())
        except ValueError:
            return False
        except RuntimeError:
            return True
        return True

    assert {m.value for m in QueueType if supported(m.value)} == set(declared)


def test_stats_backend_declared_options_match_factory(tmp_path):
    from crawlo.settings.setting_manager import SettingManager
    from crawlo.stats.backends import MemoryStatsBackend, StatsBackendFactory

    def backend(value):
        settings = SettingManager()
        settings.set('STATS_BACKEND', value)
        settings.set('STATS_FILE', str(tmp_path / 'stats.json'))
        settings.set('PROMETHEUS_METRICS_PORT', 0)
        return StatsBackendFactory.from_settings(settings)

    declared = SCHEMA['STATS_BACKEND'].options
    assert SCHEMA['STATS_BACKEND'].default in declared
    assert set(StatsBackendFactory._backends) <= set(declared)
    # 未知值回退到内存后端；声明的非 memory 取值都创建了各自的后端
    assert type(backend('no-such-backend')) is MemoryStatsBackend
    for value in declared:
        if value == 'memory':
            continue
        if value == 'prometheus':
            pytest.importorskip('prometheus_client')
        assert type(backend(value)) is not MemoryStatsBackend, value


@pytest.mark.parametrize('name', sorted(OPTION_SOURCES))
def test_options_are_rendered_in_constraint_column(name):
    row = _row(name)
    for value in _options(name):
        short = (
            value.rsplit('.', 1)[-1] if value.startswith('crawlo.pipelines.') else value
        )
        if value.startswith('crawlo.downloader.'):
            continue  # 完整路径以 crawlo.downloader.<类名> 形式说明
        assert f'`{short}`' in row, f"{name} 的可选值 {value} 未出现在参考页"


# ---------------------------------------------------------------------------
# 2. 常用配置
# ---------------------------------------------------------------------------


def test_common_settings_count_and_validity():
    assert 25 <= len(COMMON_SETTINGS) <= 35
    for name in COMMON_SETTINGS:
        setting = SCHEMA[name]
        assert not (setting.deprecated or setting.ineffective), name
        assert setting.common


def test_common_index_links_to_bold_rows():
    head, _, rest = PAGE.partition(COMMON_HEADING)
    index = rest.split('\n## ', 1)[0]
    linked = re.findall(r'^\| \[`([A-Z0-9_]+)`\]\(#([a-z0-9_]+)\)', index, re.M)
    assert [n for n, _ in linked] == [n for n in SCHEMA if n in COMMON_SETTINGS]
    for name, anchor in linked:
        assert anchor == name.lower()
        assert _row(name).startswith(f'| <a id="{anchor}"></a>**`{name}`**')
    bold = re.findall(r'^\| <a id="[a-z0-9_]+"></a>\*\*`([A-Z0-9_]+)`\*\*', PAGE, re.M)
    assert set(bold) == set(COMMON_SETTINGS)


# ---------------------------------------------------------------------------
# 3. 弃用 / 不生效配置只在页末附录
# ---------------------------------------------------------------------------


def test_retired_settings_only_in_appendix():
    body, sep, appendix = PAGE.partition(RETIRED_HEADING)
    assert sep, "参考页缺少已弃用 / 不生效配置附录"
    assert '\n## ' not in appendix, "已弃用附录必须位于页末"
    retired = [s for s in SCHEMA.values() if s.deprecated or s.ineffective]
    assert retired
    for setting in retired:
        anchor = f'<a id="{setting.name.lower()}"></a>'
        assert anchor not in body, f"{setting.name} 已弃用 / 不生效，不应出现在正文表格"
        assert anchor in appendix, f"{setting.name} 未列入附录"
        if setting.replaced_by:
            assert f'(#{setting.replaced_by.lower()})' in _row(setting.name)


def test_every_setting_has_one_anchor():
    anchors = re.findall(r'<a id="([a-z0-9_]+)"></a>', PAGE)
    assert len(anchors) == len(set(anchors))
    assert set(anchors) == {n.lower() for n in SCHEMA if not n.startswith('_')}
