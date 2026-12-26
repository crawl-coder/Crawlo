#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""HTTP-01：选择器直接执行、timeout 弃用、编码惰性计算且非文本类型不按内容猜测"""

import threading
import warnings
from unittest.mock import patch

from crawlo.http.response import Response
from crawlo.utils.encoding import EncodingDetector

HTML = b'<html><body><div class="a">x</div><div class="a">y</div></body></html>'


def test_xpath_runs_in_calling_thread_without_warning():
    response = Response("http://example.com", body=HTML)
    seen = []
    original = type(response._selector).xpath

    def spy(self, query, *a, **k):
        seen.append(threading.current_thread())
        return original(self, query, *a, **k)

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        with patch.object(type(response._selector), "xpath", spy):
            assert len(response.xpath('//div[@class="a"]')) == 2
            assert len(response.css("div.a")) == 2
    assert seen and all(t is threading.current_thread() for t in seen)


def test_encoding_is_lazy():
    with patch.object(
        EncodingDetector, "detect", wraps=EncodingDetector.detect
    ) as detect:
        response = Response(
            "http://example.com", body=HTML, headers={"Content-Type": "text/html"}
        )
        assert detect.call_count == 0
        assert response.text.startswith("<html>")
        assert detect.call_count == 1
        _ = response.encoding
        assert detect.call_count == 1


def test_non_textual_body_not_sniffed():
    body = bytes(range(256)) * 100
    with patch.object(
        EncodingDetector, "detect", wraps=EncodingDetector.detect
    ) as detect:
        response = Response(
            "http://example.com/a.png", body=body, headers={"Content-Type": "image/png"}
        )
        _ = response.encoding
    assert detect.call_args.kwargs["body"] == b""


def test_encoding_setter_resets_text_cache():
    body = "中文".encode("gbk")
    response = Response(
        "http://example.com", body=body, headers={"Content-Type": "text/plain"}
    )
    response.encoding = "utf-8"
    _ = response.text
    response.encoding = "gbk"
    assert response.text == "中文"
