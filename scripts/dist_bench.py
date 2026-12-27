#!/usr/bin/env python
# -*- coding: UTF-8 -*-
"""
真实 Redis 分布式基线（ROADMAP r2，PERF-05）
============================================
本地 mock 站点 + N 个 worker 进程（redis_stream 队列、Redis 去重、种子锁与协调退出），
共同抓取 N 个页面。两种模式：

- ``seeds``：纯种子，``-n`` 个种子页、无子请求；
- ``children``：种子 + 子请求，每个种子页产出 ``--children K`` 个子请求（子请求页不再产出），
  种子数取 ``n // (1 + K)``，总页数约为 ``n``。

输出：

- 吞吐（页/秒）：全部页面数 /（最后一次解析 − 最早一个 worker 启动），不计空闲超时的尾巴；
- 每请求 Redis 命令数，两种口径：

  - **客户端命令数**（``client_cmds_per_request``，退出标准"每请求 ≤ 6"按此口径）：worker 进程内
    统计 redis-py 发出的命令，``EVALSHA`` 计 1 条、pipeline 内每条计 1 条（事务 pipeline 另计
    ``MULTI`` / ``EXEC``）；
  - **commandstats**（``redis_cmds_per_request``，1.8.1 及以前的口径）：``INFO commandstats`` 前后差分，
    Lua 脚本内部执行的命令也计入（如每个新请求 2 次 ``EVALSHA`` 去重，在这里计约 4 条）。
    基准自身的 ``INFO`` 与 PEL 采样命令已扣除；Redis 实例上的其他客户端会计入，请用独立实例；

- 各 worker 处理的页面数（观察负载是否均衡）；
- PEL 峰值：每 50ms 采样一次 ``XPENDING`` 汇总，给出全组峰值与单个 consumer 的峰值
  （新运行时单个 worker 不超过就绪窗口 2×CONCURRENCY，SCN-C-02 / STAB-08）。

用法::

    python scripts/dist_bench.py --redis-url redis://127.0.0.1:6379/0
    python scripts/dist_bench.py --redis-url redis://127.0.0.1:6379/0 --children 4
    python scripts/dist_bench.py --redis-url redis://127.0.0.1:6379/0 --modes seeds,children \\
        --repeat 3 --json-out dist.json --baseline scripts/dist_bench_baseline.json

``--baseline`` 与上一版本的结果（本脚本的 JSON 输出）对比：吞吐低于基线 95%、客户端命令数
高于基线 5% 或超过 6 时在表格中标注（只标注，退出码不受影响）。基线来自不同环境
（``--env-label`` 不同）时只比较命令数，吞吐仅列出。在 GitHub Actions 中表格同时写入
job summary（``$GITHUB_STEP_SUMMARY``）。

注意：mock 站点、worker 与 Redis 在同一台机器上竞争 CPU，结果用于版本间相对比较。
每次运行使用新的 PROJECT_NAME，结束后删除该命名空间的键。
"""

import argparse
import json
import multiprocessing as mp
import os
import platform
import statistics
import subprocess  # nosec B404
import sys
import threading
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
PORT = 8766
SPIDER = "dist_bench"
MODES = ("seeds", "children")
#: 退出标准：每请求客户端命令数上限（PERF-04）
CMDS_LIMIT = 6.0
#: 吞吐低于基线的这个比例时标注（PERF-05）
THROUGHPUT_FLOOR = 0.95
#: 客户端命令数高于基线的这个比例时标注
CMDS_CEILING = 1.05


def _commandstats(redis_url: str) -> Dict[str, int]:
    import redis

    client = redis.Redis.from_url(redis_url)
    try:
        stats = client.info("commandstats")
    finally:
        client.close()
    return {k: int(v.get("calls", 0)) for k, v in stats.items()}


def _cleanup(redis_url: str, project: str) -> int:
    import redis

    client = redis.Redis.from_url(redis_url)
    removed = 0
    try:
        for key in client.scan_iter(match=f"crawlo:{project}*", count=1000):
            removed += int(client.delete(key))
    finally:
        client.close()
    return removed


def _install_command_counter() -> Counter:
    """统计本进程经 redis-py 异步客户端发出的命令（客户端口径）。

    普通命令与 ``EVALSHA`` 各计 1 条（不展开脚本内部命令）；pipeline 内每条计 1 条，
    事务 pipeline 另计 ``MULTI`` / ``EXEC``。
    """
    counts: Counter = Counter()
    try:
        from redis.asyncio import client as aio_client
    except ImportError:  # pragma: no cover
        return counts

    original_execute = aio_client.Redis.execute_command
    original_pipeline = aio_client.Pipeline.execute

    async def execute_command(self, *args, **options):
        if args:
            counts[str(args[0]).split(" ")[0].lower()] += 1
        return await original_execute(self, *args, **options)

    async def pipeline_execute(self, *args, **kwargs):
        stack = list(getattr(self, "command_stack", []) or [])
        for entry in stack:
            command = (
                entry[0] if isinstance(entry, tuple) else getattr(entry, "args", ())
            )
            if command:
                counts[str(command[0]).split(" ")[0].lower()] += 1
        if stack and getattr(self, "is_transaction", False):
            counts["multi"] += 1
            counts["exec"] += 1
        return await original_pipeline(self, *args, **kwargs)

    aio_client.Redis.execute_command = execute_command
    aio_client.Pipeline.execute = pipeline_execute
    return counts


