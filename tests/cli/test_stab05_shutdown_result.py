# -*- coding: UTF-8 -*-
"""STAB-05：中断与检查点保存失败在 ``crawlo run`` 的结果中如实反映（真实子进程 + SIGINT）

- SIGINT 中断：关闭原因 ``shutdown``，``--json`` 的 ``success`` 为 false，退出码仍为 0
  （只有 ``error`` 以 1 退出，见 cli-reference；进程管理器按非 0 重启时不受影响）；
- 检查点目录不可写：``--json`` 带 ``checkpoint_saved: false``、``success`` 为 false，退出码 1。
"""

import json
import os
import signal
import subprocess
import sys
import time

import pytest

from tests.cli.conftest import cli_env

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="依赖 POSIX 信号与目录权限"
)

SPIDER = '''
import asyncio
import pathlib

from crawlo import Spider


class SlowSpider(Spider):
    name = "slow"

    async def start_requests(self):
        pathlib.Path("started.flag").write_text("1")
        while True:
            await asyncio.sleep(0.05)
            if False:
                yield None
'''


def _project(tmp_path, extra_settings=""):
    root = tmp_path / "proj"
    pkg = root / "stab05proj"
    (pkg / "spiders").mkdir(parents=True)
    (root / "crawlo.cfg").write_text(
        "[settings]\ndefault = stab05proj.settings\n", encoding="utf-8"
    )
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "spiders" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "spiders" / "slow.py").write_text(SPIDER, encoding="utf-8")
    (pkg / "settings.py").write_text(
        "PROJECT_NAME = 'stab05proj'\n"
        "SPIDER_MODULES = ['stab05proj.spiders']\n"
        "RUN_MODE = 'standalone'\n"
        "LOG_LEVEL = 'INFO'\n"
        "STATS_DUMP = False\n" + extra_settings,
        encoding="utf-8",
    )
    return root


def _run_and_interrupt(root):
    proc = subprocess.Popen(
        [sys.executable, "-m", "crawlo.cli", "run", "slow", "--json"],
        cwd=str(root),
        env=cli_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    try:
        deadline = time.time() + 60
        while not (root / "started.flag").exists():
            assert proc.poll() is None, proc.communicate()
            assert time.time() < deadline, "爬虫未启动"
            time.sleep(0.05)
        time.sleep(0.3)
        proc.send_signal(signal.SIGINT)
        out, err = proc.communicate(timeout=60)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    try:
        data = json.loads(out)
    except ValueError:
        raise AssertionError(
            f"stdout 不是 JSON:\n{out[-2000:]}\n--- stderr ---\n{err[-3000:]}"
        )
    return proc.returncode, data, err


def test_sigint_reports_not_success(tmp_path):
    code, data, err = _run_and_interrupt(_project(tmp_path))
    assert data["reason"] == "shutdown", err[-3000:]
    assert data["success"] is False
    assert "checkpoint_saved" not in data  # 未启用检查点
    assert code == 0, err[-3000:]


def test_sigint_with_checkpoint_saved(tmp_path):
    ckpt = tmp_path / "ckpt"
    root = _project(
        tmp_path,
        "CHECKPOINT_ENABLED = True\nCHECKPOINT_SAVE_ON_SIGNAL = True\n"
        f"CHECKPOINT_DIR = {str(ckpt)!r}\n",
    )
    code, data, err = _run_and_interrupt(root)
    assert data["reason"] == "shutdown", err[-3000:]
    assert data["checkpoint_saved"] is True
    assert data["success"] is False  # 中断：未爬完
    assert code == 0, err[-3000:]
    assert list(ckpt.rglob("slow.json"))


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0, reason="root 不受目录权限限制"
)
def test_checkpoint_dir_unwritable_fails_run(tmp_path):
    ckpt = tmp_path / "ckpt"
    (ckpt / "stab05proj").mkdir(parents=True)
    root = _project(
        tmp_path,
        "CHECKPOINT_ENABLED = True\nCHECKPOINT_SAVE_ON_SIGNAL = True\n"
        f"CHECKPOINT_DIR = {str(ckpt)!r}\n",
    )
    os.chmod(ckpt / "stab05proj", 0o555)
    try:
        code, data, err = _run_and_interrupt(root)
    finally:
        os.chmod(ckpt / "stab05proj", 0o755)
    assert data["reason"] == "shutdown", err[-3000:]
    assert data["checkpoint_saved"] is False
    assert data["success"] is False
    assert code == 1, err[-3000:]
    assert "checkpoint" in err.lower()
