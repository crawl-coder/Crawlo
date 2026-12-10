#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
架构守护：配置校验的已知配置集合与源码读取点保持一致

1. 源码中以字面量读取的每个配置键，必须在 default_settings.py 中有默认值，
   或登记在 crawlo.settings.validation.EXTRA_KNOWN_SETTINGS——否则用户设置
   该键时会被误报为"未知配置"；
2. INEFFECTIVE_SETTINGS 中的键确实没有读取点（一旦有代码读取，应从清单移除）。
"""

import re
from pathlib import Path

from crawlo.settings.validation import EXTRA_KNOWN_SETTINGS, INEFFECTIVE_SETTINGS

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "crawlo"

_READ_RE = re.compile(
    r"""(?:\.get(?:_int|_bool|_float|_list|_dict|_enum)?\(\s*"""
    r"""|safe_get_config\(\s*[^,()]+,\s*"""
    r"""|settings\[\s*)"""
    r"""['"]([A-Z][A-Z0-9_]{2,})['"]"""
)


def _source_files():
    for path in SRC.rglob("*.py"):
        if "templates" in path.parts:
            continue
        if path.name in ("default_settings.py", "validation.py"):
            continue
        yield path


# 文档字符串中的示例键，不是真实读取点
_DOC_EXAMPLES = {"KEY"}


def _literal_reads():
    reads = {}
    for path in _source_files():
        for match in _READ_RE.finditer(path.read_text(encoding="utf-8")):
            if match.group(1) not in _DOC_EXAMPLES:
                reads.setdefault(match.group(1), path.relative_to(ROOT).as_posix())
    return reads


def _defaults():
    from crawlo.settings import default_settings

    return {k for k in dir(default_settings) if k.isupper()}


def test_every_read_key_is_known():
    known = _defaults() | EXTRA_KNOWN_SETTINGS
    missing = {k: where for k, where in _literal_reads().items() if k not in known}
    assert not missing, (
        "以下配置键在源码中被读取，但既没有默认值也未登记到 "
        "crawlo/settings/validation.py 的 EXTRA_KNOWN_SETTINGS：\n"
        + "\n".join(f"  {k}  ({where})" for k, where in sorted(missing.items()))
    )


def test_ineffective_keys_have_no_readers():
    pattern = re.compile(
        r"\b(" + "|".join(map(re.escape, INEFFECTIVE_SETTINGS)) + r")\b"
    )
    readers = []
    for path in _source_files():
        for match in pattern.finditer(path.read_text(encoding="utf-8")):
            readers.append(f"{match.group(1)} ({path.relative_to(ROOT).as_posix()})")
    assert not readers, (
        "以下键已有读取点，应从 INEFFECTIVE_SETTINGS 移除：\n" + "\n".join(readers)
    )
