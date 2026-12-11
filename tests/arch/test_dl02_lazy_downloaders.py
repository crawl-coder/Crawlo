#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""DL-02：import crawlo.downloader 不加载具体实现与 HTTP 库；缺依赖时访问抛 ImportError"""

import subprocess
import sys


def _run(code):
    return subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )


def test_import_does_not_load_implementations_or_http_libs():
    code = (
        "import sys, crawlo.downloader; "
        "mods = [m for m in sys.modules if m.startswith('crawlo.downloader.') "
        "or m.split('.')[0] in ('aiohttp', 'httpx', 'curl_cffi', 'playwright', 'DrissionPage')]; "
        "print(sorted(mods))"
    )
    result = _run(code)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]"


def test_missing_dependency_raises_import_error_with_hint():
    code = (
        "import sys; sys.modules['DrissionPage'] = None\n"
        "import crawlo.downloader as d\n"
        "assert 'drissionpage' not in d.available_downloaders()\n"
        "try:\n"
        "    d.DrissionPageDownloader\n"
        "except ImportError as e:\n"
        "    print('IMPORT_ERROR', 'pip install' in str(e))\n"
        "try:\n"
        "    d.get_downloader_class('drissionpage')\n"
        "except ImportError:\n"
        "    print('MAP_IMPORT_ERROR')\n"
    )
    result = _run(code)
    assert "IMPORT_ERROR True" in result.stdout, result.stderr
    assert "MAP_IMPORT_ERROR" in result.stdout


def test_class_identity_and_user_registration():
    import inspect

    import crawlo.downloader as d
    from crawlo.downloader.aiohttp_downloader import AioHttpDownloader

    assert d.AioHttpDownloader is AioHttpDownloader
    assert d.DOWNLOADER_MAP["aiohttp"] is AioHttpDownloader
    assert d.AioHttpDownloader.__module__ == "crawlo.downloader.aiohttp_downloader"
    assert inspect.isclass(d.get_downloader_class("aiohttp"))

    class Custom(d.DownloaderBase):
        async def download(self, request):
            return None

    d.register_downloader("custom_dl02", Custom)
    try:
        assert d.get_downloader_class("custom_dl02") is Custom
        assert dict(d.DOWNLOADER_MAP.items())["custom_dl02"] is Custom
    finally:
        d.unregister_downloader("custom_dl02")
