#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""UTIL-07：DedupPipeline 按 LEGACY_ITEM_FINGERPRINT 选择数据指纹算法（两个取值）"""

from unittest.mock import patch

import pytest

from crawlo.pipelines.base_pipeline import DedupPipeline
from crawlo.utils.request.fingerprint import FingerprintGenerator


@pytest.mark.parametrize("legacy", [True, False])
def test_dedup_pipeline_passes_switch(legacy):
    class _Probe(DedupPipeline):
        async def _check_fingerprint_exists(self, fingerprint):
            return False

        async def _record_fingerprint(self, fingerprint):
            pass

    pipeline = _Probe.__new__(_Probe)
    pipeline._legacy_item_fp = legacy
    pipeline.debug_mode = False
    item = {"a": {"y": 1, "x": 2}}
    with patch.object(
        FingerprintGenerator,
        "item_fingerprint",
        wraps=FingerprintGenerator.item_fingerprint,
    ) as fp:
        try:
            pipeline._generate_item_fingerprint(item)
        except Exception:
            pass  # 仅关心传入的开关；后续步骤依赖完整初始化
    assert fp.call_args.kwargs.get("legacy") is legacy


def test_stable_mode_ignores_nested_key_order():
    a = {"a": {"y": 1, "x": 2}, "b": [1, 2]}
    b = {"b": [1, 2], "a": {"x": 2, "y": 1}}
    assert FingerprintGenerator.item_fingerprint(a, legacy=False) == (
        FingerprintGenerator.item_fingerprint(b, legacy=False)
    )
