#!/usr/bin/env bash
# 发布就绪检查（P0-A4）——供 CI 与开发者本地使用，转调 scripts/release_check.py
# （crawlo release / python -m crawlo.commands.release 已弃用，2.0 删除）
#
# 用法：
#   scripts/release_check.sh          # 只做 dry-run 检查（默认）
#   scripts/release_check.sh --tests  # 检查 + 跑与 CI test job 同范围的测试
set -euo pipefail

cd "$(dirname "$0")/.."

if [[ "${1:-}" == "--tests" ]]; then
  python scripts/release_check.py
else
  python scripts/release_check.py --dry-run
fi
