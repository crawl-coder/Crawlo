#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
TEST-13 混合版本集群的 worker 进程（同一份脚本由 1.7.5 与当前分支的解释器分别运行）

只使用两个版本都有的公开 API（Spider / Request / CrawlerProcess.crawl(cls, settings=)、
``crawlo.core.config.base.MODE_CONFIG_MAP``），不依赖当前分支新增的任何东西。

每处理一个页面向 ``--out`` 追加一行 JSON：
    {"url": 路径, "cb": 实际执行的回调名, "n": cb_kwargs 里的序号,
     "k": 扇出序号, "enq": 入队方版本（meta 里携带）, "worker": 本 worker 标签, "body_ok": POST 请求体是否完整}

页面链：/a/{n} --parse_a--> /b/{n}-{k}（POST json，k < fanout） --parse_b--> /c/{n}-{k}
（GET，带 params/headers）--parse_c
回调名由 URL 路径唯一确定，测试据此判断回调是否错配；``parse`` 是兜底回调，出现即说明回调丢失。
"""

import argparse
import asyncio
import json
import os
import sys


def parse_args(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--label", required=True, help="old / new，写进 meta 与输出")
    p.add_argument("--redis-url", required=True)
    p.add_argument("--project", required=True)
    p.add_argument("--base-url", required=True)
    p.add_argument("--queue-type", default="redis_stream")
    p.add_argument("--seeds", type=int, default=0, help="start_requests 产生的种子数")
    p.add_argument("--fanout", type=int, default=3, help="每个 /a 页派生的 /b 请求数")
    p.add_argument("--out", required=True)
    p.add_argument("--idle-timeout", type=int, default=8)
    p.add_argument("--concurrency", type=int, default=2)
    p.add_argument(
        "--compat", default="v1", help="QUEUE_SERIALIZATION_COMPAT（1.7.5 忽略）"
    )
    return p.parse_args(argv)


def build_spider(args):
    from crawlo import Request, Spider

    out_path = args.out
    label = args.label
    base = args.base_url.rstrip("/")

    def record(response, cb, n, k=None, body_ok=None):
        path = "/" + response.url.split("://", 1)[1].split("/", 1)[1].split("?", 1)[0]
        line = {
            "url": path,
            "cb": cb,
            "n": n,
            "k": k,
            "enq": (response.meta or {}).get("enq"),
            "worker": label,
            "body_ok": body_ok,
        }
        with open(out_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
            f.flush()

    class MixedVersionSpider(Spider):
        name = "mixed_version"

        def start_requests(self):
            for i in range(args.seeds):
                yield Request(
                    f"{base}/a/{i}",
                    callback=self.parse_a,
                    cb_kwargs={"n": i},
                    meta={"enq": label},
                )

        def parse_a(self, response, n=None):
            record(response, "parse_a", n)
            # 扇出：产出速度大于消费速度，队列形成积压，两个 worker 从同一积压里取，
            # 保证双方都会处理对方入队的请求（一对一链式时入队方往往立刻取回自己的请求）
            for k in range(args.fanout):
                yield Request(
                    f"{base}/b/{n}-{k}",
                    method="POST",
                    json_body={"n": n, "k": k, "text": "中文-ü"},
                    callback=self.parse_b,
                    cb_kwargs={"n": n, "k": k},
                    meta={"enq": label},
                    priority=-1,
                )

        def parse_b(self, response, n=None, k=None):
            try:
                echoed = json.loads(response.text)
                body_ok = echoed == {"n": n, "k": k, "text": "中文-ü"}
            except Exception:
                body_ok = False
            record(response, "parse_b", n, k, body_ok)
            yield Request(
                f"{base}/c/{n}-{k}",
                params={"q": str(n)},
                headers={"X-Mixed": "1"},
                callback=self.parse_c,
                cb_kwargs={"n": n, "k": k},
                meta={"enq": label},
            )

        def parse_c(self, response, n=None, k=None):
            record(response, "parse_c", n, k)

        def parse(self, response, **kwargs):
            # 回调丢失时请求落到默认 parse（cb_kwargs 仍会传进来），测试据此判定"回调错配"
            record(response, "parse", kwargs.get("n"), kwargs.get("k"))

    return MixedVersionSpider


def main(argv=None):
    args = parse_args(argv)
    os.environ["CRAWLO_MODE"] = "distributed"
    from crawlo.core.config.base import MODE_CONFIG_MAP
    from crawlo.crawler import CrawlerProcess

    settings = dict(MODE_CONFIG_MAP["distributed"])
    settings.update(
        {
            "PROJECT_NAME": args.project,
            "REDIS_URL": args.redis_url,
            "QUEUE_TYPE": args.queue_type,
            "QUEUE_SERIALIZATION_COMPAT": args.compat,
            "CONCURRENCY": args.concurrency,
            "DOWNLOAD_DELAY": 0,
            "RANDOMNESS": False,
            "DISTRIBUTED_WORKER_IDLE_TIMEOUT": args.idle_timeout,
            "LOG_LEVEL": "INFO",
            "MAX_RETRY_TIMES": 0,
            # 1.7.5 的 Stream 把内部优先级 < 0 的请求都放进 :high 流，默认 DEPTH_PRIORITY=1
            # 使派生请求全部进 :high；当前分支按 STREAM_HIGH_PRIORITY_THRESHOLD=100 分流，
            # 同样的请求进普通流。两边都先读 :high，于是 1.7.5 入队的请求总是排在前面，
            # 1.7.5 worker 很少取到当前分支入队的请求（调度偏斜，不丢不错）。
            # 这里关掉深度调整，让两个版本的路由一致，"双方互相消费"的断言才稳定
            "DEPTH_PRIORITY": 0,
        }
    )
    if os.environ.get("CRAWLO_TEST_LEGACY_ENGINE", "").lower() in ("1", "true", "yes"):
        settings["LEGACY_ENGINE"] = True  # 1.7.5 不认识该键，忽略即可

    import crawlo

    print(
        f"[mixed-worker] label={args.label} crawlo={crawlo.__version__} "
        f"python={sys.version.split()[0]} file={crawlo.__file__}",
        flush=True,
    )
    asyncio.run(CrawlerProcess().crawl(build_spider(args), settings=settings))
    print(f"[mixed-worker] label={args.label} done", flush=True)


if __name__ == "__main__":
    main()
