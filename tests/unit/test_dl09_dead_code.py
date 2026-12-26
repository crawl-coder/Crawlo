#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""DL-09：下载器死代码清理守护（已删除符号不得回归，保留符号仍可用）。"""

import importlib

import pytest


@pytest.mark.parametrize(
    "module, attr",
    [
        ("crawlo.downloader.wait_strategies", "ResourceType"),
        ("crawlo.downloader.constants", "EXTRA_RESOURCES"),
    ],
)
def test_removed_module_symbols(module, attr):
    assert not hasattr(importlib.import_module(module), attr)


@pytest.mark.parametrize(
    "module, cls",
    [
        ("crawlo.downloader.aiohttp_downloader", "AioHttpDownloader"),
        ("crawlo.downloader.cffi_downloader", "CurlCffiDownloader"),
    ],
)
def test_removed_handle_download_error(module, cls):
    mod = pytest.importorskip(module)
    assert not hasattr(getattr(mod, cls), "_handle_download_error")


def test_kept_symbols_still_importable():
    from crawlo.downloader.constants import AD_DOMAINS, STEALTH_ARGS
    from crawlo.downloader.wait_strategies import (
        SPA_CONTENT_SELECTORS,
        SmartWaitMixin,
        WaitStrategy,
    )
    from crawlo.utils.resource_manager import ResourceType

    assert AD_DOMAINS and STEALTH_ARGS and SPA_CONTENT_SELECTORS
    assert SmartWaitMixin and WaitStrategy.AUTO == "auto"
    # 被大量使用的是 utils.resource_manager.ResourceType，不受影响
    assert ResourceType.DOWNLOADER


def test_httpx_no_longer_imports_time():
    mod = pytest.importorskip("crawlo.downloader.httpx_downloader")
    assert not hasattr(mod, "time")
