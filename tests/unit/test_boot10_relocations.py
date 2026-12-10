#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
BOOT-10：common_call / SingletonMeta 迁到 utils；project 旧入口兼容；
spider_closed 为同步方法时也能被调用（[01 B8]）。
"""

import asyncio
import functools
import subprocess
import sys
from unittest.mock import AsyncMock, Mock

import pytest

from crawlo.utils.aio import common_call


class TestCommonCall:
    def test_sync_and_async(self):
        async def double(x):
            return x * 2

        assert asyncio.run(common_call(lambda x: x + 1, 1)) == 2
        assert asyncio.run(common_call(double, 2)) == 4

    def test_partial_of_coroutine_function_is_awaited(self):
        """旧实现用 iscoroutinefunction 判断，partial 包装的协程函数会返回未 await 的协程"""

        async def add(a, b):
            return a + b

        assert asyncio.run(common_call(functools.partial(add, 1), 2)) == 3

    def test_async_callable_object_is_awaited(self):
        class Hook:
            async def __call__(self, x):
                return x

        assert asyncio.run(common_call(Hook(), "ok")) == "ok"


class TestCompatPaths:
    def test_project_common_call_is_same_object(self):
        from crawlo.project import common_call as old

        assert old is common_call

    def test_core_singleton_reexports(self):
        from crawlo.core.singleton import SingletonMeta as old
        from crawlo.utils.singleton import SingletonMeta

        assert old is SingletonMeta

    def test_load_class_and_merge_settings_deprecated(self):
        from crawlo.project import load_class, merge_settings

        with pytest.warns(DeprecationWarning, match="load_object"):
            assert load_class("builtins.str") is str
        with pytest.warns(DeprecationWarning, match="custom_settings"):
            merge_settings(Mock(custom_settings={}), Mock())


class TestLogManagerSingleton:
    def test_same_instance_and_state_kept(self):
        from crawlo.logging.manager import LogManager

        a = LogManager()
        before = a.is_configured
        b = LogManager()
        assert a is b
        assert b.is_configured == before  # 再次调用不会重置状态

    def test_logging_does_not_import_upper_layers(self):
        code = (
            "import sys, crawlo.logging.manager; "
            "print(sorted(m for m in sys.modules if m.startswith(('crawlo.core', 'crawlo.utils'))))"
        )
        out = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, check=True
        ).stdout.strip()
        assert "crawlo.core.singleton" not in out


class TestSpiderClosedHook:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("is_async", [True, False])
    async def test_sync_or_async_spider_closed_is_called(self, is_async):
        from tests.unit.test_engine_phase4 import _make_minimal_engine

        engine = _make_minimal_engine()
        calls = []
        spider = Mock()
        if is_async:
            spider.spider_closed = AsyncMock(side_effect=lambda: calls.append("a"))
        else:
            spider.spider_closed = Mock(side_effect=lambda: calls.append("s"))
        engine.spider = spider
        engine.crawler = Mock()
        engine.crawler.subscriber.notify = AsyncMock()
        engine.logger = Mock()

        await engine.close_spider(reason="finished")

        assert calls == (["a"] if is_async else ["s"])
        warnings = [c.args[0] for c in engine.logger.warning.call_args_list]
        assert not any("spider_closed hook failed" in w for w in warnings)
