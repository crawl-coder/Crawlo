"""
QUE-11：DiskQueue 加固
======================

- 默认 msgpack 序列化（Request 可往返）；pickle 需显式指定并发出 UserWarning
- 默认目录 ``~/.crawlo/disk_queue``，权限 0700
- 出队即删除行；打开旧库时清理遗留的已处理行
- 非 pickle 模式不反序列化旧 pickle 行，只隔离；显式 pickle 模式可恢复读出
- ``get(timeout=None)`` 无限等待，``timeout=0`` 立即返回
"""

import asyncio
import os
import pickle
import sqlite3
import stat
import sys
import time
import warnings

import pytest

from crawlo.http.request import Request
from crawlo.queue.backends.disk import DiskQueue, DiskQueueConfig


def _make(tmp_path, **kw):
    return DiskQueue(DiskQueueConfig(path=str(tmp_path), name='q', **kw))


def _raw_rows(tmp_path):
    conn = sqlite3.connect(os.path.join(str(tmp_path), 'q', 'queue.db'))
    try:
        return conn.execute(
            "SELECT data, processed FROM queue_items ORDER BY id"
        ).fetchall()
    finally:
        conn.close()


def _insert_raw(tmp_path, data, processed=0, priority=0):
    conn = sqlite3.connect(os.path.join(str(tmp_path), 'q', 'queue.db'))
    try:
        conn.execute(
            "INSERT INTO queue_items (priority, data, created_at, processed) "
            "VALUES (?, ?, ?, ?)",
            (priority, data, time.time(), processed),
        )
        conn.commit()
    finally:
        conn.close()


def test_default_serialization_is_msgpack_and_no_warning(tmp_path):
    with warnings.catch_warnings():
        warnings.simplefilter('error')
        q = _make(tmp_path)
    assert DiskQueueConfig().serialization == 'msgpack'
    assert q.get_extended_stats()['config']['serialization'] == 'msgpack'


def test_explicit_pickle_warns(tmp_path):
    with pytest.warns(UserWarning, match='pickle'):
        _make(tmp_path, serialization='pickle')


def test_unknown_serialization_rejected(tmp_path):
    with pytest.raises(ValueError):
        _make(tmp_path, serialization='marshal')


@pytest.mark.asyncio
async def test_msgpack_roundtrip_and_priority(tmp_path):
    q = _make(tmp_path)
    await q.open()
    req = Request('http://example.com/a', meta={'k': 1})
    assert await q.put('low', priority=10)
    assert await q.put(req, priority=1)
    assert await q.put({'x': [1, 2]}, priority=5)

    first = await q.get(timeout=0)
    assert isinstance(first, Request)
    assert first.url == 'http://example.com/a'
    assert first.meta['k'] == 1
    assert await q.get(timeout=0) == {'x': [1, 2]}
    assert await q.get(timeout=0) == 'low'
    await q.close()


@pytest.mark.asyncio
async def test_unsupported_type_put_returns_false(tmp_path):
    q = _make(tmp_path)
    await q.open()
    assert await q.put(object()) is False
    assert await q.size() == 0
    await q.close()


@pytest.mark.asyncio
async def test_dequeue_deletes_row(tmp_path):
    q = _make(tmp_path)
    await q.open()
    await q.put('a')
    await q.put('b')
    assert await q.get(timeout=0) == 'a'
    assert await q.total_size() == 1
    assert len(_raw_rows(tmp_path)) == 1
    assert await q.get(timeout=0) == 'b'
    assert await q.total_size() == 0
    await q.close()


@pytest.mark.asyncio
async def test_open_purges_legacy_processed_rows(tmp_path):
    q = _make(tmp_path)
    await q.open()
    await q.close()
    _insert_raw(tmp_path, b'\xa3old', processed=1)  # 旧版本已处理行
    _insert_raw(tmp_path, b'\xa3new', processed=0)

    q = _make(tmp_path)
    await q.open()
    assert await q.total_size() == 1
    assert await q.get(timeout=0) == 'new'
    await q.close()


