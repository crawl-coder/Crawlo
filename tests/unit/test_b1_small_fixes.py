"""
1.8.0b1 小缺陷回归（docs/roadmap/v1.8.md 第 7 节）：
UTILA-B20 / UTILA-B13 / UTILA-B23 / UTILB-A16 / UTILA-B24 / QUE-B29 / QUE-B22。
（QUE-B33 见 tests/queue/test_backend_consistency.py 的 test_blocking_get_*[memory]；
QUE-B27 见 tests/integration/test_que_b27_redis_resource_leak.py）
"""

import asyncio
import builtins
import importlib
import json
import sys

import msgpack
import pytest


# ---------------------------------------------------------------- UTILA-B20
def _reload_serializer_without_msgpack(monkeypatch):
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "msgpack":
            raise ImportError("simulated")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    import crawlo.utils.request.request_serializer as mod

    return importlib.reload(mod)


def test_utila_b20_msgpack_available_reflects_import(monkeypatch):
    import crawlo.utils.request.request_serializer as mod

    assert mod.MSGPACK_AVAILABLE is True
    try:
        reloaded = _reload_serializer_without_msgpack(monkeypatch)
        assert reloaded.MSGPACK_AVAILABLE is False
    finally:
        monkeypatch.undo()
        importlib.reload(mod)
    assert mod.MSGPACK_AVAILABLE is True


# ---------------------------------------------------------------- UTILA-B13
def test_utila_b13_mongo_stats_keys_match_resource_scope(monkeypatch):
    from crawlo.core._resource_scope import capture_pool_snapshot
    from crawlo.utils.db.mongo_connection_pool import MongoConnectionPoolManager

    with_client = MongoConnectionPoolManager("a")
    with_client.client = object()
    without_client = MongoConnectionPoolManager("b")
    monkeypatch.setattr(
        MongoConnectionPoolManager,
        "_instances",
        {"a": with_client, "b": without_client},
    )

    stats = MongoConnectionPoolManager.get_pool_stats()
    assert stats["total_pools"] == 2
    assert stats["total_clients"] == 1

    snap = capture_pool_snapshot()
    assert snap.mongo_pools == 2
    assert snap.mongo_clients == 1


# ---------------------------------------------------------------- UTILA-B23
def test_utila_b23_rlock_without_task_does_not_skip_underlying_lock(monkeypatch):
    from crawlo.utils.concurrency import async_lock

    lock = async_lock.AsyncRLock()
    # 模拟无当前任务（current_task() 返回 None）的调用环境
    monkeypatch.setattr(async_lock.asyncio, "current_task", lambda: None)

    async def scenario():
        await lock.acquire()
        assert lock.locked()
        # 第二次 acquire 不应被当成"同一协程重入"直接返回（应阻塞在底层锁上）
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(lock.acquire(), 0.05)

    asyncio.run(scenario())


def test_utila_b23_rlock_reentry_still_works():
    from crawlo.utils.concurrency import AsyncRLock

    async def scenario():
        lock = AsyncRLock()
        async with lock:
            async with lock:
                assert lock.locked()
        assert not lock.locked()

    asyncio.run(scenario())


# ---------------------------------------------------------------- UTILB-A16
@pytest.mark.filterwarnings(
    "ignore::DeprecationWarning"
)  # crawlo.utils._compat 已弃用（UTIL-11）
def test_utilb_a16_interpreter_pool_import_path():
    import concurrent.futures

    from crawlo.utils._compat import py314_compat

    has_native = hasattr(concurrent.futures, "InterpreterPoolExecutor")
    assert py314_compat.HAS_SUBINTERPRETERS is has_native
    if has_native:
        assert (
            py314_compat.InterpreterPoolExecutor
            is concurrent.futures.InterpreterPoolExecutor
        )
    else:
        assert (
            py314_compat.InterpreterPoolExecutor
            is concurrent.futures.ProcessPoolExecutor
        )


# ---------------------------------------------------------------- UTILA-B24
def _contend(lock):
    """在当前事件循环上制造一次争用（争用时 asyncio.Lock 才绑定事件循环）"""

    async def holder(started):
        async with lock:
            started.set()
            await asyncio.sleep(0.01)

    async def main():
        started = asyncio.Event()
        task = asyncio.create_task(holder(started))
        await started.wait()
        async with lock:
            pass
        await task

    asyncio.run(main())


