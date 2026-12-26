#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
TEST-11 开关矩阵：LEGACY_MEMORY_FILTER_EVICT 新旧两种取值的行为用例（QUE-09）

- False（1.8 默认）：MemoryFilter 达到 MEMORY_FILTER_MAX_CAPACITY 后只告警一次、不删除指纹，
  已见过的请求仍判重；
- True（1.7 行为）：达到容量上限时随机淘汰指纹，指纹数被压回上限以内（被淘汰的请求会重复抓取）。
"""

from collections import defaultdict

from crawlo import Request
from crawlo.filters.memory_filter import MemoryFilter


class _Stats:
    def __init__(self):
        self.values = defaultdict(int)

    def inc_value(self, key, count=1, start=0):
        self.values[key] += count


class _Settings(dict):
    def get_bool(self, key, default=False):
        return bool(self.get(key, default))


class _Crawler:
    def __init__(self, **settings):
        self.settings = _Settings(settings)
        self.stats = _Stats()


def _filter(legacy):
    return MemoryFilter(
        _Crawler(
            MEMORY_FILTER_MAX_CAPACITY=10,
            MEMORY_FILTER_CLEANUP_THRESHOLD=0.5,
            LEGACY_MEMORY_FILTER_EVICT=legacy,
        )
    )


async def test_new_false_keeps_all_fingerprints_and_warns_once(monkeypatch):
    f = _filter(False)
    warnings = []
    monkeypatch.setattr(f.logger, 'warning', lambda msg: warnings.append(msg))
    reqs = [Request(f'http://example.com/{i}') for i in range(30)]
    for r in reqs:
        assert await f.requested_async(r) is False

    # 超过容量也不删除：全部指纹保留，已见过的请求全部判重
    assert len(f.fingerprints) == 30
    for r in reqs:
        assert await f.requested_async(r) is True
    assert len(warnings) == 1


async def test_old_true_randomly_evicts_to_capacity():
    f = _filter(True)
    reqs = [Request(f'http://example.com/{i}') for i in range(30)]
    for r in reqs:
        await f.requested_async(r)

    # 随机淘汰：指纹数不超过上限，部分已见过的请求不再判重（会重复抓取）
    assert len(f.fingerprints) <= 10
    seen_again = [await f.requested_async(r) for r in reqs[:20]]
    assert False in seen_again
