#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
TEST-02：退出 / 关闭行为基线（单机部分）

在本地 aiohttp 站点上端到端运行真实爬虫，固定以下场景的可观察结果：
正常结束、SIGINT、callback 抛关键错误（MemoryError）、start_requests 抛错。
观察点：crawl 是否按时返回、关闭原因（StatsCollector.close_spider 收到的 reason）、
Spider.spider_closed 是否被调用、检查点是否被清除、在途请求是否被记为失败。

已知缺陷用 ``xfail(strict=True)`` 标注：修复后测试会意外通过而报错，提醒把标注去掉。
分布式场景（pause/resume/shutdown/idle 超时/XCLAIM/drain）见 test_exit_baseline_cluster.py。
"""

import asyncio
import itertools
import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time

import pytest
from aiohttp import web

CRAWL_TIMEOUT = 30
_SPIDER_SEQ = itertools.count()
# 显式指定内存队列与过滤器：默认 QUEUE_TYPE='auto' 会在本机 Redis 可达时改用 Redis，
# 使基线结果随环境变化；不写日志文件，避免在工作目录生成 logs/
CRAWL_SETTINGS = {
    "LOG_LEVEL": "ERROR",
    "LOG_FILE": None,
    "DOWNLOAD_DELAY": 0,
    "QUEUE_TYPE": "memory",
    "FILTER_CLASS": "crawlo.filters.memory_filter.MemoryFilter",
}


def _start_site():
    """后台线程中的本地站点：/slow/* 延迟 3 秒，其余立即返回"""
    holder, ready = {}, threading.Event()

    def run():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        async def handler(request):
            if request.path.startswith("/slow"):
                await asyncio.sleep(3)
            return web.Response(
                text="<html><body>ok</body></html>", content_type="text/html"
            )

        app = web.Application()
        app.router.add_get("/{tail:.*}", handler)
        runner = web.AppRunner(app)
        loop.run_until_complete(runner.setup())
        site = web.TCPSite(runner, "127.0.0.1", 0)
        loop.run_until_complete(site.start())
        holder["port"] = site._server.sockets[0].getsockname()[1]
        holder["loop"] = loop
        ready.set()
        loop.run_forever()
        loop.run_until_complete(runner.cleanup())
        loop.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(10), "本地站点启动超时"
    return f"http://127.0.0.1:{holder['port']}", holder["loop"], thread


@pytest.fixture(
    scope="module", params=[True, False], ids=["legacy", "runtime"], autouse=True
)
def legacy_engine(request):
    """行为基线对现有引擎与新运行时各跑一遍（CORE-13）"""
    from crawlo.settings import default_settings

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(default_settings, "LEGACY_ENGINE", request.param)
        yield request.param


@pytest.fixture(scope="module")
def site():
    base, loop, thread = _start_site()
    yield base
    loop.call_soon_threadsafe(loop.stop)
    thread.join(timeout=10)


@pytest.fixture
def observed(monkeypatch):
    """记录关闭原因与检查点清除调用"""
    from crawlo.core.checkpoint_coordinator import CheckpointCoordinator
    from crawlo.stats.collector import StatsCollector

    record = {"reasons": [], "checkpoint_cleared": 0}
    close_spider = StatsCollector.close_spider
    clear_checkpoint = CheckpointCoordinator.clear_checkpoint

    def spy_close(self, spider, reason):
        record["reasons"].append(reason)
        return close_spider(self, spider, reason)

    async def spy_clear(self, spider):
        record["checkpoint_cleared"] += 1
        return await clear_checkpoint(self, spider)

    monkeypatch.setattr(StatsCollector, "close_spider", spy_close)
    monkeypatch.setattr(CheckpointCoordinator, "clear_checkpoint", spy_clear)
    return record


def _make_spider(base, mode):
    """每次生成名称唯一的爬虫类，避免重复定义触发名称冲突告警"""
    from crawlo import Request, Spider

    seq = next(_SPIDER_SEQ)

    class ExitProbeSpider(Spider):
        name = f"exit_probe_{mode}_{seq}"
        closed_calls = 0
        parsed = 0

        def start_requests(self):
            if mode == "start_error":
                raise RuntimeError("seed boom")
            for i in range(3):
                yield Request(f"{base}/page/{i}", dont_filter=True)

        def parse(self, response):
            type(self).parsed += 1
            if mode == "memory_error":
                raise MemoryError("callback boom")

        def spider_closed(self):
            type(self).closed_calls += 1

    return ExitProbeSpider


def _run(spider_cls):
    from crawlo.crawler import CrawlerProcess
    from crawlo.settings.setting_manager import SettingManager

    started = time.monotonic()
    asyncio.run(
        asyncio.wait_for(
            CrawlerProcess(SettingManager()).crawl(
                spider_cls, settings=dict(CRAWL_SETTINGS)
            ),
            CRAWL_TIMEOUT,
        )
    )
    return time.monotonic() - started


class TestNormalFinish:
    def test_returns_with_finished_reason(self, site, observed):
        spider_cls = _make_spider(site, "normal")

        elapsed = _run(spider_cls)

        assert elapsed < 10
        assert spider_cls.parsed == 3
        assert observed["reasons"] == ["finished"]
        assert spider_cls.closed_calls == 1
        assert observed["checkpoint_cleared"] == 1  # 正常结束清除检查点


class TestCallbackCriticalError:
    def test_crawl_still_returns(self, site, observed):
        """callback 抛 MemoryError：crawl 必须结束，不能挂住"""
        spider_cls = _make_spider(site, "memory_error")

        assert _run(spider_cls) < 10
        assert spider_cls.closed_calls == 1

    def test_close_reason_is_error(self, site, observed):
        _run(_make_spider(site, "memory_error"))

        assert observed["reasons"] == ["error"]


class TestStartRequestsError:
    def test_crawl_still_returns(self, site, observed):
        spider_cls = _make_spider(site, "start_error")

        assert _run(spider_cls) < 10
        assert spider_cls.closed_calls == 1

    def test_close_reason_is_error(self, site, observed):
        _run(_make_spider(site, "start_error"))

        assert observed["reasons"] == ["error"]

    def test_checkpoint_kept(self, site, observed):
        _run(_make_spider(site, "start_error"))

        assert observed["checkpoint_cleared"] == 0


_SIGINT_CHILD = textwrap.dedent(
    """
    import asyncio, json, sys

    from crawlo import Request, Spider
    from crawlo.core.engine import Engine
    from crawlo.crawler import CrawlerProcess
    from crawlo.settings.setting_manager import SettingManager
    from crawlo.stats.collector import StatsCollector

    base = sys.argv[1]
    legacy_engine = sys.argv[2] == "1"
    result = {"reasons": [], "failures": 0, "closed": 0}

    close_spider = StatsCollector.close_spider
    def spy_close(self, spider, reason):
        result["reasons"].append(reason)
        return close_spider(self, spider, reason)
    StatsCollector.close_spider = spy_close

    handle_failure = Engine._handle_request_failure
    async def spy_failure(self, *args, **kwargs):
        result["failures"] += 1
        return await handle_failure(self, *args, **kwargs)
    Engine._handle_request_failure = spy_failure

    class SigintSpider(Spider):
        name = "exit_probe_sigint"

        def start_requests(self):
            print("STARTED", flush=True)
            for i in range(50):
                yield Request(f"{base}/slow/{i}", dont_filter=True)

        def parse(self, response):
            pass

        def spider_closed(self):
            result["closed"] += 1

    try:
        asyncio.run(CrawlerProcess(SettingManager()).crawl(
            SigintSpider, settings={"LOG_LEVEL": "CRITICAL", "LOG_FILE": None,
            "DOWNLOAD_DELAY": 0, "QUEUE_TYPE": "memory",
            "FILTER_CLASS": "crawlo.filters.memory_filter.MemoryFilter",
            "LEGACY_ENGINE": legacy_engine}))
        result["outcome"] = "returned"
    except KeyboardInterrupt:
        result["outcome"] = "KeyboardInterrupt"
    print("RESULT " + json.dumps(result), flush=True)
    """
)


@pytest.fixture(scope="module")
def sigint_result(site, tmp_path_factory, legacy_engine):
    """子进程运行慢站点爬虫，开始后 1 秒发 SIGINT，记录退出耗时与观察结果"""
    if sys.platform == "win32":
        pytest.skip("SIGINT 场景仅在 POSIX 上验证")
    script = tmp_path_factory.mktemp("sigint") / "child.py"
    script.write_text(_SIGINT_CHILD, encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(script), site, "1" if legacy_engine else "0"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    try:
        assert proc.stdout.readline().strip() == "STARTED"
        time.sleep(1)
        os.kill(proc.pid, signal.SIGINT)
        sent = time.monotonic()
        out, _ = proc.communicate(timeout=CRAWL_TIMEOUT)
        elapsed = time.monotonic() - sent
    finally:
        if proc.poll() is None:
            proc.kill()
    line = next(x for x in out.splitlines() if x.startswith("RESULT "))
    data = json.loads(line[len("RESULT ") :])
    data["elapsed"] = elapsed
    return data


class TestSigint:
    def test_exits_promptly_with_shutdown_reason(self, sigint_result):
        assert sigint_result["elapsed"] < 10
        assert sigint_result["reasons"] == ["shutdown"]
        assert sigint_result["closed"] == 1

    def test_cancelled_inflight_requests_not_counted_as_failures(
        self, sigint_result, legacy_engine
    ):
        # CORE-B15：3.10 上现有引擎的下载走 wait_for 子任务回退路径，关闭时在途请求仍被当作
        # 下载失败（严格 xfail：修复后会提示移除）；新运行时在请求停止后才取消，不受影响
        known_bug = legacy_engine and sys.version_info < (3, 11)
        if known_bug:
            if sigint_result["failures"] == 0:
                pytest.fail("CORE-B15 已不再复现：请移除 3.10 + 现有引擎的 xfail 分支")
            pytest.xfail("CORE-B15：3.10 现有引擎关闭时在途请求被当作下载失败")
        assert sigint_result["failures"] == 0


def test_engine_mode_applied(legacy_engine):
    """参数化确实切换了引擎：新 SettingManager 读到对应的 LEGACY_ENGINE"""
    from crawlo.core.runtime import build_engine, use_legacy_engine
    from crawlo.settings.setting_manager import SettingManager

    assert use_legacy_engine(SettingManager()) is legacy_engine
    assert build_engine.__module__ == "crawlo.core.runtime.builder"
