"""TEST-04 队列后端一致性测试（1.8 QueueBackend 重构前的行为基线）。

三个后端统一通过用户可见的 ``QueueManager`` 构造（与调度器同一入口）：

- ``memory``：``QUEUE_TYPE='memory'`` → ``SpiderPriorityQueue``
- ``zset``  ：``QUEUE_TYPE='redis'``（非 distributed）→ ``RedisPriorityQueue``
- ``stream``：``QUEUE_TYPE='redis_stream'`` → ``RedisStreamQueue``（运行时默认 json 序列化）

Redis 后端使用 uuid 唯一的 PROJECT_NAME 作为 key 命名空间，用例结束后按前缀删除。
127.0.0.1:6379 不可达时 Redis 参数自动 skip，memory 参数照常执行。

断言的是用户应能依赖的行为；当前实现不满足的用例保留断言并标
strict xfail（raises=AssertionError），reason 中引用 docs/roadmap/v1.8.md §7 的 QUE-B* 编号。
修复后 xfail 变 XPASS 会直接失败，提醒移除标记。
"""

import asyncio
import socket
import time
import uuid

import pytest

from crawlo import Request
from crawlo.utils.request.request_serializer import RequestSerializer

REDIS_URL = "redis://127.0.0.1:6379/0"


def _redis_reachable() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", 6379), timeout=0.5):
            return True
    except OSError:
        return False


REDIS_UP = _redis_reachable()
_SKIP_NO_REDIS = pytest.mark.skipif(
    not REDIS_UP, reason="Redis (127.0.0.1:6379) 不可达，跳过 Redis 后端"
)

BACKENDS = ("memory", "zset", "stream")
_QUEUE_TYPE = {"memory": "memory", "zset": "redis", "stream": "redis_stream"}


def backends(xfail=None, skip=None):
    """生成三个后端的参数列表。

    Args:
        xfail: {backend: reason}，对应后端标 strict xfail（仅接受 AssertionError）
        skip: {backend: reason}，后端不具备该概念时跳过
    """
    xfail = xfail or {}
    skip = skip or {}
    params = []
    for name in BACKENDS:
        marks = []
        if name != "memory":
            marks.append(_SKIP_NO_REDIS)
        if name in skip:
            marks.append(pytest.mark.skip(reason=skip[name]))
        if name in xfail:
            marks.append(
                pytest.mark.xfail(
                    strict=True, raises=AssertionError, reason=xfail[name]
                )
            )
        params.append(pytest.param(name, marks=marks, id=name))
    return params


def make_settings(project: str) -> dict:
    return {
        "PROJECT_NAME": project,
        "SPIDER_NAME": "consistency",
        "STREAM_SERIALIZATION_FORMAT": "json",
    }


async def open_manager(backend: str, project: str):
    """按后端构造并初始化 QueueManager，并确认没有静默回退到其他后端。"""
    from crawlo.queue.config import QueueConfig
    from crawlo.queue.queue_manager import QueueManager
    from crawlo.queue.queue_types import QueueType

    config = QueueConfig(
        queue_type=_QUEUE_TYPE[backend],
        redis_url=REDIS_URL,
        settings=make_settings(project),
    )
    manager = QueueManager(config)
    await manager.initialize()
    assert manager._queue_type == QueueType(_QUEUE_TYPE[backend]), (
        f"{backend} 初始化后实际类型为 {manager._queue_type}"
    )
    return manager


async def _cleanup_redis(project: str) -> None:
    import redis.asyncio as aioredis

    from crawlo.utils.redis.pool import close_all_pools

    client = aioredis.from_url(REDIS_URL)
    try:
        keys = [k async for k in client.scan_iter(match=f"crawlo:{project}:*")]
        if keys:
            await client.delete(*keys)
    finally:
        await client.aclose()
    # ZSET 后端走 RuntimeContext 共享连接池，按用例关闭，避免跨事件循环复用连接
    await close_all_pools()


@pytest.fixture
def project():
    return f"qtest_{uuid.uuid4().hex[:12]}"


