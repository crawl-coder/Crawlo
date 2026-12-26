"""
PIPE-04：去重管道 `_add_if_absent` 单次往返；旧 check/record 钩子仍作默认实现
"""

from unittest.mock import MagicMock

import pytest

from crawlo.items import Field, Item
from crawlo.items.exceptions import ItemDiscard
from crawlo.pipelines.base_pipeline import DedupPipeline
from crawlo.pipelines.dedup.memory import MemoryDedupPipeline
from crawlo.pipelines.dedup.redis import RedisDedupPipeline
from crawlo.settings.setting_manager import SettingManager


class _Item(Item):
    a = Field()


def _crawler():
    crawler = MagicMock()
    crawler.settings = SettingManager()
    return crawler


class _CountingRedis:
    def __init__(self):
        self.calls = []
        self.data = set()

    async def sadd(self, key, value):
        self.calls.append("sadd")
        if value in self.data:
            return 0
        self.data.add(value)
        return 1

    async def sismember(self, key, value):
        self.calls.append("sismember")
        return value in self.data


@pytest.mark.asyncio
async def test_redis_dedup_uses_one_command_per_item():
    pipe = RedisDedupPipeline(_crawler())
    redis = _CountingRedis()
    pipe.redis_client = redis

    item = _Item(a=1)
    assert await pipe.process_item(item, None) is item
    with pytest.raises(ItemDiscard):
        await pipe.process_item(_Item(a=1), None)

    assert redis.calls == ["sadd", "sadd"]  # 每 item 一次 Redis 命令


@pytest.mark.asyncio
async def test_redis_error_lets_item_through():
    pipe = RedisDedupPipeline(_crawler())

    class Broken:
        async def sadd(self, *a):
            raise ConnectionError("down")

    pipe.redis_client = Broken()
    item = _Item(a=2)
    assert await pipe.process_item(item, None) is item
    pipe.crawler.stats.inc_value.assert_any_call('dedup/redis_error_count')


@pytest.mark.asyncio
async def test_subclass_overriding_legacy_hooks_keeps_its_behaviour():
    seen = []

    class Custom(RedisDedupPipeline):
        async def _check_fingerprint_exists(self, fingerprint):
            seen.append(("check", fingerprint))
            return False

        async def _record_fingerprint(self, fingerprint):
            seen.append(("record", fingerprint))

    pipe = Custom(_crawler())
    pipe.redis_client = _CountingRedis()
    await pipe.process_item(_Item(a=3), None)
    assert [k for k, _ in seen] == ["check", "record"]
    assert pipe.redis_client.calls == []


@pytest.mark.asyncio
async def test_memory_dedup_add_if_absent():
    pipe = MemoryDedupPipeline(_crawler())
    assert await pipe._add_if_absent("x") is True
    assert await pipe._add_if_absent("x") is False


@pytest.mark.asyncio
async def test_new_subclass_may_implement_only_add_if_absent():
    class OnlyAdd(DedupPipeline):
        def __init__(self, crawler):
            super().__init__(crawler)
            self.store = set()

        async def _add_if_absent(self, fingerprint):
            if fingerprint in self.store:
                return False
            self.store.add(fingerprint)
            return True

    pipe = OnlyAdd(_crawler())
    item = _Item(a=4)
    assert await pipe.process_item(item, None) is item
    with pytest.raises(ItemDiscard):
        await pipe.process_item(_Item(a=4), None)
