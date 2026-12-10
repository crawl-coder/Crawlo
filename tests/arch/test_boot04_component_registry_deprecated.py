#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""BOOT-04：组件注册表相关模块已弃用——外部导入告警，框架自身导入不告警"""

import subprocess
import sys

import pytest

MODULES = [
    "crawlo.core.factories",
    "crawlo.core.component_registry",
    "crawlo.core.component_utils",
    "crawlo.core.component_base",
    "crawlo.core.interfaces",
]


def _run(code):
    return subprocess.run(
        [sys.executable, "-W", "error::DeprecationWarning", "-c", code],
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize("module", MODULES)
def test_external_import_warns(module):
    result = _run(f"import {module}")
    assert result.returncode != 0
    assert "已弃用" in result.stderr and module in result.stderr


def test_framework_import_does_not_touch_deprecated_modules():
    code = (
        "import sys, crawlo, crawlo.crawler, crawlo.core.engine; "
        f"print([m for m in {MODULES!r} if m in sys.modules])"
    )
    result = _run(code)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]"
