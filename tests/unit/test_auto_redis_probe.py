"""
auto 模式的 Redis 探测（CrawloConfig.auto）：Redis 不可用时立即失败（关闭 redis-py 连接重试，
此前默认重试 3 次并退避，每次启动爬虫阻塞事件循环约 4 秒），结果按 (host, port, db) 缓存 30 秒。
"""

import socket
import time

from crawlo.core.config import factories


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_unreachable_redis_fails_fast_and_is_cached(monkeypatch):
    monkeypatch.setattr(factories, "_REDIS_PROBE_CACHE", {})
    port = _free_port()
    started = time.monotonic()
    assert factories._probe_redis("127.0.0.1", port, None, 0) is False
    assert time.monotonic() - started < 1.0

    calls = []
    real = factories._probe_redis

    import redis

    original = redis.Redis.ping

    def counting_ping(self, *a, **k):
        calls.append(1)
        return original(self, *a, **k)

    monkeypatch.setattr(redis.Redis, "ping", counting_ping)
    assert real("127.0.0.1", port, None, 0) is False
    assert calls == []  # 30 秒内复用缓存，不再探测


def test_cache_expires(monkeypatch):
    monkeypatch.setattr(factories, "_REDIS_PROBE_CACHE", {})
    monkeypatch.setattr(factories, "_REDIS_PROBE_TTL", 0.0)
    port = _free_port()
    factories._probe_redis("127.0.0.1", port, None, 0)
    first = factories._REDIS_PROBE_CACHE[("127.0.0.1", port, 0)][0]
    time.sleep(0.01)
    factories._probe_redis("127.0.0.1", port, None, 0)
    assert factories._REDIS_PROBE_CACHE[("127.0.0.1", port, 0)][0] > first