class _PelSampler(threading.Thread):
    """每 ``interval`` 秒读一次各 Stream 的 ``XPENDING`` 汇总，记录 PEL 峰值"""

    def __init__(self, redis_url: str, project: str, interval: float = 0.05):
        super().__init__(daemon=True)
        base = f"crawlo:{project}:{SPIDER}"
        self.streams = [f"{base}:stream:tasks", f"{base}:stream:tasks:high"]
        self.group = f"{base}:group:workers"
        self.redis_url = redis_url
        self.interval = interval
        self.peak_total = 0
        self.peak_consumer = 0
        self.calls = 0  # 采样发出的 XPENDING 条数（从 commandstats 中扣除）
        self._stop_event = threading.Event()

    def run(self) -> None:
        import redis

        client = redis.Redis.from_url(self.redis_url)
        try:
            while not self._stop_event.is_set():
                total = 0
                per_consumer: Counter = Counter()
                for stream in self.streams:
                    self.calls += 1
                    try:
                        summary = client.xpending(stream, self.group)
                    except Exception:  # Stream / 消费组尚未创建
                        continue
                    total += int(summary.get("pending") or 0)
                    for item in summary.get("consumers") or []:
                        name = item.get("name")
                        per_consumer[name] += int(item.get("pending") or 0)
                self.peak_total = max(self.peak_total, total)
                if per_consumer:
                    self.peak_consumer = max(
                        self.peak_consumer, max(per_consumer.values())
                    )
                self._stop_event.wait(self.interval)
        finally:
            client.close()

    def stop(self) -> None:
        self._stop_event.set()
        self.join(timeout=5)


def worker(args) -> None:
    """单个 worker 进程：运行分布式爬虫，结束后在 stdout 输出一行 JSON"""
    import asyncio

    client_counts = _install_command_counter()

    from crawlo import Request, Spider
    from crawlo.crawler import CrawlerProcess
    from crawlo.settings.setting_manager import SettingManager

    n, port, children = args.n, args.port, args.children
    parsed = {"count": 0, "last": 0.0}

    class DistBenchSpider(Spider):
        name = SPIDER

        def start_requests(self):
            for i in range(n):
                yield Request(f"http://127.0.0.1:{port}/p/{i}", callback=self.parse)

        def parse(self, response):
            response.xpath("//title/text()").get()
            response.css("div.item a::attr(href)").getall()
            parsed["count"] += 1
            parsed["last"] = time.time()
            if children and "-" not in response.url.rsplit("/", 1)[-1]:
                seed = response.url.rsplit("/", 1)[-1]
                for j in range(children):
                    yield Request(
                        f"http://127.0.0.1:{port}/p/{seed}-{j}", callback=self.parse
                    )

    settings = {
        "CONCURRENCY": args.concurrency,
        "LOG_LEVEL": "WARNING",
        "DOWNLOAD_DELAY": 0,
        "RUN_MODE": "distributed",
        "QUEUE_TYPE": "redis_stream",
        "PROJECT_NAME": args.project,
        "REDIS_URL": args.redis_url,
        "DISTRIBUTED_WORKER_IDLE_TIMEOUT": args.idle_timeout,
        "STATS_DUMP": False,
    }
    started = time.time()
    asyncio.run(
        CrawlerProcess(SettingManager()).crawl(DistBenchSpider, settings=settings)
    )
    print(
        json.dumps(
            {
                "pages": parsed["count"],
                "started": started,
                "last_parse": parsed["last"],
                "exited": time.time(),
                "client_commands": dict(client_counts),
            }
        ),
        flush=True,
    )


def _per_request(total: int, pages: int) -> float:
    return round(total / max(pages, 1), 2)


