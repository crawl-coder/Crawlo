#!/usr/bin/env python
# -*- coding: UTF-8 -*-
"""
REL-01：维护分支漏合检查

``release/x.y`` 上自切出点（``vX.Y.Z`` tag）以来、带缺陷 ID 的提交，
必须在目标分支（默认 ``origin/develop``）上有对应提交。满足任一即算已同步：

1. 目标分支上存在提交信息含 ``(cherry picked from commit <hash>)``（``git cherry-pick -x``）；
2. 目标分支上存在提交信息含同一缺陷 ID（如 ``CLU-B20``）；
3. ``git cherry`` 判定补丁内容相同（等价提交）。

提交信息中可写 ``No-Backport: <原因>`` 显式豁免（例如仅适用于 1.7 的修复）。

用法::

    python scripts/check_backports.py                       # release/1.7 → develop
    python scripts/check_backports.py --release origin/release/1.7 --target origin/develop
"""

import argparse
import re
import subprocess
import sys

# 缺陷 ID：包前缀 + -B + 序号（可带后缀字母），如 QUE-B3b、CLU-B20、MW-B20
DEFECT_ID_RE = re.compile(r"\b[A-Z]{2,8}-B\d+[a-z]?\b")
NO_BACKPORT_RE = re.compile(r"^No-Backport:", re.MULTILINE)


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True
    ).stdout


def branch_point(release: str) -> str:
    """维护分支的切出点：release 可达的最近 v* tag"""
    return git("describe", "--tags", "--abbrev=0", "--match", "v*", release).strip()


def release_commits(base: str, release: str):
    """[(hash, 完整提交信息)]，不含合并提交"""
    out = git("log", "--no-merges", "--format=%H%x00%B%x01", f"{base}..{release}")
    for entry in filter(None, (e.strip() for e in out.split("\x01"))):
        sha, _, body = entry.partition("\x00")
        yield sha.strip(), body


def equivalent_on_target(target: str, release: str) -> set:
    """git cherry：'-' 开头的提交在 target 上已有等价补丁"""
    out = git("cherry", target, release)
    return {line[2:].strip() for line in out.splitlines() if line.startswith("- ")}


def find_missing(release: str, target: str, base: str = None):
    base = base or branch_point(release)
    target_log = git("log", "--format=%B", target)
    equivalent = equivalent_on_target(target, release)
    missing = []
    for sha, body in release_commits(base, release):
        ids = sorted(set(DEFECT_ID_RE.findall(body)))
        if not ids or NO_BACKPORT_RE.search(body):
            continue
        if sha in equivalent or f"cherry picked from commit {sha}" in target_log:
            continue
        if all(i in target_log for i in ids):
            continue
        missing.append((sha, ids, body.splitlines()[0] if body else ""))
    return base, missing


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--release", default="origin/release/1.7")
    parser.add_argument("--target", default="origin/develop")
    parser.add_argument("--base", default=None, help="切出点，默认自动取最近 v* tag")
    args = parser.parse_args(argv)

    base, missing = find_missing(args.release, args.target, args.base)
    if not missing:
        print(
            f"[backport] {args.release}（自 {base}）的缺陷修复均已同步到 {args.target}"
        )
        return 0
    print(f"[backport] {args.release} 上以下修复未同步到 {args.target}：")
    for sha, ids, subject in missing:
        print(f"  {sha[:10]} {', '.join(ids)}  {subject}")
    print(
        "处理：git cherry-pick -x <hash>（格式冲突时加 -X ignore-all-space 后再 ruff format）；"
        "不适用于目标分支的修复在原提交信息中写 'No-Backport: <原因>'。"
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
