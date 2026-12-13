#!/usr/bin/env python
# -*- coding: UTF-8 -*-
"""
SET-04 / DOC-06：由 ``crawlo/settings/schema.py`` 生成配置参考 ``docs/reference/settings.md``

每个分组一张表：配置项、默认值、类型、约束、说明、引入版本。

用法::

    python scripts/gen_settings_doc.py           # 重新生成
    python scripts/gen_settings_doc.py --check   # 只检查是否与 schema 一致（不一致时退出码 1）
"""

import argparse
import sys
from pathlib import Path
from typing import List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crawlo.settings.schema import ENTRIES, SCHEMA, Section, Setting  # noqa: E402

TARGET = ROOT / 'docs' / 'reference' / 'settings.md'
MAX_DEFAULT_WIDTH = 60
TABLE_HEADER = [
    '| 配置项 | 默认值 | 类型 | 约束 | 说明 | 引入版本 |',
    '|---|---|---|---|---|---|',
]


def _cell(text: str) -> str:
    return text.replace('|', '\\|').replace('\n', ' ')


def _code(text: str) -> str:
    return f"`{text}`"


def describe_default(setting: Setting) -> str:
    if not setting.has_default:
        return '—'
    if setting.is_dynamic:
        return setting.default.describe()
    value = setting.default
    text = repr(value)
    if len(text) <= MAX_DEFAULT_WIDTH:
        return _code(text)
    if isinstance(value, (list, tuple, dict)):
        open_, close = {dict: '{}', tuple: '()'}.get(type(value), '[]')
        return f"{_code(open_[0] + '…' + close[-1])}（{len(value)} 项，见 default_settings.py）"
    return _code(text[: MAX_DEFAULT_WIDTH - 2] + '…' + text[-1])


def describe_constraints(setting: Setting) -> str:
    parts = []
    if setting.choices is not None:
        parts.append(' \\| '.join(_code(str(c)) for c in setting.choices))
        if setting.ignore_case:
            parts.append('不区分大小写')
    if setting.min is not None and setting.max is not None:
        parts.append(f"{setting.min} – {setting.max}")
    elif setting.min is not None:
        parts.append(f"≥ {setting.min}")
    elif setting.max is not None:
        parts.append(f"≤ {setting.max}")
    return '；'.join(parts)


def describe(setting: Setting) -> str:
    parts = []
    if setting.ineffective:
        hint = f"，请改用 {_code(setting.replaced_by)}" if setting.replaced_by else ''
        parts.append(f"**不生效**（框架不读取{hint}）。")
    elif setting.deprecated:
        if setting.alias:
            hint = f"旧名，值转交给 {_code(setting.replaced_by)}"
        elif setting.replaced_by:
            hint = f"请改用 {_code(setting.replaced_by)}"
        else:
            hint = '无替代'
        parts.append(f"**已弃用**（1.8，计划 2.0 删除；{hint}）。")
    if setting.doc:
        parts.append(setting.doc)
    if setting.comment:
        parts.append(' '.join(c.strip() for c in setting.comment if c.strip()))
    return _cell(' '.join(parts))


def render_row(setting: Setting) -> str:
    cells = [
        _code(setting.name),
        _cell(describe_default(setting)),
        '/'.join(setting.type or ()) or '—',
        describe_constraints(setting),
        describe(setting),
        setting.since or '',
    ]
    return '| ' + ' | '.join(cells) + ' |'


def render() -> str:
    public = [s for s in SCHEMA.values() if not s.name.startswith('_')]
    effective = sum(1 for s in public if s.generated)
    retired = sum(1 for s in public if s.deprecated or s.ineffective)
    registered = len(public) - effective - retired
    out: List[str] = [
        '# 配置参考',
        '',
        '<!-- 本文件由 scripts/gen_settings_doc.py 根据 crawlo/settings/schema.py 生成，请勿手工编辑 -->',
        '',
        f"共 {len(public)} 个配置项：{effective} 个有效配置（即 `crawlo/settings/default_settings.py` "
        f"中的模块属性），{retired} 个已弃用或不生效（只保留在 schema 中，计划 2.0 删除），"
        f"{registered} 个只登记名字（框架会读取，但没有默认值）。",
        '',
        '- **类型**：配置校验（`SETTINGS_VALIDATION`）期望的类型；默认值为 `None` 的配置不做类型校验。',
        '  与框架读取方式一致的写法视为合法，例如整数写成 `"8"`、列表写成逗号分隔字符串、布尔写成 `"true"`。',
        '- **约束**：取值范围（1.8 起校验）；不满足时按 `SETTINGS_VALIDATION` 告警或报错。',
        '- **引入版本**：1.7.4 及以前已有的配置不标注。',
        '- 浏览器下载器另外接受 `{PLAYWRIGHT|CAMOUFOX|CLOAKBROWSER|DRISSIONPAGE}_{KEY}` 形式的覆盖'
        '（`KEY` 为 `BROWSER_*` 去掉前缀后的部分），未设置时回退到对应的 `BROWSER_*`。',
    ]
    table_open = False
    for entry in ENTRIES:
        if isinstance(entry, Section):
            out.append('')
            out.append(('## ' if entry.level == 1 else '### ') + entry.title)
            out.append('')
            if entry.comment:
                out.append('```text')
                out += list(entry.comment)
                out.append('```')
                out.append('')
            table_open = False
            continue
        if entry.name.startswith('_'):
            continue
        if not table_open:
            out += TABLE_HEADER
            table_open = True
        out.append(render_row(entry))
    return '\n'.join(_collapse_blank_lines(out)) + '\n'


def _collapse_blank_lines(lines: List[str]) -> List[str]:
    """去掉连续空行（分组只有标题、没有配置项时会出现）"""
    result: List[str] = []
    for line in lines:
        if line == '' and result and result[-1] == '':
            continue
        result.append(line)
    while result and result[-1] == '':
        result.pop()
    return result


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
                "请运行 python scripts/gen_settings_doc.py 重新生成",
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
