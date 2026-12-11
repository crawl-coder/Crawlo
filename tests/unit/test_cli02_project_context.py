#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""CLI-02：ProjectContext / Reporter 单元测试（不初始化框架）"""

import json
import sys

import pytest
from rich.console import Console

from crawlo.commands._output import Reporter
from crawlo.commands._project import (
    IMPORT_FAILED,
    INVALID_CFG,
    NOT_FOUND,
    ProjectContext,
    ProjectError,
    find_project_root,
)


@pytest.fixture
def project(tmp_path, monkeypatch):
    pkg = 'cli02_ctx_proj'
    (tmp_path / 'crawlo.cfg').write_text(
        f'[settings]\ndefault = {pkg}.settings\n', encoding='utf-8'
    )
    (tmp_path / pkg / 'spiders').mkdir(parents=True)
    (tmp_path / pkg / '__init__.py').write_text('', encoding='utf-8')
    (tmp_path / pkg / 'settings.py').write_text('', encoding='utf-8')
    monkeypatch.chdir(tmp_path / pkg / 'spiders')
    monkeypatch.setattr(sys, 'path', list(sys.path))
    yield tmp_path, pkg
    sys.modules.pop(pkg, None)


def test_discover_from_subdirectory(project):
    root, pkg = project
    ctx = ProjectContext.discover()
    assert ctx.root.resolve() == root.resolve()
    assert ctx.package == pkg and ctx.settings_module == f'{pkg}.settings'
    assert ctx.spiders_dir == ctx.root / pkg / 'spiders'
    assert ctx.stats_dir == ctx.root / 'logs' / 'stats'
    assert str(ctx.root) in sys.path
    assert find_project_root().resolve() == root.resolve()


def test_discover_errors(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ProjectError) as exc:
        ProjectContext.discover(find_root=lambda: None)
    assert exc.value.kind == NOT_FOUND
    assert 'crawlo.cfg' in exc.value.legacy_message

    with pytest.raises(ProjectError) as exc:
        ProjectContext.discover(
            find_root=lambda: str(tmp_path), read_cfg=lambda p: None
        )
    assert exc.value.kind == INVALID_CFG

    def importer(name):
        raise ImportError('boom')

    with pytest.raises(ProjectError) as exc:
        ProjectContext.discover(
            find_root=lambda: str(tmp_path),
            read_cfg=lambda p: 'nopkg.settings',
            importer=importer,
        )
    assert exc.value.kind == IMPORT_FAILED
    assert exc.value.message == "导入项目包 'nopkg' 失败: boom"
    assert exc.value.legacy_message == "Failed to import project package 'nopkg': boom"
    assert ProjectContext.discover_optional(str(tmp_path)) is None


def test_spider_modules_and_injected_loader(tmp_path):
    ctx = ProjectContext(tmp_path, 'pkg.settings')
    assert ctx.spider_modules({}) == ['pkg.spiders']
    assert ctx.spider_modules({'SPIDER_MODULES': []}) == ['pkg.spiders']
    assert ctx.spider_modules({'SPIDER_MODULES': ['a.b', 'c']}) == ['a.b', 'c']
    assert ctx.spider_modules({'SPIDER_MODULES': 'a.b, c'}) == ['a.b', 'c']

    calls = []
    settings = ctx.load_settings({'X': 1}, loader=lambda o: calls.append(o) or {'Y': 2})
    assert calls == [{'X': 1}] and ctx.settings is settings
    ctx.load_settings({}, loader=lambda o: calls.append(o) or {})
    assert (
        calls[-1] is None
    )  # 空覆盖项按 None 传入（与 initialize_framework(None) 一致）


def test_utils_aliases_forward_to_project_context(project):
    from crawlo.commands.utils import get_project_root, validate_project_environment

    root, pkg = project
    assert get_project_root().resolve() == root.resolve()
    assert validate_project_environment() == (True, pkg, None)


def _reporter(**kwargs):
    console = Console(record=True, width=200, color_system=None)
    return Reporter(console=console, **kwargs), console


def test_reporter_project_error_modes():
    err = ProjectError(NOT_FOUND, '未找到项目根目录')
    rep, console = _reporter(json=True)
    assert rep.project_error(err) == 1
    assert json.loads(console.export_text()) == {
        'success': False,
        'error': '未找到项目根目录',
    }

    rep, console = _reporter(ci=True)
    rep.project_error(err)
    assert console.export_text().strip() == '未找到项目根目录。缺少 crawlo.cfg。'

    rep, console = _reporter()
    rep.project_error(err)
    text = console.export_text()
    assert '非Crawlo项目' in text and "找不到 'crawlo.cfg'" in text


def test_reporter_escapes_dynamic_text():
    """[11 B9]：动态内容中的方括号不再被当作 rich 标记"""
    err = ProjectError(IMPORT_FAILED, "导入项目包 'p' 失败: bad [/tmp] [spider]")
    rep, console = _reporter()
    assert rep.project_error(err) == 1
    assert '[/tmp] [spider]' in console.export_text()

    rep, console = _reporter()
    rep.unexpected('意外错误: ', RuntimeError('x [/y]'))
    assert '意外错误: x [/y]' in console.export_text()

    rep, console = _reporter(json=True)
    rep.legacy_project_error(ProjectError(NOT_FOUND, 'x'))
    assert json.loads(console.export_text())['error'].startswith(
        "Cannot find 'crawlo.cfg'"
    )
