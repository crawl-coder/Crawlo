#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
配置项校验（1.7.5 起）

方案（自研、轻量，不引入 pydantic）：

- **类型**：以 ``default_settings.py`` 中的默认值推断期望类型（bool / int / float / str /
  list / dict），对最终生效的配置逐项校验；默认值为 None 的配置不做类型推断。
  与框架读取方式一致的写法视为合法，例如整数写成 ``"8"``（环境变量注入）、
  列表写成逗号分隔字符串、布尔写成 ``"true"`` / ``1``。
- **拼写**：不在已知配置集合中、但与某个已知配置名高度相似的键，提示"是否想写 X"。
  只提示疑似拼写错误，用户自定义的业务配置键不会被报告。
- **无效配置**：设置了框架从不读取的配置项时提示"此配置当前不生效"。
- **取值**（1.8 起）：schema 中声明了 ``choices`` / ``min`` / ``max`` 的配置项，类型正确但
  取值不在允许范围内时提示。

已知配置集合、类型、取值约束与无效配置清单均由 :mod:`crawlo.settings.schema` 派生（SET-04），
本模块不再单独维护清单。

``SETTINGS_VALIDATION`` 控制行为：``"warn"``（默认，只记录警告）/ ``"strict"``
（发现问题时 Crawler 抛出 ConfigValidationError）/ ``"off"``。2.0 起默认 strict。
"""

import difflib
import re
from typing import Any, Dict, FrozenSet, List, Mapping, Optional

from crawlo.logging import get_logger
from crawlo.settings.schema import BROWSER_LAYERED_SETTINGS, SCHEMA, Setting, kind_of

__all__ = [
    'validate_settings',
    'collect_issues',
    'settings_validation_mode',
    'format_issues',
    'SettingIssue',
    'INEFFECTIVE_SETTINGS',
    'EXTRA_KNOWN_SETTINGS',
]

_logger = get_logger(__name__)

# 框架会读取、但 default_settings.py 中没有默认值的配置项（schema 中 default=UNSET 的项）。
# 代码新增读取点时须登记到 schema（tests/arch/test_settings_schema.py 守护）
EXTRA_KNOWN_SETTINGS: FrozenSet[str] = frozenset(
    name for name, setting in SCHEMA.items() if not setting.has_default
)

# 在 default_settings.py 中定义、但框架从未读取的配置项：用户设置了也不会生效。
# 值为替代配置（无则为 None）。按弃用政策，2.0 之前不会删除这些键。
INEFFECTIVE_SETTINGS: Dict[str, Optional[str]] = {
    name: setting.replaced_by for name, setting in SCHEMA.items() if setting.ineffective
}

# 浏览器下载器通过 get_browser_config(prefix, key) 读取 "{PREFIX}_{KEY}"，
# 回退到 BROWSER_{KEY}（crawlo/utils/misc.py）
_BROWSER_SETTINGS: FrozenSet[str] = BROWSER_LAYERED_SETTINGS

from crawlo.settings.coerce import BOOL_STRINGS as _BOOL_STRINGS  # noqa: E402  与读取端共用词表（SET-03）

_INT_RE = re.compile(r'^\s*[-+]?\d+\s*$')

_reported: set = set()


class SettingIssue:
    """一条配置问题"""

    __slots__ = ('key', 'kind', 'message')

    def __init__(self, key: str, kind: str, message: str):
        self.key = key
        self.kind = kind  # 'type' | 'typo' | 'ineffective' | 'value'
        self.message = message

    def __repr__(self) -> str:
        return f"<SettingIssue {self.kind} {self.key}: {self.message}>"


def _is_float_str(value: str) -> bool:
    try:
        float(value)
        return True
    except ValueError:
        return False


def _accepts(kind: str, value: Any) -> bool:
    """value 是否能被框架按 kind 正常读取"""
    if kind == 'bool':
        return (
            isinstance(value, bool)
            or (isinstance(value, int) and value in (0, 1))
            or (isinstance(value, str) and value.strip().lower() in _BOOL_STRINGS)
        )
    if kind == 'int':
        if isinstance(value, bool):
            return False
        return (
            isinstance(value, int)
            or (isinstance(value, float) and value.is_integer())
            or (isinstance(value, str) and bool(_INT_RE.match(value)))
        )
    if kind == 'float':
        if isinstance(value, bool):
            return False
        return isinstance(value, (int, float)) or (
            isinstance(value, str) and _is_float_str(value)
        )
    if value is None:
        return True  # str / list / dict 配置普遍以 None 表示"不启用"
    if kind == 'str':
        return isinstance(value, str)
    if kind == 'list':
        return isinstance(value, (list, tuple, set, frozenset, str))
    if kind == 'dict':
        return isinstance(value, dict)
    return True


_KIND_NAMES = {
    'bool': '布尔值',
    'int': '整数',
    'float': '数字',
    'str': '字符串',
    'list': '列表',
    'dict': '字典',
}


def _defaults() -> Dict[str, Any]:
    from crawlo.settings import default_settings

    return {
        k: getattr(default_settings, k) for k in dir(default_settings) if k.isupper()
    }


def collect_issues(
    settings: Mapping[str, Any], defaults: Optional[Dict[str, Any]] = None
) -> List[SettingIssue]:
    """检查配置，返回问题列表（不记录日志、不抛异常）"""
    defaults = _defaults() if defaults is None else defaults
    # 弃用 / 无效配置不再生成到 default_settings.py（SET-09），但仍是已知配置
    known = set(defaults) | set(SCHEMA) | _BROWSER_SETTINGS
    issues: List[SettingIssue] = []

    for key in settings:
        if not isinstance(key, str) or not key.isupper():
            continue
        value = settings.get(key) if hasattr(settings, 'get') else settings[key]

        if key in INEFFECTIVE_SETTINGS:
            if value != SCHEMA[key].resolve_default():
                replacement = INEFFECTIVE_SETTINGS[key]
                hint = f"，请改用 {replacement}" if replacement else ""
                issues.append(
                    SettingIssue(
                        key, 'ineffective', f"{key} 当前不会被框架读取，设置无效{hint}"
                    )
                )
            continue

        if key not in known:
            match = difflib.get_close_matches(key, known, n=1, cutoff=0.9)
            if match:
                issues.append(
                    SettingIssue(
                        key, 'typo', f"未知配置项 {key}，是否想写 {match[0]}？"
                    )
                )
            continue

        setting = SCHEMA.get(key)
        if setting is not None:
            allowed = setting.type
        else:
            kind = kind_of(defaults.get(key))
            allowed = (kind,) if kind else None
        if allowed is None:
            continue
        if not any(_accepts(kind, value) for kind in allowed):
            expected = ' 或 '.join(_KIND_NAMES.get(k, k) for k in allowed)
            issues.append(
                SettingIssue(
                    key,
                    'type',
                    f"{key} 期望{expected}，实际为 {type(value).__name__}: {value!r:.60}",
                )
            )
            continue
        if setting is not None:
            message = _value_problem(setting, value)
            if message:
                issues.append(SettingIssue(key, 'value', message))
    return issues


def _value_problem(setting: Setting, value: Any) -> Optional[str]:
    """类型正确的值是否满足 schema 中的 choices / min / max；不满足时返回提示"""
    if value is None:
        return None
    key = setting.name
    if setting.choices is not None:
        if setting.ignore_case and isinstance(value, str):
            ok = value.strip().lower() in {str(c).lower() for c in setting.choices}
        else:
            ok = value in setting.choices
        if not ok:
            options = ' | '.join(str(c) for c in setting.choices)
            return f"{key} 取值 {value!r:.60} 无效，可选：{options}"
    if setting.min is not None or setting.max is not None:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        if setting.min is not None and number < setting.min:
            return f"{key} 不应小于 {setting.min}，实际为 {value!r}"
        if setting.max is not None and number > setting.max:
            return f"{key} 不应大于 {setting.max}，实际为 {value!r}"
    return None


def settings_validation_mode(settings: Mapping[str, Any]) -> str:
    """SETTINGS_VALIDATION 的取值：warn / strict / off"""
    mode = str(settings.get('SETTINGS_VALIDATION', 'warn') or 'warn').lower()
    return mode if mode in ('warn', 'strict', 'off') else 'warn'


def format_issues(issues: List[SettingIssue]) -> str:
    return "配置校验未通过（SETTINGS_VALIDATION='strict'）：\n" + "\n".join(
        f"  - {i.message}" for i in issues
    )


def validate_settings(settings: Mapping[str, Any]) -> List[SettingIssue]:
    """按 SETTINGS_VALIDATION 模式校验配置

    - off：不检查，返回空列表；
    - warn：记录警告（同一进程内同一问题只提示一次）并返回问题列表；
    - strict：不记录日志，返回问题列表，由调用方抛出 ConfigValidationError
      （crawlo.settings 位于分层架构底层，不依赖 crawlo.errors）。
    """
    mode = settings_validation_mode(settings)
    if mode == 'off':
        return []
    issues = collect_issues(settings)
    if mode == 'warn':
        for issue in issues:
            if issue.message not in _reported:
                _reported.add(issue.message)
                _logger.warning(f"[配置校验] {issue.message}")
    return issues
