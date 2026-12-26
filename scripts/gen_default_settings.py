#!/usr/bin/env python
# -*- coding: UTF-8 -*-
"""
SET-04：由 ``crawlo/settings/schema.py`` 生成 ``crawlo/settings/default_settings.py``

default_settings.py 保留为普通模块（模块属性、IDE 补全、``from ... import X`` 照常可用），
但内容只从 schema 渲染，不再手工维护。生成结果本身满足 ``ruff format``（行宽 88，
行尾注释放不下时移到赋值语句上方）。

用法::

    python scripts/gen_default_settings.py           # 重新生成
    python scripts/gen_default_settings.py --check   # 只检查是否与 schema 一致（不一致时退出码 1）
"""

import argparse
import sys
import unicodedata
from pathlib import Path
from typing import Any, List, Mapping, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crawlo.settings.schema import ENTRIES, Section, Setting  # noqa: E402

TARGET = ROOT / 'crawlo' / 'settings' / 'default_settings.py'
LINE_LENGTH = 88
INDENT = '    '
MAJOR_RULE = '# ' + '#' * 77
MINOR_RULE = '# ' + '-' * 75 + '#'

HEADER = '''\
# -*- coding:UTF-8 -*-
"""
默认配置文件
包含 Crawlo 框架的所有默认设置项

本文件由 scripts/gen_default_settings.py 根据 crawlo/settings/schema.py 生成，请勿手工编辑。
修改默认值、说明或分组请改 schema.py，再运行 ``python scripts/gen_default_settings.py``
（tests/arch/test_settings_schema.py 校验二者一致）。
"""
'''


def width(text: str) -> int:
    """显示宽度（与 ruff 一致：东亚宽字符计 2）"""
    return sum(
        2 if unicodedata.east_asian_width(ch) in ('W', 'F') else 1 for ch in text
    )


def _fits(line: str) -> bool:
    return width(line) <= LINE_LENGTH


def _comment(text: str, indent: str = '') -> str:
    return f"{indent}# {text}".rstrip() if text else f"{indent}#"


def _flat(value: Any) -> str:
    """单行字面量（与 repr 一致）"""
    return repr(value)


def _is_container(value: Any) -> bool:
    return isinstance(value, (list, tuple, dict))


def _brackets(value: Any) -> Tuple[str, str]:
    if isinstance(value, dict):
        return '{', '}'
    if isinstance(value, tuple):
        return '(', ')'
    return '[', ']'


def _items(value: Any) -> List[Tuple[Any, Optional[str], Any]]:
    """[(注释键, 字典键源码或 None, 值)]"""
    if isinstance(value, dict):
        return [(k, repr(k), v) for k, v in value.items()]
    return [(v if not _is_container(v) else i, None, v) for i, v in enumerate(value)]


def render_value(
    value: Any,
    indent: str,
    prefix: str,
    suffix: str = '',
    item_docs: Optional[Mapping[Any, str]] = None,
    item_notes: Optional[Mapping[Any, Tuple[str, ...]]] = None,
) -> List[str]:
    """渲染 ``prefix + 值 + suffix``，放不下或有逐项注释时按 ruff 风格展开"""
    item_docs = item_docs or {}
    item_notes = item_notes or {}
    flat = f"{indent}{prefix}{_flat(value)}{suffix}"
    if not _is_container(value) or not value:
        return [flat]
    if not item_docs and not item_notes and _fits(flat):
        return [flat]
    if isinstance(value, tuple) and len(value) == 1 and _fits(flat):
        return [flat]
    open_, close = _brackets(value)
    inner = indent + INDENT
    lines = [f"{indent}{prefix}{open_}"]
    for note_key, key_src, item in _items(value):
        for note in item_notes.get(note_key, ()):
            lines.append(_comment(note, inner))
        item_prefix = f"{key_src}: " if key_src is not None else ''
        doc = item_docs.get(note_key)
        tail = f",  # {doc}" if doc else ','
        lines.extend(render_value(item, inner, item_prefix, tail))
    lines.append(f"{indent}{close}{suffix}")
    return lines


