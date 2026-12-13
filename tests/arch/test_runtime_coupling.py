#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
架构守护：导入例外与运行期耦合"只减不增"（TEST-09、TEST-16）

- TEST-09：import-linter 的 ``ignore_imports`` 条数不得超过基线。
- TEST-16：import-linter 查不到运行期反查（``crawler.engine``、``crawler._x``、
  ``engine._x``）。这类访问只允许出现在 ``crawlo/core/`` 与 ``crawlo/crawler/``；
  其余位置按"文件 + 访问名"登记在 ``ALLOWED`` 中，次数只许减少。

消除一处后，测试会提示把基线 / 允许名单同步调低，保证棘轮只往一个方向走。
1.8.0b1 时两者都应为 0。
"""

import ast
from collections import Counter
from pathlib import Path

import pytest

try:
    import tomllib
except ImportError:  # Python 3.10
    tomllib = pytest.importorskip("tomli")

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "crawlo"
EXEMPT_DIRS = ("crawlo/core/", "crawlo/crawler/")

# TEST-09 基线：pyproject.toml [tool.importlinter] 全部 ignore_imports 条数
IGNORE_IMPORTS_BASELINE = 20

# TEST-16 允许名单：(文件, 访问名) -> AST 出现次数
ALLOWED = {
    ("crawlo/cluster/coordinator.py", "engine._cluster_state"): 1,
    ("crawlo/extensions/log_interval.py", "crawler._engine"): 1,
    ("crawlo/extensions/log_interval.py", "crawler.engine"): 7,
    ("crawlo/extensions/log_interval.py", "engine._processor"): 1,
    ("crawlo/middleware/middleware_manager.py", "crawler.engine"): 3,
    ("crawlo/stats/collector.py", "crawler._engine"): 1,
    ("crawlo/utils/concurrency/process_utils.py", "crawler._cleanup"): 2,
    ("crawlo/utils/concurrency/process_utils.py", "crawler._engine"): 1,
    ("crawlo/utils/concurrency/process_utils.py", "crawler._state"): 2,
}


def _count_ignore_imports():
    with open(ROOT / "pyproject.toml", "rb") as f:
        data = tomllib.load(f)
    contracts = data["tool"]["importlinter"]["contracts"]
    return sum(len(c.get("ignore_imports", [])) for c in contracts)


def _base_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _is_private(attr):
    return attr.startswith("_") and not attr.startswith("__")


def _classify(base, attr):
    if base == "crawler" and (attr == "engine" or _is_private(attr)):
        return f"crawler.{attr}"
    if base == "engine" and _is_private(attr):
        return f"engine.{attr}"
    return None


def scan_runtime_coupling(source):
    """返回源码中运行期反查的访问名计数（含 getattr/hasattr 字符串形式）"""
    found = Counter()
    for node in ast.walk(ast.parse(source)):
        key = None
        if isinstance(node, ast.Attribute):
            key = _classify(_base_name(node.value), node.attr)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in ("getattr", "hasattr", "setattr")
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and isinstance(node.args[1].value, str)
        ):
            key = _classify(_base_name(node.args[0]), node.args[1].value)
        if key:
            found[key] += 1
    return found


def _collect():
    hits = Counter()
    for path in sorted(PKG.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith(EXEMPT_DIRS) or "/templates/" in rel:
            continue
        for key, n in scan_runtime_coupling(path.read_text(encoding="utf-8")).items():
            hits[(rel, key)] += n
    return hits


def test_ignore_imports_only_decrease():
    count = _count_ignore_imports()
    assert count <= IGNORE_IMPORTS_BASELINE, (
        f"import-linter ignore_imports 增加到 {count} 条（基线 "
        f"{IGNORE_IMPORTS_BASELINE}）。新代码请按分层修正依赖，不要加例外。"
    )
    assert count == IGNORE_IMPORTS_BASELINE, (
        f"ignore_imports 已减少到 {count} 条，请把 IGNORE_IMPORTS_BASELINE 调为 {count}"
    )


# 已清零、不允许再出现例外的包（CLU-08：cluster 只保留 Redis 原语，协调逻辑在 core/cluster_node.py）
ZERO_EXCEPTION_PACKAGES = ("crawlo.cluster",)


def test_zero_exception_packages_stay_clean():
    with open(ROOT / "pyproject.toml", "rb") as f:
        data = tomllib.load(f)
    entries = [
        entry
        for contract in data["tool"]["importlinter"]["contracts"]
        for entry in contract.get("ignore_imports", [])
    ]
    offenders = [
        entry
        for entry in entries
        for package in ZERO_EXCEPTION_PACKAGES
        if entry.split("->", 1)[0].strip().startswith(package)
    ]
    assert not offenders, (
        "以下包的越层导入例外已清零，不允许再添加（按分层修正依赖）：\n"
        + "\n".join(offenders)
    )


def test_runtime_coupling_only_decrease():
    hits = _collect()
    added = {k: n for k, n in hits.items() if n > ALLOWED.get(k, 0)}
    assert not added, (
        "新增运行期反查（只允许出现在 crawlo/core/ 与 crawlo/crawler/）："
        f"{added}。请通过构造参数/端口注入依赖，而不是经 crawler/engine 反查。"
    )
    reduced = {k: hits.get(k, 0) for k, n in ALLOWED.items() if hits.get(k, 0) < n}
    assert not reduced, f"运行期反查已减少，请同步调低 ALLOWED：{reduced}"


def test_scanner_detects_patterns():
    src = (
        "def f(self, crawler, engine):\n"
        "    self.crawler.engine.x\n"
        "    crawler._state\n"
        "    engine._queue\n"
        "    getattr(self.crawler, 'engine', None)\n"
        "    crawler.settings\n"
        "    engine.__class__\n"
    )
    assert scan_runtime_coupling(src) == Counter(
        {"crawler.engine": 2, "crawler._state": 1, "engine._queue": 1}
    )
