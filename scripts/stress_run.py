#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
长驻稳定性压力测试（P4-E2，1.8 TEST-15 扩展）
============================================

周期性运行 real_world_catalog 示例爬虫（对本地 mock 站），收集：
    - RSS 内存、文件描述符数（psutil，macOS / Linux 均可）
    - 事件循环延迟 P50/P95/P99（整个运行期间持续采样）
    - ResourceScope 对象计数（Crawler/Pipeline/Downloader/Filter 泄漏斜率）
    - RSS 线性斜率（MB/小时，预热之后）
    - 分布式模式：每个 worker 的上述指标 + Redis 内存（used_memory）与连接数曲线

用法：
    # 单机，按轮次
    python scripts/stress_run.py --rounds 50 --interval 10 --report /tmp/stress.json
    # 单机，2 小时（a2 退出标准）
    python scripts/stress_run.py --duration 7200 --interval 5 --start-server \\
        --report /tmp/stress_standalone.json --markdown /tmp/stress_standalone.md
    # 分布式：3 个 worker + 真实 Redis，2 小时
    python scripts/stress_run.py --mode distributed --workers 3 --duration 7200 \\
        --redis-url redis://127.0.0.1:6379/0 --start-server \\
        --report /tmp/stress_dist.json --markdown /tmp/stress_dist.md