@pytest.fixture
async def open_qm(project):
    """工厂：open_qm(backend) → 已初始化的 QueueManager；用例结束统一关闭并清理 key。"""
    managers = []
    backends_used = set()

    async def _open(backend: str):
        backends_used.add(backend)
        manager = await open_manager(backend, project)
        managers.append(manager)
        return manager

    yield _open

    for manager in managers:
        await manager.close()
    if backends_used - {"memory"}:
        await _cleanup_redis(project)


@pytest.fixture
async def qm(request, open_qm):
    """间接参数化：request.param 为后端名。"""
    return await open_qm(request.param)


# ---------------------------------------------------------------------------
# 公共辅助
# ---------------------------------------------------------------------------


class _Spider:
    """仅用于回调名恢复（RequestSerializer 按方法名 getattr）。"""

    name = "consistency"

    def parse_detail(self, response):  # pragma: no cover - 不会被调用
        return None


async def put(manager, request):
    """与调度器 enqueue_request 相同的调用方式：priority 取 request.priority（内部取反值）。"""
    ok = await manager.put(request, priority=request.priority)
    assert ok is True
    return request


async def drain(manager, n, attempts=50):
    """非阻塞地取出 n 个请求（每个最多重试 attempts 次，容忍 Redis 往返抖动）。"""
    out = []
    for _ in range(n):
        got = None
        for _ in range(attempts):
            got = await manager.get()
            if got is not None:
                break
        assert got is not None, f"仅取出 {len(out)}/{n} 个请求"
        out.append(got)
    return out


async def settle(manager, request):
    """消费者处理完成：Stream 需 ACK（调度器 ack_request 的做法），其余后端出队即完成。"""
    message_id = request.meta.get("__stream_message_id")
    if message_id:
        assert await manager._queue.ack(message_id)


# ---------------------------------------------------------------------------
# 1. put/get 往返保真
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "qm",
    backends(
        xfail={
            "stream": "QUE-B30：Stream 精简序列化跳过 priority、出队不从消息字段回填 → Request.priority 归 0",
        }
    ),
    indirect=True,
)
async def test_round_trip_preserves_request_fields(qm):
    spider = _Spider()
    original = Request(
        "http://example.com/item?id=1",
        callback=spider.parse_detail,
        method="POST",
        headers={"Authorization": "Bearer t", "Referer": "http://example.com/"},
        body="a=1",
        meta={"depth": 2, "tag": "x", "nested": {"k": [1, 2]}},
        priority=7,
    )
    await put(qm, original)

    (got,) = await drain(qm, 1)
    got = RequestSerializer().restore_after_deserialization(got, spider)

    assert got.url == "http://example.com/item?id=1"
    assert got.method == "POST"
    for k, v in {"Authorization": "Bearer t", "Referer": "http://example.com/"}.items():
        assert got.headers.get(k) == v
    for k, v in {"depth": 2, "tag": "x", "nested": {"k": [1, 2]}}.items():
        assert got.meta.get(k) == v
    assert got.callback is not None and got.callback.__name__ == "parse_detail"
    assert got.priority == original.priority == -7


# ---------------------------------------------------------------------------
# 2. 优先级：Request.priority 数值越大越先出队
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("qm", backends(), indirect=True)
async def test_priority_high_before_normal(qm):
    """两档：高优（priority>0）先于普通（priority=0），与入队顺序无关。"""
    await put(qm, Request("http://example.com/n1"))
    await put(qm, Request("http://example.com/n2"))
    await put(qm, Request("http://example.com/hi", priority=10))

    got = await drain(qm, 3)
    assert got[0].url == "http://example.com/hi"


