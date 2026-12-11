#!/usr/bin/env python
# -*- coding: UTF-8 -*-
"""
发布就绪检查（P0-A4；CLI-07 起从 ``crawlo release`` 迁出，仅源码仓库可用）

检查项：
    1. 版本号：crawlo/__version__.py 必须是合法 semver（MAJOR.MINOR.PATCH，可带 aN/bN/rcN）；
    2. CHANGELOG.md：必须存在，且包含当前版本的条目（格式 ## [x.y.z] - YYYY-MM-DD）；
    3. 发布说明：docs/releases/v{x.y.z}.md 必须存在；
    4. Git tag：若已打 tag，tag 必须与版本号一致；
    5. 测试（非 --dry-run）：全量测试套件必须通过。
开发版本（x.y.z.devN，develop 分支）只要求 CHANGELOG 有 ``## [Unreleased]`` 段且 HEAD 未打 tag。

用法（在仓库根目录）：
    python scripts/release_check.py --dry-run   # 只检查发布就绪度，不跑测试（CI 用）
    python scripts/release_check.py             # 检查 + 跑全量测试

本脚本只依赖标准库，不导入 crawlo（版本号按文本解析），未安装 crawlo 也能运行。
``crawlo release`` 在 1.8 保留为弃用桩并转调本脚本，2.0 删除。
"""

import argparse
import logging
import re
import subprocess  # nosec B404  # 固定命令数组 + shell=False，无注入面
import sys
from pathlib import Path
from typing import Callable, List, Optional, Sequence

logger = logging.getLogger("crawlo.release_check")

ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = ROOT / "crawlo" / "__version__.py"
CHANGELOG_FILE = ROOT / "CHANGELOG.md"
RELEASES_DIR = ROOT / "docs" / "releases"

# 发布版本：MAJOR.MINOR.PATCH，可带 PEP 440 预发布后缀（1.8.0a1 / 1.8.0b1 / 1.8.0rc1）
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?$")
# 开发版本：develop 分支上的 1.8.0.dev0、1.8.0a2.dev0 等，不对应任何发布
DEV_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?\.dev\d+$")
UNRELEASED_RE = re.compile(r"^## \[Unreleased\]", re.MULTILINE)
CHANGELOG_ENTRY_RE = re.compile(
    r"^## \[(\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?)\] - \d{4}-\d{2}-\d{2}",
    re.MULTILINE,
)


def get_current_version(version_file: Optional[Path] = None) -> str:
    """读取 crawlo/__version__.py 中的版本号。"""
    version_file = VERSION_FILE if version_file is None else version_file
    text = version_file.read_text(encoding="utf-8")
    match = re.search(r"__version__\s*=\s*['\"]([^'\"]+)['\"]", text)
    if not match:
        raise RuntimeError(f"无法从 {version_file} 解析版本号")
    return match.group(1)


