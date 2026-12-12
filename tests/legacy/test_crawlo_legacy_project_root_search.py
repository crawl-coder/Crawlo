"""
TEST-11 开关矩阵：CRAWLO_LEGACY_PROJECT_ROOT_SEARCH（环境变量）两种取值的行为用例

设置为 1（旧行为）：先 os.walk 遍历起点下整棵子树，子目录里的 crawlo.cfg 也会被当作项目根；
未设置（新行为，BOOT-01）：只向上查找 crawlo.cfg，起点下子目录中的项目不会被误用。
"""

import sys

import pytest

from crawlo.project import _find_project_root
from crawlo.settings.loader import ENV_LEGACY_ROOT_SEARCH


@pytest.fixture
def nested_project(tmp_path, monkeypatch):
    """起点目录本身不是项目，只有子目录 sub/demo 下有 crawlo.cfg"""
    start = tmp_path / "workspace"
    project = start / "sub" / "demo"
    project.mkdir(parents=True)
    (project / "crawlo.cfg").write_text(
        "[settings]\ndefault = demo.settings\n", encoding="utf-8"
    )
    monkeypatch.chdir(start)
    # 入口脚本目录也放在起点下，避免向上回退到真实工作区
    monkeypatch.setattr(sys, "argv", [str(start / "run.py")])
    return start, project


def test_unset_new_behavior_searches_upward_only(nested_project, monkeypatch):
    start, _ = nested_project
    monkeypatch.delenv(ENV_LEGACY_ROOT_SEARCH, raising=False)
    assert _find_project_root(str(start)) is None


def test_set_old_behavior_walks_subtree(nested_project, monkeypatch):
    start, project = nested_project
    monkeypatch.setenv(ENV_LEGACY_ROOT_SEARCH, "1")
    assert _find_project_root(str(start)) == str(project)


def test_both_values_find_cfg_upward(tmp_path, monkeypatch):
    """起点在项目内部时，两种取值都向上找到同一项目根"""
    (tmp_path / "crawlo.cfg").write_text(
        "[settings]\ndefault = demo.settings\n", encoding="utf-8"
    )
    inner = tmp_path / "a" / "b"
    inner.mkdir(parents=True)
    monkeypatch.setattr(sys, "argv", [str(inner / "run.py")])
    monkeypatch.delenv(ENV_LEGACY_ROOT_SEARCH, raising=False)
    assert _find_project_root(str(inner)) == str(tmp_path)
    monkeypatch.setenv(ENV_LEGACY_ROOT_SEARCH, "1")
    assert _find_project_root(str(inner)) == str(tmp_path)
