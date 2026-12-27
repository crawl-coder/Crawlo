#!/usr/bin/env python
# -*- coding: UTF-8 -*-
"""
SET-04 / DOC-06：由 ``crawlo/settings/schema.py`` 生成配置参考 ``docs/reference/settings.md``

页面结构：

- 顶部"常用配置"索引表（schema 中 ``common`` 非空的配置，链接到正文锚点）；
- 正文按分组每组一张表：配置项、默认值、类型、约束 / 可选值、说明、引入版本。
  只列有效配置与只登记名字的配置（后者在"附录：无默认值的配置"）；常用配置加粗；
- 页末"附录：已弃用与不生效的配置"（含替代写法）。

每个配置项都有锚点 ``#<配置名小写>``（如 ``settings.md#concurrency``），其他页面可直接链接。
类路径 / 短名类配置（schema 中 ``options_from``）的可选值在生成时从框架的注册表或内置清单读取，
见 :data:`OPTION_SOURCES`。

用法::

    python scripts/gen_settings_doc.py           # 重新生成
    python scripts/gen_settings_doc.py --check   # 只检查是否与 schema 一致（不一致时退出码 1）
"""

import argparse
import ast
import importlib.util
import sys
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crawlo.downloader import _BUILTIN_DOWNLOADERS, _SHORT_NAMES  # noqa: E402
from crawlo.settings.schema import ENTRIES, SCHEMA, Section, Setting  # noqa: E402

TARGET = ROOT / 'docs' / 'reference' / 'settings.md'
MAX_DEFAULT_WIDTH = 60
TABLE_HEADER = [
    '| 配置项 | 默认值 | 类型 | 约束 / 可选值 | 说明 | 引入版本 |',
    '|---|---|---|---|---|---|',
]
RETIRED_HEADER = [
    '| 配置项 | 状态 | 替代写法 | 原默认值 | 类型 | 说明 | 原所在分组 |',
    '|---|---|---|---|---|---|---|',
]
COMMON_HEADER = [
    '| 配置项 | 用途 | 默认值 |',
    '|---|---|---|',
]
DOWNLOADERS_DOC = 'downloaders.md'
DEDUP_GUIDE = '../guides/dedup-queue.md'


def _cell(text: str) -> str:
    return text.replace('|', '\\|').replace('\n', ' ')


def _code(text: str) -> str:
    return f"`{text}`"


def anchor(name: str) -> str:
    """配置项锚点（全小写，与 pymdownx slugify(case=lower) 的标题锚点风格一致）"""
    return name.lower()


def is_retired(setting: Setting) -> bool:
    return setting.deprecated or setting.ineffective


# ---------------------------------------------------------------------------#
# 可选值来源（OPTION_SOURCES）：从框架注册表 / 内置清单读取
# ---------------------------------------------------------------------------#


def _load_downloader_doc():
    path = ROOT / 'scripts' / 'gen_downloader_doc.py'
    spec = importlib.util.spec_from_file_location('_gen_downloader_doc', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def _short_names_by_class() -> Dict[str, List[str]]:
    """下载器注册表的内置项：类名 → 短名称（按 _SHORT_NAMES 顺序）"""
    grouped: Dict[str, List[str]] = {}
    for short, class_name in _SHORT_NAMES.items():
        grouped.setdefault(class_name, []).append(short)
    return grouped


def _downloader_names(javascript: Optional[bool]) -> List[Tuple[str, List[str]]]:
    """(类名, 短名称) 列表；javascript 为 True / False 时只取浏览器 / 协议下载器（不含 Hybrid）"""
    grouped = _short_names_by_class()
    if javascript is None:
        return list(grouped.items())
    read_capabilities = _load_downloader_doc().read_capabilities
    result = []
    for class_name, shorts in grouped.items():
        if class_name == 'HybridDownloader':
            continue
        module_name = _BUILTIN_DOWNLOADERS[class_name][0]
        caps, _ = read_capabilities(module_name, class_name)
        if ('javascript' in caps) == javascript:
            result.append((class_name, shorts))
    return result


def builtin_filters() -> List[str]:
    """crawlo/filters 中直接继承 BaseFilter 的公开类（静态读取，与是否装有 redis 无关）"""
    names = []
    for path in sorted((ROOT / 'crawlo' / 'filters').glob('*.py')):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for node in tree.body:
            if (
                isinstance(node, ast.ClassDef)
                and not node.name.startswith('_')
                and any(
                    isinstance(b, ast.Name) and b.id == 'BaseFilter' for b in node.bases
                )
            ):
                names.append(node.name)
    order = {'MemoryFilter': 0, 'MemoryFileFilter': 1}
    return sorted(names, key=lambda n: (order.get(n, 2), n))


def builtin_dedup_pipelines() -> List[str]:
    """crawlo.pipelines.dedup.__all__（静态读取，不导入有可选依赖的实现）"""
    tree = ast.parse(
        (ROOT / 'crawlo' / 'pipelines' / 'dedup' / '__init__.py').read_text(
            encoding='utf-8'
        )
    )
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == '__all__' for t in node.targets
        ):
            return [ast.literal_eval(e) for e in node.value.elts]  # type: ignore[attr-defined]
    raise ValueError('crawlo/pipelines/dedup/__init__.py 中没有 __all__')