def run_once(args, children: int) -> Dict[str, Any]:
    project = f"dist_bench_{uuid.uuid4().hex[:8]}"
    seeds = args.n if not children else max(1, args.n // (1 + children))
    expected = seeds * (1 + children)
    sampler = _PelSampler(args.redis_url, project)
    before = _commandstats(args.redis_url)
    sampler.start()
    cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--worker",
        "-n",
        str(seeds),
        "-c",
        str(args.concurrency),
        "--children",
        str(children),
        "--port",
        str(args.port),
        "--redis-url",
        args.redis_url,
        "--project",
        project,
        "--idle-timeout",
        str(args.idle_timeout),
    ]
    procs = [
        subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
        )  # nosec B603
        for _ in range(args.workers)
    ]
    results: List[Dict[str, Any]] = []
    try:
        for p in procs:
            out, _ = p.communicate(timeout=args.timeout)
            line = [x for x in out.splitlines() if x.startswith("{")]
            results.append(
                json.loads(line[-1]) if line else {"pages": 0, "error": p.returncode}
            )
    finally:
        sampler.stop()
    after = _commandstats(args.redis_url)
    _cleanup(args.redis_url, project)

    pages = sum(r.get("pages", 0) for r in results)
    start = min((r["started"] for r in results if "started" in r), default=0.0)
    last = max((r.get("last_parse", 0) for r in results), default=0.0)
    elapsed = max(last - start, 1e-6)

    server = {
        k.replace("cmdstat_", ""): after.get(k, 0) - before.get(k, 0) for k in after
    }
    # 扣除基准自身发出的命令：前后两次 INFO commandstats 与 PEL 采样的 XPENDING
    server["info"] = server.get("info", 0) - 1
    server["xpending"] = server.get("xpending", 0) - sampler.calls
    server = {k: v for k, v in server.items() if v > 0}
    client: Counter = Counter()
    for r in results:
        client.update(r.get("client_commands") or {})
    server_total = sum(server.values())
    client_total = sum(client.values())
    return {
        "workers": args.workers,
        "concurrency": args.concurrency,
        "children_per_seed": children,
        "seeds": seeds,
        "pages": pages,
        "expected": expected,
        "seconds": round(elapsed, 2),
        "pages_per_s": round(pages / elapsed),
        "client_cmds_per_request": _per_request(client_total, pages),
        "redis_cmds_per_request": _per_request(server_total, pages),
        "per_worker_pages": [r.get("pages", 0) for r in results],
        "pel_peak": sampler.peak_total,
        "pel_peak_per_worker": sampler.peak_consumer,
        "client_commands": dict(sorted(client.items(), key=lambda kv: -kv[1])),
        "top_commands": dict(sorted(server.items(), key=lambda kv: -kv[1])[:10]),
    }


