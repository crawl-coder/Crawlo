#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
回归：get_mysql_helper(spider=...) 在闭包内给 settings 重新赋值，
缺少 nonlocal 时 settings 被视为局部变量，`if settings is None`
抛 UnboundLocalError（ruff F823）。
"""

from unittest.mock import AsyncMock, Mock, patch

import pytest

from crawlo.utils.db import mysql_helper


@pytest.mark.asyncio
async def test_get_mysql_helper_merges_spider_settings():
    spider = Mock()
    spider.custom_settings = {'MYSQL_DB': 'custom_db'}
    spider.crawler.settings = {'MYSQL_HOST': 'db.example', 'MYSQL_PORT': 3307}

    with patch.object(
        mysql_helper.MySQLHelper, 'get_instance', new_callable=AsyncMock
    ) as get_instance:
        with pytest.warns(DeprecationWarning):
            coro = mysql_helper.get_mysql_helper(spider=spider)
        await coro

    settings = get_instance.await_args.args[0]
    assert settings.get('MYSQL_HOST') == 'db.example'
    assert settings.get('MYSQL_PORT') == 3307
    assert settings.get('MYSQL_DB') == 'custom_db'
