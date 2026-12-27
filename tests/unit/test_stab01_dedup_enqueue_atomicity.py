# -*- coding: UTF-8 -*-
"""STAB-01：去重与入队的原子性。

- Redis 队列后端不可达时入队失败：请求不丢弃，等待恢复后重试入队（此前写入重试约 0.6 秒后丢弃，
  而指纹已登记，本次运行不再入队）；
- 后端可达而入队失败 / 等待中被取消：撤销指纹，撤销失败记 ERROR 并计数；
- 去重 SADD 发出后超时不由 redis-py 自动重发（重发的 SADD 返回 0，请求被当作重复而丢失）。
"""

import asyncio
import logging
from unittest.mock import MagicMock

import pytest
import redis.asyncio as aioredis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import TimeoutError as RedisTimeoutError

from crawlo import Request
from crawlo.core.scheduling import task_scheduler
from crawlo.core.scheduling.task_scheduler import Scheduler
from crawlo.filters.aioredis_filter import AioRedisFilter
from crawlo.queue.config import QueueConfig
from crawlo.queue.queue_manager import QueueManager
from crawlo.settings.setting_manager import SettingManager


class _Stats:
    def __init__(self):
        self.values = {}

    def inc_value(self, key, count=1):
        self.values[key] = self.values.get(key, 0) + count


class _SetFilter:
    """记录指纹、支持撤销的去重过滤器（discard_error 给出时撤销失败）"""

    def __init__(self, discard_error=None):
        self.fingerprints = set()
        self.discard_error = discard_error
        self.discarded = []

    def _get_fingerprint(self, request):
        return request.fingerprint()

    async def requested_async(self, request):
        fp = request.fingerprint()
        if fp in self.fingerprints:
            return True
        self.fingerprints.add(fp)
        return False

    async def _discard_fingerprint(self, fp):
        self.discarded.append(fp)
        if self.discard_error is not None:
            raise self.discard_error
        self.fingerprints.discard(fp)
        return True

    def log_stats(self, request):
        pass


class _FlakyBackend:
    """模拟 Redis 队列：前 ``down_puts`` 次 put 失败；``reachable`` 决定 PING 结果"""

    def __init__(self, down_puts, reachable_after=None):
        self.down_puts = down_puts
        # 第几次 put 之后 PING 恢复；None = 一直不可达
        self.reachable_after = reachable_after
        self.puts = 0
        self.stored = []

    def reachable(self):
        return self.reachable_after is not None and self.puts >= self.reachable_after


async def _scheduler(monkeypatch, backend, dupe_filter, *, checkpoint=False):
    monkeypatch.setattr(task_scheduler, "_PUT_RETRY_INITIAL_DELAY", 0.01)
    monkeypatch.setattr(task_scheduler, "_PUT_RETRY_MAX_DELAY", 0.02)
    crawler = MagicMock()
    settings = SettingManager()
    settings.set("CHECKPOINT_ENABLED", checkpoint)
    crawler.settings = settings
    stats = _Stats()
    scheduler = Scheduler(crawler, dupe_filter, stats, 0)
    qm = QueueManager(
        QueueConfig(queue_type="memory", max_queue_size=1000, settings=SettingManager())
    )
    await qm.initialize()

    async def put(request, priority=0, **kwargs):
        backend.puts += 1
        if backend.puts <= backend.down_puts:
            return False
        backend.stored.append(request)
        return True

    async def unreachable():
        return not backend.reachable()

    monkeypatch.setattr(qm, "put", put)
    monkeypatch.setattr(qm, "_backend_unreachable", unreachable)
    scheduler.queue_manager = qm
    return scheduler, stats


@pytest.mark.asyncio
async def test_put_failure_while_backend_down_retries_until_recovered(monkeypatch):
    backend = _FlakyBackend(down_puts=3, reachable_after=None)
    dupe = _SetFilter()
    scheduler, stats = await _scheduler(monkeypatch, backend, dupe)
    req = Request("http://a.com/child")

    assert await scheduler.enqueue_request(req, block=False) is True
    assert backend.stored == [req]
    assert backend.puts == 4
    assert "queue/put_failed" not in stats.values
    assert stats.values["queue/backend_unavailable"] >= 1
    assert dupe.discarded == []  # 入队成功，指纹保留
    assert scheduler._put_retrying == 0


