#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
TEST-02：退出 / 关闭行为基线（分布式部分）

在 Redis（CI 为 redis 服务，本地可用 fakeredis TcpFakeServer）上端到端运行
RUN_MODE=distributed 的真实 worker，固定以下场景的可观察结果：
空闲超时退出、pause / resume、控制通道 shutdown、XCLAIM 回收崩溃 worker 的消息。
控制命令与 ``crawlo cluster`` 命令行一致：只写 ``control:state`` 键，不发 Pub/Sub。

已知缺陷以 ``xfail(strict=True, raises=AssertionError)`` 标注，修复后转正。
方案中的 "drain" 场景：框架目前没有 drain 指令，暂不覆盖（CLU-03 设计时补）。
"""

import asyncio
import itertools
import threading
import time
import uuid

import pytest
import pytest_asyncio
import redis.asyncio as aioredis
from aiohttp import web

REDIS_URL = "redis://127.0.0.1:6379/0"
PAGE_DELAY = 0.3
_SEQ = itertools.count()


def _redis_available():
    import socket

    try:
        socket.create_connection(("127.0.0.1", 6379), timeout=1).close()
        return True
    except OSError:
        return False


pytestmark = pytest.mark.skipif(not _redis_available(), reason="需要 127.0.0.1:6379")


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
    """本地站点：每页延迟 PAGE_DELAY 秒"""
    holder, ready = {}, threading.Event()

    def run():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        async def handler(request):
            await asyncio.sleep(PAGE_DELAY)
            return web.Response(text="<html>ok</html>", content_type="text/html")

        app = web.Application()
        app.router.add_get("/{tail:.*}", handler)
        runner = web.AppRunner(app)
        loop.run_until_complete(runner.setup())
        tcp = web.TCPSite(runner, "127.0.0.1", 0)
        loop.run_until_complete(tcp.start())
        holder["port"] = tcp._server.sockets[0].getsockname()[1]
        holder["loop"] = loop
        ready.set()
        loop.run_forever()
        loop.run_until_complete(runner.cleanup())
        loop.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(10)
    yield f"http://127.0.0.1:{holder['port']}"
    holder["loop"].call_soon_threadsafe(holder["loop"].stop)
    thread.join(timeout=10)


@pytest.fixture
def observed(monkeypatch):
    from crawlo.stats.collector import StatsCollector

    record = {"reasons": []}
    close_spider = StatsCollector.close_spider

    def spy(self, spider, reason):
        record["reasons"].append(reason)
        return close_spider(self, spider, reason)

    monkeypatch.setattr(StatsCollector, "close_spider", spy)
    return record


@pytest_asyncio.fixture
async def cluster():
    """唯一的 project 命名空间；结束后删除该命名空间下的全部键"""
    project = f"exitbase_{uuid.uuid4().hex[:8]}"
    client = aioredis.from_url(REDIS_URL)
    yield project, client
    async for key in client.scan_iter(f"crawlo:{project}:*"):
        await client.delete(key)
    await client.aclose()


def _spider(base, seeds):
    from crawlo import Request, Spider

    class ClusterProbeSpider(Spider):
        name = f"cluster_probe_{next(_SEQ)}"
        parsed = 0

        def start_requests(self):
            for i in range(seeds):
                yield Request(f"{base}/page/{i}")

        def parse(self, response):
            type(self).parsed += 1

    return ClusterProbeSpider


def _settings(project, **overrides):
    from crawlo.core.config.base import MODE_CONFIG_MAP

    settings = {
        **MODE_CONFIG_MAP["distributed"],
        "PROJECT_NAME": project,
        "REDIS_URL": REDIS_URL,
        # 控制命令只写 control:state 键（不发 Pub/Sub）：主循环按兜底间隔轮询（CLU-04，
        # 默认 5 秒）；测试中 30 页很快抓完，用 0.2 秒让 pause / shutdown 及时生效
        "CLUSTER_CONTROL_POLL_INTERVAL": 0.2,
        "LOG_LEVEL": "ERROR",
        "LOG_FILE": None,
        "DOWNLOAD_DELAY": 0,
        "CONCURRENCY": 2,
        "DISTRIBUTED_WORKER_IDLE_TIMEOUT": 2,
    }
    settings.update(overrides)
    return settings


def _start(spider_cls, settings):
    from crawlo.crawler import CrawlerProcess
    from crawlo.settings.setting_manager import SettingManager

    return asyncio.create_task(
        CrawlerProcess(SettingManager()).crawl(spider_cls, settings=settings)
    )


def _control(client, project, spider_cls):
    from crawlo.cluster.config import DynamicConfig

    return DynamicConfig(
        client, None, f"crawlo:{project}:{spider_cls.name}", enabled=False
    )


async def _wait_parsed(spider_cls, n, timeout=15):
    deadline = time.monotonic() + timeout
    while spider_cls.parsed < n:
        assert time.monotonic() < deadline, f"等待解析 {n} 页超时"
        await asyncio.sleep(0.05)


async def _stream_backlog(client, project, spider_cls):
    total = 0
    async for key in client.scan_iter(f"crawlo:{project}:{spider_cls.name}:stream*"):
        if await client.type(key) == b"stream":
            total += await client.xlen(key)
    return total


class TestIdleTimeout:
    @pytest.mark.asyncio
    async def test_worker_exits_after_idle_timeout(self, site, cluster, observed):
        project, _ = cluster
        spider_cls = _spider(site, 3)

        started = time.monotonic()
        await asyncio.wait_for(_start(spider_cls, _settings(project)), 30)

        assert spider_cls.parsed == 3
        assert time.monotonic() - started < 15
        assert observed["reasons"] == ["finished"]


class TestPauseResume:
    @pytest.mark.asyncio
    async def test_pause_stops_consumption_and_resume_finishes(self, site, cluster):
        project, client = cluster
        spider_cls = _spider(site, 30)
        task = _start(spider_cls, _settings(project))
        control = _control(client, project, spider_cls)

        await _wait_parsed(spider_cls, 2)
        await control.pause_spider()

        # 已派发的在途请求会先完成；之后在 1.5 秒窗口内不再有新的解析
        deadline = time.monotonic() + 8
        while True:
            before = spider_cls.parsed
            await asyncio.sleep(1.5)
            if spider_cls.parsed == before:
                break
            assert time.monotonic() < deadline, "pause 后仍在持续消费"
        paused_at = spider_cls.parsed
        assert paused_at < 30

        await control.resume_spider()
        await asyncio.wait_for(task, 60)
        assert spider_cls.parsed == 30


class TestControlShutdown:
    @pytest.mark.asyncio
    async def test_shutdown_keeps_unfinished_messages(self, site, cluster):
        """收到 shutdown：停止消费、按时退出，未处理的消息留在 Stream 中不丢失"""
        project, client = cluster
        spider_cls = _spider(site, 30)
        task = _start(
            spider_cls,
            _settings(project, CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START=False),
        )

        await _wait_parsed(spider_cls, 2)
        await _control(client, project, spider_cls).shutdown_cluster(cleanup=False)
        sent = time.monotonic()
        await asyncio.wait_for(task, 30)

        assert time.monotonic() - sent < 10
        assert spider_cls.parsed < 30
        assert await _stream_backlog(client, project, spider_cls) > 0

    @pytest.mark.asyncio
    async def test_single_worker_shutdown_with_default_settings(self, site, cluster):
        project, client = cluster
        spider_cls = _spider(site, 30)
        task = _start(spider_cls, _settings(project))

        await _wait_parsed(spider_cls, 2)
        await _control(client, project, spider_cls).shutdown_cluster(cleanup=False)
        await asyncio.wait_for(task, 60)

        assert spider_cls.parsed < 30

    @pytest.mark.asyncio
    async def test_shutdown_reason(self, site, cluster, observed):
        project, client = cluster
        spider_cls = _spider(site, 30)
        task = _start(
            spider_cls,
            _settings(project, CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START=False),
        )

        await _wait_parsed(spider_cls, 2)
        await _control(client, project, spider_cls).shutdown_cluster(cleanup=False)
        await asyncio.wait_for(task, 30)

        assert observed["reasons"] == ["shutdown"]


async def _orphan_messages(site, project, spider_cls, n):
    """模拟崩溃 worker：取走 n 条消息但不 ACK，留在 pending 中"""
    from crawlo import Request
    from crawlo.queue.backends.redis_stream import RedisStreamQueue

    dead = RedisStreamQueue(
        redis_url=REDIS_URL,
        project_name=project,
        spider_name=spider_cls.name,
        consumer_name="dead-worker",
        serialization_format="json",  # 与运行时默认 STREAM_SERIALIZATION_FORMAT 一致
    )
    await dead.connect()
    for i in range(n):
        await dead.put(Request(f"{site}/orphan/{i}"))
    for _ in range(n):
        assert await dead.get(consumer_name="dead-worker", timeout=1) is not None
    await dead.close()
    await asyncio.sleep(1.2)  # 让 pending 消息的 idle 超过回收下限


async def _run_reclaiming_worker(spider_cls, project, budget, stop_when=None):
    """运行一个无种子的 worker；自行退出、满足 stop_when 或超出 budget 秒时结束，返回是否自行退出"""
    task = _start(
        spider_cls,
        _settings(
            project,
            DISTRIBUTED_WORKER_IDLE_TIMEOUT=6,
            DISTRIBUTED_IDLE_XCLAIM_SCAN_INTERVAL=1,
            DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE=1,
        ),
    )
    deadline = time.monotonic() + budget
    while not task.done() and time.monotonic() < deadline:
        if stop_when is not None and stop_when():
            break
        await asyncio.sleep(0.1)
    if task.done():
        task.result()
        return True
    task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):
        pass
    return False


class TestXclaimRecovery:
    @pytest.mark.asyncio
    async def test_dead_worker_messages_are_reclaimed(self, site, cluster):
        """崩溃 worker 已取走但未 ACK 的消息，被存活 worker 的空闲扫描回收并处理"""
        project, _ = cluster
        spider_cls = _spider(site, 0)
        await _orphan_messages(site, project, spider_cls, 3)

        await _run_reclaiming_worker(
            spider_cls, project, budget=30, stop_when=lambda: spider_cls.parsed >= 1
        )

        assert spider_cls.parsed >= 1

    @pytest.mark.asyncio
    async def test_all_reclaimed_and_worker_exits(self, site, cluster):
        project, _ = cluster
        spider_cls = _spider(site, 0)
        await _orphan_messages(site, project, spider_cls, 3)

        exited = await _run_reclaiming_worker(spider_cls, project, budget=40)

        assert spider_cls.parsed == 3
        assert exited


class TestRuntimeRunMode:
    @pytest.mark.xfail(
        strict=True,
        raises=AssertionError,
        reason="BOOT-B19：crawl(settings=) 传入的 RUN_MODE=distributed 不套用分布式模式配置，"
        "静默改用 ZSET 队列、不初始化集群组件",
    )
    @pytest.mark.asyncio
    async def test_runtime_run_mode_uses_stream_queue(self, site, cluster):
        project, client = cluster
        spider_cls = _spider(site, 2)
        settings = {
            "RUN_MODE": "distributed",
            "PROJECT_NAME": project,
            "REDIS_URL": REDIS_URL,
            "LOG_LEVEL": "ERROR",
            "LOG_FILE": None,
            "DOWNLOAD_DELAY": 0,
            "DISTRIBUTED_WORKER_IDLE_TIMEOUT": 2,
        }
        task = _start(spider_cls, settings)
        await _wait_parsed(spider_cls, 1)
        streams = [
            k async for k in client.scan_iter(f"crawlo:{project}:*") if b":stream" in k
        ]
        await asyncio.wait_for(task, 30)

        assert streams


def test_engine_mode_applied(legacy_engine):
    """参数化确实切换了引擎：新 SettingManager 读到对应的 LEGACY_ENGINE"""
    from crawlo.core.runtime import build_engine, use_legacy_engine
    from crawlo.settings.setting_manager import SettingManager

    assert use_legacy_engine(SettingManager()) is legacy_engine
    assert build_engine.__module__ == "crawlo.core.runtime.builder"
