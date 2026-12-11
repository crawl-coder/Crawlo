"""
CORE-06：新运行时的输出处理——统一归一化与现有实现逐形态一致；当场处理不经 Processor 队列
"""

import asyncio
import logging

import pytest

from crawlo import Item, Request
from crawlo.core.engine_helpers import process_callback_output
from crawlo.core.runtime.outputs import iter_outputs


class _Spider:
    pass


def _key(o):
    if isinstance(o, Request):
        return ("req", o.url)
    if isinstance(o, Item):
        return ("item", dict(o))
    return ("other", repr(o))


def _shapes():
    req = Request("http://a.com/1")

    def sync_gen(_r):
        yield req
        yield {"k": 1}

    async def async_gen(_r):
        yield req
        yield {"k": 2}

    async def coro_list(_r):
        return [req, {"k": 3}, "ignored", None]

    async def coro_single(_r):
        return {"k": 4}

    async def coro_gen(_r):
        def inner():
            yield {"k": 5}

        return inner()

    return {
        "sync_gen": sync_gen,
        "async_gen": async_gen,
        "coro_list": coro_list,
        "coro_single": coro_single,
        "coro_gen": coro_gen,
        "list": lambda _r: [req, {"k": 6}, 42],
        "tuple": lambda _r: (req,),
        "single_request": lambda _r: req,
        "single_dict": lambda _r: {"k": 7},
        "none": lambda _r: None,
        "unexpected": lambda _r: 42,
    }


async def _legacy(callback):
    gen = await process_callback_output(
        _Spider(), callback, {}, object(), logging.getLogger("t")
    )
    if gen is None:
        return []
    return [_key(o) async for o in gen]


async def _new(callback):
    return [_key(o) async for o in iter_outputs(callback(object()))]


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", list(_shapes()))
async def test_same_outputs_as_legacy_normalization(shape):
    callback = _shapes()[shape]
    assert await _new(callback) == await _legacy(callback)


@pytest.mark.asyncio
async def test_generator_error_propagates():
    def boom(_r):
        yield Request("http://a.com/1")
        raise ValueError("x")

    out = []
    with pytest.raises(ValueError):
        async for o in iter_outputs(boom(object())):
            out.append(o)
    assert len(out) == 1
