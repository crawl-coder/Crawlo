#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
Deprecation shim 契约测试（P0-A2）
=================================

覆盖 DEPRECATION.md「进行中」的全部条目：
1. 旧路径导入会发出 DeprecationWarning（仅 shim 自身；其余测试由全局
   ``filterwarnings = error::DeprecationWarning`` 强制不得出现未预期警告）；
2. 旧路径返回的对象与新路径**同一对象**（sys.modules 重定向 / meta-path
   finder 保证，混用新旧路径时 isinstance / is 不得失效）；
3. 顶层推荐路径（crawlo.* / crawlo.crawler / crawlo.core.application）不受影响。
"""

import subprocess
import sys
import textwrap
import warnings
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

# 本文件测试对象就是废弃 shim，旧路径导入的 DeprecationWarning 为预期；
# 警告行为本身由子进程隔离断言（_import_old_path）。
pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


def _import_old_path(path):
    """在子进程中导入旧路径并断言：成功 + 触发 DeprecationWarning。"""
    code = textwrap.dedent(f"""
        import importlib, sys, warnings
        sys.path.insert(0, {str(ROOT)!r})
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter('always')
            mod = importlib.import_module({path!r})
        caught = [x.category.__name__ for x in w]
        assert caught, f"import {{{path!r}}} 未触发 DeprecationWarning"
        assert all(c == 'DeprecationWarning' for c in caught)
        print("OK", {path!r})
    """)
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=ROOT,
    )
    assert result.returncode == 0, (
        f"旧路径导入失败: {path}\n{result.stdout}\n{result.stderr}"
    )
    assert "OK" in result.stdout


@pytest.mark.parametrize(
    "old_path",
    [
        "crawlo.crawler_process",
        "crawlo.framework",
        "crawlo.container",
    ],
)
def test_old_path_emits_deprecation_warning(old_path):
    """所有废弃路径导入必须发出 DeprecationWarning 且不报错。"""
    _import_old_path(old_path)


def test_crawler_process_identity():
    """crawlo.crawler_process / crawlo.framework 与 crawlo.crawler 同一类对象。"""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        from crawlo.crawler_process import CrawlerProcess as OldCP
        from crawlo.framework import CrawloFramework as OldFW
    from crawlo.crawler import CrawlerProcess as NewCP, CrawloFramework as NewFW

    assert OldCP is NewCP
    assert OldFW is NewFW


def test_container_identity():
    """crawlo.container 与 crawlo.core.application 同一模块对象。"""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        import crawlo.container as old_container
    import crawlo.core.application as new_app

    assert old_container is new_app
    # BOOT-03：default_container 本身也已弃用，访问即警告
    with pytest.warns(DeprecationWarning, match="default_container"):
        assert old_container.default_container is new_app._default_container


def test_top_level_recommended_paths_clean():
    """推荐路径导入不产生任何 DeprecationWarning（子进程严格模式）。"""
    code = textwrap.dedent(
        """
        import sys
        sys.path.insert(0, %r)
        import warnings
        warnings.simplefilter("error", DeprecationWarning)
        import crawlo
        import crawlo.crawler
        import crawlo.core.application
        import crawlo.extensions.notifications
        print("OK")
    """
        % str(ROOT)
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=ROOT,
    )
    assert result.returncode == 0, f"推荐路径产生 DeprecationWarning:\n{result.stderr}"
    assert "OK" in result.stdout
