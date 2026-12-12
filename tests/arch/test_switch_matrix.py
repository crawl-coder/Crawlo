#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
架构守护：开关矩阵（TEST-11）

1. schema 中 ``group='legacy'`` / ``group='behavior'`` 的每个配置项，在
   ``tests/legacy/test_<键名小写>.py`` 中有同名用例文件，且至少包含两个测试函数
   （新旧两种取值各至少一条行为用例）；
2. 每个 ``LEGACY_*`` 配置项都必须标注 ``group='legacy'``——新增 LEGACY 开关而不补
   用例时本测试失败；
3. group 只能取已知值。
"""

import ast
from pathlib import Path

import pytest

from crawlo.settings.schema import SCHEMA

LEGACY_TESTS = Path(__file__).resolve().parents[1] / "legacy"
GROUPS = ("legacy", "behavior")

SWITCHES = sorted(name for name, s in SCHEMA.items() if s.group in GROUPS)


def _test_functions(path: Path):
    """文件中的测试函数名（模块级与 Test* 类中的 test_*，含 async）"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("test_"):
                names.append(node.name)
        elif isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for sub in node.body:
                if isinstance(
                    sub, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and sub.name.startswith("test_"):
                    names.append(f"{node.name}.{sub.name}")
    return names


def test_switch_matrix_not_empty():
    assert any(SCHEMA[name].group == "legacy" for name in SWITCHES)
    assert any(SCHEMA[name].group == "behavior" for name in SWITCHES)


@pytest.mark.parametrize("name", SWITCHES)
def test_switch_has_behavior_tests(name):
    path = LEGACY_TESTS / f"test_{name.lower()}.py"
    assert path.is_file(), (
        f"开关 {name}（group={SCHEMA[name].group!r}）缺少行为用例文件 "
        f"tests/legacy/{path.name}：两种取值各至少写一条行为用例（TEST-11）"
    )
    tests = _test_functions(path)
    assert len(tests) >= 2, (
        f"tests/legacy/{path.name} 只有 {len(tests)} 个测试函数，"
        f"开关 {name} 的两种取值需各至少一条行为用例"
    )


def test_every_legacy_key_is_in_matrix():
    missing = sorted(
        name
        for name, s in SCHEMA.items()
        if name.startswith("LEGACY_") and s.group != "legacy"
    )
    assert not missing, (
        f"以下 LEGACY_* 配置项未标注 group='legacy'（需在 schema 中标注并在 "
        f"tests/legacy/ 中补两种取值的行为用例）：{missing}"
    )


def test_group_values_known():
    unknown = {
        name: s.group
        for name, s in SCHEMA.items()
        if s.group is not None and s.group not in GROUPS
    }
    assert not unknown, f"未知的 group 取值：{unknown}"
