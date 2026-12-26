#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
架构守护（BOOT-03，[02 B-10]）：框架内部不再使用已弃用的 DI 容器

``default_container`` / ``Container`` / ``inject`` / ``Scope`` / ``create_context`` 访问即发出
DeprecationWarning；crawlo 包内除定义处（core/application.py）与旧路径存根（container.py）外，
不得再导入或经属性访问这些符号——否则框架自身就会触发弃用警告。
"""

import ast
from pathlib import Path

CRAWLO_ROOT = Path(__file__).resolve().parents[2] / "crawlo"
DEPRECATED = {"default_container", "Container", "inject", "Scope", "create_context"}
SOURCE_MODULES = {"crawlo.core.application", "crawlo.container"}
EXEMPT = {CRAWLO_ROOT / "core" / "application.py", CRAWLO_ROOT / "container.py"}


def _offences(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in SOURCE_MODULES:
            for alias in node.names:
                if alias.name in DEPRECATED:
                    yield f"{path.relative_to(CRAWLO_ROOT)}:{node.lineno} import {alias.name}"
        elif isinstance(node, ast.Attribute) and node.attr == "default_container":
            yield f"{path.relative_to(CRAWLO_ROOT)}:{node.lineno} .default_container"


def test_framework_does_not_use_deprecated_container():
    offenders = []
    for path in CRAWLO_ROOT.rglob("*.py"):
        if path in EXEMPT:
            continue
        offenders.extend(_offences(path))
    assert not offenders, f"框架内部仍在使用已弃用的 DI 容器符号：{offenders}"
