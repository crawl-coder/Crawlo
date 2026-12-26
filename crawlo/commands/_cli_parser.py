#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
命令行参数解析公共工具（CLI-03）

每个命令模块提供 ``build_parser() -> argparse.ArgumentParser``（prog 为
``crawlo <name>``），``main(args)`` 用本模块的 ``parse_command_args`` 解析：

- 选项与位置参数可任意交错（``parse_known_intermixed_args``）；
- 未知参数 1.8 打印警告后忽略（此前被静默忽略或被误当位置参数），2.0 改为报错；
- ``-h/--help`` 由 argparse 处理，打印该命令自己的帮助并以 0 退出。

带子命令的命令（cluster / dead-letter）用 ``split_subcommand`` 先取出子命令名，
再交给子命令自己的 parser 做交错解析：``add_subparsers`` 的子 parser 走
``parse_known_args``，Python 3.10/3.11 下 ``nargs='?'`` 位置参数会被提前空匹配，
``p --redis-url URL s`` 这类历史写法会错位。
"""

import argparse
import sys
from typing import Iterable, List, Optional, Sequence, Tuple

UNKNOWN_ARGS_NOTICE = "1.8 起仅警告并忽略，2.0 将报错"


def build_command_parser(
    name: str,
    description: str,
    epilog: Optional[str] = None,
    **kwargs,
) -> argparse.ArgumentParser:
    """创建 ``crawlo <name>`` 命令的 parser（禁用前缀缩写，避免 ``--conf`` 之类误匹配）。"""
    return argparse.ArgumentParser(
        prog=f"crawlo {name}",
        description=description,
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
        **kwargs,
    )


def warn_unknown_args(prog: str, unknown: Sequence[str]) -> None:
    """打印未知参数警告（stderr，不影响 --json 等 stdout 输出）。"""
    if not unknown:
        return
    print(
        f"警告: {prog} 无法识别的参数已忽略: {' '.join(unknown)}"
        f"（{UNKNOWN_ARGS_NOTICE}；使用 {prog} -h 查看可用参数）",
        file=sys.stderr,
    )


def parse_known(
    parser: argparse.ArgumentParser, args: Iterable[str]
) -> Tuple[argparse.Namespace, List[str]]:
    """交错解析，返回 (namespace, 未知参数列表)，不打印警告。"""
    return parser.parse_known_intermixed_args(list(args))


def parse_command_args(
    parser: argparse.ArgumentParser, args: Iterable[str]
) -> argparse.Namespace:
    """交错解析并对未知参数打印警告。"""
    namespace, unknown = parse_known(parser, args)
    warn_unknown_args(parser.prog, unknown)
    return namespace


def subcommand_parsers(parser: argparse.ArgumentParser) -> dict:
    """返回 parser 中 ``add_subparsers`` 注册的 {子命令名: 子 parser}。"""
    for action in parser._actions:  # noqa: SLF001 - argparse 无公开访问方式
        if isinstance(action, argparse._SubParsersAction):  # noqa: SLF001
            return dict(action.choices)
    return {}


def split_subcommand(
    args: Iterable[str], value_options: Sequence[str] = ()
) -> Tuple[Optional[str], List[str]]:
    """取出第一个位置参数作为子命令名，返回 (子命令名或 None, 其余参数)。

    ``value_options`` 中的选项（如 ``--redis-url``）后面跟的值不会被当成子命令，
    以支持 ``crawlo cluster --redis-url URL state p s`` 这种把公共选项写在前面的写法。
    ``-h/--help`` 出现在子命令名之前时返回 (None, ['--help'])，由调用方显示总帮助。
    """
    args = list(args)
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-h", "--help"):
            return None, ["--help"]
        if arg in value_options:
            i += 2
            continue
        if arg.startswith("-") and arg != "-":
            i += 1
            continue
        return arg, args[:i] + args[i + 1 :]
    return None, args
