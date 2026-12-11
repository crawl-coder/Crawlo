#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""HTTP-04：Request.to_dict / from_dict 单一格式 v2，读兼容 v1；QUEUE_SERIALIZATION_COMPAT='v1'"""

import pytest

from crawlo import Request, Spider
from crawlo.http import request as request_mod
from crawlo.utils.request.request import request_from_dict, request_to_dict
from crawlo.utils.request.request_serializer import RequestSerializer


class _Spider(Spider):
    name = "http04_probe"

    def parse_item(self, response):
        pass

    def on_error(self, failure):
        pass


@pytest.fixture
def spider():
    return _Spider()


@pytest.fixture(autouse=True)
def _reset_compat():
    yield
    request_mod.set_serialization_compat(None)


def _sample(spider):
    return Request(
        "http://example.com/a",
        method="POST",
        params={"page": 2},
        body=b"\xff\x00binary",
        callback=spider.parse_item,
        errback=spider.on_error,
        priority=7,
        cookies={"sid": "1"},
        cb_kwargs={"k": 1},
        meta={"nested": {"a": [1, 2]}},
        dont_filter=True,
        timeout=12,
    )


def _restore(data, spider):
    return RequestSerializer().restore_after_deserialization(dict(data), spider)


def test_v2_round_trip(spider):
    original = _sample(spider)
    data = original.to_dict()

    assert data["_v"] == 2 and data["body_b64"] is True
    assert data["callback"] == "parse_item" and data["errback"] == "on_error"
    assert (
        "_callback_info" not in data["meta"] and "_callback_info" not in original.meta
    )

    restored = _restore(data, spider)
    assert restored.url == original.url
    assert restored.body == b"\xff\x00binary"
    assert restored.callback == spider.parse_item
    assert restored.errback == spider.on_error  # MW-B19
    assert restored.priority == original.priority
    assert restored.cookies == {"sid": "1"} and restored.cb_kwargs == {"k": 1}
    assert restored.meta == {"nested": {"a": [1, 2]}}
    assert restored.dont_filter is True and restored.timeout == 12


def test_v1_data_still_readable(spider):
    original = _sample(spider)
    request_mod.set_serialization_compat("v1")
    data = original.to_dict()
    assert "_v" not in data
    assert data["meta"]["_callback_info"]["method_name"] == "parse_item"
    assert isinstance(data["body"], str)  # v1 语义：文本 body

    restored = _restore(data, spider)
    assert restored.callback == spider.parse_item
    assert "_callback_info" not in restored.meta


def test_legacy_helpers_delegate(spider):
    original = _sample(spider)
    data = request_to_dict(original)
    assert data["_v"] == 2 and "_class" in data
    restored = request_from_dict(data, spider)
    assert restored.body == original.body and restored.errback == spider.on_error


def test_restore_without_spider_keeps_names_for_later(spider):
    restored = RequestSerializer().restore_after_deserialization(
        dict(_sample(spider).to_dict()), None
    )
    assert restored.callback is None
    later = RequestSerializer().restore_after_deserialization(restored, spider)
    assert later.callback == spider.parse_item
