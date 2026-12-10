#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""REL-01：scripts/check_backports.py 在临时仓库中的判定"""

import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load():
    spec = importlib.util.spec_from_file_location(
        "check_backports", ROOT / "scripts" / "check_backports.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit(repo, name, message):
    (repo / name).write_text(message + "\n", encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    _git(tmp_path, "init", "-q", "-b", "develop")
    _git(tmp_path, "config", "user.name", "t")
    _git(tmp_path, "config", "user.email", "t@example.invalid")
    _git(tmp_path, "config", "commit.gpgsign", "false")
    _commit(tmp_path, "base.txt", "init")
    _git(tmp_path, "tag", "v1.7.5")
    _git(tmp_path, "checkout", "-q", "-b", "release/1.7")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_detects_unsynced_and_accepts_synced(repo):
    picked = _commit(repo, "a.txt", "fix(CORE-B1): 已 cherry-pick")
    _commit(repo, "b.txt", "fix(QUE-B9): 同 ID 在 develop 上重新实现")
    _commit(repo, "c.txt", "fix(MW-B4): 漏合")
    _commit(repo, "d.txt", "fix(CLI-B2): 仅 1.7\n\nNo-Backport: 1.8 已重写该模块")
    _commit(repo, "e.txt", "docs: 无缺陷 ID 的提交不检查")

    _git(repo, "checkout", "-q", "develop")
    _git(repo, "cherry-pick", "-x", picked)
    _commit(repo, "b2.txt", "fix(QUE-B9): 1.8 中的等价修复")

    check = _load()
    base, missing = check.find_missing("release/1.7", "develop")

    assert base == "v1.7.5"
    assert [ids for _, ids, _ in missing] == [["MW-B4"]]
    assert check.main(["--release", "release/1.7", "--target", "develop"]) == 1


def test_all_synced_returns_zero(repo):
    sha = _commit(repo, "a.txt", "fix(CLU-B20): 修复")
    _git(repo, "checkout", "-q", "develop")
    _git(repo, "cherry-pick", sha)  # 不带 -x，靠补丁等价识别

    assert _load().main(["--release", "release/1.7", "--target", "develop"]) == 0