def option_values(setting: Setting) -> List[str]:
    """配置的可选值（短名或完整路径，供测试与渲染使用）；没有登记时返回空列表"""
    source = setting.options_from
    if source is None:
        return list(setting.options)
    if source in ('downloader', 'downloader_name'):
        values = [s for _, shorts in _downloader_names(None) for s in shorts]
        if source == 'downloader':
            values += [f'crawlo.downloader.{c}' for c, _ in _downloader_names(None)]
        return values
    if source in ('protocol_downloader', 'dynamic_downloader'):
        pairs = _downloader_names(source == 'dynamic_downloader')
        return [s for _, shorts in pairs for s in shorts]
    if source == 'filter':
        return [f'crawlo.filters.{n}' for n in builtin_filters()]
    if source == 'dedup_pipeline':
        return [f'crawlo.pipelines.{n}' for n in builtin_dedup_pipelines()]
    raise ValueError(f"{setting.name}：未知的可选值来源 {source!r}")


def _short_list(pairs: List[Tuple[str, List[str]]]) -> str:
    return ' \\| '.join('/'.join(_code(s) for s in shorts) for _, shorts in pairs)


def _render_downloader(setting: Setting) -> str:
    text = _short_list(_downloader_names(None))
    if setting.options_from == 'downloader':
        text += '；或完整路径 `crawlo.downloader.<类名>`（如 `crawlo.downloader.AioHttpDownloader`）'
    return text + f"，对照见[下载器能力表]({DOWNLOADERS_DOC})"


def _render_typed_downloader(setting: Setting) -> str:
    pairs = _downloader_names(setting.options_from == 'dynamic_downloader')
    return _short_list(pairs) + f"（见[下载器能力表]({DOWNLOADERS_DOC})）"


def _render_filter(setting: Setting) -> str:
    return ' \\| '.join(_code(v) for v in option_values(setting))


def _render_dedup(setting: Setting) -> str:
    names = ' \\| '.join(_code(n) for n in builtin_dedup_pipelines())
    return f"`crawlo.pipelines.` + {names}（见[去重与队列]({DEDUP_GUIDE})）"


_RENDERERS: Dict[str, Callable[[Setting], str]] = {
    'downloader': _render_downloader,
    'downloader_name': _render_downloader,
    'protocol_downloader': _render_typed_downloader,
    'dynamic_downloader': _render_typed_downloader,
    'filter': _render_filter,
    'dedup_pipeline': _render_dedup,
}


def describe_options(setting: Setting) -> str:
    if setting.options_from is not None:
        return _RENDERERS[setting.options_from](setting)
    if setting.options:
        return ' \\| '.join(_code(v) for v in setting.options)
    return ''


# ---------------------------------------------------------------------------#
# 单元格
# ---------------------------------------------------------------------------#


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
    options = describe_options(setting)
    if options:
        parts.append(options)
    return '；'.join(parts)


def _notes(setting: Setting) -> List[str]:
    parts = []
    if setting.doc:
        parts.append(setting.doc)
    if setting.comment:
        parts.append(' '.join(c.strip() for c in setting.comment if c.strip()))
    return parts


def describe(setting: Setting) -> str:
    return _cell(' '.join(_notes(setting)))


def _name_cell(setting: Setting) -> str:
    name = _code(setting.name)
    if setting.common:
        name = f"**{name}**"
    return f'<a id="{anchor(setting.name)}"></a>{name}'


def render_row(setting: Setting) -> str:
    cells = [
        _name_cell(setting),
        _cell(describe_default(setting)),
        '/'.join(setting.type or ()) or '—',
        describe_constraints(setting),
        describe(setting),
        setting.since or '',
    ]
    return '| ' + ' | '.join(cells) + ' |'


def retired_status(setting: Setting) -> str:
    if setting.ineffective:
        return '不生效（框架不读取）'
    if setting.alias:
        return '已弃用（旧名）'
    return '已弃用'


def retired_replacement(setting: Setting) -> str:
    target = setting.replaced_by
    if not target:
        return '无，删除即可'
    link = f"[{_code(target)}](#{anchor(target)})"
    if setting.alias:
        return f"改用 {link}（旧名的值仍转交给它）"
    return f"改用 {link}"


def render_retired_row(setting: Setting) -> str:
    group = setting.section
    if setting.subsection:
        group += f" / {setting.subsection}"
    cells = [
        f'<a id="{anchor(setting.name)}"></a>{_code(setting.name)}',
        retired_status(setting),
        retired_replacement(setting),
        _cell(describe_default(setting)),
        '/'.join(setting.type or ()) or '—',
        describe(setting),
        _cell(group),
    ]
    return '| ' + ' | '.join(cells) + ' |'


