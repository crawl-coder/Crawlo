#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
1.8.0b1 退出核对补齐：已发 DeprecationWarning、但此前没有测试断言警告的弃用项

（其余弃用项的测试见 docs/reference/DEPRECATION.md 各行"守护测试"列；
``tests/arch/test_deprecation_registry.py`` 校验每个发警告的源文件都已登记。）
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from crawlo.http.request import Request
from crawlo.settings.setting_manager import SettingManager


def _crawler(**overrides):
    settings = SettingManager()
    for key, value in overrides.items():
        settings.set(key, value)
    return SimpleNamespace(settings=settings, stats=None)


def test_handle_exception_warns():
    from crawlo.utils.errors import handle_exception

    with pytest.warns(DeprecationWarning, match="handle_exception"):
        decorator = handle_exception(context="x", raise_error=False)
    assert callable(decorator)


def test_request_fingerprint_warns_and_matches_generator():
    from crawlo.utils.request.request import request_fingerprint

    request = Request("https://example.com/a?b=1")
    with pytest.warns(DeprecationWarning, match="request_fingerprint"):
        fp = request_fingerprint(request)
    assert isinstance(fp, str) and fp


async def test_check_exists_warns_and_delegates():
    from crawlo.utils.db import mysql_helper

    helper = SimpleNamespace(exists=AsyncMock(return_value=True))
    with patch.object(
        mysql_helper.MySQLHelper, "get_instance", AsyncMock(return_value=helper)
    ):
        with pytest.warns(DeprecationWarning, match="check_exists"):
            assert await mysql_helper.check_exists("t", {"id": 1}) is True
    helper.exists.assert_awaited_once_with("t", {"id": 1})


def test_memory_filter_sync_methods_warn():
    from crawlo.filters.memory_filter import MemoryFilter

    flt = MemoryFilter(_crawler(FILTER_DEBUG=False))
    with pytest.warns(DeprecationWarning, match="add_fingerprint"):
        flt.add_fingerprint("abc")
    with pytest.warns(DeprecationWarning, match="requested"):
        flt.requested(Request("https://example.com/x"))


def test_memory_file_filter_add_fingerprint_warns(tmp_path):
    from crawlo.filters.memory_filter import MemoryFileFilter

    flt = MemoryFileFilter(_crawler(REQUEST_DIR=str(tmp_path), FILTER_DEBUG=False))
    with pytest.warns(DeprecationWarning, match="add_fingerprint"):
        flt.add_fingerprint("abc")
