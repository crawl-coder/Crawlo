# -*- coding: UTF-8 -*-
"""
SCN-C 场景通用爬虫（被复制进临时项目的 spiders 包，由 ``crawlo run scn`` 加载）。

行为全部由环境变量 ``SCN_CONF``（JSON）控制，worker 子进程继承：

- ``base``：mock 站点根地址；
- ``seeds``：种子路径列表；``seed_range``：``[前缀, 起, 止, 后缀]`` 生成大量种子；
- ``follow``：是否跟进页面里的链接；
- ``proxy``：给每个请求设置的代理（"大量域名"场景经 mock 站点代理）；
- ``out_dir``：每个 worker 把解析过的 URL 逐行追加到 ``parsed.<pid>.txt``，
  关闭时写 ``closed.<pid>.json``（含事件循环延迟分位数）；
- ``log_parsed``：是否逐行记录解析过的 URL（默认是；吞吐测试关闭）；
- ``parse_sleep``：每页解析后 sleep 秒数（模拟慢 worker）；
- ``items``：每页产出一条 ``{"url": ...}``；``item_pid`` 时另带进程号 ``pid``；
- ``pipeline_sleep``：配合 :class:`SlowPipeline`（``PIPELINES`` 中写
  ``<package>.spiders.scn.SlowPipeline``），每条数据在管道中 sleep 的秒数（拉长去重与写入之间的窗口）。
"""

import asyncio
import json
import os
import time

from crawlo import Request, Spider


def _conf() -> dict:
    return json.loads(os.environ.get("SCN_CONF", "{}"))


class SlowPipeline:
    """每条数据 sleep ``pipeline_sleep`` 秒后放行（模拟较慢的中间管道）"""

    def __init__(self):
        self.delay = float(_conf().get("pipeline_sleep", 0) or 0)

    @classmethod
    def from_crawler(cls, crawler):
        return cls()

    async def process_item(self, item, spider):
        if self.delay:
            await asyncio.sleep(self.delay)
        return item


class _Lag:
    def __init__(self, period: float = 0.1):
        self.period = period
        self.samples: list = []
        self.task = None

    async def _run(self):
        loop = asyncio.get_running_loop()
        while True:
            t0 = loop.time()
            await asyncio.sleep(self.period)
            lag = (loop.time() - t0 - self.period) * 1000
            if len(self.samples) < 200000:
                self.samples.append(max(0.0, lag))

    def start(self):
        self.task = asyncio.ensure_future(self._run())

    def summary(self) -> dict:
        if self.task:
            self.task.cancel()
        data = sorted(self.samples)
        if not data:
            return {}

        def p(q):
            return round(data[min(int(q * len(data)), len(data) - 1)], 2)

        return {"p50_ms": p(0.5), "p99_ms": p(0.99), "max_ms": p(1.0), "n": len(data)}


class ScnSpider(Spider):
    name = "scn"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.conf = _conf()
        self._lag = _Lag()
        self._parsed = 0
        self._first = None
        self._last = None
        self._fh = None
        out_dir = self.conf.get("out_dir")
        if out_dir:
            os.makedirs(out_dir, exist_ok=True)
        if out_dir and self.conf.get("log_parsed", True):
            # 行缓冲：被 kill -9 时已解析的 URL 也已落盘
            self._fh = open(
                os.path.join(out_dir, f"parsed.{os.getpid()}.txt"),
                "a",
                buffering=1,
                encoding="utf-8",
            )

    def _req(self, url: str) -> Request:
        kwargs = {"callback": self.parse, "errback": self.on_error}
        proxy = self.conf.get("proxy")
        if proxy:
            kwargs["proxy"] = proxy
        return Request(url, **kwargs)

    def start_requests(self):
        base = self.conf["base"]
        for path in self.conf.get("seeds", []):
            yield self._req(base + path if path.startswith("/") else path)
        rng = self.conf.get("seed_range")
        if rng:
            prefix, start, stop, suffix = rng
            for i in range(start, stop):
                url = f"{prefix}{i}{suffix}"
                yield self._req(base + url if url.startswith("/") else url)

    async def spider_opened(self) -> None:
        self._lag.start()

    async def parse(self, response):
        now = time.time()
        if self._first is None:
            self._first = now
        self._last = now
        self._parsed += 1
        if self._fh is not None:
            self._fh.write(response.url + "\n")
        delay = self.conf.get("parse_sleep")
        if delay:
            await asyncio.sleep(delay)
        if self.conf.get("follow"):
            for href in response.css("a::attr(href)").getall():
                yield self._req(response.urljoin(href))
        if self.conf.get("items"):
            item = {"url": response.url}
            if self.conf.get("item_pid"):
                # 内容带上进程号：被回收重抓的数据不会被数据项去重当作重复丢弃
                item["pid"] = os.getpid()
            yield item

    async def on_error(self, failure):
        if self.conf.get("out_dir"):
            path = os.path.join(self.conf["out_dir"], f"errors.{os.getpid()}.txt")
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{getattr(failure, 'request', None)}\n")

    async def spider_closed(self) -> None:
        if self._fh is not None:
            self._fh.close()
        out_dir = self.conf.get("out_dir")
        if out_dir:
            info = {
                "pid": os.getpid(),
                "parsed": self._parsed,
                "first": self._first,
                "last": self._last,
                "lag": self._lag.summary(),
                "closed_at": time.time(),
            }
            with open(
                os.path.join(out_dir, f"closed.{os.getpid()}.json"),
                "w",
                encoding="utf-8",
            ) as f:
                json.dump(info, f)
