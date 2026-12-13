#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
浏览器残留进程清理（仅限当前进程的子孙进程）

此前浏览器下载器在启动超时或打开时执行 ``pkill -f chrome`` / ``taskkill /IM chrome.exe``
或向所有匹配 ``drissionpage`` 的进程发 SIGTERM，会误杀用户自己的 Chrome 和同机其他爬虫。
这里只清理由当前 Python 进程（直接或间接）启动的浏览器进程。
"""

import os
import signal
import subprocess  # nosec B404
import sys
from typing import Iterable, List, Optional, Tuple

from crawlo.logging import get_logger

_logger = get_logger(__name__)

DEFAULT_BROWSER_PATTERNS = ("chrome", "chromium")


def _descendants_psutil(root_pid: int) -> List[Tuple[int, str]]:
    import psutil

    result = []
    for proc in psutil.Process(root_pid).children(recursive=True):
        try:
            cmd = " ".join(proc.cmdline()) or proc.name()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        result.append((proc.pid, cmd))
    return result


def _descendants_posix(root_pid: int) -> List[Tuple[int, str]]:
    result, pending, seen = [], [root_pid], {root_pid}
    while pending:
        parent = pending.pop()
        out = subprocess.run(  # nosec B603, B607
            ["pgrep", "-P", str(parent)],
            capture_output=True,
            text=True,
            timeout=5,
        )
        for line in out.stdout.split():
            pid = int(line)
            if pid in seen:
                continue
            seen.add(pid)
            pending.append(pid)
            cmd = subprocess.run(  # nosec B603, B607
                ["ps", "-o", "command=", "-p", str(pid)],
                capture_output=True,
                text=True,
                timeout=5,
            ).stdout.strip()
            result.append((pid, cmd))
    return result


def find_descendant_processes(root_pid: Optional[int] = None) -> List[Tuple[int, str]]:
    """返回 ``[(pid, 命令行)]``：root_pid（默认当前进程）的全部子孙进程"""
    root_pid = os.getpid() if root_pid is None else root_pid
    try:
        return _descendants_psutil(root_pid)
    except ImportError:
        pass
    if sys.platform == "win32":
        return []  # 无 psutil 时 Windows 无法安全枚举子孙进程，宁可不清理
    try:
        return _descendants_posix(root_pid)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        _logger.debug("枚举子进程失败: %s", e)
        return []


def kill_descendant_browsers(patterns: Iterable[str] = DEFAULT_BROWSER_PATTERNS) -> int:
    """终止当前进程启动的、命令行匹配 patterns 的浏览器进程，返回终止数量"""
    patterns = tuple(p.lower() for p in patterns)
    killed = 0
    for pid, cmd in find_descendant_processes():
        if not any(p in cmd.lower() for p in patterns):
            continue
        try:
            os.kill(pid, signal.SIGTERM)
            killed += 1
        except (ProcessLookupError, PermissionError, OSError) as e:
            _logger.debug("终止进程 %s 失败: %s", pid, e)
    return killed