# ---------------------------------------------------------------------------#
# 页面
# ---------------------------------------------------------------------------#


def _visible_sections() -> set:
    """有正文行可显示的分组（id(Section)）；只含弃用 / 不生效配置的二级分组不输出标题"""
    visible = set()
    current_l2 = None
    for entry in ENTRIES:
        if isinstance(entry, Section):
            if entry.level == 1:
                current_l2 = None
                visible.add(id(entry))  # 一级标题始终保留（其他页面链接其锚点）
            else:
                current_l2 = entry
                if entry.comment:
                    visible.add(id(entry))
            continue
        if entry.name.startswith('_') or is_retired(entry):
            continue
        if current_l2 is not None:
            visible.add(id(current_l2))
    return visible


def render_common(public: List[Setting]) -> List[str]:
    common = [s for s in public if s.common]
    out = [
        '## 常用配置',
        '',
        '最常修改的配置（正文中加粗标出）。按需求查找配置见'
        '[配置指南 · 按需求速查](../guides/configuration/index.md#按需求速查)。',
        '',
    ]
    out += COMMON_HEADER
    for s in common:
        out.append(
            f"| [{_code(s.name)}](#{anchor(s.name)}) | {_cell(s.common)} | "
            f"{_cell(describe_default(s))} |"
        )
    return out


def render_retired(public: List[Setting]) -> List[str]:
    retired = [s for s in public if is_retired(s)]
    out = [
        '',
        '## 附录：已弃用与不生效的配置',
        '',
        '- **已弃用**：1.8 起弃用，计划 2.0 删除；仍按旧逻辑生效（旧名的值转交给新名），'
        '设置时 `SettingManager` 发出 `DeprecationWarning`。',
        '- **不生效**：框架从不读取，设置了也没有效果；配置校验（`SETTINGS_VALIDATION`）会提示替代项。',
        '- 这些配置不生成到 `default_settings.py`。弃用清单与迁移说明另见'
        '[弃用登记](DEPRECATION.md)与[1.7 → 1.8 迁移指南](../migration/1.7-to-1.8.md)。',
        '',
    ]
    out += RETIRED_HEADER
    out += [render_retired_row(s) for s in retired]
    return out


def render() -> str:
    public = [s for s in SCHEMA.values() if not s.name.startswith('_')]
    effective = sum(1 for s in public if s.generated)
    retired = sum(1 for s in public if is_retired(s))
    registered = len(public) - effective - retired
    out: List[str] = [
        '# 配置参考',
        '',
        '<!-- 本文件由 scripts/gen_settings_doc.py 根据 crawlo/settings/schema.py 生成，请勿手工编辑 -->',
        '',
        f"共 {len(public)} 个配置项：{effective} 个有效配置（即 `crawlo/settings/default_settings.py` "
        f"中的模块属性）；{registered} 个只登记名字（框架会读取，但没有默认值，见"
        f"[附录：无默认值的配置](#附录无默认值的配置)）；{retired} 个已弃用或不生效"
        f"（见页末[附录：已弃用与不生效的配置](#附录已弃用与不生效的配置)）。"
        '配置怎么生效（优先级、环境变量、校验）见[配置指南](../guides/configuration/index.md)。',
        '',
        '- **加粗**的配置项为常用配置，汇总在下方[常用配置](#常用配置)表中。'
        '每个配置项都可用 `settings.md#<配置名小写>` 直接链接，如 `#concurrency`。',
        '- **类型**：配置校验（`SETTINGS_VALIDATION`）期望的类型；默认值为 `None` 的配置不做类型校验。',
        '  与框架读取方式一致的写法视为合法，例如整数写成 `"8"`、列表写成逗号分隔字符串、布尔写成 `"true"`。',
        '- **约束 / 可选值**：取值范围（1.8 起校验，不满足时按 `SETTINGS_VALIDATION` 告警或报错）；'
        '填类路径或短名的配置列出框架内置的可选值（由注册表生成，不做校验，也可填自己实现的类路径）。',
        '- **引入版本**：1.7.4 及以前已有的配置不标注。',
        '- 浏览器下载器另外接受 `{PLAYWRIGHT|CAMOUFOX|CLOAKBROWSER|DRISSIONPAGE}_{KEY}` 形式的覆盖'
        '（`KEY` 为 `BROWSER_*` 去掉前缀后的部分），未设置时回退到对应的 `BROWSER_*`。',
        '',
    ]
    out += render_common(public)
    visible = _visible_sections()
    table_open = False
    for entry in ENTRIES:
        if isinstance(entry, Section):
            table_open = False
            if id(entry) not in visible:
                continue
            out.append('')
            out.append(('## ' if entry.level == 1 else '### ') + entry.title)
            out.append('')
            if entry.comment:
                out.append('```text')
                out += list(entry.comment)
                out.append('```')
                out.append('')
            continue
        if entry.name.startswith('_') or is_retired(entry):
            continue
        if not table_open:
            out += TABLE_HEADER
            table_open = True
        out.append(render_row(entry))
    out += render_retired(public)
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
