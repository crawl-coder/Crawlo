# -*- coding: UTF-8 -*-
"""
进程内运行一次 ``scn`` 爬虫并采样资源（极限测试用）
==================================================

与 ``crawlo run`` 不同，本脚本在爬取结束后不退出，而是 ``gc.collect()`` 并等待几秒再采样 RSS，
用于判断"结束后内存是否回落"。采样（每 0.5 秒）：RSS、FD；事件循环延迟由爬虫自身的探针统计
（见 ``scn_spider._Lag``），并写入报告。

用法::

    python run_inproc.py --conf '<SCN_CONF JSON>' --settings '<settings JSON>' --report out.json
"""

import argparse
import asyncio
import gc
import json
import os
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _sampler(points, stop, interval=0.5):
    import psutil

    proc = psutil.Process()
    t0 = time.time()
    while not stop.is_set():
        try:
            points.append(
                (
                    round(time.time() - t0, 2),
                    round(proc.memory_info().rss / 1048576, 1),
                    proc.num_fds(),
                )
            )
        except Exception:  # nosec B110
            pass
        stop.wait(interval)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--conf", required=True)
    parser.add_argument("--settings", required=True)
    parser.add_argument("--report", required=True)
    parser.add_argument("--after-sleep", type=float, default=3.0)
    parser.add_argument(
        "--nofile", type=int, default=0, help="把本进程的 RLIMIT_NOFILE 软限制调到该值"
    )
    args = parser.parse_args(argv)
    if args.nofile:
        import resource

        _, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        resource.setrlimit(resource.RLIMIT_NOFILE, (args.nofile, hard))

    os.environ["SCN_CONF"] = args.conf
    sys.path.insert(0, str(HERE))
    from scn_spider import ScnSpider

    from crawlo.crawler import CrawlerProcess
    from crawlo.settings.setting_manager import SettingManager

    settings = json.loads(args.settings)
    points: list = []
    stop = threading.Event()
    thread = threading.Thread(target=_sampler, args=(points, stop), daemon=True)
    thread.start()
    import psutil

    rss_start = psutil.Process().memory_info().rss / 1048576
    t0 = time.time()
    crawler = asyncio.run(
        CrawlerProcess(SettingManager()).crawl(ScnSpider, settings=settings)
    )
    elapsed = time.time() - t0
    gc.collect()
    time.sleep(args.after_sleep)
    gc.collect()
    rss_after = psutil.Process().memory_info().rss / 1048576
    fd_after = psutil.Process().num_fds()
    stop.set()
    thread.join(timeout=5)

    stats = dict(getattr(crawler, "final_stats", None) or {})
    out_dir = json.loads(args.conf).get("out_dir")
    closed = {}
    if out_dir:
        path = Path(out_dir) / f"closed.{os.getpid()}.json"
        if path.exists():
            closed = json.loads(path.read_text(encoding="utf-8"))
    pages = int(stats.get("response_received_count", 0) or 0)
    rss_series = [p[1] for p in points]
    report = {
        "reason": getattr(crawler, "close_reason", None),
        "elapsed_s": round(elapsed, 2),
        "pages": pages,
        "pages_per_s": round(pages / max(elapsed, 1e-6), 1),
        "rss_start_mb": round(rss_start, 1),
        "rss_peak_mb": max(rss_series) if rss_series else -1,
        "rss_after_gc_mb": round(rss_after, 1),
        "fd_peak": max((p[2] for p in points), default=-1),
        "fd_after": fd_after,
        "lag": closed.get("lag", {}),
        "rss_curve": points[:: max(1, len(points) // 30)],
        "stats": {
            k: v
            for k, v in stats.items()
            if isinstance(v, (int, float, str)) and not k.startswith("resource/")
        },
    }
    Path(args.report).write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps({k: v for k, v in report.items() if k not in ("rss_curve", "stats")})
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
