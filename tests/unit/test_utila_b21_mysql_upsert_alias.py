#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
UTILA-B21：MYSQL_UPSERT_ALIAS 控制 ON DUPLICATE KEY UPDATE 的写法

- True（默认，保持 1.7 行为）：``VALUES (...) AS `excluded` ... col=`excluded`.col``（MySQL 8.0.19+）；
- False：``col=VALUES(col)``（MySQL 5.7 / MariaDB）。

此前 ``MySQLHelper.insert / insert_many`` 与 ``MySQLPipeline`` 不传 ``prefer_alias``，
5.7 / MariaDB 上配置 ``MYSQL_UPDATE_COLUMNS`` 即语法错误且无法关闭。
另含 PIPE-B13 在 MySQL 侧的核对：``make_batch`` 本就取整批列并集、缺失列写 NULL。
"""

import types
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock

import pytest

from crawlo.pipelines.sql.mysql import MySQLPipeline
from crawlo.settings.setting_manager import SettingManager
from crawlo.utils.db.mysql_helper import MySQLHelper
from crawlo.utils.db.sql_builder import SQLBuilder

ALIAS_CLAUSE = "AS `excluded` ON DUPLICATE KEY UPDATE `title`=`excluded`.`title`"
VALUES_CLAUSE = "ON DUPLICATE KEY UPDATE `title`=VALUES(`title`)"


def _helper(settings):
    helper = MySQLHelper(settings)
    helper._execute_write = AsyncMock(return_value=1)
    return helper


def _sql(helper):
    return helper._execute_write.await_args.args[0]


@pytest.mark.parametrize(
    "settings, expected",
    [
        (None, ALIAS_CLAUSE),
        (SettingManager({}), ALIAS_CLAUSE),
        (SettingManager({"MYSQL_UPSERT_ALIAS": True}), ALIAS_CLAUSE),
        (SettingManager({"MYSQL_UPSERT_ALIAS": False}), VALUES_CLAUSE),
        (SettingManager({"MYSQL_UPSERT_ALIAS": "false"}), VALUES_CLAUSE),
        ({"MYSQL_UPSERT_ALIAS": False}, VALUES_CLAUSE),
    ],
)
async def test_helper_reads_setting(settings, expected):
    helper = _helper(settings)
    await helper.insert("t", {"id": 1, "title": "a"}, update_columns=("title",))
    assert _sql(helper).endswith(expected)
    await helper.insert_many(
        "t", [{"id": 1, "title": "a"}, {"id": 2}], update_columns=("title",)
    )
    assert _sql(helper).endswith(expected)


async def test_helper_explicit_argument_overrides_setting():
    helper = _helper(SettingManager({"MYSQL_UPSERT_ALIAS": True}))
    await helper.insert(
        "t", {"id": 1, "title": "a"}, update_columns=("title",), prefer_alias=False
    )
    sql = _sql(helper)
    assert " AS `excluded`" not in sql
    assert sql.endswith(VALUES_CLAUSE)


def _pipeline(**settings):
    crawler = Mock()
    crawler.settings = SettingManager(
        {"MYSQL_TABLE": "t", "MYSQL_UPDATE_COLUMNS": ("title",), **settings}
    )
    crawler.spider = types.SimpleNamespace(name="probe", custom_settings={})
    pipeline = MySQLPipeline(crawler)
    pipeline._helper = _helper(crawler.settings)
    return pipeline


@pytest.mark.parametrize(
    "alias, expected", [(True, ALIAS_CLAUSE), (False, VALUES_CLAUSE)]
)
async def test_pipeline_passes_setting_to_helper(alias, expected):
    pipeline = _pipeline(MYSQL_UPSERT_ALIAS=alias)
    assert pipeline.upsert_alias is alias
    helper = pipeline._helper

    await pipeline._do_insert({"id": 1, "title": "a"})
    assert _sql(helper).endswith(expected)

    await pipeline._do_batch_insert_no_tx([{"id": 1, "title": "a"}, {"id": 2}])
    assert _sql(helper).endswith(expected)

    cursor = Mock(execute=AsyncMock(), rowcount=2)

    @asynccontextmanager
    async def transaction():
        yield cursor

    helper.transaction = transaction
    await pipeline._do_batch_insert([{"id": 1, "title": "a"}, {"id": 2}])
    assert cursor.execute.await_args.args[0].endswith(expected)


def test_pipeline_default_keeps_alias():
    assert _pipeline().upsert_alias is True


def test_make_batch_union_columns_and_null():
    """PIPE-B13 核对：MySQL 批量 SQL 本就取整批列并集，缺失列写 NULL（不受开关影响）"""
    sql, params = SQLBuilder.make_batch(
        "t", [{"id": 1, "title": "a"}, {"id": 2, "price": 9.5}]
    )
    assert "(`id`, `price`, `title`)" in sql
    assert params == [1, None, "a", 2, 9.5, None]