@pytest.mark.asyncio
async def test_put_failure_with_backend_reachable_discards_fingerprint(monkeypatch):
    backend = _FlakyBackend(down_puts=10**6, reachable_after=0)
    dupe = _SetFilter()
    scheduler, stats = await _scheduler(monkeypatch, backend, dupe)
    req = Request("http://a.com/bad")

    assert await scheduler.enqueue_request(req, block=False) is False
    assert backend.puts == 1  # 后端可达：失败另有原因，不重试
    assert stats.values["queue/put_failed"] == 1
    assert dupe.discarded == [req.fingerprint()]
    # 指纹已撤销：同一请求之后还能入队
    backend.down_puts = 0
    assert await scheduler.enqueue_request(req, block=False) is True


@pytest.mark.asyncio
async def test_backend_recovers_but_put_still_fails_gives_up(monkeypatch):
    backend = _FlakyBackend(down_puts=10**6, reachable_after=2)
    dupe = _SetFilter()
    scheduler, stats = await _scheduler(monkeypatch, backend, dupe)
    req = Request("http://a.com/x")

    assert await scheduler.enqueue_request(req, block=False) is False
    assert stats.values["queue/put_failed"] == 1
    assert dupe.discarded == [req.fingerprint()]


@pytest.mark.asyncio
async def test_dont_filter_request_not_discarded(monkeypatch):
    backend = _FlakyBackend(down_puts=10**6, reachable_after=0)
    dupe = _SetFilter()
    scheduler, stats = await _scheduler(monkeypatch, backend, dupe)

    req = Request("http://a.com/df", dont_filter=True)
    assert await scheduler.enqueue_request(req, block=False) is False
    assert dupe.discarded == []


@pytest.mark.asyncio
async def test_discard_failure_logs_error_and_counts(monkeypatch, caplog):
    backend = _FlakyBackend(down_puts=10**6, reachable_after=0)
    dupe = _SetFilter(discard_error=ConnectionError("redis down"))
    scheduler, stats = await _scheduler(monkeypatch, backend, dupe)

    caplog.set_level(logging.ERROR)
    scheduler.logger.propagate = True
    req = Request("http://a.com/lost")
    assert await scheduler.enqueue_request(req, block=False) is False
    assert stats.values["queue/dedup_discard_failed"] == 1
    assert stats.values["queue/put_failed"] == 1


@pytest.mark.parametrize("checkpoint", [False, True])
@pytest.mark.asyncio
async def test_cancel_while_waiting_backend_discards_and_raises(
    monkeypatch, checkpoint
):
    backend = _FlakyBackend(down_puts=10**6, reachable_after=None)
    dupe = _SetFilter()
    scheduler, stats = await _scheduler(
        monkeypatch, backend, dupe, checkpoint=checkpoint
    )
    req = Request("http://a.com/shutdown")

    task = asyncio.ensure_future(scheduler.enqueue_request(req, block=False))
    for _ in range(50):
        await asyncio.sleep(0.01)
        if backend.puts >= 2:
            break
    assert not task.done()
    task.cancel()
    # 检查点模式下入队对取消屏蔽，但等待 Redis 恢复的入队必须能被取消（否则关闭卡住）
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=2)
    assert dupe.discarded == [req.fingerprint()]
    assert scheduler._put_retrying == 0


@pytest.mark.asyncio
async def test_engine_stopping_while_waiting_backend_gives_up(monkeypatch):
    """关闭会等在途任务结束：Redis 一直不可用时，引擎停止后放弃入队（否则关闭卡住）"""
    monkeypatch.setattr(task_scheduler, "_PUT_RETRY_STOP_CHECK_INTERVAL", 0.01)
    backend = _FlakyBackend(down_puts=10**6, reachable_after=None)
    dupe = _SetFilter()
    scheduler, stats = await _scheduler(monkeypatch, backend, dupe)
    monkeypatch.setattr(task_scheduler, "_PUT_RETRY_INITIAL_DELAY", 30.0)
    req = Request("http://a.com/stop")

    task = asyncio.ensure_future(scheduler.enqueue_request(req, block=False))
    await asyncio.sleep(0.05)
    assert not task.done()
    scheduler.crawler.engine.running = False
    assert await asyncio.wait_for(task, timeout=2) is False
    assert stats.values["queue/put_failed"] == 1
    assert dupe.discarded == [req.fingerprint()]


