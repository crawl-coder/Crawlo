#!/usr/bin/env python
# -*- coding: UTF-8 -*-
"""
CI 非阻塞基准（TEST-08）
======================

对当前代码（以及可选的 1.7.5 基线）各运行 throughput_bench.py 若干次取中位数，
输出 Markdown 表格；在 GitHub Actions 中写入 job summary（$GITHUB_STEP_SUMMARY）。

指标：吞吐（页/秒）、裸 aiohttp + parsel 上限及占比、每请求创建的任务数、峰值内存。
尚未覆盖（随新运行时补齐）：每请求 Redis 命令数、事件循环延迟 P99、多域名延迟槽利用率。

用法::

    python scripts/ci_bench.py                                   # 只测当前代码
    python scripts/ci_bench.py --baseline-python /path/to/py      # 同时测基线（如装有 crawlo==1.7.5 的环境）

基线解释器在仓库外的临时目录中运行同一份脚本，因此导入的是它自己环境里的 crawlo。
本脚本始终以 0 退出（非阻塞）；吞吐低于基线 95% 时在报告中标注。
"""

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
from pathlib import Path

BENCH = Path(__file__).resolve().parent / "throughput_bench.py"


def _run(python, n, concurrency, port, cwd, extra):
    cmd = [
        python,
        str(BENCH),
        "-n",
        str(n),
        "-c",
        str(concurrency),
        "--port",
        str(port),
        "--json",
        *extra,
    ]
    out = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd, timeout=600)
    for line in reversed(out.stdout.strip().splitlines()):
        if line.startswith("{"):
            return json.loads(line)
    raise RuntimeError(f"基准未输出结果：{out.stderr[-500:]}")


def measure(python, n, concurrency, repeat, port_base, cwd, extra):
    runs = [
        _run(python, n, concurrency, port_base + i, cwd, extra) for i in range(repeat)
    ]
    keys = [k for k, v in runs[0].items() if isinstance(v, (int, float))]
    return {k: statistics.median(r[k] for r in runs if k in r) for k in keys}


def _version(python, cwd):
    code = "import crawlo; print(crawlo.__version__)"
    try:
        return subprocess.run(
            [python, "-c", code], capture_output=True, text=True, cwd=cwd, timeout=60
        ).stdout.strip()
    except Exception:
        return "?"


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("-n", type=int, default=3000)
    parser.add_argument("-c", "--concurrency", type=int, default=32)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--baseline-python", default=None)
    args = parser.parse_args()

    current = measure(
        sys.executable,
        args.n,
        args.concurrency,
        args.repeat,
        19300,
        None,
        ["--ceiling", "--count-tasks"],
    )
    rows = [("当前·现有引擎", _version(sys.executable, None), current)]
    # 1.8 新运行时（LEGACY_ENGINE=False，1.8.0b1 起默认）
    runtime = measure(
        sys.executable,
        args.n,
        args.concurrency,
        args.repeat,
        19500,
        None,
        ["--count-tasks", "--engine", "runtime"],
    )
    rows.append(("当前·新运行时（默认）", _version(sys.executable, None), runtime))
    baseline = None
    if args.baseline_python:
        with tempfile.TemporaryDirectory() as tmp:
            baseline = measure(
                args.baseline_python,
                args.n,
                args.concurrency,
                args.repeat,
                19400,
                tmp,
                ["--count-tasks"],
            )
            rows.append(("基线", _version(args.baseline_python, tmp), baseline))

    lines = [
        f"### Crawlo 基准（{args.n} 页，并发 {args.concurrency}，{args.repeat} 次中位数）",
        "",
        "| 版本 | crawlo | 页/秒 | 裸上限页/秒 | 占比 | 每请求任务数 | 峰值内存 MB |",
        "|---|---|---|---|---|---|---|",
    ]
    for label, version, r in rows:
        lines.append(
            f"| {label} | {version} | {r.get('pages_per_s', '-'):.0f} | "
            f"{r.get('raw_pages_per_s', 0) or '-'} | {r.get('ratio', '-')} | "
            f"{r.get('tasks_per_request', '-')} | {r.get('peak_rss_mb', '-'):.0f} |"
        )
    if baseline:
        # 与默认引擎比较（1.8.0b1 起为新运行时）
        change = runtime["pages_per_s"] / baseline["pages_per_s"] - 1
        flag = "⚠️ 低于基线 95%" if change < -0.05 else "✅"
        lines += ["", f"吞吐相对基线（默认引擎）：{change:+.1%} {flag}"]
    lines += [
        "",
        "未覆盖（随新运行时补齐）：每请求 Redis 命令数、事件循环延迟 P99、多域名延迟槽利用率。",
    ]
    report = "\n".join(lines) + "\n"
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
