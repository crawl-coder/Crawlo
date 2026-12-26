#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""HTTP-05：Request 级默认指纹缓存；url / method / body 改变后指纹随之变化"""

import copy
import pickle
from unittest.mock import patch

from crawlo import Request
from crawlo.filters.memory_filter import MemoryFilter
from crawlo.utils.request.fingerprint import generate_request_fingerprint


def test_cached_and_consistent_with_generator():
    req = Request("http://example.com/a?b=1&a=2")
    with patch(
        "crawlo.utils.request.fingerprint.generate_request_fingerprint",
        wraps=generate_request_fingerprint,
    ) as gen:
        first = req.fingerprint()
        assert req.fingerprint() == first
    assert gen.call_count == 1
    assert first == generate_request_fingerprint("GET", req.url, b"")


def test_changes_invalidate_cache():
    req = Request("http://example.com/a")
    before = req.fingerprint()

    req.method = "POST"
    assert req.fingerprint() != before

    req.body = b"payload"
    assert req.fingerprint() == generate_request_fingerprint(
        "POST", req.url, b"payload"
    )

    req._set_url("http://example.com/other")
    assert req.fingerprint() == generate_request_fingerprint(
        "POST", "http://example.com/other", b"payload"
    )


def test_copies_and_serialization_agree():
    req = Request("http://example.com/c", method="POST", body=b"x")
    fp = req.fingerprint()
    for other in (
        copy.copy(req),
        req.copy(),
        pickle.loads(pickle.dumps(req)),
        Request.from_dict(req.to_dict()),
    ):
        assert other.fingerprint() == fp
    assert "_fp_cache" not in req.to_dict()


def test_filter_uses_cached_fingerprint_by_default():
    flt = MemoryFilter.__new__(MemoryFilter)
    req = Request("http://example.com/x")

    assert flt._get_fingerprint(req) == req.fingerprint()
    assert req._fp_cache is not None


def test_filter_with_included_headers_still_computes_fresh():
    flt = MemoryFilter.__new__(MemoryFilter)
    flt._dupe_include_headers = ["X-Token"]
    a = Request("http://example.com/x", headers={"X-Token": "1"})
    b = Request("http://example.com/x", headers={"X-Token": "2"})

    assert flt._get_fingerprint(a) != flt._get_fingerprint(b)
