#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
架构守护：配置 schema 是唯一来源（SET-04 / SET-05 / TEST-10）

1. ``default_settings.py`` / ``docs/reference/settings.md`` 由 schema 生成且未漂移
   （等价于 ``python scripts/gen_default_settings.py --check`` 与 ``gen_settings_doc.py --check``）；
2. 生成的 ``default_settings`` 模块与夹具逐键相等（``fixtures/default_settings_1_8_0a2.json``：
   SET-04 验收时为 1.8.0a2 迁移前的模块；SET-09 起弃用 / 无效配置不再生成，新增与改名的键、
   默认值变化同步记入夹具——改夹具即改默认配置，须在迁移指南中说明）；
3. 源码中读取的每个配置键都登记在 schema 中，且读取处的回退字面量与 schema 默认值一致
   （TEST-10，取代原 test_settings_validation_registry.py）；
4. ``INEFFECTIVE_SETTINGS`` 中的键确实没有读取点（一旦有代码读取，应在 schema 中去掉 ineffective）；
5. schema 自洽：默认值满足自身的 choices / min / max，replaced_by 指向已登记的配置。
"""

import ast
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from crawlo.settings.schema import (
    BROWSER_LAYERED_SETTINGS,
    SCHEMA,
    EnvDefault,
    Setting,
)
from crawlo.settings.validation import INEFFECTIVE_SETTINGS, _value_problem

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "crawlo"
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "default_settings_1_8_0a2.json"

# 生成物与 schema 本身不算"读取点"
_GENERATED_OR_SCHEMA = {
    SRC / "settings" / "default_settings.py",
    SRC / "settings" / "schema.py",
}

_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,}$")
# 以 (settings, 'KEY', default) 或 ('KEY', default) 形式读取配置的函数 / 方法名
_GETTER_NAMES = {
    "get",
    "get_int",
    "get_float",
    "get_bool",
    "get_list",
    "get_dict",
    "get_enum",
    "get_val",
    "_get",
    "_get_setting",
}
# 读取处带此标记时不比较回退字面量（读取对象不是完整配置，例如运行模式预设字典），
# 标记后须写明原因
_FALLBACK_EXEMPT_MARK = "schema-fallback:"
# 看起来像配置读取、实际不是配置键的大写字符串
_NOT_SETTINGS = {
    "KEY",  # 文档字符串示例
    "GET",  # HTTP 方法名（请求对象上的 dict.get）
}


def _load_script(name):
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"_crawlo_script_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# 1. 生成物未漂移
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "script", ["gen_default_settings", "gen_settings_doc", "gen_downloader_doc"]
)
def test_generated_files_match_schema(script):
    module = _load_script(script)
    current = module.TARGET.read_text(encoding="utf-8")
    assert current == module.render(), (
        f"{module.TARGET.relative_to(ROOT)} 与源码（schema / 下载器 capabilities）不一致："
        f"请运行 python scripts/{script}.py 重新生成（不要手工编辑生成物）"
    )


# ---------------------------------------------------------------------------
# 2. 与迁移前的 default_settings 逐键相等
# ---------------------------------------------------------------------------

# 在受控环境中导入：清除会覆盖默认值的 CRAWLO_* 环境变量，并让 brotli 检测恒为"未安装"
# （夹具在未安装 Brotli 的环境下生成），使结果与运行环境无关
_SNAPSHOT_CODE = """
import importlib.util, json, sys
_real = importlib.util.find_spec
def _no_brotli(name, *args, **kwargs):
    if name in ('brotli', 'brotlicffi'):
        return None
    return _real(name, *args, **kwargs)