验收阈值（a2）：泄漏斜率 ≈ 0（对象 < 0.05 / 轮）、事件循环延迟 P99 < 100 ms；
rc1 起正式执行 24 小时。
"""

import argparse
import asyncio
import gc
import json
import os
import subprocess  # nosec B404 - 启动本地 mock 站与 worker 子进程
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_DIR = ROOT / "examples" / "real_world_catalog"


# ---------------------------------------------------------------------------
# 采样工具
# ---------------------------------------------------------------------------


def _proc(pid: Optional[int] = None):
    try:
        import psutil

        return psutil.Process(pid) if pid else psutil.Process()
    except Exception:
        return None


def _rss_mb(pid: Optional[int] = None) -> float:
    p = _proc(pid)
    if p is not None:
        try:
            return p.memory_info().rss / 1024.0 / 1024.0
        except Exception:
            return -1.0
    import resource

    ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return ru / 1024.0 if sys.platform.startswith("linux") else ru / 1024.0 / 1024.0


def _fd_count(pid: Optional[int] = None) -> int:
    p = _proc(pid)
    if p is not None and hasattr(p, "num_fds"):
        try:
            return int(p.num_fds())
        except Exception:
            return -1
    return len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else -1


def _redis_info(redis_url: str) -> Dict[str, Any]:
    try:
        import redis

        r = redis.Redis.from_url(redis_url, socket_connect_timeout=2)
        memory = r.info("memory")
        clients = r.info("clients")
        return {
            "redis_used_memory_mb": round(
                int(memory.get("used_memory", 0)) / 1024 / 1024, 2
            ),
            "redis_clients": int(clients.get("connected_clients", -1)),
        }
    except Exception:
        return {"redis_used_memory_mb": -1, "redis_clients": -1}


def _drop_old_namespaces(redis_url: str, window: int) -> int:
    """删除两个时间窗之前的 stress 命名空间（``crawlo:stress_<窗口号>:*``）。

    每个时间窗都会新建一组队列 / 去重键，不清理时 Redis 内存随运行时长线性累积，
    掩盖框架自身是否泄漏。
    """
    try:
        import redis

        r = redis.Redis.from_url(redis_url, socket_connect_timeout=2)
        current = int(time.time() // window)
        removed = 0
        for key in r.scan_iter(match="crawlo:stress_*", count=500):
            name = key.decode() if isinstance(key, bytes) else key
            try:
                bucket = int(name.split(":", 2)[1].split("_", 1)[1])
            except (IndexError, ValueError):
                continue
            if bucket < current - 1:
                removed += r.delete(key)
        return removed
    except Exception:
        return -1


def _percentiles(values: List[float]) -> Dict[str, float]:
    if not values:
        return {"p50_ms": -1, "p95_ms": -1, "p99_ms": -1, "max_ms": -1}
    data = sorted(values)

    def p(q):
        return round(data[min(int(q * len(data)), len(data) - 1)], 3)

    return {"p50_ms": p(0.5), "p95_ms": p(0.95), "p99_ms": p(0.99), "max_ms": p(1.0)}


def _slope(points: List[tuple]) -> float:
    """最小二乘斜率（y 对 x）"""
    n = len(points)
    if n < 2:
        return 0.0
    mx = sum(x for x, _ in points) / n
    my = sum(y for _, y in points) / n
    den = sum((x - mx) ** 2 for x, _ in points)
    if den == 0:
        return 0.0
    return sum((x - mx) * (y - my) for x, y in points) / den


def _lag_bucket(lag_ms: float) -> float:
    """延迟取 3 位有效数字作为直方图桶（< 10 ms 精确到 0.01 ms）"""
    if lag_ms < 10:
        return round(lag_ms, 2)
    if lag_ms < 100:
        return round(lag_ms, 1)
    if lag_ms < 1000:
        return float(round(lag_ms))
    return float(round(lag_ms, -1))


class BoundedSeries:
    """内存有上限的等间隔采样序列：满 ``max_points`` 后隔一个丢一个、采样间隔翻倍。

    长跑每轮一条快照，全部留在内存里会让压测脚本自身的 RSS 随轮次线性上涨，
    被误读为框架泄漏（rc1 24 小时长跑）。
    """

    def __init__(self, max_points: int = 500):
        self.max_points = max(2, max_points)
        self.items: List[Any] = []
        self.stride = 1
        self.seen = 0

    def append(self, item: Any) -> None:
        index = self.seen
        self.seen += 1
        if index % self.stride:
            return
        self.items.append(item)
        if len(self.items) >= self.max_points:
            self.items = self.items[::2]
            self.stride *= 2

    def __len__(self) -> int:
        return len(self.items)


class LagProbe:
    """持续采样事件循环延迟：每 ``period`` 秒 sleep 一次，记录实际超出的毫秒数。

    样本按 3 位有效数字计入直方图（内存有上限）：此前每个样本存进列表，24 小时约
    86 万个 float，是 rc1 长跑 RSS 线性上涨（约 2.4 KB/轮）的主要来源。
    """

    def __init__(self, period: float = 0.1):
        self.period = period
        self.histogram: Dict[float, int] = {}
        self.count = 0
        self.max_ms = 0.0
        self._task: Optional[asyncio.Task] = None

    def record(self, lag_ms: float) -> None:
        lag_ms = max(0.0, lag_ms)
        bucket = _lag_bucket(lag_ms)
        self.histogram[bucket] = self.histogram.get(bucket, 0) + 1
        self.count += 1
        self.max_ms = max(self.max_ms, lag_ms)

    def reset(self) -> None:
        self.histogram.clear()
        self.count = 0
        self.max_ms = 0.0

    def percentiles(self) -> Dict[str, float]:
        if not self.count:
            return _percentiles([])
        buckets = sorted(self.histogram.items())
        result: Dict[str, float] = {}
        for key, q in (("p50_ms", 0.5), ("p95_ms", 0.95), ("p99_ms", 0.99)):
            # 与 _percentiles 相同的取位：排序后第 int(q * n) 个样本（0 起）
            rank = min(int(q * self.count), self.count - 1)
            seen = 0
            for value, n in buckets:
                seen += n
                if seen > rank:
                    result[key] = round(value, 3)
                    break
        result["max_ms"] = round(self.max_ms, 3)
        return result

    async def _run(self):
        loop = asyncio.get_running_loop()
        while True:
            t0 = loop.time()
            await asyncio.sleep(self.period)
            self.record((loop.time() - t0 - self.period) * 1000)

    def start(self):
        self._task = asyncio.create_task(self._run())

    async def stop(self):
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass


# ---------------------------------------------------------------------------
# 单轮爬取
# ---------------------------------------------------------------------------


def _prepare_env(
    base_url: str, distributed: bool, redis_url: str, role: str = "main"
) -> None:
    sys.path.insert(0, str(ROOT / "examples"))
    os.environ["CATALOG_BASE_URL"] = base_url
    os.environ["CATALOG_MAX_PAGES"] = "2"
    os.environ["CATALOG_OUTPUT_PATH"] = f"/tmp/stress_catalog_{role}.jsonl"  # nosec B108
    if distributed:
        os.environ["CRAWLO_MODE"] = "distributed"
        os.environ["CRAWLO_REDIS_URL"] = redis_url
    os.chdir(EXAMPLE_DIR)


def _output_lines() -> int:
    path = Path(os.environ.get("CATALOG_OUTPUT_PATH", ""))
    try:
        with path.open("rb") as f:
            return sum(1 for _ in f)
    except OSError:
        return 0


async def _run_round(
    round_no: int, distributed: bool, redis_url: str, window: int
) -> dict:
    from crawlo.core.initialization.core import CoreInitializer

    CoreInitializer().reset()
    from crawlo.crawler import CrawlerProcess

    # 单机：固定为内存队列 + 内存去重（示例项目是 auto 模式，探测到 Redis 会改用 Redis 去重，
    # 指纹跨轮次持久化后种子被过滤，后续轮次无事可做）
    overrides: Dict[str, Any] = {
        "RUN_MODE": "standalone",
        "QUEUE_TYPE": "memory",
        "FILTER_CLASS": "crawlo.filters.MemoryFilter",
        "DEFAULT_DEDUP_PIPELINE": "crawlo.pipelines.MemoryDedupPipeline",
    }
    if distributed:
        # 同一时间窗内的 worker 共用一个命名空间协作抓取；换窗后用新命名空间，
        # 避免 Redis 去重集合让后续轮次无事可做
        overrides = {
            "RUN_MODE": "distributed",
            "QUEUE_TYPE": "redis_stream",
            "PROJECT_NAME": f"stress_{int(time.time() // window)}",
            "REDIS_URL": redis_url,
            # 队列取空后 5 秒退出本轮（示例项目为 60 秒，长跑中大部分时间会花在空等上）
            "DISTRIBUTED_WORKER_IDLE_TIMEOUT": 5,
        }
    t0 = time.monotonic()
    before = _output_lines()
    await CrawlerProcess().crawl("catalog", settings=overrides)
    return {
        "round": round_no,
        "duration_s": round(time.monotonic() - t0, 2),
        "items": _output_lines() - before,  # 本轮写入的 item 数（JSONL 行数增量）
    }


# ---------------------------------------------------------------------------
# 运行一个进程（单机模式的主体 / 分布式模式的 worker）
# ---------------------------------------------------------------------------


async def run_process(args) -> dict:
    distributed = args.mode == "distributed"
    _prepare_env(args.base_url, distributed, args.redis_url, args.role)

    from crawlo.core._resource_scope import ResourceScope

    scope = ResourceScope(
        mode="scheduler",
        name="stress",
        watch_types={
            "Crawler",
            "CrawlerProcess",
            "PipelineManager",
            "AioHttpDownloader",
            "AioRedisFilter",
        },
        iteration_warn_slope={"Crawler": 0.05},
    )
    probe = LagProbe()
    probe.start()

    for i in range(1, args.warmup + 1):
        await _run_round(i, distributed, args.redis_url, args.window)
        gc.collect()
        print(f"[WARMUP {i}] rss={_rss_mb():.1f}MB", flush=True)
    scope.counter.set_baseline()
    gc.collect()
    probe.reset()

    report: Dict[str, Any] = {
        "role": args.role,
        "mode": args.mode,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "interval_s": args.interval,
        "duration_target_s": args.duration,
        "warmup_rounds": args.warmup,
        "rss_mb_start": round(_rss_mb(), 1),
        "fd_start": _fd_count(),
    }
    # 每轮快照只保留等间隔的有限条（完整逐轮数据见标准输出），避免脚本自身内存随轮次增长
    series = BoundedSeries()
    started = time.monotonic()
    i = 0
    while True:
        i += 1
        info = await _run_round(i, distributed, args.redis_url, args.window)
        gc.collect()
        delta = scope.counter.delta()
        snap = {
            "round": i,
            "t_s": round(time.monotonic() - started, 1),
            "rss_mb": round(_rss_mb(), 1),
            "fd_count": _fd_count(),
            "object_delta": delta,
            **info,
        }
        series.append(snap)
        await scope.on_iteration_end(f"R{i}")
        print(
            f"[{args.role} R{i:>4}] t={snap['t_s']}s rss={snap['rss_mb']}MB "
            f"fd={snap['fd_count']} items={info['items']} delta={delta} "
            f"dur={info['duration_s']}s",
            flush=True,
        )
        elapsed = time.monotonic() - started
        if args.duration > 0:
            if elapsed >= args.duration:
                break
        elif i >= args.rounds:
            break
        await asyncio.sleep(args.interval)

    await probe.stop()
    snaps = series.items
    report["snapshots"] = snaps
    report["snapshot_stride"] = series.stride
    report["rounds"] = series.seen
    report["leak_slopes"] = scope.counter.linear_slopes()
    report["rss_mb_end"] = round(_rss_mb(), 1)
    report["rss_growth_mb"] = round(report["rss_mb_end"] - report["rss_mb_start"], 1)
    # 跳过前 10% 的采样（首轮之后的一次性抬升：解释器 / 连接池 / 选择器缓存进入常驻）
    steady = snaps[max(1, len(snaps) // 10) :] if len(snaps) > 2 else snaps
    report["rss_slope_mb_per_hour"] = round(
        _slope([(s["t_s"] / 3600, s["rss_mb"]) for s in steady]), 3
    )
    report["fd_end"] = _fd_count()
    report["eventloop_lag"] = probe.percentiles()
    report["eventloop_lag_samples"] = probe.count
    await scope.close()
    return report


# ---------------------------------------------------------------------------
# 分布式协调：启动 worker 子进程并采样 Redis 内存
# ---------------------------------------------------------------------------


async def run_distributed(args) -> dict:
    procs = []
    worker_reports = []
    for n in range(args.workers):
        out = Path(args.report).with_suffix(f".worker{n}.json")
        cmd = [
            sys.executable,
            str(Path(__file__).resolve()),
            "--role",
            f"worker{n}",
            "--mode",
            "distributed",
            "--duration",
            str(args.duration),
            "--rounds",
            str(args.rounds),
            "--interval",
            str(args.interval),
            "--warmup",
            str(args.warmup),
            "--window",
            str(args.window),
            "--base-url",
            args.base_url,
            "--redis-url",
            args.redis_url,
            "--report",
            str(out),
        ]
        log = open(Path(args.report).with_suffix(f".worker{n}.log"), "w")
        procs.append(
            (subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT), out, log)
        )  # nosec B603

    curve = []
    started = time.monotonic()
    while any(p.poll() is None for p, _, _ in procs):
        removed = _drop_old_namespaces(args.redis_url, args.window)
        point = {
            "dropped_keys": removed,
            "t_s": round(time.monotonic() - started, 1),
            **_redis_info(args.redis_url),
        }
        point["workers_rss_mb"] = [round(_rss_mb(p.pid), 1) for p, _, _ in procs]
        curve.append(point)
        await asyncio.sleep(max(args.interval, 5))
    for p, out, log in procs:
        log.close()
        if out.exists():
            worker_reports.append(json.loads(out.read_text(encoding="utf-8")))
        else:
            worker_reports.append(
                {"role": out.name, "error": f"exit code {p.returncode}"}
            )

    mem = [
        (c["t_s"] / 3600, c["redis_used_memory_mb"])
        for c in curve
        if c["redis_used_memory_mb"] >= 0
    ]
    return {
        "mode": "distributed",
        "workers": args.workers,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "redis_curve": curve,
        "redis_memory_slope_mb_per_hour": round(_slope(mem), 3),
        "worker_reports": worker_reports,
    }


# ---------------------------------------------------------------------------
# 报告
# ---------------------------------------------------------------------------


def _verdict(report: dict) -> List[str]:
    lines = []
    for r in report.get("worker_reports", [report]):
        if "error" in r:
            lines.append(f"- {r.get('role')}: ❌ {r['error']}")
            continue
        slopes = r.get("leak_slopes", {})
        max_slope = max([abs(v) for v in slopes.values()] or [0])
        p99 = r.get("eventloop_lag", {}).get("p99_ms", -1)
        ok = max_slope < 0.05 and 0 <= p99 < 100
        lines.append(
            f"- {r.get('role', 'main')}：{'✅ 通过' if ok else '❌ 不通过'}"
            f"（对象泄漏斜率最大 {max_slope}/轮，事件循环延迟 P99 {p99} ms，"
            f"RSS {r.get('rss_mb_start')} → {r.get('rss_mb_end')} MB，"
            f"斜率 {r.get('rss_slope_mb_per_hour')} MB/h，"
            f"FD {r.get('fd_start')} → {r.get('fd_end')}，{r.get('rounds')} 轮）"
        )
    return lines


def render_markdown(report: dict, command: str) -> str:
    out = [
        f"### {report.get('mode')} 长跑（{report.get('started_at')}）",
        "",
        f"命令：`{command}`",
        "",
    ]
    if report.get("mode") == "distributed":
        out.append(
            f"Redis 内存斜率：{report.get('redis_memory_slope_mb_per_hour')} MB/h；"
            f"采样 {len(report.get('redis_curve', []))} 点"
        )
        curve = report.get("redis_curve", [])
        if curve:
            out.append(
                f"Redis 内存 {curve[0]['redis_used_memory_mb']} → "
                f"{curve[-1]['redis_used_memory_mb']} MB，连接数 "
                f"{curve[0]['redis_clients']} → {curve[-1]['redis_clients']}"
            )
        out.append("")
    out.extend(_verdict(report))
    out.append("")
    return "\n".join(out)


def _start_server(base_url: str):
    port = base_url.rstrip("/").rsplit(":", 1)[-1]
    return subprocess.Popen(  # nosec B603
        [sys.executable, str(EXAMPLE_DIR / "demo_server.py"), "--port", port],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Crawlo 长驻稳定性压力测试")
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument(
        "--duration", type=float, default=0, help="按时长运行（秒，>0 时忽略 --rounds）"
    )
    parser.add_argument("--interval", type=float, default=5.0, help="轮间间隔（秒）")
    parser.add_argument("--warmup", type=int, default=2, help="预热轮数（不计入斜率）")
    parser.add_argument(
        "--mode", choices=("standalone", "distributed"), default="standalone"
    )
    parser.add_argument("--workers", type=int, default=3, help="分布式 worker 进程数")
    parser.add_argument(
        "--window", type=int, default=60, help="分布式命名空间时间窗（秒）"
    )
    parser.add_argument("--redis-url", default="redis://127.0.0.1:6379/0")
    parser.add_argument("--base-url", default="http://127.0.0.1:9200")
    parser.add_argument("--start-server", action="store_true", help="启动本地 mock 站")
    parser.add_argument("--report", default="/tmp/crawlo_stress_report.json")  # nosec B108
    parser.add_argument("--markdown", default=None, help="同时输出 Markdown 摘要")
    parser.add_argument("--role", default="main", help=argparse.SUPPRESS)
    return parser.parse_args(argv)


async def main(argv=None):
    args = parse_args(argv)
    server = _start_server(args.base_url) if args.start_server else None
    try:
        if server is not None:
            await asyncio.sleep(1.5)
        if args.mode == "distributed" and args.role == "main":
            report = await run_distributed(args)
        else:
            report = await run_process(args)
    finally:
        if server is not None:
            server.terminate()

    Path(args.report).parent.mkdir(parents=True, exist_ok=True)
    Path(args.report).write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    if args.role == "main":
        command = "python scripts/stress_run.py " + " ".join(argv or sys.argv[1:])
        summary = render_markdown(report, command)
        print("\n" + summary)
        if args.markdown:
            Path(args.markdown).write_text(summary, encoding="utf-8")
    print(f"报告已写入: {args.report}")


if __name__ == "__main__":
    asyncio.run(main())