@pytest.mark.asyncio
async def test_backend_unreachable_probe():
    qm = QueueManager(
        QueueConfig(queue_type="memory", max_queue_size=10, settings=SettingManager())
    )
    await qm.initialize()
    assert await qm._backend_unreachable() is False  # 内存队列从不重试

    from crawlo.queue.queue_types import QueueType

    class _Client:
        def __init__(self, ok):
            self.ok = ok

        async def ping(self):
            if not self.ok:
                raise ConnectionError("down")
            return True

    qm._queue_type = QueueType.REDIS_STREAM
    qm._queue = MagicMock(_redis=_Client(True))
    assert await qm._backend_unreachable() is False
    qm._queue = MagicMock(_redis=_Client(False))
    assert await qm._backend_unreachable() is True
    qm._queue = MagicMock(_redis=None)
    assert await qm._backend_unreachable() is True


# ----------------------------------------------------------------------
# SADD 超时后不重发
# ----------------------------------------------------------------------


class _Server:
    def __init__(self):
        self.members = set()
        self.sadd_calls = 0


class _Conn:
    """SADD 在服务端执行、第一次回复超时（Redis 卡住 ≥ socket_timeout）"""

    host, port, db = "127.0.0.1", 0, 0

    def __init__(self, server):
        self.server = server
        self.retry = Retry(NoBackoff(), 3, supported_errors=(RedisTimeoutError,))
        self._reply = None
        self.timeouts_left = 1
        self.disconnected = 0

    async def send_command(self, *args, **kwargs):
        assert args[0] == "SADD"
        self.server.sadd_calls += 1
        fp = args[2]
        self._reply = 0 if fp in self.server.members else 1
        self.server.members.add(fp)

    async def read_response(self, *args, **kwargs):
        if self.timeouts_left:
            self.timeouts_left -= 1
            raise RedisTimeoutError("Timeout reading from socket")
        return self._reply

    async def disconnect(self, *args, **kwargs):
        self.disconnected += 1

    async def connect(self):
        pass


class _Pool:
    connection_kwargs = {}

    def __init__(self, conn):
        self.conn = conn
        self.released = 0

    async def get_connection(self, *args, **kwargs):
        return self.conn

    async def release(self, conn):
        self.released += 1

    def get_encoder(self):
        return MagicMock()


@pytest.mark.asyncio
async def test_sadd_timeout_not_resent_and_request_passes():
    server = _Server()
    conn = _Conn(server)
    pool = _Pool(conn)
    flt = AioRedisFilter(
        redis_key="p:s:filter:fingerprint", client=None, stats=_Stats()
    )
    flt.redis = aioredis.Redis(connection_pool=pool)

    # 服务端已执行 SADD、回复超时：不重发（重发会返回 0，请求被当作重复而丢失），按不可用放行
    assert await flt._add("fp-1") is True
    assert server.sadd_calls == 1
    assert "fp-1" in server.members
    assert conn.disconnected >= 1  # 回复状态未知的连接不复用
    assert pool.released == 1

    # 正常路径：新指纹返回 True，已存在返回 False
    assert await flt._add("fp-2") is True
    assert await flt._add("fp-2") is False


@pytest.mark.asyncio
async def test_redis_filter_discard_fingerprint_srem():
    class _Client:
        def __init__(self):
            self.removed = []

        async def srem(self, key, fp):
            self.removed.append((key, fp))
            return 1

    flt = AioRedisFilter(redis_key="k", client=None, stats=None)
    flt.redis = _Client()
    assert await flt._discard_fingerprint("fp") is True
    assert flt.redis.removed == [("k", "fp")]

    flt2 = AioRedisFilter(redis_key="k", client=None, stats=None)
    with pytest.raises(ConnectionError):
        await flt2._discard_fingerprint("fp")  # 无客户端 / 连接池：撤销失败


@pytest.mark.asyncio
async def test_memory_filter_discard_fingerprint():
    from crawlo.filters.memory_filter import MemoryFilter

    crawler = MagicMock()
    crawler.settings = SettingManager()
    flt = MemoryFilter(crawler)
    req = Request("http://a.com/m")
    assert await flt.requested_async(req) is False
    assert await flt.requested_async(req) is True
    assert await flt._discard_fingerprint(flt._get_fingerprint(req)) is True
    assert await flt.requested_async(req) is False