def run_mode(args, mode: str) -> Dict[str, Any]:
    children = args.children if mode == "children" else 0
    runs = [run_once(args, children) for _ in range(args.repeat)]
    median = sorted(runs, key=lambda r: r["pages_per_s"])[len(runs) // 2]
    return {
        "children_per_seed": children,
        "runs": runs,
        "median_pages_per_s": statistics.median(r["pages_per_s"] for r in runs),
        "median_run": median,
    }


def _flags(mode: str, report: Dict[str, Any], baseline, same_env: bool) -> List[str]:
    flags = []
    run = report["median_run"]
    if run["pages"] != run["expected"]:
        flags.append(f"页数不符 {run['pages']}/{run['expected']}")
    if run["client_cmds_per_request"] > CMDS_LIMIT:
        flags.append(f"客户端命令数超过 {CMDS_LIMIT:g}")
    if baseline is not None:
        base_tp = baseline.get("median_pages_per_s") or 0
        if (
            same_env
            and base_tp
            and report["median_pages_per_s"] < THROUGHPUT_FLOOR * base_tp
        ):
            flags.append(f"吞吐低于基线 {THROUGHPUT_FLOOR:.0%}")
        base_cmds = (baseline.get("median_run") or {}).get("client_cmds_per_request")
        if base_cmds and run["client_cmds_per_request"] > CMDS_CEILING * base_cmds:
            flags.append("客户端命令数高于基线 5%")
    return flags


def render_markdown(
    report: Dict[str, Any], baseline_report: Optional[Dict[str, Any]]
) -> str:
    base_modes = (baseline_report or {}).get("modes") or {}
    base_env = (baseline_report or {}).get("environment")
    same_env = baseline_report is not None and base_env == report.get("environment")
    lines = [
        f"### 分布式基准（dist_bench，crawlo {report['crawlo_version']}，"
        f"{report['workers']} worker × 并发 {report['concurrency']}）",
        "",
    ]
    if baseline_report is not None:
        note = (
            ""
            if same_env
            else f"；基线环境 `{base_env}` 与本次 `{report.get('environment')}` 不同，吞吐不比较"
        )
        lines.append(f"基线：crawlo {baseline_report.get('crawlo_version')}{note}")
        lines.append("")
    lines += [
        "| 模式 | 页/秒 | 基线页/秒 | 比例 | 客户端命令/请求 | 基线 | commandstats/请求 | PEL 峰值（单 worker） | 各 worker 页数 | 标注 |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for mode, data in report["modes"].items():
        run = data["median_run"]
        base = base_modes.get(mode)
        base_tp = base.get("median_pages_per_s") if base else None
        base_cmds = (
            (base.get("median_run") or {}).get("client_cmds_per_request")
            if base
            else None
        )
        ratio = f"{data['median_pages_per_s'] / base_tp:.0%}" if base_tp else "-"
        label = (
            mode
            if not data["children_per_seed"]
            else f"{mode}（K={data['children_per_seed']}）"
        )
        flags = _flags(mode, data, base, same_env)
        lines.append(
            f"| {label} | {data['median_pages_per_s']:g} | {base_tp if base_tp is not None else '-'} | {ratio} "
            f"| {run['client_cmds_per_request']} | {base_cmds if base_cmds is not None else '-'} "
            f"| {run['redis_cmds_per_request']} | {run['pel_peak']}（{run['pel_peak_per_worker']}） "
            f"| {run['per_worker_pages']} | {'**' + '；'.join(flags) + '**' if flags else 'OK'} |"
        )
    lines.append("")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("-n", type=int, default=3000, help="页面数（默认 3000）")
    parser.add_argument(
        "-c", "--concurrency", type=int, default=32, help="每个 worker 的并发"
    )
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--redis-url")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument(
        "--children",
        type=int,
        default=0,
        help="每个种子页产出的子请求数 K（给出时默认模式为 children；默认 0）",
    )
    parser.add_argument(
        "--modes",
        default=None,
        help="逗号分隔的模式：seeds / children（默认按 --children 选一种；children 模式未给 K 时取 4）",
    )
    parser.add_argument("--repeat", type=int, default=1, help="重复次数，取吞吐中位数")
    parser.add_argument(
        "--idle-timeout", type=int, default=3, help="worker 队列取空后的退出等待（秒）"
    )
    parser.add_argument("--timeout", type=int, default=600, help="单次运行超时（秒）")
    parser.add_argument("--json", action="store_true", help="在 stdout 输出 JSON")
    parser.add_argument("--json-out", help="JSON 结果写入文件")
    parser.add_argument("--baseline", help="上一版本的 JSON 结果，用于对比")
    parser.add_argument(
        "--env-label",
        default=os.environ.get("DIST_BENCH_ENV")
        or f"{platform.system()}-{platform.machine()}".lower(),
        help="运行环境标签（与基线相同时才比较吞吐；默认取 DIST_BENCH_ENV 或系统-架构）",
    )
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--project", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.worker:
        worker(args)
        return 0
    if not args.redis_url:
        parser.error("--redis-url is required")

    if args.modes:
        modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    else:
        modes = ["children" if args.children else "seeds"]
    unknown = [m for m in modes if m not in MODES]
    if unknown:
        parser.error(f"unknown mode(s): {', '.join(unknown)}")
    if "children" in modes and not args.children:
        args.children = 4

    from throughput_bench import serve

    server = mp.Process(target=serve, args=(args.port,), daemon=True)
    server.start()
    time.sleep(1.0)
    try:
        results = {mode: run_mode(args, mode) for mode in modes}
    finally:
        server.terminate()
    first = results[modes[0]]
    report = {
        "crawlo_version": _version(),
        "environment": args.env_label,
        "workers": args.workers,
        "concurrency": args.concurrency,
        "modes": results,
        # 1.8.1 及以前的输出字段（第一个模式）
        "runs": first["runs"],
        "median_pages_per_s": first["median_pages_per_s"],
        "median_run": first["median_run"],
    }
    baseline = None
    if args.baseline:
        with open(args.baseline, encoding="utf-8") as fh:
            baseline = json.load(fh)
    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for mode, data in results.items():
            for r in data["runs"]:
                print(
                    f"[{mode}] {r['workers']} worker × 并发 {r['concurrency']}：{r['pages']}/{r['expected']} 页，"
                    f"{r['seconds']} 秒，{r['pages_per_s']} 页/秒，每请求客户端命令 {r['client_cmds_per_request']}"
                    f"（commandstats {r['redis_cmds_per_request']}），PEL 峰值 {r['pel_peak']}"
                    f"（单 worker {r['pel_peak_per_worker']}），各 worker {r['per_worker_pages']}"
                )
            print(
                f"[{mode}] 中位数：{data['median_pages_per_s']} 页/秒；"
                f"客户端命令：{data['median_run']['client_commands']}"
            )
    markdown = render_markdown(report, baseline)
    if baseline is not None and not args.json:
        print(markdown)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(markdown + "\n")
    return (
        0
        if all(
            r["pages"] == r["expected"]
            for data in results.values()
            for r in data["runs"]
        )
        else 1
    )


def _version() -> str:
    try:
        from crawlo import __version__

        return str(__version__)
    except Exception:  # pragma: no cover
        return os.environ.get("CRAWLO_VERSION", "unknown")


if __name__ == "__main__":
    sys.exit(main())