@pytest.mark.parametrize(
    "qm",
    backends(
        xfail={
            "stream": "QUE-B31：Stream 只有高/普通两档（priority<0 进 :high 流），档内按入队顺序，不按数值排序",
        }
    ),
    indirect=True,
)
async def test_priority_full_ordering(qm):
    """多档：按 priority 数值降序出队（低优先级入队在前也不能先出）。"""
    for p in (-10, 0, 5, 10, -5, 20):
        await put(qm, Request(f"http://example.com/p{p}", priority=p))

    got = await drain(qm, 6)
    assert [r.url.rsplit("/p", 1)[1] for r in got] == [
        "20",
        "10",
        "5",
        "0",
        "-5",
        "-10",
    ]


# ---------------------------------------------------------------------------
# 3. 同优先级 FIFO
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "qm",
    backends(
        xfail={
            "memory": "QUE-B4：PriorityCalculator 对同域名后续请求 priority-=2，数值越小越先出 → 后入先出",
            "zset": "QUE-B4：PriorityCalculator 对同域名后续请求 priority-=2，数值越小越先出 → 后入先出",
        }
    ),
    indirect=True,
)
async def test_fifo_equal_priority_same_domain(qm):
    """典型场景：同一站点、同优先级的请求按入队顺序出队。"""
    urls = [f"http://example.com/page/{i}" for i in range(8)]
    for url in urls:
        await put(qm, Request(url))

    got = await drain(qm, len(urls))
    assert [r.url for r in got] == urls


@pytest.mark.parametrize(
    "qm",
    backends(
        xfail={
            "memory": "QUE-B5：内存队列同优先级落到 Request.__lt__（恒 False），堆序不保证 FIFO",
            "zset": "QUE-B3：ZSET 同分按 member（hash(url)）字典序出队，不保证 FIFO",
        }
    ),
    indirect=True,
)
async def test_fifo_equal_priority_distinct_domains(qm):
    """隔离 PriorityCalculator 的域名调整（每个请求不同域名），只看后端自身的同分次序。"""
    urls = [f"http://site{i}.example.com/" for i in range(8)]
    for url in urls:
        await put(qm, Request(url))

    got = await drain(qm, len(urls))
    assert [r.url for r in got] == urls


# ---------------------------------------------------------------------------
# 4. size() / empty()
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "qm",
    backends(
        xfail={
            "stream": "QUE-B32：QueueManager.size() 对 Stream 恒返回 0（QUE-B1 修复未覆盖 Stream）→ 硬上限/背压对 Stream 失效",
        }
    ),
    indirect=True,
)
async def test_size_tracks_puts_and_gets(qm):
    assert await qm.size() == 0
    for i in range(5):
        await put(qm, Request(f"http://example.com/s{i}"))
    assert await qm.size() == 5

    got = await drain(qm, 2)
    for r in got:
        await settle(qm, r)
    assert await qm.size() == 3

    got = await drain(qm, 3)
    for r in got:
        await settle(qm, r)
    assert await qm.size() == 0


@pytest.mark.parametrize("qm", backends(), indirect=True)
async def test_empty_tracks_puts_and_gets(qm):
    """empty = 无待消费且无在途（Stream 未 ACK 的消息视为未完成，ACK 后才算空）。"""
    assert await qm.async_empty() is True
    for i in range(3):
        await put(qm, Request(f"http://example.com/e{i}"))
    assert await qm.async_empty() is False

    got = await drain(qm, 2)
    for r in got:
        await settle(qm, r)
    assert await qm.async_empty() is False

    (last,) = await drain(qm, 1)
    await settle(qm, last)
    assert await qm.async_empty() is True


# ---------------------------------------------------------------------------
# 5. 非阻塞 get / 阻塞 get
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("qm", backends(), indirect=True)
async def test_get_on_empty_returns_none_promptly(qm):
    start = time.monotonic()
    assert await qm.get() is None
    assert time.monotonic() - start < 0.5


_MEMORY_NO_BLOCK = (
    "QUE-B33：QueueManager.get_blocking 对内存队列退化为 10ms 的 get()，不阻塞等待"
)


