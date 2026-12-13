# -*- coding: utf-8 -*-
"""1.7.5 P1 缺陷回归测试（ext_cluster 组）：
EXT-B2 / EXT-B5 / EXT-B7 / CLU-B1 / CLU-B3 / CLU-B6 / CLU-B10 / CLU-B16
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

fakeredis = pytest.importorskip("fakeredis")

from crawlo.event import CrawlerEvent, Subscriber  # noqa: E402
from crawlo.logging import get_logger  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]


class _Settings(dict):
    def get_bool(self, k, d=False):
        return bool(self.get(k, d))

    def get_int(self, k, d=0):
        return int(self.get(k, d))


# ---------------------------------------------------------------------------
# EXT-B2：RequestRecorder 的 spider_closed 签名 / 不可序列化 meta
# ---------------------------------------------------------------------------


async def test_ext_b2_request_recorder_closes_on_spider_closed(tmp_path):
    from crawlo.extensions.request_recorder import RequestRecorderExtension

    settings = _Settings(
        REQUEST_RECORDER_ENABLED=True,
        REQUEST_RECORDER_OUTPUT_DIR=str(tmp_path),
    )
    subscriber = Subscriber()
    crawler = SimpleNamespace(settings=settings, subscriber=subscriber)
    ext = RequestRecorderExtension.create_instance(crawler)

    request = SimpleNamespace(
        url="http://example.com/",
        method="GET",
        headers={},
        meta={"obj": object()},  # 不可 JSON 序列化
    )
    await ext.request_scheduled(request, None)
    assert ext.current_file is not None
    fh = ext.current_file

    # 与 Crawler 一致：SPIDER_CLOSED 只带 reason= 关键字参数
    await subscriber.notify(CrawlerEvent.SPIDER_CLOSED, reason="finished")

    assert ext.current_file is None
    assert fh.closed
    lines = [
        json.loads(x)
        for f in tmp_path.glob("*.jsonl")
        for x in f.read_text().splitlines()
    ]
    assert len(lines) == 1 and lines[0]["url"] == "http://example.com/"


# ---------------------------------------------------------------------------
# EXT-B5：EmailChannel 读 EMAIL_TO / EMAIL_USE_TLS，SMTP 有超时
# ---------------------------------------------------------------------------


class _FakeSMTP:
    instances = []

    def __init__(self, host, port, timeout=None, **kw):
        self.host, self.port, self.timeout = host, port, timeout
        self.tls = False
        self.sent = None
        _FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self):
        self.tls = True

    def login(self, u, p):
        pass

    def sendmail(self, frm, to, text):
        self.sent = (frm, list(to))


class _FakeSMTPSSL(_FakeSMTP):
    pass


@pytest.fixture
def fake_smtp(monkeypatch):
    import smtplib

    _FakeSMTP.instances = []
    monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", _FakeSMTPSSL)
    return _FakeSMTP


def _email_message(recipients=None):
    from crawlo.extensions.notifications.core.models import (
        NotificationMessage,
        NotificationType,
    )

    return NotificationMessage(
        channel="email",
        title="t",
        content="c",
        notification_type=NotificationType.ALERT,
        recipients=recipients or [],
    )


def _email_channel(port=587):
    from crawlo.extensions.notifications.channels.email import EmailChannel

    ch = EmailChannel()
    ch.set_config("smtp.example.com", port, "u", "p", "from@example.com")
    return ch


def test_ext_b5_email_uses_email_to_tls_switch_and_timeout(fake_smtp):
    ch = _email_channel()
    ch._to_addrs = ["ops@example.com"]
    ch._use_tls = False
    resp = ch.send(_email_message())
    assert resp.success, resp.error
    smtp = fake_smtp.instances[-1]
    assert smtp.sent == ("from@example.com", ["ops@example.com"])
    assert smtp.tls is False
    assert smtp.timeout


def test_ext_b5_email_without_recipients_fails_instead_of_default(fake_smtp):
    ch = _email_channel()
    resp = ch.send(_email_message())
    assert not resp.success
    assert not fake_smtp.instances  # 不再发往 default@example.com


def test_ext_b5_email_port_465_uses_smtps(fake_smtp):
    ch = _email_channel(port=465)
    resp = ch.send(_email_message(["a@example.com"]))
    assert resp.success, resp.error
    assert isinstance(fake_smtp.instances[-1], _FakeSMTPSSL)


# ---------------------------------------------------------------------------
# EXT-B7：SMS 渠道不再假装发送成功
# ---------------------------------------------------------------------------


def test_ext_b7_sms_reports_failure_not_fake_success():
    from crawlo.extensions.notifications.channels.sms import SmsChannel

    ch = SmsChannel()
    ch.set_config("aliyun", "id", "secret", "sign")
    # SmsChannel 已弃用（b1 核对补警告）：仍如实返回失败
    with pytest.warns(DeprecationWarning, match="SmsChannel"):
        resp = ch.send(_email_message(["13800000000"]))
    assert resp.success is False
    assert resp.error


# ---------------------------------------------------------------------------
# CLU-B1：种子锁（list_workers 不存在 / 字段名 / 锁不释放）
# ---------------------------------------------------------------------------


def _make_registry(redis, timeout=90):
    from crawlo.cluster.registry import WorkerRegistry
    from crawlo.utils.redis.keys import RedisKeyManager

    return WorkerRegistry(redis, RedisKeyManager("p", "s"), worker_timeout=timeout)


def _make_node(redis, registry, worker_id):
    """ClusterNode（CLU-03，取代 ClusterMixin）+ 不依赖 Engine 的假 hooks"""
    from crawlo.core.cluster_node import ClusterNode
    from tests.fixtures.cluster_node import FakeHooks

    node = ClusterNode(
        {"CLUSTER_GRACEFUL_SHUTDOWN_TIMEOUT": 1},
        FakeHooks(running=True),
        logger=get_logger("test_seed"),
    )
    node.state.redis = redis
    node.state.registry = registry
    node.state.worker_id = worker_id
    return node


SEED_KEY = "crawlo:p:s:seed:generator"


async def test_clu_b1_restart_within_ttl_still_generates_seeds():
    redis = fakeredis.aioredis.FakeRedis()
    registry = _make_registry(redis)
    # 上一轮运行残留的种子锁（持有者已注销），TTL 尚未过期
    await redis.set(SEED_KEY, "old-worker-gone", ex=120)

    new_id = await registry.register({})
    node = _make_node(redis, registry, new_id)
    started = time.monotonic()
    acquired = await node.try_acquire_seed_lock_atomic(SEED_KEY, "p", "s")
    assert acquired is True
    assert (await redis.get(SEED_KEY)).decode() == new_id
    assert time.monotonic() - started < 2.0


async def test_clu_b1_lock_held_by_live_worker_is_respected():
    redis = fakeredis.aioredis.FakeRedis()
    registry = _make_registry(redis)
    holder = await registry.register({})
    await redis.set(SEED_KEY, holder, ex=120)
    me = await registry.register({})
    node = _make_node(redis, registry, me)
    assert await node.try_acquire_seed_lock_atomic(SEED_KEY, "p", "s") is False
    assert (await redis.get(SEED_KEY)).decode() == holder


async def test_clu_b1_seed_lock_released_on_cluster_shutdown():
    redis = fakeredis.aioredis.FakeRedis()
    registry = _make_registry(redis)
    me = await registry.register({})
    node = _make_node(redis, registry, me)
    assert await node.try_acquire_seed_lock_atomic(SEED_KEY, "p", "s") is True
    node.seed_lock_key = SEED_KEY

    await node.stop()
    assert await redis.get(SEED_KEY) is None


async def test_clu_b1_release_does_not_delete_foreign_lock():
    redis = fakeredis.aioredis.FakeRedis()
    registry = _make_registry(redis)
    node = _make_node(redis, registry, "me")
    await redis.set(SEED_KEY, "someone-else")
    node.seed_lock_key = SEED_KEY
    await node.release_seed_role()
    assert (await redis.get(SEED_KEY)).decode() == "someone-else"


# ---------------------------------------------------------------------------
# CLU-B3：failover 先清理 >2×timeout 心跳导致死节点永不被检测
# ---------------------------------------------------------------------------


async def test_clu_b3_very_stale_worker_is_still_detected():
    from crawlo.cluster.failover import FailoverManager
    from crawlo.cluster.lock import DistributedLock

    redis = fakeredis.aioredis.FakeRedis()
    registry = _make_registry(redis, timeout=2)
    dead = await registry.register({})
    # 心跳已超过 2×timeout
    await redis.zadd(registry.heartbeats_key, {f"worker:{dead}": time.time() - 10})
    # 孤儿心跳（注册信息已不存在）应被清理
    await redis.zadd(registry.heartbeats_key, {"worker:orphan": time.time() - 10})

    lock = DistributedLock(redis, "p:s:lock:failover", retry_count=1)
    fm = FailoverManager(registry, stream_queue=None, lock=lock, redis_client=redis)
    stats = await fm.check_and_recover()

    assert stats["suspect_marked"] == 1
    info = await registry.get_worker_info(dead)
    assert info["status"] == "suspect"
    assert await redis.zscore(registry.heartbeats_key, "worker:orphan") is None


# ---------------------------------------------------------------------------
# CLU-B6：leader 锁 / registry / 高优 stream 键名
# ---------------------------------------------------------------------------


async def test_clu_b6_dynamic_config_cleanup_releases_real_leader_key():
    from crawlo.cluster.config import DynamicConfig

    redis = fakeredis.aioredis.FakeRedis()
    await redis.set("crawlo:p:s:lock:leader", "holder")
    dc = DynamicConfig(redis, messenger=None, namespace="crawlo:p:s", enabled=False)
    await dc._cleanup_run_data()
    assert await redis.get("crawlo:p:s:lock:leader") is None


@pytest.fixture
def cli_redis(monkeypatch):
    import redis.asyncio as aioredis

    server = fakeredis.FakeServer()
    monkeypatch.setattr(
        aioredis,
        "from_url",
        lambda *a, **kw: fakeredis.aioredis.FakeRedis(server=server),
    )
    return lambda: fakeredis.aioredis.FakeRedis(server=server)


async def test_clu_b6_cluster_reset_uses_real_keys(cli_redis, monkeypatch, capsys):
    from crawlo.commands import cluster as cmd

    r = cli_redis()
    await r.set("crawlo:p:s:lock:leader", "holder")
    await r.zadd("crawlo:p:s:registry:heartbeats", {"worker:w1": time.time()})
    monkeypatch.setattr("builtins.input", lambda *a: "y")

    await cmd._reset("p", "s", "redis://unused")
    out = capsys.readouterr().out
    assert await r.get("crawlo:p:s:lock:leader") is None
    assert "reset 安全" not in out  # 仍有活跃心跳，不能宣称安全


async def test_clu_b6_cluster_state_counts_real_keys(cli_redis, capsys):
    from crawlo.commands import cluster as cmd

    r = cli_redis()
    await r.set("crawlo:p:s:lock:leader", "holder-id")
    await r.hset("crawlo:p:s:registry:workers", "worker:w1", "{}")
    await r.zadd("crawlo:p:s:registry:heartbeats", {"worker:w1": time.time()})
    await r.xadd("crawlo:p:s:stream:tasks:high", {"d": "1"})

    await cmd._show_state("p", "s", "redis://unused")
    out = capsys.readouterr().out
    assert "holder-id" in out
    assert "1 total / 1 alive" in out
    assert "high:1" in out


# ---------------------------------------------------------------------------
# CLU-B10：CRAWLO_* 环境变量在真实入口下被循环导入吞掉
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "entry", ["crawlo.cli", "crawlo.crawler", "crawlo.commands.run"]
)
def test_clu_b10_env_vars_honoured_through_real_entry_point(entry):
    code = (
        f"import {entry}, sys\n"
        "from crawlo.settings.setting_manager import SettingManager\n"
        "from crawlo.__version__ import __version__\n"
        "d = sys.modules['crawlo.settings.default_settings']\n"
        "s = SettingManager()\n"
        "print(d.CONCURRENCY, d.RUN_MODE, d.PROJECT_NAME, s.get('VERSION') == __version__, s.get('CONCURRENCY'))\n"
    )
    env = dict(os.environ)
    env.update(
        CRAWLO_CONCURRENCY="37",
        CRAWLO_MODE="distributed",
        CRAWLO_PROJECT_NAME="envproj",
        PYTHONPATH=str(REPO_ROOT),
    )
    out = subprocess.run(
        [sys.executable, "-W", "ignore", "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().splitlines()[-1] == "37 distributed envproj True 37"


# ---------------------------------------------------------------------------
# CLU-B16：MCP basic fetch 的 cookie 域匹配缺点边界
# ---------------------------------------------------------------------------


async def test_clu_b16_cookie_domain_match_has_dot_boundary(monkeypatch):
    import aiohttp
    from yarl import URL
    from crawlo.mcp.quick_fetcher import QuickFetcher

    monkeypatch.setattr(QuickFetcher, "_load_cookies", lambda self: None)
    jar = aiohttp.CookieJar(unsafe=True)
    jar.update_cookies({"evil": "1"}, response_url=URL("http://evil-example.com/"))
    jar.update_cookies({"good": "1"}, response_url=URL("http://example.com/"))
    jar.update_cookies({"sub": "1"}, response_url=URL("http://a.example.com/"))

    class _Resp:
        url = URL("http://example.com/")
        headers = {}
        status = 200

        async def read(self):
            return b"ok"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    session = SimpleNamespace(cookie_jar=jar, get=lambda *a, **kw: _Resp())
    fetcher = QuickFetcher()

    async def _get_session():
        return session

    fetcher._get_session = _get_session
    response = await fetcher._fetch_basic("http://example.com/", 10, {}, None)
    assert response.cookies == {"good": "1"}
