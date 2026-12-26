#!/usr/bin/env python
# -*- coding: UTF-8 -*-
"""
吞吐量基准：本地 mock 站点 + 单机爬虫，不依赖外网

在子进程中启动 aiohttp mock 站点（每页约 6KB HTML），爬虫抓取 N 个页面并用
XPath / CSS 解析，输出 页/秒 与进程峰值内存。用于 1.8 重构前后的效率对比。

用法：
    python scripts/throughput_bench.py                       # 默认 3000 页、并发 32、默认下载器
    python scripts/throughput_bench.py -n 5000 -c 64 -d aiohttp
    python scripts/throughput_bench.py --matrix               # 下载器 × 并发 全组合

注意：mock 站点与爬虫在同一台机器上竞争 CPU，结果用于版本间相对比较，
不代表真实站点的绝对吞吐。
"""

import argparse
import asyncio
import multiprocessing as mp
import resource
import subprocess
import sys
import time

PORT = 8765
BODY = (
    "<html><head><title>T{}</title></head><body>"
    + "<div class='item'><a href='/x'>link</a><p>lorem ipsum dolor</p></div>" * 60
    + "</body></html>"
)


def serve(port: int) -> None:
    from aiohttp import web

    async def page(request):
        return web.Response(
            text=BODY.format(request.match_info["i"]), content_type="text/html"
        )

    app = web.Application()
    app.router.add_get("/p/{i}", page)
    web.run_app(app, port=port, print=None, access_log=None)


def run_once(
    n: int,
    concurrency: int,
    downloader: str,
    port: int,
    count_tasks: bool = False,
    engine: str = "legacy",
) -> dict:
    from crawlo import Request, Spider
    from crawlo.crawler import CrawlerProcess

    parsed = {"count": 0}

    class BenchSpider(Spider):
        name = "throughput_bench"

        def start_requests(self):
            for i in range(n):
                yield Request(f"http://127.0.0.1:{port}/p/{i}", callback=self.parse)

        def parse(self, response):
            response.xpath("//title/text()").get()
            response.css("div.item a::attr(href)").getall()
            parsed["count"] += 1

    settings = {
        "CONCURRENCY": concurrency,
        "LOG_LEVEL": "WARNING",
        "DOWNLOAD_DELAY": 0,
        "RUN_MODE": "standalone",
        "QUEUE_TYPE": "memory",
    }
    # 显式指定引擎（1.8.0b1 起默认是新运行时）
    settings["LEGACY_ENGINE"] = engine != "runtime"
    if downloader != "default":
        settings["DOWNLOADER_TYPE"] = downloader

    start = time.perf_counter()
    # 显式传入框架默认配置：CrawlerProcess() 会在当前目录子树里搜索项目（BOOT-01），
    # 在仓库根目录运行时会误用 examples/* 的配置（如 Redis 去重，跨运行持久化）
    from crawlo.settings.setting_manager import SettingManager

    tasks = {"count": 0}

    async def crawl():
        if count_tasks:
            # 统计整次运行创建的任务数（每请求派生任务数 = 总数 / 页数，含固定开销）
            loop = asyncio.get_running_loop()
            original = loop.create_task

            def counting_create_task(coro, *a, **k):
                tasks["count"] += 1
                return original(coro, *a, **k)

            loop.create_task = counting_create_task
        await CrawlerProcess(SettingManager()).crawl(BenchSpider, settings=settings)

    asyncio.run(crawl())
    elapsed = time.perf_counter() - start
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    peak_mb = peak / 1024 / 1024 if sys.platform == "darwin" else peak / 1024
    return {
        "downloader": downloader,
        "concurrency": concurrency,
        "pages": parsed["count"],
        "seconds": round(elapsed, 2),
        "pages_per_s": round(parsed["count"] / elapsed),
        "peak_rss_mb": round(peak_mb),
        **(
            {"tasks_per_request": round(tasks["count"] / max(parsed["count"], 1), 2)}
            if count_tasks
            else {}
        ),
    }


async def _raw_ceiling(n: int, concurrency: int, port: int) -> int:
    """裸 aiohttp + parsel 做与基准爬虫相同的抓取与解析，作为同一次运行内的吞吐上限"""
    import aiohttp
    from parsel import Selector

    sem = asyncio.Semaphore(concurrency)

    async with aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(limit=100)
    ) as session:

        async def one(i: int) -> None:
            async with sem:
                async with session.get(f"http://127.0.0.1:{port}/p/{i}") as resp:
                    text = await resp.text()
                selector = Selector(text)
                selector.xpath("//title/text()").get()
                selector.css("div.item a::attr(href)").getall()

        start = time.perf_counter()
        await asyncio.gather(*(one(i) for i in range(n)))
        return round(n / (time.perf_counter() - start))


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("-n", type=int, default=3000, help="页面数（默认 3000）")
    parser.add_argument(
        "-c", "--concurrency", type=int, default=32, help="并发（默认 32）"
    )
    parser.add_argument(
        "-d",
        "--downloader",
        default="default",
        help="default（DOWNLOADER 配置）/ httpx / aiohttp / curl_cffi",
    )
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument(
        "--ceiling",
        action="store_true",
        help="同一次运行内先测裸 aiohttp + parsel 的吞吐上限，并输出 crawlo 占它的比例",
    )
    parser.add_argument(
        "--matrix", action="store_true", help="下载器 × 并发 全组合，每组独立子进程"
    )
    parser.add_argument(
        "--count-tasks", action="store_true", help="统计每请求创建的任务数（TEST-08）"
    )
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    parser.add_argument(
        "--engine",
        choices=("legacy", "runtime"),
        default="legacy",
        help="legacy = 现有引擎（LEGACY_ENGINE=True）；runtime = 1.8 新运行时（CORE-13）",
    )
    args = parser.parse_args()

    if args.matrix:
        for dl in ("default", "httpx", "aiohttp", "curl_cffi"):
            for conc in (8, 32, 64):
                subprocess.run(
                    [
                        sys.executable,
                        __file__,
                        "-n",
                        str(args.n),
                        "-c",
                        str(conc),
                        "-d",
                        dl,
                        "--port",
                        str(args.port),
                    ],
                    check=False,
                )
        return

    server = mp.Process(target=serve, args=(args.port,), daemon=True)
    server.start()
    time.sleep(1.5)
    try:
        raw = (
            asyncio.run(_raw_ceiling(args.n, args.concurrency, args.port))
            if args.ceiling
            else None
        )
        result = run_once(
            args.n,
            args.concurrency,
            args.downloader,
            args.port,
            args.count_tasks,
            engine=args.engine,
        )
        result["engine"] = args.engine
        if raw:
            result["raw_pages_per_s"] = raw
            result["ratio"] = round(result["pages_per_s"] / raw, 2)
    finally:
        server.terminate()
    if args.json:
        import json

        print(json.dumps(result))
    else:
        print(" ".join(f"{k}={v}" for k, v in result.items()))


if __name__ == "__main__":
    main()