def render_setting(setting: Setting) -> List[str]:
    lines = [_comment(c) for c in setting.comment]
    if setting.is_dynamic:
        # 动态默认值带类型标注，保留 IDE / 类型检查对模块属性类型的推断
        annotation = f": {setting.default.kind}" if setting.default.kind else ''
        body = [f"{setting.name}{annotation} = {setting.default.source()}"]
    else:
        # 空容器字面量（[] / {}）mypy 无法推断元素类型（var-annotated），补宽泛标注
        empty_kind = (
            type(setting.default).__name__
            if type(setting.default) in (list, dict) and not setting.default
            else ''
        )
        annotation = f": {empty_kind}" if empty_kind else ''
        body = render_value(
            setting.default,
            '',
            f"{setting.name}{annotation} = ",
            item_docs=setting.item_docs,
            item_notes=setting.item_notes,
        )
    trailing = []
    if setting.doc:
        trailing.append(setting.doc)
    if setting.secret:
        trailing.append('nosec B105')
    if trailing:
        candidate = body[-1] + ''.join(f"  # {t}" for t in trailing)
        if _fits(candidate):
            body[-1] = candidate
        else:
            # 行尾放不下：说明移到上方，nosec 标注必须留在赋值行
            if setting.doc:
                lines.append(_comment(setting.doc))
            if setting.secret:
                body[-1] += '  # nosec B105'
    return lines + body


def render_section(section: Section, first: bool) -> List[str]:
    lines: List[str] = []
    if section.level == 1:
        if not first:
            lines += ['', '']
        lines += [MAJOR_RULE, f"# {section.title}", MAJOR_RULE]
    else:
        lines += ['', MINOR_RULE, f"# {section.title}", MINOR_RULE]
    if section.comment:
        lines.append('')
        lines += [_comment(c) for c in section.comment]
    return lines


def render() -> str:
    # 只生成有效配置项：弃用 / 无效配置只留在 schema 中（SET-09）
    settings = [e for e in ENTRIES if isinstance(e, Setting) and e.generated]
    helpers = sorted({s.default.helper for s in settings if s.is_dynamic})
    out: List[str] = [HEADER.rstrip('\n'), '']
    if helpers:
        one_line = f"from crawlo.settings.schema import {', '.join(helpers)}"
        if _fits(one_line):
            out.append(one_line)
        else:
            out.append('from crawlo.settings.schema import (')
            out += [f"{INDENT}{h}," for h in helpers]
            out.append(')')
        out.append('')
    first = True
    section_open = False  # 当前分组内是否已输出过配置项
    pending: List[Section] = []
    for entry in ENTRIES:
        if isinstance(entry, Section):
            # 没有生成任何配置项的分组不输出：新的一级分组丢弃全部待输出分组，
            # 新的二级分组丢弃待输出的二级分组
            if entry.level == 1:
                pending = []
            else:
                pending = [p for p in pending if p.level == 1]
            pending.append(entry)
            continue
        if not entry.generated:
            continue
        # 只输出含有效配置项的分组（"附录：无默认值的配置"、全部弃用的分组等不生成）
        for section in pending:
            out += render_section(section, first)
            first = False
            section_open = False
        if pending:
            out.append('')
        pending = []
        if section_open and entry.comment:
            out.append('')
        out += render_setting(entry)
        section_open = True
    return '\n'.join(out) + '\n'


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument(
        '--check', action='store_true', help='只检查生成结果与现有文件是否一致'
    )
    args = parser.parse_args(argv)
    content = render()
    current = TARGET.read_text(encoding='utf-8') if TARGET.exists() else ''
    if args.check:
        if current != content:
            print(
                f"{TARGET.relative_to(ROOT)} 与 crawlo/settings/schema.py 不一致，"
                "请运行 python scripts/gen_default_settings.py 重新生成",
                file=sys.stderr,
            )
            return 1
        print(f"{TARGET.relative_to(ROOT)} 与 schema 一致")
        return 0
    if current != content:
        TARGET.write_text(content, encoding='utf-8')
        print(f"已生成 {TARGET.relative_to(ROOT)}")
    else:
        print(f"{TARGET.relative_to(ROOT)} 无变化")
    return 0


if __name__ == '__main__':
    sys.exit(main())
