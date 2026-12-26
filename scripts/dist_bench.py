#!/usr/bin/env python
# -*- coding: UTF-8 -*-
"""
真实 Redis 分布式基线（ROADMAP r2）
==================================
本地 mock 站点 + N 个 worker 进程（redis_stream 队列、Redis 去重、种子锁与协调退出），
共同抓取 N 个页面，输出：

- 吞吐（页/秒）：全部页面数 /（最后一次解析 − 最早一个 worker 启动），不计空闲超时的尾巴；
- 每请求 Redis 命令数：`INFO commandstats` 前后差分 / 页面数（Redis 实例上的其他客户端会计入，
  请用独立实例）；
- 各 worker 处理的页面数（观察负载是否均衡）。

用法::

    python scripts/dist_bench.py --redis-url redis://127.0.0.1:6379/0
    python scripts/dist_bench.py --redis-url redis://127.0.0.1:6379/0 -n 6000 --workers 3 --repeat 3 --json

注意：mock 站点、worker 与 Redis 在同一台机器上竞争 CPU，结果用于版本间相对比较。
每次运行使用新的 PROJECT_NAME，结束后删除该命名空间的键。
"""

import argparse
import json
import multiprocessing as mp
import os
import statistics
import subprocess  # nosec B404
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
PORT = 8766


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


def worker(args) -> None:
    """单个 worker 进程：运行分布式爬虫，结束后在 stdout 输出一行 JSON"""
    import asyncio

    from crawlo import Request, Spider
    from crawlo.crawler import CrawlerProcess
    from crawlo.settings.setting_manager import SettingManager

    n, port = args.n, args.port
    parsed = {"count": 0, "last": 0.0}

    class DistBenchSpider(Spider):
        name = "dist_bench"

        def start_requests(self):
            for i in range(n):
                yield Request(f"http://127.0.0.1:{port}/p/{i}", callback=self.parse)

        def parse(self, response):
            response.xpath("//title/text()").get()
            response.css("div.item a::attr(href)").getall()
            parsed["count"] += 1
            parsed["last"] = time.time()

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
            }
        ),
        flush=True,
    )


def run_once(args) -> Dict[str, Any]:
    project = f"dist_bench_{uuid.uuid4().hex[:8]}"
    before = _commandstats(args.redis_url)
    cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--worker",
        "-n",
        str(args.n),
        "-c",
        str(args.concurrency),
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
    for p in procs:
        out, _ = p.communicate(timeout=args.timeout)
        line = [x for x in out.splitlines() if x.startswith("{")]
        results.append(
            json.loads(line[-1]) if line else {"pages": 0, "error": p.returncode}
        )
    after = _commandstats(args.redis_url)
    _cleanup(args.redis_url, project)

    pages = sum(r.get("pages", 0) for r in results)
    start = min(r["started"] for r in results if "started" in r)
    last = max(r.get("last_parse", 0) for r in results)
    elapsed = max(last - start, 1e-6)
    calls = {k: after.get(k, 0) - before.get(k, 0) for k in after}
    calls = {k: v for k, v in calls.items() if v > 0}
    total_calls = sum(calls.values())
    top = sorted(calls.items(), key=lambda kv: -kv[1])[:8]
    return {
        "workers": args.workers,
        "concurrency": args.concurrency,
        "pages": pages,
        "expected": args.n,
        "seconds": round(elapsed, 2),
        "pages_per_s": round(pages / elapsed),
        "redis_cmds_per_request": round(total_calls / max(pages, 1), 2),
        "per_worker_pages": [r.get("pages", 0) for r in results],
        "top_commands": {k.replace("cmdstat_", ""): v for k, v in top},
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("-n", type=int, default=3000, help="页面数（默认 3000）")
    parser.add_argument(
        "-c", "--concurrency", type=int, default=32, help="每个 worker 的并发"
    )
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--redis-url", required=True)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--repeat", type=int, default=1, help="重复次数，取吞吐中位数")
    parser.add_argument(
        "--idle-timeout", type=int, default=3, help="worker 队列取空后的退出等待（秒）"
    )
    parser.add_argument("--timeout", type=int, default=600, help="单次运行超时（秒）")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--project", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.worker:
        worker(args)
        return 0

    from throughput_bench import serve

    server = mp.Process(target=serve, args=(args.port,), daemon=True)
    server.start()
    time.sleep(1.0)
    try:
        runs = [run_once(args) for _ in range(args.repeat)]
    finally:
        server.terminate()
    median = sorted(runs, key=lambda r: r["pages_per_s"])[len(runs) // 2]
    report = {
        "crawlo_version": _version(),
        "runs": runs,
        "median_pages_per_s": statistics.median(r["pages_per_s"] for r in runs),
        "median_run": median,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for r in runs:
            print(
                f"{r['workers']} worker × 并发 {r['concurrency']}：{r['pages']}/{r['expected']} 页，"
                f"{r['seconds']} 秒，{r['pages_per_s']} 页/秒，"
                f"每请求 Redis 命令 {r['redis_cmds_per_request']}，各 worker {r['per_worker_pages']}"
            )
        print(
            f"中位数：{report['median_pages_per_s']} 页/秒；主要命令：{median['top_commands']}"
        )
    return 0 if all(r["pages"] == r["expected"] for r in runs) else 1


def _version() -> str:
    try:
        from crawlo import __version__

        return str(__version__)
    except Exception:  # pragma: no cover
        return os.environ.get("CRAWLO_VERSION", "unknown")


if __name__ == "__main__":
    sys.exit(main())
