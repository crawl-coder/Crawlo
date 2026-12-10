#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
旧版 pickle 队列数据：运行时隔离 + crawlo migrate-queue 迁移

背景：1.7.3 及更早版本用 pickle 写 Redis 队列；新版本不再反序列化 pickle。
此前 Worker 把旧数据当作损坏数据直接删除，升级会静默丢失排队中的请求。
"""

import os
import pickle
from unittest.mock import AsyncMock, patch

import msgpack
import pytest

fakeredis = pytest.importorskip("fakeredis")
pytest.importorskip("lupa")  # Stream 隔离使用 Lua（XACK + XDEL）

from crawlo import Request  # noqa: E402
from crawlo.commands import migrate_queue  # noqa: E402
from crawlo.queue.backends.redis_priority import RedisPriorityQueue  # noqa: E402
from crawlo.queue.backends.redis_stream import RedisStreamQueue  # noqa: E402
from crawlo.queue.legacy_pickle import (  # noqa: E402
    LegacyPickleError,
    convert_legacy_payload,
    is_legacy_pickle,
)
from crawlo.utils.redis.keys import RedisKeyManager  # noqa: E402

PROJECT, SPIDER = "legacyproj", "legacyspider"


class _Exploit:
    """反序列化时尝试执行系统命令的恶意载荷"""

    def __reduce__(self):
        return (os.system, ("echo pwned",))


def _legacy(obj, protocol=pickle.DEFAULT_PROTOCOL) -> bytes:
    return pickle.dumps(obj, protocol=protocol)


def _request_dict(url: str) -> dict:
    return Request(url).to_dict()


@pytest.fixture
def redis():
    return fakeredis.aioredis.FakeRedis()


# ---------------------------------------------------------------------------
# 识别与受限还原
# ---------------------------------------------------------------------------


class TestLegacyDetection:
    @pytest.mark.parametrize("protocol", [2, 3, 4, 5])
    def test_detects_pickle_protocols(self, protocol):
        assert is_legacy_pickle(_legacy({"url": "http://a/"}, protocol))

    @pytest.mark.parametrize(
        "raw",
        [
            msgpack.packb({}),  # 0x80：空 map
            msgpack.packb({"url": "http://a/"}, use_bin_type=True),
            b'{"url": "http://a/"}',
            b"",
            None,
        ],
    )
    def test_new_formats_not_detected(self, raw):
        assert not is_legacy_pickle(raw)

    def test_convert_dict_to_msgpack(self):
        data = _request_dict("http://a/")
        out = convert_legacy_payload(_legacy(data))
        assert msgpack.unpackb(out, raw=False) == data

    def test_convert_pickled_request_object(self):
        out = convert_legacy_payload(_legacy(Request("http://a/obj")), "json")
        assert Request.from_dict(__import__("json").loads(out)).url == "http://a/obj"

    def test_rejects_code_execution_gadget(self):
        payload = _legacy(_Exploit())
        with patch("os.system") as system:
            with pytest.raises(LegacyPickleError):
                convert_legacy_payload(payload)
        system.assert_not_called()

    def test_rejects_crawlo_functions(self):
        from crawlo.utils.misc import load_object

        class _Gadget:
            def __reduce__(self):
                return (load_object, ("os.system",))

        with pytest.raises(LegacyPickleError):
            convert_legacy_payload(_legacy(_Gadget()))


# ---------------------------------------------------------------------------
# 运行时隔离：不解析、不删除
# ---------------------------------------------------------------------------


class TestPriorityQueueQuarantine:
    @pytest.fixture
    def queue(self, redis):
        q = RedisPriorityQueue(
            redis_url="redis://unused", project_name=PROJECT, spider_name=SPIDER
        )
        q._redis = redis
        q._ensure_connection = AsyncMock()
        return q

    @pytest.mark.asyncio
    async def test_legacy_entry_quarantined_and_next_request_served(self, queue, redis):
        km = queue.key_manager
        data_key = km.get_requests_data_key()
        await redis.zadd(queue.queue_name, {"old": 1, "new": 2})
        await redis.hset(data_key, "old", _legacy(_request_dict("http://a/old")))
        await redis.hset(
            data_key, "new", queue._serialize(_request_dict("http://a/new"))
        )

        request = await queue.get(timeout=0)

        assert request.url == "http://a/new"
        # 旧数据未被删除：数据保留在 hash，key 带原优先级移入隔离 ZSET
        assert await redis.hexists(data_key, "old")
        assert await redis.zscore(f"{queue.queue_name}:legacy", "old") == 1


class TestStreamQueueQuarantine:
    @pytest.fixture
    async def queue(self, redis):
        q = RedisStreamQueue(
            redis_url="redis://unused",
            project_name=PROJECT,
            spider_name=SPIDER,
            priority_enabled=False,
        )
        q._redis = redis
        q._connected = True
        await redis.xgroup_create(q.stream, q.group_name, id="0", mkstream=True)
        return q

    @pytest.mark.asyncio
    async def test_legacy_message_moved_to_quarantine(self, queue, redis):
        payload = _legacy(_request_dict("http://a/old"))
        await redis.xadd(queue.stream, {b"data": payload, b"retry_count": b"1"})

        assert await queue.get_with_receipt(timeout=0.01) is None

        assert await redis.xlen(queue.stream) == 0
        pending = await redis.xpending(queue.stream, queue.group_name)
        assert pending["pending"] == 0
        entries = await redis.xrange(queue.legacy_stream)
        assert len(entries) == 1
        fields = entries[0][1]
        assert fields[b"data"] == payload
        assert fields[b"retry_count"] == b"1"
        assert fields[b"source_stream"] == queue.stream.encode()


# ---------------------------------------------------------------------------
# 迁移命令
# ---------------------------------------------------------------------------


async def _seed_priority(redis):
    km = RedisKeyManager(PROJECT, SPIDER)
    queue_key, data_key = km.get_requests_queue_key(), km.get_requests_data_key()
    await redis.zadd(queue_key, {"queued": 5})
    await redis.zadd(f"{queue_key}:legacy", {"parked": 7, "evil": 9})
    await redis.hset(
        data_key,
        mapping={
            "queued": _legacy(_request_dict("http://a/queued")),
            "parked": _legacy(_request_dict("http://a/parked")),
            "evil": _legacy(_Exploit()),
        },
    )
    await redis.lpush(
        km.get_failed_queue_key(),
        _legacy({"url": "http://a/f", "request": _request_dict("http://a/f")}),
    )
    return km


async def _seed_stream(redis):
    main, _high, failed, legacy, group = migrate_queue._stream_keys(PROJECT, SPIDER)
    await redis.xgroup_create(main, group, id="0", mkstream=True)
    await redis.xadd(
        main, {b"data": _legacy(_request_dict("http://s/main")), b"retry_count": b"0"}
    )
    await redis.xadd(
        main, {b"data": msgpack.packb(_request_dict("http://s/new"), use_bin_type=True)}
    )
    await redis.xadd(
        failed, {b"data": _legacy(_request_dict("http://s/dead")), b"dead_reason": b"x"}
    )
    await redis.xadd(
        legacy,
        {
            b"data": _legacy(_request_dict("http://s/parked")),
            b"source_stream": main.encode(),
        },
    )
    return main, failed, legacy


class TestMigrateQueue:
    @pytest.mark.asyncio
    async def test_dry_run_writes_nothing(self, redis):
        km = await _seed_priority(redis)
        await _seed_stream(redis)
        before = {k: await redis.type(k) for k in await redis.keys("*")}
        snapshot = await redis.hgetall(km.get_requests_data_key())

        report = await migrate_queue.migrate(redis, PROJECT, SPIDER, dry_run=True)

        assert report.converted == 5 and report.restored == 2
        assert len(report.failed) == 1
        assert await redis.hgetall(km.get_requests_data_key()) == snapshot
        assert {k: await redis.type(k) for k in await redis.keys("*")} == before

    @pytest.mark.asyncio
    async def test_priority_queue_migrated(self, redis):
        km = await _seed_priority(redis)
        queue_key, data_key = km.get_requests_queue_key(), km.get_requests_data_key()

        report = await migrate_queue.migrate_priority_queue(redis, PROJECT, SPIDER)

        assert report.converted == 3  # queued + parked + failed 列表
        assert report.restored == 1  # parked 放回主队列
        assert len(report.failed) == 1 and "evil" in report.failed[0]
        assert await redis.zscore(queue_key, "parked") == 7  # 原优先级
        assert (
            await redis.zscore(f"{queue_key}:legacy", "evil") == 9
        )  # 恶意数据留在隔离区
        assert is_legacy_pickle(await redis.hget(data_key, "evil"))

        # 迁移后的数据可被新版本队列正常消费
        q = RedisPriorityQueue(
            redis_url="redis://unused", project_name=PROJECT, spider_name=SPIDER
        )
        q._redis = redis
        q._ensure_connection = AsyncMock()
        urls = {(await q.get(timeout=0)).url, (await q.get(timeout=0)).url}
        assert urls == {"http://a/queued", "http://a/parked"}
        failed = msgpack.unpackb(
            await redis.lindex(km.get_failed_queue_key(), 0), raw=False
        )
        assert failed["url"] == "http://a/f"

    @pytest.mark.asyncio
    async def test_stream_queue_migrated(self, redis):
        main, failed, legacy = await _seed_stream(redis)

        report = await migrate_queue.migrate_stream_queue(redis, PROJECT, SPIDER)

        assert report.converted == 2 and report.restored == 1 and not report.failed
        assert await redis.xlen(legacy) == 0
        for stream in (main, failed):
            for _, fields in await redis.xrange(stream):
                assert not is_legacy_pickle(fields[b"data"])
        main_urls = {
            msgpack.unpackb(f[b"data"], raw=False)["url"]
            for _, f in await redis.xrange(main)
        }
        assert main_urls == {"http://s/main", "http://s/new", "http://s/parked"}
        assert await redis.xlen(failed) == 1

    @pytest.mark.asyncio
    async def test_idempotent(self, redis):
        await _seed_priority(redis)
        await _seed_stream(redis)
        await migrate_queue.migrate(redis, PROJECT, SPIDER)

        again = await migrate_queue.migrate(redis, PROJECT, SPIDER)

        assert again.converted == 0 and again.restored == 0
        assert len(again.failed) == 1  # 只剩无法安全还原的那条


class TestCliArguments:
    """cli.py 传给子命令的参数不含命令名本身"""

    def test_migrate_queue_parses_project_and_spider(self):
        with patch.object(migrate_queue, "_run", new=AsyncMock(return_value=0)) as run:
            assert (
                migrate_queue.main(
                    [
                        "proj",
                        "spi",
                        "--dry-run",
                        "--format",
                        "json",
                        "--redis-url",
                        "redis://h:1/0",
                    ]
                )
                == 0
            )
        run.assert_awaited_once_with("proj", "spi", "json", True, "redis://h:1/0")

    def test_dead_letter_action_not_shifted(self):
        from crawlo.commands import dead_letter

        with patch.object(dead_letter, "_show_stats", new=AsyncMock()) as show:
            dead_letter.main(["stats", "proj", "spi", "--redis-url", "redis://h:1/0"])
        show.assert_awaited_once_with("proj", "spi", "redis://h:1/0")

    def test_cluster_action_not_shifted(self):
        from crawlo.commands import cluster

        with patch.object(cluster, "_show_state", new=AsyncMock()) as show:
            cluster.main(["state", "proj", "spi"])
        assert show.await_args.args[:2] == ("proj", "spi")
