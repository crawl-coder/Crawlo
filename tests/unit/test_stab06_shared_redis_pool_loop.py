"""STAB-06 / SCN-B-01：进程级共享 Redis 连接池按事件循环区分，爬取结束时释放。

只创建连接池对象，不连接 Redis（redis-py 首次执行命令时才建连接）。
"""

import asyncio

import pytest

URL = "redis://127.0.0.1:19459/0"  # 不会真正连接


@pytest.fixture(autouse=True)
def _isolated_context():
    from crawlo.core import application as app_mod

    app_mod.reset_global_context()
    yield
    app_mod.reset_global_context()


def _pools():
    from crawlo.utils.app_state import runtime_state

    return runtime_state().connection_pools


def test_same_loop_reuses_shared_pool():
    from crawlo.utils.redis.pool import get_redis_pool

    async def go():
        return get_redis_pool(URL), get_redis_pool(URL)

    a, b = asyncio.run(go())
    assert a is b


def test_second_asyncio_run_gets_new_pool_bound_to_new_loop():
    """同一进程中两次 asyncio.run：第二次不能拿到绑定已关闭循环的池"""
    from crawlo.utils.redis.pool import get_redis_pool

    async def go():
        pool = get_redis_pool(URL)
        return pool, asyncio.get_running_loop()

    first, loop1 = asyncio.run(go())
    second, loop2 = asyncio.run(go())
    assert first is not second
    assert first._owner_loop is loop1
    assert second._owner_loop is loop2
    # 已关闭循环的池不再留在登记表中
    assert first not in _pools().values()


def test_pools_of_closed_loop_dropped_outside_loop():
    from crawlo.utils.redis.pool import get_redis_pool

    async def go():
        return get_redis_pool(URL)

    stale = asyncio.run(go())
    fresh = get_redis_pool(URL)  # 循环外调用
    assert fresh is not stale
    assert stale not in _pools().values()


def test_last_crawl_finished_releases_loop_pools():
    """当前循环最后一个爬取结束时关闭并移除属于该循环的共享池；仍有爬取时不关闭"""
    from crawlo.utils.redis.pool import (
        _crawl_finished,
        _crawl_started,
        get_redis_pool,
    )

    async def go():
        _crawl_started()
        _crawl_started()
        pool = get_redis_pool(URL)
        closed = []
        orig_close = pool.close

        async def close():
            closed.append(True)
            await orig_close()

        pool.close = close
        await _crawl_finished()
        still_registered = pool in _pools().values()
        closed_after_first = bool(closed)
        await _crawl_finished()
        return still_registered, closed_after_first, bool(closed), pool

    still_registered, closed_after_first, closed_after_last, pool = asyncio.run(go())
    assert still_registered and not closed_after_first
    assert closed_after_last
    assert pool not in _pools().values()


def test_close_all_pools_skips_pools_of_closed_loop():
    """close_all_pools 不 await 属于已关闭循环的池（只移出登记表）"""
    from crawlo.utils.redis.pool import close_all_pools, get_redis_pool

    async def make():
        return get_redis_pool(URL)

    stale = asyncio.run(make())
    called = []

    async def close():
        called.append(True)

    stale.close = close
    _pools()["stale"] = stale  # 模拟仍留在登记表中的旧池

    async def go():
        await close_all_pools()

    asyncio.run(go())
    assert not called
    assert not _pools()
