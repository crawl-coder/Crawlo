#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
UTIL-07：数据指纹稳定化（[09 B22]）+ FingerprintGenerator.request_fingerprint(include_headers=)
"""

from collections import namedtuple

import pytest

from crawlo.utils.request import fingerprint as fp_mod
from crawlo.utils.request.fingerprint import (
    FingerprintGenerator,
    generate_data_fingerprint,
    generate_request_fingerprint,
)

A = {'title': 't', 'meta': {'a': 1, 'b': 2}, 'tags': {'x', 'y', 'z'}}
B = {'tags': {'z', 'y', 'x'}, 'meta': {'b': 2, 'a': 1}, 'title': 't'}


@pytest.fixture(autouse=True)
def _restore_switch():
    old = fp_mod.is_legacy_item_fingerprint()
    yield
    fp_mod.set_legacy_item_fingerprint(old)


def test_default_is_legacy_in_1_8():
    assert fp_mod.is_legacy_item_fingerprint() is True


def test_legacy_nested_key_order_sensitive():
    # 旧行为（1.8 默认）保持不变：嵌套 dict 键顺序不同 → 指纹不同
    a = {'k': {'a': 1, 'b': 2}}
    b = {'k': {'b': 2, 'a': 1}}
    assert generate_data_fingerprint(a) != generate_data_fingerprint(b)


def test_stable_nested_key_and_set_order_insensitive():
    assert generate_data_fingerprint(A, legacy=False) == generate_data_fingerprint(
        B, legacy=False
    )
    deep_a = {'x': [{'p': 1, 'q': {'m': 1, 'n': 2}}]}
    deep_b = {'x': [{'q': {'n': 2, 'm': 1}, 'p': 1}]}
    assert generate_data_fingerprint(deep_a, legacy=False) == generate_data_fingerprint(
        deep_b, legacy=False
    )


def test_stable_list_order_still_significant():
    assert generate_data_fingerprint(
        {'x': [1, 2]}, legacy=False
    ) != generate_data_fingerprint({'x': [2, 1]}, legacy=False)


@pytest.mark.parametrize(
    'data',
    [
        {'title': 'a', 'price': 1.5, 'n': 3, 'ok': True, 'none': None},
        'plain string',
        namedtuple('P', 'a b')(1, 'x'),
    ],
)
def test_stable_equals_legacy_for_flat_data(data):
    # 只有含嵌套容器的数据项指纹会变化；扁平数据持久化指纹不失配
    assert generate_data_fingerprint(data, legacy=False) == generate_data_fingerprint(
        data, legacy=True
    )


def test_stable_handles_mixed_type_keys_and_nested_item_like():
    class ItemLike:
        def __init__(self, d):
            self._d = d

        def to_dict(self):
            return dict(self._d)

    a = {1: 'x', 'b': ItemLike({'p': 1, 'q': 2}), 'c': b'raw'}
    b = {'c': b'raw', 'b': ItemLike({'q': 2, 'p': 1}), 1: 'x'}
    assert generate_data_fingerprint(a, legacy=False) == generate_data_fingerprint(
        b, legacy=False
    )


def test_module_switch_controls_default_and_item_fingerprint():
    fp_mod.set_legacy_item_fingerprint(False)
    assert FingerprintGenerator.item_fingerprint(
        A
    ) == FingerprintGenerator.item_fingerprint(B)
    assert FingerprintGenerator.data_fingerprint(
        A
    ) == FingerprintGenerator.data_fingerprint(B)
    # 显式参数优先于进程级开关
    assert FingerprintGenerator.item_fingerprint(
        {'k': {'a': 1, 'b': 2}}, legacy=True
    ) != FingerprintGenerator.item_fingerprint({'k': {'b': 2, 'a': 1}}, legacy=True)


def test_request_fingerprint_include_headers_passthrough():
    headers = {'X-Token': 'a', 'User-Agent': 'ua1'}
    other = {'X-Token': 'b', 'User-Agent': 'ua2'}
    base = FingerprintGenerator.request_fingerprint(
        'GET', 'http://e.com/', b'', headers
    )
    # 默认不含 headers（行为不变）
    assert base == FingerprintGenerator.request_fingerprint(
        'GET', 'http://e.com/', b'', other
    )
    assert base == generate_request_fingerprint('GET', 'http://e.com/', b'', headers)
    with_h = FingerprintGenerator.request_fingerprint(
        'GET', 'http://e.com/', b'', headers, include_headers=['x-token']
    )
    assert with_h != base
    assert with_h == generate_request_fingerprint(
        'GET', 'http://e.com/', b'', headers, include_headers=['X-TOKEN']
    )
    assert with_h != FingerprintGenerator.request_fingerprint(
        'GET', 'http://e.com/', b'', other, include_headers=['x-token']
    )
