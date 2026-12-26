#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""回归：curl-cffi 响应对象的状态码字段是 status_code，此前读 .status 导致该下载器每个请求都失败"""

import pytest

curl_requests = pytest.importorskip("curl_cffi.requests")

from crawlo import Request  # noqa: E402
from crawlo.downloader.cffi_downloader import CurlCffiDownloader  # noqa: E402


def test_structure_response_uses_status_code():
    raw = curl_requests.Response()
    raw.status_code = 404
    raw.url = "http://example.com/x"
    request = Request("http://example.com/x")

    response = CurlCffiDownloader._structure_response(request, raw, b"not found")

    assert response.status == 404
    assert response.body == b"not found"
    assert response.request is request
