#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""1.7.5：默认协议下载器改为 aiohttp（吞吐约为 httpx 的 3 倍），且连接器不再使用已弃用参数"""

import warnings

import pytest

from crawlo.downloader.aiohttp_downloader import _connector_kwargs
from crawlo.settings import default_settings


def test_default_protocol_downloader_is_aiohttp():
    assert default_settings.HYBRID_DEFAULT_PROTOCOL_DOWNLOADER == "aiohttp"


def test_engine_fallback_downloader_is_aiohttp():
    from crawlo.core.engine import Engine
    from crawlo.downloader import AioHttpDownloader

    engine = Engine.__new__(Engine)
    engine.downloader_type = None
    engine.downloader_path = None
    assert engine._get_downloader_cls() is AioHttpDownloader


def test_connector_kwargs_ssl_switch():
    assert "verify_ssl" not in _connector_kwargs(True, 100, 0)
    assert "ssl" not in _connector_kwargs(True, 100, 0)
    assert _connector_kwargs(False, 100, 0)["ssl"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("verify", [True, False])
async def test_connector_creation_emits_no_deprecation_warning(verify):
    from aiohttp import TCPConnector

    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        connector = TCPConnector(**_connector_kwargs(verify, 100, 0))
    await connector.close()
