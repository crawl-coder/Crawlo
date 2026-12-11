#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
QUE-09：MemoryFileFilter 缓冲 fsync（FILTER_FSYNC）；MemoryFilter 去锁、默认不随机淘汰
（LEGACY_MEMORY_FILTER_EVICT）。[03 W10][03 B19]
"""

import asyncio
import time
from collections import defaultdict

import pytest

from crawlo import Request
from crawlo.filters import memory_filter as mf_module
from crawlo.filters.memory_filter import MemoryFileFilter, MemoryFilter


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


@pytest.fixture
def fsync_calls(monkeypatch):
    calls = []
    real = mf_module.os.fsync

    def _spy(fd):
        calls.append(fd)
        real(fd)

    monkeypatch.setattr(mf_module.os, 'fsync', _spy)
    return calls


def _lines(path):
    return [x for x in path.read_text(encoding='utf-8').splitlines() if x]


# ---------------------------------------------------------------------------
# MemoryFilter
# ---------------------------------------------------------------------------


def test_memory_filter_has_no_lock():
    f = MemoryFilter(_Crawler())
    assert not hasattr(f, '_lock')


@pytest.mark.asyncio
async def test_memory_filter_default_no_eviction_warns_once(monkeypatch):
    f = MemoryFilter(_Crawler(MEMORY_FILTER_MAX_CAPACITY=10))
    warnings_logged = []
    monkeypatch.setattr(f.logger, 'warning', lambda msg: warnings_logged.append(msg))
    reqs = [Request(f'http://example.com/{i}') for i in range(30)]
    for r in reqs:
        assert await f.requested_async(r) is False
    # 不删除任何指纹：全部仍判重
    assert len(f.fingerprints) == 30
    for r in reqs:
        assert await f.requested_async(r) is True
    assert len(warnings_logged) == 1
    assert 'LEGACY_MEMORY_FILTER_EVICT' in warnings_logged[0]


@pytest.mark.asyncio
async def test_memory_filter_legacy_evict_restores_random_eviction():
    f = MemoryFilter(
        _Crawler(
            MEMORY_FILTER_MAX_CAPACITY=10,
            MEMORY_FILTER_CLEANUP_THRESHOLD=0.5,
            LEGACY_MEMORY_FILTER_EVICT=True,
        )
    )
    for i in range(30):
        await f.requested_async(Request(f'http://example.com/{i}'))
    assert len(f.fingerprints) <= 10


@pytest.mark.asyncio
async def test_memory_filter_concurrent_dedup_without_lock():
    f = MemoryFilter(_Crawler())
    reqs = [Request(f'http://example.com/{i % 50}') for i in range(500)]
    results = await asyncio.gather(*(f.requested_async(r) for r in reqs))
    assert results.count(False) == 50
    assert f.stats_summary['uniques'] == 50
    assert f.stats_summary['duplicates'] == 450


# ---------------------------------------------------------------------------
# MemoryFileFilter：FILTER_FSYNC
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fsync_always_syncs_every_fingerprint(tmp_path, fsync_calls):
    f = MemoryFileFilter(_Crawler(REQUEST_DIR=str(tmp_path), FILTER_FSYNC='always'))
    try:
        for i in range(5):
            await f.requested_async(Request(f'http://example.com/{i}'))
        assert len(fsync_calls) == 5
        # 每条都已落盘
        assert len(_lines(tmp_path / 'request_fingerprints.txt')) == 5
    finally:
        f.close()


@pytest.mark.asyncio
async def test_fsync_interval_is_default_and_batches(tmp_path, fsync_calls):
    f = MemoryFileFilter(_Crawler(REQUEST_DIR=str(tmp_path)))
    assert f._fsync_mode == 'interval'
    f.FSYNC_INTERVAL = 0.05
    try:
        for i in range(200):
            await f.requested_async(Request(f'http://example.com/{i}'))
        # 突发写入期间至多 fsync 一两次，而不是每条一次
        assert len(fsync_calls) <= 2
        # 定时回调保证最后一批也在间隔内落盘（无需再有新写入）
        await asyncio.sleep(0.2)
        assert not f._dirty
        assert len(_lines(tmp_path / 'request_fingerprints.txt')) == 200
    finally:
        f.close()


def test_fsync_interval_without_event_loop_syncs_on_elapsed_or_close(
    tmp_path, fsync_calls
):
    f = MemoryFileFilter(_Crawler(REQUEST_DIR=str(tmp_path), FILTER_FSYNC='interval'))
    f._last_sync = time.monotonic()
    f.requested(Request('http://example.com/a'))
    assert fsync_calls == []
    f._last_sync -= 10  # 间隔已过：下一次写入时落盘
    f.requested(Request('http://example.com/b'))
    assert len(fsync_calls) == 1
    f.requested(Request('http://example.com/c'))
    f.close()
    assert len(fsync_calls) == 2
    assert len(_lines(tmp_path / 'request_fingerprints.txt')) == 3


@pytest.mark.asyncio
async def test_fsync_close_mode_only_on_close(tmp_path, fsync_calls):
    f = MemoryFileFilter(_Crawler(REQUEST_DIR=str(tmp_path), FILTER_FSYNC='close'))
    for i in range(50):
        await f.requested_async(Request(f'http://example.com/{i}'))
    assert fsync_calls == []
    await f.closed()
    assert len(fsync_calls) == 1
    assert len(_lines(tmp_path / 'request_fingerprints.txt')) == 50


def test_invalid_fsync_value_falls_back_to_interval(tmp_path):
    f = MemoryFileFilter(_Crawler(REQUEST_DIR=str(tmp_path), FILTER_FSYNC='bogus'))
    try:
        assert f._fsync_mode == 'interval'
    finally:
        f.close()


@pytest.mark.asyncio
async def test_restart_recovers_fingerprints(tmp_path):
    f = MemoryFileFilter(_Crawler(REQUEST_DIR=str(tmp_path)))
    req = Request('http://example.com/a')
    assert await f.requested_async(req) is False
    await f.close_async()

    f2 = MemoryFileFilter(_Crawler(REQUEST_DIR=str(tmp_path)))
    try:
        assert await f2.requested_async(Request('http://example.com/a')) is True
        assert await f2.requested_async(Request('http://example.com/b')) is False
    finally:
        f2.close()
    assert len(_lines(tmp_path / 'request_fingerprints.txt')) == 2


@pytest.mark.asyncio
async def test_100k_dedup_interval_does_not_fsync_per_fingerprint(
    tmp_path, fsync_calls
):
    """基准（宽松）：10 万指纹去重在 interval 模式下 fsync 次数与耗时都与条数无关"""
    f = MemoryFileFilter(_Crawler(REQUEST_DIR=str(tmp_path)))
    try:
        start = time.perf_counter()
        for i in range(100_000):
            await f._add(f'{i:040x}')
        elapsed = time.perf_counter() - start
        assert len(fsync_calls) <= int(elapsed / f.FSYNC_INTERVAL) + 2
        assert elapsed < 10
    finally:
        f.close()
    assert len(_lines(tmp_path / 'request_fingerprints.txt')) == 100_000
