"""
STAT-02 RedisStatsBackend：inc_value 本地累计（不再每次同步往返 Redis），flush() 以一个 pipeline
批量写入；close() 时 / 超过 STATS_REDIS_FLUSH_INTERVAL 时自动写入；读取包含未写入的增量。
"""

import time
import uuid

import pytest

from crawlo.stats.backends import MemoryStatsBackend, RedisStatsBackend

redis = pytest.importorskip("redis")


def _client():
    client = redis.Redis(host="127.0.0.1", port=6379, socket_connect_timeout=0.5)
    try:
        client.ping()
    except Exception:
        pytest.skip("Redis (127.0.0.1:6379) 不可达")
    return client


@pytest.fixture
def backend_and_client():
    client = _client()
    key = f"stat02:{uuid.uuid4().hex[:8]}"
    backend = RedisStatsBackend(client, key=key)
    yield backend, client, key
    client.delete(key)


class _CountingClient:
    """记录发往 Redis 的命令数"""

    def __init__(self, client):
        self._client = client
        self.calls = 0

    def __getattr__(self, name):
        attr = getattr(self._client, name)
        if callable(attr):

            def wrapper(*a, **k):
                self.calls += 1
                return attr(*a, **k)

            return wrapper
        return attr


def test_inc_value_does_not_touch_redis_until_flush(backend_and_client):
    _, client, key = backend_and_client
    counting = _CountingClient(client)
    backend = RedisStatsBackend(counting, key=key)
    for _ in range(1000):
        backend.inc_value("requests")
    assert counting.calls == 0  # 此前 1000 次 HINCRBY
    assert backend.get_value("requests") == 1000  # 读取包含本地增量
    backend.close()
    assert int(client.hget(key, "requests")) == 1000
    backend.flush()  # 无增量时不再写入
    assert int(client.hget(key, "requests")) == 1000


def test_merge_with_existing_and_set_value(backend_and_client):
    backend, client, key = backend_and_client
    client.hset(key, "a", 5)
    backend.inc_value("a", 3)
    backend.inc_value("b", 2)
    assert backend.get_stats()["a"] == 8 and backend.get_stats()["b"] == 2
    backend.set_value("b", 100)  # 覆盖写，之前的本地增量作废
    backend.flush()
    assert int(client.hget(key, "a")) == 8
    assert int(client.hget(key, "b")) == 100


def test_flush_interval_writes_periodically(backend_and_client):
    _, client, key = backend_and_client
    backend = RedisStatsBackend(client, key=key, flush_interval=0.05)
    backend.inc_value("x")
    time.sleep(0.06)
    backend.inc_value("x")
    assert int(client.hget(key, "x")) == 2


def test_failed_flush_keeps_pending(backend_and_client):
    backend, client, key = backend_and_client

    class Broken:
        def pipeline(self, **kw):
            raise ConnectionError("down")

        def hget(self, *a):
            return None

    backend._redis = Broken()
    backend.inc_value("y", 4)
    backend.flush()
    backend._redis = client
    backend.flush()
    assert int(client.hget(key, "y")) == 4


def test_inc_value_cost_close_to_memory():
    backend = RedisStatsBackend(object(), key="unused")
    memory = MemoryStatsBackend()
    n = 20000
    t0 = time.perf_counter()
    for _ in range(n):
        memory.inc_value("k")
    t_memory = time.perf_counter() - t0
    t0 = time.perf_counter()
    for _ in range(n):
        backend.inc_value("k")
    t_redis = time.perf_counter() - t0
    assert t_redis < t_memory * 5 + 0.05  # 只有本地计数，无网络往返
