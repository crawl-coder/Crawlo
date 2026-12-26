#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""BOOT-01：项目定位只向上查找；CRAWLO_SETTINGS_MODULE；旧的子树遍历可由开关恢复"""

import sys
import uuid

import pytest

from crawlo.settings import loader


def _project(path, settings_body="PROBE = 'from-project'\n"):
    pkg = f"boot01_{uuid.uuid4().hex[:8]}"
    (path / pkg).mkdir(parents=True)
    (path / pkg / "__init__.py").write_text("")
    (path / pkg / "settings.py").write_text(settings_body)
    (path / "crawlo.cfg").write_text(f"[settings]\ndefault = {pkg}.settings\n")
    return pkg


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.delenv(loader.ENV_SETTINGS_MODULE, raising=False)
    monkeypatch.delenv(loader.ENV_LEGACY_ROOT_SEARCH, raising=False)
    # 入口脚本目录指向一个非项目目录，避免向上找到仓库本身
    script_dir = tmp_path / "bin"
    script_dir.mkdir()
    monkeypatch.setattr(sys, "argv", [str(script_dir / "run.py")])


def test_subdirectory_projects_are_not_picked_up(tmp_path, monkeypatch):
    _project(tmp_path / "examples" / "demo")
    monkeypatch.chdir(tmp_path)

    from crawlo.project import _find_project_root

    assert loader.find_project_root() is None
    assert _find_project_root() is None


def test_legacy_switch_restores_subtree_walk(tmp_path, monkeypatch):
    _project(tmp_path / "examples" / "demo")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(loader.ENV_LEGACY_ROOT_SEARCH, "1")

    from crawlo.project import _find_project_root

    assert _find_project_root() == str(tmp_path / "examples" / "demo")


def test_upward_search_from_nested_directory(tmp_path, monkeypatch):
    _project(tmp_path)
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    monkeypatch.chdir(nested)

    assert loader.find_project_root() == str(tmp_path)


def test_settings_module_env_overrides_project_search(tmp_path, monkeypatch):
    pkg = _project(tmp_path / "elsewhere", settings_body="PROBE = 'from-env'\n")
    monkeypatch.syspath_prepend(str(tmp_path / "elsewhere"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(loader.ENV_SETTINGS_MODULE, f"{pkg}.settings")

    from crawlo.project import _load_project_settings

    settings = _load_project_settings()
    assert settings.get("PROBE") == "from-env"


def test_read_crawlo_cfg_compat_path(tmp_path):
    from crawlo.project import read_crawlo_cfg

    pkg = _project(tmp_path)
    assert read_crawlo_cfg(str(tmp_path / "crawlo.cfg")) == f"{pkg}.settings"
    assert read_crawlo_cfg is loader.read_crawlo_cfg