def test_utila_b24_plain_asyncio_lock_fails_across_runs():
    """对照：类级 asyncio.Lock 在第二个事件循环争用时报错（说明测试场景有效）"""
    lock = asyncio.Lock()
    _contend(lock)
    with pytest.raises(RuntimeError, match="different event loop"):
        _contend(lock)


@pytest.mark.parametrize(
    "path, attr",
    [
        ("crawlo.utils.db.mysql_connection_pool:MySQLConnectionPoolManager", "_lock"),
        ("crawlo.utils.db.mongo_connection_pool:MongoConnectionPoolManager", "_lock"),
        ("crawlo.utils.db.pool_manager:BasePoolManager", "_pool_lock"),
    ],
)
def test_utila_b24_class_locks_work_across_asyncio_runs(path, attr):
    module_name, cls_name = path.split(":")
    cls = getattr(importlib.import_module(module_name), cls_name)
    lock = getattr(cls, attr)
    _contend(lock)
    _contend(lock)  # 修复前：RuntimeError ... bound to a different event loop
    assert not lock.locked()


def test_utila_b24_per_loop_lock_is_exclusive_within_loop():
    from crawlo.utils.concurrency.async_lock import PerLoopLock

    lock = PerLoopLock()
    order = []

    async def worker(i):
        async with lock:
            order.append(("in", i))
            await asyncio.sleep(0.01)
            order.append(("out", i))

    async def main():
        await asyncio.gather(worker(1), worker(2))

    asyncio.run(main())
    assert order in (
        [("in", 1), ("out", 1), ("in", 2), ("out", 2)],
        [("in", 2), ("out", 2), ("in", 1), ("out", 1)],
    )
    assert not lock.locked()  # 无运行中事件循环时返回 False


# ---------------------------------------------------------------- QUE-B29
@pytest.mark.parametrize("configured", ["json", "msgpack"])
@pytest.mark.parametrize("written", ["json", "msgpack"])
def test_que_b29_stream_decode_falls_back_to_other_format(configured, written):
    from crawlo import Request
    from crawlo.queue.backends.redis_stream import RedisStreamQueue

    queue = RedisStreamQueue(
        "redis://127.0.0.1:6379/0",
        project_name="b29",
        spider_name="s",
        serialization_format=configured,
        stream_compact=False,
    )
    data = Request("http://example.com/b29", priority=3).to_dict()
    data.pop("callback", None)
    if written == "json":
        raw = json.dumps(data, default=str).encode("utf-8")
    else:
        raw = msgpack.packb(data, default=str, use_bin_type=True)

    request = queue._deserialize_request(raw)
    assert request is not None
    assert request.url == "http://example.com/b29"


def test_que_b29_garbage_still_returns_none():
    from crawlo.queue.backends.redis_stream import RedisStreamQueue

    queue = RedisStreamQueue("redis://127.0.0.1:6379/0", serialization_format="json")
    assert queue._deserialize_request(b"\xc1\xff not a payload") is None


# ---------------------------------------------------------------- QUE-B22
def _adaptive(**cfg):
    from crawlo.queue.backpressure.interfaces import BackpressureStrategyConfig
    from crawlo.queue.backpressure.strategies import AdaptiveStrategy

    return AdaptiveStrategy(config=BackpressureStrategyConfig(**cfg))


def test_que_b22_dynamic_threshold_has_upper_bound():
    strategy = _adaptive(threshold=0.8, base_delay=0.1)

    async def main():
        for _ in range(500):
            strategy.record_delay(0.0)  # 平均延迟始终低于 base_delay → 阈值持续上调
            strategy._last_update_time = 0  # 绕过 1 秒更新频率限制
            await strategy._update_dynamic_threshold()

    asyncio.run(main())
    assert strategy._dynamic_threshold <= 1.0


def test_que_b22_zero_base_delay_no_zero_division():
    strategy = _adaptive(threshold=0.8, base_delay=0.0)
    strategy.record_delay(0.5)

    assert asyncio.run(strategy._adjust_delay_based_on_history(0.0)) == 0.0


def test_que_b22_below_threshold_with_history_no_zero_division():
    """利用率低于阈值时 base_delay=0.0，历史延迟 > 0 时此前会 ZeroDivisionError"""
    strategy = _adaptive(threshold=0.8, base_delay=0.1)
    strategy.record_delay(0.3)

    class Q:
        async def size(self):
            return 0

        max_size = 100

    assert asyncio.run(strategy.calculate_delay(Q())) == 0.0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(pytest.main([__file__, "-q"]))
