#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
UTIL-12：CurlParser 实现位于 crawlo.http.curl；utils 旧路径按名称懒转发，
返回同一对象，且导入 utils.parsing 不会在导入期拉起 http 层。
"""

import subprocess
import sys

import pytest


def test_old_paths_resolve_to_same_class():
    from crawlo.http.curl import CurlParser
    from crawlo.utils.parsing import CurlParser as via_package
    from crawlo.utils.parsing.curl_parser import CurlParser as via_module

    assert via_package is CurlParser
    assert via_module is CurlParser


def test_unknown_attribute_still_raises():
    import crawlo.utils.parsing as parsing

    with pytest.raises(AttributeError):
        parsing.NoSuchThing  # noqa: B018


def test_importing_utils_parsing_does_not_import_http_curl():
    code = "import sys, crawlo.utils.parsing; print('crawlo.http.curl' in sys.modules)"
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert out == "False"
