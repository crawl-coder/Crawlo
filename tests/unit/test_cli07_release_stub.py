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


# ---------------------------------------------------------------------------
# 非 --dry-run 的测试门禁：与 CI test job 同范围（不跑 tests/ 全量），开发版本也要跑
# ---------------------------------------------------------------------------


class _FakeRun:
    """替换脚本模块里的 subprocess.run，记录调用并返回指定退出码"""

    def __init__(self, returncode=0):
        self.returncode = returncode
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append((list(cmd), kwargs))
        return subprocess.CompletedProcess(cmd, self.returncode)


def _check(script, tmp_path, version, changelog, run_tests, release_doc=False):
    vf, cf, rd = _fake_repo(tmp_path, version, changelog)
    if release_doc:
        (rd / f"v{version}.md").write_text(f"# v{version}\n", encoding="utf-8")
    return script.check_release_readiness(
        run_tests,
        root=tmp_path,
        version_file=vf,
        changelog_file=cf,
        releases_dir=rd,
        head_tag=lambda: None,
    )


def test_test_command_matches_ci_scope():
    script = _load_script()
    cmd = script.build_test_command(python="py")
    assert cmd[:3] == ["py", "-m", "pytest"]
    for path in script.CI_TEST_PATHS:
        assert path in cmd
    assert "tests/" not in cmd and "tests" not in cmd
    assert cmd[cmd.index("-m", 3) + 1] == "not browser"


def test_dry_run_never_runs_tests(monkeypatch, tmp_path):
    script = _load_script()
    fake = _FakeRun()
    monkeypatch.setattr(script.subprocess, "run", fake)
    assert _check(script, tmp_path, "1.8.0.dev0", "## [Unreleased]\n", False) == []
    assert (
        _check(
            script,
            tmp_path,
            "9.9.9",
            "## [9.9.9] - 2027-01-01\n",
            False,
            release_doc=True,
        )
        == []
    )
    assert fake.calls == []


@pytest.mark.parametrize(
    "version, changelog",
    [
        ("1.8.0.dev0", "## [Unreleased]\n"),
        ("1.8.0rc3", "## [1.8.0rc3] - 2027-01-01\n"),
        ("1.8.0", "## [1.8.0] - 2027-01-01\n"),
    ],
)
def test_non_dry_run_runs_ci_scope_tests(monkeypatch, tmp_path, version, changelog):
    """开发版本不再提前返回；发布版本不再跑 tests/ 全量"""
    script = _load_script()
    fake = _FakeRun()
    monkeypatch.setattr(script.subprocess, "run", fake)
    assert _check(script, tmp_path, version, changelog, True, release_doc=True) == []
    assert len(fake.calls) == 1
    cmd, kwargs = fake.calls[0]
    assert cmd == script.build_test_command()
    assert kwargs["cwd"] == tmp_path
    assert kwargs["timeout"] == script.TEST_RUN_TIMEOUT


def test_non_dry_run_reports_test_failure(monkeypatch, tmp_path):
    script = _load_script()
    monkeypatch.setattr(script.subprocess, "run", _FakeRun(returncode=1))
    failures = _check(script, tmp_path, "1.8.0.dev0", "## [Unreleased]\n", True)
    assert failures == ["测试未通过（pytest 退出码 1）"]
    assert script.report(failures, "1.8.0.dev0", dry_run=False) == 1


def test_non_dry_run_reports_timeout(monkeypatch, tmp_path):
    script = _load_script()

    def _timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(script.subprocess, "run", _timeout)
    failures = _check(script, tmp_path, "1.8.0.dev0", "## [Unreleased]\n", True)
    assert len(failures) == 1 and "测试超时" in failures[0]


def test_tests_skipped_when_readiness_fails(monkeypatch, tmp_path):
    """文档项未通过时不跑测试（先修文档项，省去一轮半小时的测试）"""
    script = _load_script()
    fake = _FakeRun()
    monkeypatch.setattr(script.subprocess, "run", fake)
    failures = _check(script, tmp_path, "1.8.0", "## [Unreleased]\n", True)
    assert any("CHANGELOG.md 缺少当前版本条目" in f for f in failures)
    assert fake.calls == []


def test_report_messages(capsys):
    script = _load_script()
    assert script.report([], "1.8.0.dev0", dry_run=False) == 0
    assert "CI 同范围测试已通过" in capsys.readouterr().out
    assert script.report([], "1.8.0", dry_run=True) == 0
    assert "dry-run" in capsys.readouterr().out
