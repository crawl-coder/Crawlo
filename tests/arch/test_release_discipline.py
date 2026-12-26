#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
发布纪律守护测试（P0-A4）
========================

守护 crawlo release --dry-run 的发布就绪检查逻辑：
1. 当前状态（版本 + CHANGELOG + 发布说明齐全）必须通过检查；
2. 版本号缺失 / CHANGELOG 缺失 / 版本不匹配 / 发布说明缺失必须被拦截；
3. crawlo release 命令已注册。
"""

from pathlib import Path

from crawlo.commands import get_commands
import pytest

from crawlo.commands.release import (
    CHANGELOG_FILE,
    DEV_VERSION_RE,
    RELEASES_DIR,
    VERSION_FILE,
    check_release_readiness,
    get_current_version,
)

ROOT = Path(__file__).resolve().parents[2]


def test_current_release_is_ready():
    """当前版本必须通过发布就绪检查（无失败项）。"""
    assert VERSION_FILE.exists(), "缺少 crawlo/__version__.py"
    assert CHANGELOG_FILE.exists(), "缺少 CHANGELOG.md"
    failures = check_release_readiness()
    assert not failures, "当前版本发布就绪检查失败，请补齐:\n" + "\n".join(failures)


def test_release_command_registered():
    """crawlo release 命令必须已注册。"""
    assert "release" in get_commands()


_IS_DEV = bool(DEV_VERSION_RE.match(get_current_version()))
_dev_skip = pytest.mark.skipif(
    _IS_DEV,
    reason="开发版本没有版本条目与发布说明，由 test_dev_version_requires_unreleased 覆盖",
)


@_dev_skip
def test_changelog_has_current_version_entry():
    """CHANGELOG.md 必须包含当前版本条目（格式 ## [x.y.z] - YYYY-MM-DD）。"""
    import re

    version = get_current_version()
    text = CHANGELOG_FILE.read_text(encoding="utf-8")
    pattern = re.compile(
        rf"^## \[{re.escape(version)}\] - \d{{4}}-\d{{2}}-\d{{2}}",
        re.MULTILINE,
    )
    assert pattern.search(text), f"CHANGELOG.md 缺少当前版本 {version} 的条目"


@_dev_skip
def test_release_doc_exists_for_current_version():
    """docs/releases/v{x.y.z}.md 必须存在（发布说明）。"""
    version = get_current_version()
    doc = RELEASES_DIR / f"v{version}.md"
    assert doc.exists(), f"缺少发布说明 {doc}"


def test_missing_changelog_entry_is_detected(monkeypatch, tmp_path):
    """版本号在 CHANGELOG 中无条目时必须被拦截。"""
    import crawlo.commands.release as release_mod

    vf = tmp_path / "__version__.py"
    vf.write_text("__version__ = '9.9.9'\n", encoding="utf-8")
    cf = tmp_path / "CHANGELOG.md"
    cf.write_text("## [Unreleased]\n\nnothing\n", encoding="utf-8")
    rd = tmp_path / "releases"
    rd.mkdir()

    monkeypatch.setattr(release_mod, "VERSION_FILE", vf)
    monkeypatch.setattr(release_mod, "CHANGELOG_FILE", cf)
    monkeypatch.setattr(release_mod, "RELEASES_DIR", rd)

    failures = check_release_readiness()
    assert any("CHANGELOG.md 缺少当前版本条目" in f for f in failures), failures
    assert any("v9.9.9" in f for f in failures), failures


def _patch_files(monkeypatch, tmp_path, version, changelog):
    from crawlo.commands import release

    vf = tmp_path / "__version__.py"
    vf.write_text(f"__version__ = '{version}'\n", encoding="utf-8")
    cf = tmp_path / "CHANGELOG.md"
    cf.write_text(changelog, encoding="utf-8")
    rd = tmp_path / "releases"
    rd.mkdir(exist_ok=True)
    monkeypatch.setattr(release, "VERSION_FILE", vf)
    monkeypatch.setattr(release, "CHANGELOG_FILE", cf)
    monkeypatch.setattr(release, "RELEASES_DIR", rd)
    monkeypatch.setattr(release, "_head_tag", lambda: None)
    return rd


def test_dev_version_requires_unreleased(monkeypatch, tmp_path):
    """开发版本（如 1.8.0.dev0）只要求 [Unreleased] 段，不要求版本条目与发布说明"""
    _patch_files(
        monkeypatch, tmp_path, "1.8.0.dev0", "# Changelog\n\n## [Unreleased]\n"
    )
    assert check_release_readiness() == []
    _patch_files(
        monkeypatch, tmp_path, "1.8.0.dev0", "# Changelog\n\n## [1.7.5] - 2026-11-28\n"
    )
    assert any("Unreleased" in f for f in check_release_readiness())


def test_dev_version_must_not_be_tagged(monkeypatch, tmp_path):
    from crawlo.commands import release

    _patch_files(monkeypatch, tmp_path, "1.8.0.dev0", "## [Unreleased]\n")
    monkeypatch.setattr(release, "_head_tag", lambda: "v1.8.0")
    assert any("不应被打 tag" in f for f in check_release_readiness())


def test_prerelease_version_needs_entry_and_notes(monkeypatch, tmp_path):
    """预发布版本（1.8.0a1）按发布版本检查：需要 CHANGELOG 条目与发布说明"""
    rd = _patch_files(monkeypatch, tmp_path, "1.8.0a1", "## [1.8.0a1] - 2027-01-10\n")
    assert any("v1.8.0a1.md" in f for f in check_release_readiness())
    (rd / "v1.8.0a1.md").write_text("# v1.8.0a1\n", encoding="utf-8")
    assert check_release_readiness() == []


def _ci_test_job_pytest_args():
    """从 .github/workflows/test.yml 的 test job 取出 pytest 命令的参数（不依赖 PyYAML）"""
    import re
    import shlex

    workflow = (ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    # test job 位于 "  test:" 与下一个顶层 job "  integration:" 之间
    job = re.search(r"^  test:\n(.*?)^  integration:", workflow, re.S | re.M)
    assert job, "test.yml 中找不到 test job"
    command = re.search(r"python -m pytest \\\n(.*?)(?:\n\s*\n|\Z)", job.group(1), re.S)
    assert command, "test job 中找不到 python -m pytest 命令"
    return shlex.split(command.group(1).replace("\\\n", " "))


def test_release_check_runs_same_tests_as_ci():
    """scripts/release_check.py（非 --dry-run）与 CI test job 的测试范围、marker 一致"""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "_arch_release_check", ROOT / "scripts" / "release_check.py"
    )
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)

    args = _ci_test_job_pytest_args()
    paths = tuple(a for a in args if a.startswith("tests/"))
    assert paths == script.CI_TEST_PATHS, (
        f"test.yml 的测试目录 {paths} 与 release_check.CI_TEST_PATHS "
        f"{script.CI_TEST_PATHS} 不一致，请同步"
    )
    assert args[args.index("-m") + 1] == script.CI_TEST_MARKER
    timeout = next(a for a in args if a.startswith("--timeout="))
    assert timeout == f"--timeout={script.CI_TEST_CASE_TIMEOUT}"