def _head_tag(root: Optional[Path] = None) -> Optional[str]:
    """当前 HEAD 上的 tag；没有 tag 或非 git 环境（如 sdist 内）返回 None"""
    try:
        result = subprocess.run(  # nosec B607, B603
            ["git", "describe", "--tags", "--exact-match", "--abbrev=0"],
            cwd=ROOT if root is None else root,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (subprocess.SubprocessError, FileNotFoundError):
        logger.debug("git tag 检查跳过（非 git 环境）")
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def check_release_readiness(
    run_tests: bool = False,
    *,
    root: Optional[Path] = None,
    version_file: Optional[Path] = None,
    changelog_file: Optional[Path] = None,
    releases_dir: Optional[Path] = None,
    head_tag: Optional[Callable[[], Optional[str]]] = None,
) -> List[str]:
    """执行发布就绪检查，返回失败信息列表（空列表 = 全部通过）。

    路径与 tag 查询均可注入（测试与 ``crawlo.commands.release`` 兼容层使用），
    缺省为本仓库的默认位置。
    """
    root = ROOT if root is None else root
    version_file = VERSION_FILE if version_file is None else version_file
    changelog_file = CHANGELOG_FILE if changelog_file is None else changelog_file
    releases_dir = RELEASES_DIR if releases_dir is None else releases_dir
    if head_tag is None:

        def head_tag():
            return _head_tag(root)

    failures: List[str] = []

    version = get_current_version(version_file)

    # 开发版本（develop 分支）：只要求 CHANGELOG 有 [Unreleased] 段、HEAD 未被打 tag；
    # 版本条目与发布说明在切发布版本时才需要
    if DEV_VERSION_RE.match(version):
        if not changelog_file.exists():
            failures.append(f"缺少 CHANGELOG.md（{changelog_file}）")
        elif not UNRELEASED_RE.search(changelog_file.read_text(encoding="utf-8")):
            failures.append("开发版本要求 CHANGELOG.md 包含 '## [Unreleased]' 段")
        tag = head_tag()
        if tag:
            failures.append(
                f"开发版本 {version} 不应被打 tag（当前 HEAD tag: {tag!r}）"
            )
        return failures

    # 1. semver
    if not SEMVER_RE.match(version):
        failures.append(f"版本号 {version!r} 不是合法 semver（期望 MAJOR.MINOR.PATCH）")

    # 2. CHANGELOG 存在 + 包含当前版本条目
    if not changelog_file.exists():
        failures.append(f"缺少 CHANGELOG.md（{changelog_file}）")
    else:
        text = changelog_file.read_text(encoding="utf-8")
        entries = CHANGELOG_ENTRY_RE.findall(text)
        if version not in entries:
            failures.append(
                f"CHANGELOG.md 缺少当前版本条目 [ {version} ] "
                f"（期望格式: ## [{version}] - YYYY-MM-DD）"
            )
        # 不允许同一版本出现两次
        duplicates = {v for v in entries if entries.count(v) > 1}
        if duplicates:
            failures.append(f"CHANGELOG.md 版本条目重复: {sorted(duplicates)}")

    # 3. 发布说明
    release_doc = releases_dir / f"v{version}.md"
    if not release_doc.exists():
        failures.append(f"缺少发布说明 docs/releases/v{version}.md")

    # 4. Git tag 一致性（仅当存在 tag 时校验）
    tag = head_tag()
    if tag:
        expected = f"v{version}"
        if tag != expected:
            failures.append(
                f"当前 HEAD 的 git tag {tag!r} 与版本号 {expected!r} 不一致"
            )

    # 5. 全量测试（仅非 --dry-run）
    if run_tests and not failures:
        logger.info("运行全量测试套件（发布前验证）...")
        result = subprocess.run(  # nosec B607, B603
            [sys.executable, "-m", "pytest", "tests/", "-q"],
            cwd=root,
            timeout=1800,
        )
        if result.returncode != 0:
            failures.append("全量测试未通过")

    return failures


def build_parser(prog: str = "release_check.py") -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog,
        description="发布就绪检查：semver + CHANGELOG 条目 + docs/releases 发布说明 + git tag 一致性",
        allow_abbrev=False,
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="只检查发布就绪度，不跑全量测试（CI 用）"
    )
    return parser


def report(failures: Sequence[str], version: str, dry_run: bool) -> int:
    """打印检查结果并返回退出码。"""
    if not failures:
        if DEV_VERSION_RE.match(version):
            print(f"OK: Crawlo {version} 为开发版本，开发分支检查通过（不可发布）")
            return 0
        print(
            f"OK: Crawlo {version} 发布就绪"
            + ("（dry-run，未跑测试）" if dry_run else "（全量测试已通过）")
        )
        return 0

    print(f"发布就绪检查失败（{len(failures)} 项）：", file=sys.stderr)
    for failure in failures:
        print(f"  - {failure}", file=sys.stderr)
    return 1


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(sys.argv[1:] if argv is None else list(argv))
    failures = check_release_readiness(run_tests=not args.dry_run)
    return report(failures, get_current_version(), args.dry_run)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    sys.exit(main())
