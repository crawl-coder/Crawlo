#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
命令行入口：crawlo release [--dry-run]（CLI-07 起为弃用桩，计划 2.0 删除）

发布就绪检查已迁到仓库脚本 ``scripts/release_check.py``（只在源码仓库中存在）：

    python scripts/release_check.py --dry-run   # 只检查发布就绪度，不跑测试（CI 用）
    python scripts/release_check.py             # 检查 + 跑 CI 测试集

本命令的行为：
- 在源码仓库（含 editable 安装）中运行：打印弃用提示后转调该脚本，结果与退出码不变；
- 在 wheel 安装中运行：提示"仅源码仓库可用"并以 1 退出（此前会在 site-packages 下
  查找 CHANGELOG / docs 并恒失败，非 dry-run 还会在 site-packages 跑 pytest，[11 B14]）。

兼容：``VERSION_FILE`` / ``CHANGELOG_FILE`` / ``RELEASES_DIR`` / ``_head_tag`` 仍为本模块
属性，``check_release_readiness`` 在调用时读取它们，monkeypatch 本模块的写法继续有效；
``SEMVER_RE`` / ``DEV_VERSION_RE`` 等常量按需从脚本转出。
"""

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT_FILE = ROOT / "scripts" / "release_check.py"
VERSION_FILE = ROOT / "crawlo" / "__version__.py"
CHANGELOG_FILE = ROOT / "CHANGELOG.md"
RELEASES_DIR = ROOT / "docs" / "releases"

SOURCE_ONLY_MESSAGE = (
    "crawlo release 仅源码仓库可用：发布就绪检查已迁到仓库脚本 "
    "scripts/release_check.py，请在 Crawlo 源码仓库根目录运行 "
    "python scripts/release_check.py [--dry-run]"
)
DEPRECATION_MESSAGE = (
    "DeprecationWarning: crawlo release 已弃用（计划 2.0 删除），"
    "请改用 python scripts/release_check.py [--dry-run]"
)

# 按需从脚本转出的常量（PEP 562 模块 __getattr__）
_REEXPORTED = (
    "SEMVER_RE",
    "DEV_VERSION_RE",
    "UNRELEASED_RE",
    "CHANGELOG_ENTRY_RE",
)

_impl_module = None


def is_source_checkout() -> bool:
    """当前 crawlo 包是否位于源码仓库中（存在 scripts/release_check.py 与 pyproject.toml）"""
    return (
        SCRIPT_FILE.is_file()
        and VERSION_FILE.is_file()
        and (ROOT / "pyproject.toml").is_file()
    )


def _impl():
    """加载 scripts/release_check.py（仅源码仓库可用）"""
    global _impl_module
    if _impl_module is None:
        if not SCRIPT_FILE.is_file():
            raise RuntimeError(SOURCE_ONLY_MESSAGE)
        spec = importlib.util.spec_from_file_location(
            "crawlo_scripts_release_check", SCRIPT_FILE
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _impl_module = module
    return _impl_module


def __getattr__(name):
    if name in _REEXPORTED:
        try:
            return getattr(_impl(), name)
        except RuntimeError as exc:
            raise AttributeError(f"{name}: {exc}") from exc
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def get_current_version() -> str:
    """读取 crawlo/__version__.py 中的版本号。"""
    return _impl().get_current_version(VERSION_FILE)


def _head_tag():
    """当前 HEAD 上的 tag；没有 tag 或非 git 环境返回 None"""
    return _impl()._head_tag(ROOT)


def check_release_readiness(run_tests: bool = False) -> list:
    """执行发布就绪检查，返回失败信息列表（空列表 = 全部通过）。

    在调用时读取本模块的路径属性与 ``_head_tag``，兼容 monkeypatch 本模块的旧用法。
    """
    module = sys.modules[__name__]
    return _impl().check_release_readiness(
        run_tests,
        root=ROOT,
        version_file=module.VERSION_FILE,
        changelog_file=module.CHANGELOG_FILE,
        releases_dir=module.RELEASES_DIR,
        head_tag=module._head_tag,
    )


def build_parser():
    """``crawlo release`` 的 parser（CLI-03/07，弃用桩）"""
    from crawlo.commands._cli_parser import build_command_parser

    parser = build_command_parser(
        "release",
        "【已弃用，2.0 删除】发布就绪检查，仅源码仓库可用；"
        "请改用 python scripts/release_check.py [--dry-run]",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="只检查发布就绪度，不跑测试"
    )
    return parser


def main(args):
    from crawlo.commands._cli_parser import parse_command_args

    ns = parse_command_args(build_parser(), args)

    if not is_source_checkout():
        print(SOURCE_ONLY_MESSAGE, file=sys.stderr)
        return 1

    print(DEPRECATION_MESSAGE, file=sys.stderr)
    failures = check_release_readiness(run_tests=not ns.dry_run)
    return _impl().report(failures, get_current_version(), ns.dry_run)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
