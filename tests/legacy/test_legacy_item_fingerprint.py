#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
TEST-11 开关矩阵：LEGACY_ITEM_FINGERPRINT 新旧两种取值的行为用例（UTIL-07）

经 MemoryDedupPipeline 处理两个内容相同、嵌套 dict 键顺序不同的数据项：

- True（1.8 默认，旧算法）：嵌套键顺序影响指纹，两者都放行（去重漏判）；
- False（2.0 默认）：嵌套结构稳定排序，第二个被判重丢弃。
"""

from unittest.mock import MagicMock

import pytest

from crawlo.items.exceptions import ItemDiscard
from crawlo.pipelines.dedup.memory import MemoryDedupPipeline
from crawlo.settings.setting_manager import SettingManager

ITEM_A = {'title': 't', 'meta': {'y': 1, 'x': 2}}
ITEM_B = {'title': 't', 'meta': {'x': 2, 'y': 1}}


def _pipeline(legacy):
    crawler = MagicMock()
    crawler.settings = SettingManager({'LEGACY_ITEM_FINGERPRINT': legacy})
    return MemoryDedupPipeline(crawler)


async def test_old_true_nested_key_order_changes_fingerprint():
    pipe = _pipeline(True)
    assert await pipe.process_item(dict(ITEM_A), None) == ITEM_A
    # 旧算法：键顺序不同 → 指纹不同 → 未判重
    assert await pipe.process_item(dict(ITEM_B), None) == ITEM_B
    assert pipe.dropped_count == 0
    assert len(pipe.seen_items) == 2


async def test_new_false_nested_key_order_is_stable():
    pipe = _pipeline(False)
    assert await pipe.process_item(dict(ITEM_A), None) == ITEM_A
    with pytest.raises(ItemDiscard):
        await pipe.process_item(dict(ITEM_B), None)
    assert pipe.dropped_count == 1
    assert len(pipe.seen_items) == 1
