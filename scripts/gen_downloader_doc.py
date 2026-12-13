#!/usr/bin/env python
# -*- coding: UTF-8 -*-
"""
DOC-06：由各下载器类的 ``capabilities`` 声明生成下载器能力表 ``docs/reference/downloaders.md``

静态读取源码（AST），不导入实现模块：生成结果与本机是否安装 playwright / h2 等可选依赖无关。
能力取决于运行时是否装有某个包时（如 httpx 的 HTTP/2 需要 h2），表中以星号标注。

用法::

    python scripts/gen_downloader_doc.py           # 重新生成
    python scripts/gen_downloader_doc.py --check   # 只检查是否与源码一致（不一致时退出码 1）
"""

import argparse
import ast
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from crawlo.downloader import _BUILTIN_DOWNLOADERS, _SHORT_NAMES  # noqa: E402

TARGET = ROOT / 'docs' / 'reference' / 'downloaders.md'
PACKAGE_DIR = ROOT / 'crawlo' / 'downloader'

#: 能力列（顺序固定）及说明
CAPABILITIES: List[Tuple[str, str, str]] = [
    ('http2', 'HTTP/2', '支持 HTTP/2；`DOWNLOAD_HTTP2` / `meta["http2"]` 据此路由'),
    ('tls_fingerprint', 'TLS 指纹', '模拟浏览器 TLS 指纹'),
    ('javascript', 'JavaScript', '执行页面脚本（浏览器下载器）'),
]


def _string_set(node: ast.AST) -> Optional[frozenset]:
    """``frozenset()`` / ``frozenset({'a', ...})`` / ``frozenset(['a'])`` → 字符串集合"""
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == 'frozenset'
    ):
        if not node.args:
            return frozenset()
        arg = node.args[0]
        if isinstance(arg, (ast.Set, ast.List, ast.Tuple)) and all(
            isinstance(e, ast.Constant) and isinstance(e.value, str) for e in arg.elts
        ):
            return frozenset(e.value for e in arg.elts)  # type: ignore[attr-defined]
    return None


def _resolve(node: ast.AST, names: Dict[str, ast.AST]) -> Tuple[frozenset, frozenset]:
    """返回 (能力, 其中依赖可选依赖的能力)"""
    if isinstance(node, ast.Name) and node.id in names:
        return _resolve(names[node.id], names)
    if isinstance(node, ast.IfExp):
        body, _ = _resolve(node.body, names)
        orelse, _ = _resolve(node.orelse, names)
        return body | orelse, body ^ orelse
    value = _string_set(node)
    if value is None:
        raise ValueError(f"无法静态解析 capabilities：{ast.dump(node)}")
    return value, frozenset()


def read_capabilities(module_name: str, class_name: str) -> Tuple[frozenset, frozenset]:
    tree = ast.parse((PACKAGE_DIR / f'{module_name}.py').read_text(encoding='utf-8'))
    names = {
        target.id: stmt.value
        for stmt in tree.body
        if isinstance(stmt, ast.Assign)
        for target in stmt.targets
        if isinstance(target, ast.Name)
    }
    for stmt in tree.body:
        if isinstance(stmt, ast.ClassDef) and stmt.name == class_name:
            for item in stmt.body:
                if isinstance(item, ast.Assign) and any(
                    isinstance(t, ast.Name) and t.id == 'capabilities'
                    for t in item.targets
                ):
                    return _resolve(item.value, names)
            return frozenset(), frozenset()  # 未声明：继承基类（无能力）
    raise ValueError(f"{module_name}.py 中没有类 {class_name}")


def _extras() -> frozenset:
    """setup.cfg 中声明的 extras 名"""
    import configparser

    parser = configparser.ConfigParser()
    parser.read(ROOT / 'setup.cfg', encoding='utf-8')
    return frozenset(parser['options.extras_require'])


def render() -> str:
    aliases: Dict[str, List[str]] = {}
    for short, cls in _SHORT_NAMES.items():
        aliases.setdefault(cls, []).append(short)

    lines = [
        '# 下载器能力表',
        '',
        '<!-- 本文件由 scripts/gen_downloader_doc.py 根据各下载器类的 capabilities 声明生成，'
        '请勿手工编辑 -->',
        '',
        '内置下载器及其声明的能力（`DownloaderBase.capabilities`）。`DOWNLOAD_HTTP2=True` 或',
        "`meta['http2']=True` 时，`HybridDownloader` 把协议请求路由到声明了 `http2` 的下载器；",
        '非 Hybrid 的下载器不支持 HTTP/2 时启动报错。选型建议见'
        '[下载器选择与使用指南](../guides/downloader-guide.md)。',
        '',
        '| 下载器 | 短名称 | 类别 | '
        + ' | '.join(c[1] for c in CAPABILITIES)
        + ' | 安装 |',
        '|---|---|---|' + '---|' * len(CAPABILITIES) + '---|',
    ]
    extras = _extras()
    for class_name, (module_name, package, extra) in _BUILTIN_DOWNLOADERS.items():
        if class_name == 'HybridDownloader':
            continue
        if extra and extra not in extras:
            raise ValueError(
                f"{class_name} 的安装提示指向 setup.cfg 中不存在的 extras：{extra}"
            )
        caps, conditional = read_capabilities(module_name, class_name)
        unknown = caps - {c[0] for c in CAPABILITIES}
        if unknown:
            raise ValueError(f"{class_name} 声明了未登记的能力 {sorted(unknown)}")
        kind = '浏览器' if 'javascript' in caps else '协议'
        cells = []
        for key, _, _ in CAPABILITIES:
            if key in conditional:
                cells.append('✓\\*')
            else:
                cells.append('✓' if key in caps else '—')
        dependency = f'`pip install "crawlo[{extra}]"`' if extra else '随 crawlo 安装'
        short = ' / '.join(f"`{s}`" for s in aliases.get(class_name, [])) or '—'
        lines.append(
            f"| `{class_name}` | {short} | {kind} | "
            + ' | '.join(cells)
            + f" | {dependency} |"
        )
    lines += [
        '',
        '`HybridDownloader`（短名称 `hybrid`，默认下载器）本身不声明能力：它按路由规则把请求交给上表中的协议 / '
        '动态下载器，HTTP/2 请求交给声明了 `http2` 的协议下载器。',
        '',
        '能力说明：',
        '',
    ]
    lines += [f"- **{label}**（`{key}`）：{desc}" for key, label, desc in CAPABILITIES]
    lines += [
        '- **✓\\***：该能力取决于运行时是否装有相应的包（`HttpXDownloader` 的 HTTP/2 需要 `h2`，'
        'crawlo 默认依赖 `httpx[http2]` 已包含；手动卸载 `h2` 后不再声明 HTTP/2）。',
        '',
    ]
    return '\n'.join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    content = render()
    if args.check:
        current = TARGET.read_text(encoding='utf-8') if TARGET.exists() else ''
        if current != content:
            print(
                f"{TARGET.relative_to(ROOT)} 与下载器源码不一致，"
                "请运行 python scripts/gen_downloader_doc.py"
            )
            return 1
        return 0
    TARGET.write_text(content, encoding='utf-8')
    print(f"已生成 {TARGET.relative_to(ROOT)}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