@pytest.mark.asyncio
async def test_legacy_pickle_rows_quarantined_then_readable_in_pickle_mode(tmp_path):
    q = _make(tmp_path)
    await q.open()
    await q.close()
    _insert_raw(tmp_path, pickle.dumps({'legacy': True}), priority=0)
    _insert_raw(tmp_path, b'\xa3new', priority=5)

    # 默认 msgpack：不反序列化 pickle 行，隔离后继续取下一行
    q = _make(tmp_path)
    await q.open()
    assert await q.get(timeout=0) == 'new'
    assert await q.get(timeout=0) is None
    assert await q.size() == 0
    assert [p for _, p in _raw_rows(tmp_path)] == [2]
    await q.close()

    # 显式 pickle 模式（可信环境）：恢复隔离行并读出
    with pytest.warns(UserWarning):
        q = _make(tmp_path, serialization='pickle')
    await q.open()
    assert await q.get(timeout=0) == {'legacy': True}
    await q.close()


@pytest.mark.asyncio
async def test_undecodable_row_does_not_block_queue(tmp_path):
    q = _make(tmp_path)
    await q.open()
    await q.close()
    _insert_raw(tmp_path, b'\xc1', priority=0)  # msgpack 保留字节，无法解码
    _insert_raw(tmp_path, b'\xa2ok', priority=1)

    q = _make(tmp_path)
    await q.open()
    assert await q.get(timeout=0) == 'ok'
    assert [p for _, p in _raw_rows(tmp_path)] == [3]
    await q.close()


@pytest.mark.asyncio
async def test_get_timeout_semantics(tmp_path):
    q = _make(tmp_path)
    await q.open()

    t0 = time.monotonic()
    assert await q.get(timeout=0) is None
    assert time.monotonic() - t0 < 0.1

    t0 = time.monotonic()
    assert await q.get(timeout=0.3) is None
    assert time.monotonic() - t0 >= 0.25

    # timeout=None：无限等待，直到有数据
    async def _later():
        await asyncio.sleep(0.3)
        await q.put('late')

    task = asyncio.create_task(_later())
    assert await asyncio.wait_for(q.get(timeout=None), timeout=5) == 'late'
    await task
    await q.close()


@pytest.mark.asyncio
async def test_get_none_returns_when_closed(tmp_path):
    q = _make(tmp_path)
    await q.open()
    waiter = asyncio.create_task(q.get(timeout=None))
    await asyncio.sleep(0.15)
    assert not waiter.done()
    await q.close()
    assert await asyncio.wait_for(waiter, timeout=5) is None


@pytest.mark.asyncio
async def test_single_long_connection(tmp_path):
    q = _make(tmp_path)
    await q.open()
    conn = q._conn
    assert conn is not None
    for i in range(5):
        await q.put(i)
    for _ in range(5):
        await q.get(timeout=0)
    await q.size()
    assert q._conn is conn
    await q.close()
    assert q._conn is None


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX 权限位')
@pytest.mark.asyncio
async def test_default_dir_is_private(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    cfg = DiskQueueConfig(name='q')
    assert cfg.path == os.path.join(str(home), '.crawlo', 'disk_queue')

    q = DiskQueue(cfg)
    await q.open()
    await q.put('x')
    await q.close()
    for path in (
        home / '.crawlo',
        home / '.crawlo' / 'disk_queue',
        home / '.crawlo' / 'disk_queue' / 'q',
    ):
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o700, path


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX 权限位')
@pytest.mark.asyncio
async def test_default_dir_tightens_existing_crawlo_dir(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    (home / '.crawlo').mkdir(parents=True)
    os.chmod(home / '.crawlo', 0o755)
    monkeypatch.setenv('HOME', str(home))
    q = DiskQueue(DiskQueueConfig(name='q'))
    await q.open()
    await q.close()
    assert stat.S_IMODE(os.stat(home / '.crawlo').st_mode) == 0o700


@pytest.mark.asyncio
async def test_put_batch_and_get_batch(tmp_path):
    q = _make(tmp_path)
    await q.open()
    assert await q.put_batch(['a', 'b', 'c']) == 3
    assert await q.get_batch(5, timeout=1.0) == ['a', 'b', 'c']
    await q.close()