importlib.util.find_spec = _no_brotli
from crawlo.settings import default_settings as d
json.dump({k: repr(getattr(d, k)) for k in dir(d) if k.isupper()}, sys.stdout)
"""


def test_default_settings_equal_pre_schema_snapshot():
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("CRAWLO_PROJECT_NAME", "CRAWLO_MODE", "CRAWLO_CONCURRENCY")
    }
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(ROOT), env.get("PYTHONPATH")])
    )
    out = subprocess.run(
        [sys.executable, "-c", _SNAPSHOT_CODE],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(ROOT),
        check=True,
    ).stdout
    current = json.loads(out)
    expected = json.loads(FIXTURE.read_text(encoding="utf-8"))

    # VERSION 已弃用（SET-09）：不再生成到 default_settings，只留在 schema 中
    assert "VERSION" not in current

    assert sorted(current) == sorted(expected), "配置键集合与迁移前不一致"
    changed = {
        k: (expected[k], current[k]) for k in expected if current[k] != expected[k]
    }
    assert not changed, f"以下配置的默认值与迁移前不一致（旧, 新）：{changed}"


# ---------------------------------------------------------------------------
# 3. TEST-10：读取的键都在 schema 中，回退字面量与 schema 默认值一致
# ---------------------------------------------------------------------------


def _source_files():
    for path in sorted(SRC.rglob("*.py")):
        if "templates" in path.parts or path in _GENERATED_OR_SCHEMA:
            continue
        yield path


def _func_name(call):
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr, ast.unparse(func.value)
    if isinstance(func, ast.Name):
        return func.id, ""
    return None, ""


def _is_key(node):
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and _KEY_RE.match(node.value) is not None
    )


_NO_LITERAL = object()


def _literal(node):
    """回退表达式的字面量值；不是字面量（变量、调用等）时返回 _NO_LITERAL"""
    try:
        return ast.literal_eval(node)
    except ValueError:
        pass
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mult, ast.Add)):
        left, right = _literal(node.left), _literal(node.right)
        if isinstance(left, (int, float)) and isinstance(right, (int, float)):
            return left * right if isinstance(node.op, ast.Mult) else left + right
    return _NO_LITERAL


class _Read:
    """一个读取点：``key`` 须登记在 schema；回退字面量与 ``default_keys`` 中
    第一个默认值不为 None 的配置比较（浏览器分层读取为 {PREFIX}_{KEY} → BROWSER_{KEY}）"""

    __slots__ = ("key", "where", "fallback", "exempt", "default_keys")

    def __init__(
        self, key, where, fallback=_NO_LITERAL, exempt=False, default_keys=None
    ):
        self.key = key
        self.where = where
        self.fallback = fallback
        self.exempt = exempt
        self.default_keys = default_keys or (key,)


def _reads():
    """源码中的全部配置读取点"""
    reads = []
    for path in _source_files():
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        rel = path.relative_to(ROOT).as_posix()
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
                receiver = ast.unparse(node.value)
                if "settings" in receiver and _is_key(node.slice):
                    reads.append(_Read(node.slice.value, f"{rel}:{node.lineno}"))
                continue
            if not isinstance(node, ast.Call):
                continue
            name, receiver = _func_name(node)
            if name is None or "environ" in receiver:
                continue
            args = node.args
            default_keys = None
            if name.startswith("get_browser_config"):
                # get_browser_config*(settings, 'PREFIX', 'KEY', default)：读 {PREFIX}_{KEY} → BROWSER_{KEY}
                if len(args) < 3 or not all(
                    isinstance(a, ast.Constant) for a in args[1:3]
                ):
                    continue
                key = f"{args[1].value}_{args[2].value}"
                default_keys = (key, f"BROWSER_{args[2].value}")
                default_node = args[3] if len(args) > 3 else None
            elif name in _GETTER_NAMES or name.startswith("safe_get"):
                index = next((i for i, a in enumerate(args) if _is_key(a)), None)
                if index is None:
                    continue
                key = args[index].value
                default_node = args[index + 1] if len(args) > index + 1 else None
            else:
                continue
            for kw in node.keywords:
                if kw.arg == "default":
                    default_node = kw.value
            # 标记可写在读取语句的上一行
            segment = "\n".join(lines[max(node.lineno - 2, 0) : node.end_lineno])
            reads.append(
                _Read(
                    key,
                    f"{rel}:{node.lineno}",
                    _NO_LITERAL if default_node is None else _literal(default_node),
                    exempt=_FALLBACK_EXEMPT_MARK in segment,
                    default_keys=default_keys,
                )
            )
    return [r for r in reads if r.key not in _NOT_SETTINGS]


def _schema_fallback(setting: Setting):
    default = setting.default
    if isinstance(default, EnvDefault):
        return default.fallback
    if setting.is_dynamic:
        return _NO_LITERAL
    return default


def _effective_default(read):
    """读取点实际生效的 schema 默认值；读取的键没有默认值时返回 _NO_LITERAL（不比较）"""
    settings = [SCHEMA[k] for k in read.default_keys if k in SCHEMA]
    settings = [s for s in settings if s.has_default]
    if not settings:
        return _NO_LITERAL
    for setting in settings:
        value = _schema_fallback(setting)
        if value is not None:
            return value
    return None


def _same(literal, default):
    if isinstance(literal, bool) or isinstance(default, bool):
        return type(literal) is type(default) and literal == default
    if isinstance(literal, (int, float)) and isinstance(default, (int, float)):
        return literal == default
    if isinstance(literal, (list, tuple)) and isinstance(default, (list, tuple)):
        return list(literal) == list(default)
    return type(literal) is type(default) and literal == default


def test_every_read_key_is_in_schema():
    known = set(SCHEMA) | BROWSER_LAYERED_SETTINGS
    missing = sorted({f"{r.key}  ({r.where})" for r in _reads() if r.key not in known})
    assert not missing, (
        "以下配置键在源码中被读取，但未登记到 crawlo/settings/schema.py"
        "（有默认值写 default，没有默认值只登记名字）：\n" + "\n".join(missing)
    )


def test_read_fallback_literals_match_schema_defaults():
    mismatched = []
    for read in _reads():
        if read.exempt or read.fallback is _NO_LITERAL:
            continue
        expected = _effective_default(read)
        if expected is _NO_LITERAL:
            continue
        if not _same(read.fallback, expected):
            mismatched.append(
                f"{read.key}  ({read.where})：回退 {read.fallback!r:.60}，schema 默认 {expected!r:.60}"
            )
    assert not mismatched, (
        "以下读取点的回退字面量与 schema 默认值不一致（改为与 schema 一致，"
        "或 SettingManager 上直接 get(key) 不写字面量）：\n"
        + "\n".join(sorted(mismatched))
    )


def test_scanner_finds_reads():
    """扫描逻辑自检：常见读取写法都能识别（防止正则 / AST 规则失效后测试空转）"""
    keys = {r.key for r in _reads()}
    assert {
        "CONCURRENCY",
        "DOWNLOAD_DELAY",
        "LOG_LEVEL",
        "CLOAKBROWSER_HEADLESS",
    } <= keys


# ---------------------------------------------------------------------------
# 4. INEFFECTIVE 键没有读取点
# ---------------------------------------------------------------------------


def test_ineffective_keys_have_no_readers():
    assert INEFFECTIVE_SETTINGS, "schema 中没有 ineffective 配置，派生逻辑可能失效"
    pattern = re.compile(
        r"\b(" + "|".join(map(re.escape, INEFFECTIVE_SETTINGS)) + r")\b"
    )
    readers = []
    for path in _source_files():
        if path.name == "validation.py":
            continue
        for match in pattern.finditer(path.read_text(encoding="utf-8")):
            readers.append(f"{match.group(1)} ({path.relative_to(ROOT).as_posix()})")
    assert not readers, (
        "以下键已有读取点，应在 schema 中去掉 ineffective：\n" + "\n".join(readers)
    )


# ---------------------------------------------------------------------------
# 4b. 未使用键：schema 中登记、未标 ineffective / deprecated，但源码中没有任何读取点
#     （1.8.0b1 退出标准"未使用 / 未定义键 0"中的"未使用"一半；"未定义"由
#     test_every_read_key_is_in_schema 守护）
# ---------------------------------------------------------------------------


def _referenced_keys():
    """源码中可能读取的配置键（宽松判定，宁可漏报不误报）：

    - 任意与键名完全相同的字符串常量（``settings.get('KEY')``、键名列表等）；
    - ``get_browser_config*(settings, 'PREFIX', 'KEY')``：``PREFIX_KEY`` 与 ``BROWSER_KEY``；
    - 存储管道按 ``_PREFIX`` 拼接的读取：类属性 ``_PREFIX = 'MYSQL'`` 与
      ``f'{prefix}_SUFFIX'`` 的全部组合。
    """
    constants, prefixes, suffixes, layered = set(), set(), set(), set()
    for path in _source_files():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                constants.add(node.value)
            elif isinstance(node, ast.JoinedStr):
                parts = node.values
                if (
                    len(parts) == 2
                    and isinstance(parts[0], ast.FormattedValue)
                    and isinstance(parts[1], ast.Constant)
                    and str(parts[1].value).startswith("_")
                ):
                    suffixes.add(parts[1].value)
            elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
                if any(
                    isinstance(t, ast.Name) and t.id == "_PREFIX" for t in node.targets
                ):
                    prefixes.add(node.value.value)
            elif isinstance(node, ast.Call):
                name, _ = _func_name(node)
                args = node.args
                if (
                    name
                    and name.startswith("get_browser_config")
                    and len(args) >= 3
                    and all(isinstance(a, ast.Constant) for a in args[1:3])
                ):
                    layered.add(f"{args[1].value}_{args[2].value}")
                    layered.add(f"BROWSER_{args[2].value}")
    return constants | layered | {p + s for p in prefixes for s in suffixes}


def test_no_unused_schema_keys():
    referenced = _referenced_keys()
    unused = sorted(
        name
        for name, setting in SCHEMA.items()
        if not setting.ineffective
        and not setting.deprecated
        # 下划线开头为生成文件内部值（如 _BROTLI_AVAILABLE），不是用户配置
        and not name.startswith("_")
        and name not in referenced
    )
    assert not unused, (
        "以下配置键登记在 schema 中，但源码中没有读取点："
        "确实无人读取的标 ineffective=True（设置时提示不生效），否则补上读取点：\n"
        + "\n".join(unused)
    )


def test_unused_key_scanner_finds_dynamic_reads():
    """扫描逻辑自检：浏览器分层读取与存储管道前缀拼接读取都能识别"""
    referenced = _referenced_keys()
    assert {
        "CAMOUFOX_HUMANIZE",
        "BROWSER_TIMEOUT",
        "MYSQL_TABLE",
        "ELASTICSEARCH_FALLBACK_THRESHOLD",
    } <= referenced


# ---------------------------------------------------------------------------
# 5. schema 自洽
# ---------------------------------------------------------------------------


def test_schema_is_consistent():
    problems = []
    for name, setting in SCHEMA.items():
        if setting.has_default and not setting.is_dynamic:
            message = _value_problem(setting, setting.default)
            if message:
                problems.append(f"默认值不满足约束：{message}")
        if setting.is_dynamic and isinstance(setting.default, EnvDefault):
            message = _value_problem(setting, setting.default.fallback)
            if message:
                problems.append(f"默认值不满足约束：{message}")
        if setting.ineffective and not setting.has_default:
            problems.append(f"{name}：ineffective 配置必须有默认值")
        if setting.replaced_by and setting.replaced_by not in SCHEMA:
            problems.append(f"{name}：replaced_by={setting.replaced_by} 未登记")
        if (setting.min is not None or setting.max is not None) and not set(
            setting.type or ()
        ) & {"int", "float"}:
            problems.append(f"{name}：min/max 只适用于数值配置")
    assert not problems, "\n".join(problems)