@pytest.mark.parametrize(
    "qm", backends(xfail={"memory": _MEMORY_NO_BLOCK}), indirect=True
)
async def test_blocking_get_receives_item_put_later(qm):
    async def late_put():
        await asyncio.sleep(0.3)
        await put(qm, Request("http://example.com/late"))

    producer = asyncio.create_task(late_put())
    try:
        start = time.monotonic()
        got = await qm.get_blocking(timeout=2.0)
        elapsed = time.monotonic() - start
    finally:
        await producer

    assert got is not None and got.url == "http://example.com/late"
    assert elapsed < 2.0


@pytest.mark.parametrize(
    "qm", backends(xfail={"memory": _MEMORY_NO_BLOCK}), indirect=True
)
async def test_blocking_get_times_out_with_none(qm):
    start = time.monotonic()
    got = await qm.get_blocking(timeout=1.0)
    elapsed = time.monotonic() - start

    assert got is None
    assert 0.8 <= elapsed < 2.0, f"阻塞 {elapsed:.2f}s，期望约 1s"


# ---------------------------------------------------------------------------
# 6. ACK / NACK（仅 Stream 提供；ZSET 有 fail() 重试；内存队列无此概念）
# ---------------------------------------------------------------------------

_NO_ACK = "出队即视为完成（at-most-once），无 ACK/在途概念"


@pytest.mark.parametrize(
    "qm",
    backends(
        skip={
            "memory": _NO_ACK,
            "zset": _NO_ACK + "（RedisPriorityQueue.ack 为空操作）",
        }
    ),
    indirect=True,
)
async def test_ack_removes_in_flight_message(qm):
    await put(qm, Request("http://example.com/ack"))
    (got,) = await drain(qm, 1)

    # 已投递未 ACK：在途，不应再次投递，也不算空
    assert await qm.get() is None
    assert await qm.async_empty() is False
    assert (await qm._queue.pending_info())["pending"] == 1

    assert await qm._queue.ack(got.meta["__stream_message_id"]) is True
    assert (await qm._queue.pending_info())["pending"] == 0
    assert await qm.async_empty() is True
    assert await qm.get() is None


@pytest.mark.parametrize(
    "qm", backends(skip={"memory": "内存队列无 NACK/重试接口"}), indirect=True
)
async def test_nack_redelivers(qm):
    """NACK（Stream: nack(RETRY)；ZSET: fail()）后同一请求可再次取出。"""
    await put(qm, Request("http://example.com/retry", meta={"k": "v"}))
    (got,) = await drain(qm, 1)

    if qm._queue_type.value == "redis_stream":
        assert await qm._queue.nack(got.meta["__stream_message_id"], error="boom")
    else:
        await qm._queue.fail(got, reason="boom")

    (again,) = await drain(qm, 1)
    assert again.url == "http://example.com/retry"
    assert again.meta.get("k") == "v"
    if qm._queue_type.value == "redis_stream":
        assert again.meta["__stream_retry_count"] == 1
        await settle(qm, again)
    assert await qm.async_empty() is True


@pytest.mark.parametrize(
    "backend",
    backends(skip={"memory": _NO_ACK, "zset": _NO_ACK + "，消费者崩溃即丢任务"}),
)
async def test_unacked_message_redelivered_after_consumer_restart(backend, open_qm):
    """消费者取出后未 ACK 即退出，请求不丢失，可被其他消费者重新取到（at-least-once）。

    Stream 的回收机制：启动时 _recover_orphan_pending 仅在组内无活跃消费者
    （idle >= 30s）时执行；运行期由分布式引擎空闲时调用 claim_stale_pending
    （阈值 STREAM_CONSUMER_IDLE_TIMEOUT）回收。这里用阈值 0 直接走后者。
    """
    first = await open_qm(backend)
    await put(first, Request("http://example.com/orphan"))
    (got,) = await drain(first, 1)
    assert got.url == "http://example.com/orphan"
    await first.close()
    await asyncio.sleep(0.05)

    second = await open_qm(backend)
    assert await second._queue.claim_stale_pending(min_idle_sec=0) == 1
    (again,) = await drain(second, 1)
    assert again.url == "http://example.com/orphan"
    await settle(second, again)
    assert await second.async_empty() is True
