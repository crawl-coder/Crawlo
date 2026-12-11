#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
CLI-07：发布就绪检查迁到 scripts/release_check.py，``crawlo release`` 为弃用桩

- 源码仓库内：打印弃用提示并转调脚本，结果与退出码不变；
- wheel 安装（找不到 scripts/release_check.py）：提示"仅源码仓库可用"并退出 1，
  不再在 site-packages 下检查 CHANGELOG / 跑 pytest（[11 B14]）。
"""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

from crawlo.commands import release

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "release_check.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("_test_release_check", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_repo(tmp_path, version, changelog):
    vf = tmp_path / "__version__.py"
    vf.write_text(f"__version__ = '{version}'\n", encoding="utf-8")
    cf = tmp_path / "CHANGELOG.md"
    cf.write_text(changelog, encoding="utf-8")
    rd = tmp_path / "releases"
    rd.mkdir(exist_ok=True)
    return vf, cf, rd


@pytest.fixture
def patched_release(monkeypatch, tmp_path):
    def _patch(version, changelog):
        vf, cf, rd = _fake_repo(tmp_path, version, changelog)
        monkeypatch.setattr(release, "VERSION_FILE", vf)
        monkeypatch.setattr(release, "CHANGELOG_FILE", cf)
        monkeypatch.setattr(release, "RELEASES_DIR", rd)
        monkeypatch.setattr(release, "_head_tag", lambda: None)
        return rd

    return _patch


def test_script_exists_and_runs_standalone():
    """脚本只依赖标准库，可直接以 python scripts/release_check.py 运行"""
    assert SCRIPT.is_file()
    result = subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--help"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0
    assert "--dry-run" in result.stdout


def test_script_check_with_injected_paths(tmp_path):
    script = _load_script()
    vf, cf, rd = _fake_repo(tmp_path, "9.9.9", "## [9.9.9] - 2027-01-01\n")
    kwargs = dict(
        root=tmp_path,
        version_file=vf,
        changelog_file=cf,
        releases_dir=rd,
        head_tag=lambda: None,
    )
    assert any("v9.9.9.md" in f for f in script.check_release_readiness(**kwargs))
    (rd / "v9.9.9.md").write_text("# v9.9.9\n", encoding="utf-8")
    assert script.check_release_readiness(**kwargs) == []
    assert script.report([], "9.9.9", dry_run=True) == 0
    assert script.report(["x"], "9.9.9", dry_run=True) == 1


def test_stub_reexports_names():
    script = _load_script()
    assert release.SEMVER_RE.pattern == script.SEMVER_RE.pattern
    assert release.DEV_VERSION_RE.match("1.8.0.dev0")
    assert release.DEV_VERSION_RE.match("1.8.0a2.dev0")
    assert not release.DEV_VERSION_RE.match("1.8.0a2")
    assert release.VERSION_FILE.name == "__version__.py"
    with pytest.raises(AttributeError):
        release.NO_SUCH_NAME  # noqa: B018


def test_stub_in_source_repo_delegates_with_deprecation(patched_release, capsys):
    patched_release("1.8.0.dev0", "# Changelog\n\n## [Unreleased]\n")
    assert release.is_source_checkout()
    assert release.main(["--dry-run"]) == 0
    captured = capsys.readouterr()
    assert "已弃用" in captured.err and "scripts/release_check.py" in captured.err
    assert "开发分支检查通过" in captured.out


def test_stub_in_source_repo_reports_failures(patched_release, capsys):
    patched_release("9.9.9", "## [Unreleased]\n")
    assert release.main(["--dry-run"]) == 1
    assert "CHANGELOG.md 缺少当前版本条目" in capsys.readouterr().err


def test_stub_outside_source_repo(monkeypatch, tmp_path, capsys):
    """wheel 安装：scripts/ 不存在 → 提示仅源码仓库可用，退出 1，不跑任何检查"""
    monkeypatch.setattr(release, "SCRIPT_FILE", tmp_path / "missing.py")
    monkeypatch.setattr(
        release,
        "check_release_readiness",
        lambda *a, **kw: pytest.fail("不应执行检查"),
    )
    assert not release.is_source_checkout()
    assert release.main(["--dry-run"]) == 1
    assert release.main([]) == 1
    assert "仅源码仓库可用" in capsys.readouterr().err


def test_stub_unknown_option_warns(patched_release, capsys):
    patched_release("1.8.0.dev0", "## [Unreleased]\n")
    assert release.main(["--dry-run", "--bogus"]) == 0
    assert "--bogus" in capsys.readouterr().err
