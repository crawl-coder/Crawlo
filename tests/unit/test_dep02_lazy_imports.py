# -*- coding: utf-8 -*-
"""DEP-02：curl-cffi、aiofiles、ujson、chardet、httpx 按需导入，缺失时报安装命令。

导入检查都在子进程中进行（干净的 sys.modules）。
"""

import json
import os
import subprocess
import sys
import textwrap

import pytest

OPTIONAL = ('ujson', 'chardet', 'aiofiles', 'curl_cffi', 'httpx')
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _run(code: str, timeout: int = 60) -> str:
    proc = subprocess.run(
        [sys.executable, '-c', textwrap.dedent(code)],
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=REPO_ROOT,
    )
    assert proc.returncode == 0, proc.stderr[-3000:]
    return proc.stdout.strip().splitlines()[-1]


# 屏蔽可选依赖：sys.modules[name] = None 使 import 抛 ImportError
_BLOCK = """
import sys
for _n in {names!r}:
    sys.modules[_n] = None
"""


def test_import_crawlo_does_not_load_optional_deps():
    out = _run(
        f"""
        import sys, json
        import crawlo, crawlo.http.response, crawlo.pipelines
        import crawlo.crawler, crawlo.core.engine
        from crawlo.settings.setting_manager import SettingManager
        from crawlo.utils.misc import load_object
        s = SettingManager()
        for key in ('MIDDLEWARES', 'PIPELINES', 'EXTENSIONS'):
            v = s.get(key) or []
            for p in (v if isinstance(v, (list, tuple)) else v.keys()):
                load_object(p)
        load_object(s.get('DOWNLOADER'))
        from crawlo.downloader import AioHttpDownloader
        print(json.dumps([m for m in {OPTIONAL!r} if m in sys.modules]))
        """
    )
    assert json.loads(out) == []


def test_default_aiohttp_crawl_does_not_load_optional_deps():
    out = _run(
        f"""
        import asyncio, json, socket, sys
        from aiohttp import web

        async def main():
            async def page(request):
                return web.Response(
                    text='<html><head><title>t</title></head><body>ok</body></html>',
                    content_type='text/html',
                )

            app = web.Application()
            app.router.add_get('/p/{{i}}', page)
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, '127.0.0.1', 0)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]

            from crawlo import Request, Spider
            from crawlo.crawler import CrawlerProcess
            from crawlo.settings.setting_manager import SettingManager

            seen = []

            class S(Spider):
                name = 'dep02_spider'

                def start_requests(self):
                    for i in range(5):
                        yield Request(f'http://127.0.0.1:{{port}}/p/{{i}}', callback=self.parse)

                def parse(self, response):
                    seen.append(response.xpath('//title/text()').get())
                    response.text

            settings = {{
                'LOG_LEVEL': 'WARNING', 'RUN_MODE': 'standalone', 'QUEUE_TYPE': 'memory',
                'DOWNLOAD_DELAY': 0,
            }}
            await CrawlerProcess(SettingManager()).crawl(S, settings=settings)
            await runner.cleanup()
            return seen

        seen = asyncio.run(main())
        assert seen == ['t'] * 5, seen
        print(json.dumps([m for m in {OPTIONAL!r} if m in sys.modules]))
        """,
        timeout=120,
    )
    assert json.loads(out) == []


@pytest.mark.parametrize(
    'module, package, hint',
    [
        ('crawlo.downloader.httpx_downloader', 'httpx', "pip install 'httpx[http2]'"),
        ('crawlo.downloader.cffi_downloader', 'curl_cffi', 'pip install curl-cffi'),
    ],
)
def test_missing_downloader_dependency_reports_pip_hint(module, package, hint):
    out = _run(
        _BLOCK.format(names=[package])
        + f"""
import importlib, json
try:
    importlib.import_module({module!r})
except ImportError as e:
    print(json.dumps(str(e)))
else:
    print(json.dumps('NO ERROR'))
"""
    )
    msg = json.loads(out)
    assert hint in msg


def test_missing_httpx_via_downloader_registry_reports_pip_hint():
    out = _run(
        _BLOCK.format(names=['httpx'])
        + """
import json
import crawlo.downloader as d
try:
    d.HttpXDownloader
except ImportError as e:
    print(json.dumps(str(e)))
"""
    )
    assert 'pip install' in json.loads(out)


def test_missing_aiofiles_lazy_proxy_reports_pip_hint():
    out = _run(
        _BLOCK.format(names=['aiofiles'])
        + """
import json
from crawlo.middleware.file_middleware import aiofiles
from crawlo.pipelines.base_pipeline import AIOFILES_AVAILABLE
try:
    aiofiles.open
except ImportError as e:
    print(json.dumps([AIOFILES_AVAILABLE, str(e)]))
"""
    )
    available, msg = json.loads(out)
    assert available is False
    assert 'pip install aiofiles' in msg


def test_missing_ujson_and_chardet_degrade_gracefully():
    out = _run(
        _BLOCK.format(names=['ujson', 'chardet'])
        + """
import json
from crawlo.http.response import Response
import crawlo.http.response as rmod
r = Response(url='http://x/', body=b'{"a": 1}', headers={'Content-Type': 'application/json'})
gbk = Response(url='http://x/', body='中文内容测试，编码检测'.encode('gbk') * 20)
print(json.dumps([r.json(), rmod.USE_UJSON, gbk.encoding]))
"""
    )
    data, use_ujson, enc = json.loads(out)
    assert data == {'a': 1}
    assert use_ujson is False
    assert enc.lower() in ('gb18030', 'gbk', 'gb2312')


def test_json_uses_ujson_lazily_when_installed():
    pytest.importorskip('ujson')
    out = _run(
        """
import json, sys
from crawlo.http.response import Response
before = 'ujson' in sys.modules
r = Response(url='http://x/', body=b'[1, 2]')
value = r.json()
import crawlo.http.response as rmod
print(json.dumps([before, value, 'ujson' in sys.modules, rmod.USE_UJSON]))
"""
    )
    assert json.loads(out) == [False, [1, 2], True, True]


def test_retry_middleware_matches_httpx_exceptions_lazily():
    pytest.importorskip('httpx')
    out = _run(
        """
import json, sys
from crawlo.middleware.retry import _retry_exceptions
from crawlo.middleware.proxy import CONNECTION_EXCEPTIONS
assert 'httpx' not in sys.modules
import httpx
excs = [httpx.ConnectError('x'), httpx.ReadTimeout('x'), httpx.RemoteProtocolError('x')]
print(json.dumps([
    all(isinstance(e, tuple(_retry_exceptions)) for e in excs),
    all(isinstance(e, CONNECTION_EXCEPTIONS) for e in excs),
    isinstance(ValueError('x'), tuple(_retry_exceptions)),
]))
"""
    )
    assert json.loads(out) == [True, True, False]


def test_notification_channel_creates_httpx_client_lazily():
    pytest.importorskip('httpx')
    out = _run(
        """
import json, sys
from crawlo.extensions.notifications.channels import dingtalk, feishu, wecom
before = 'httpx' in sys.modules
client = feishu._HTTP_CLIENT
post = client.post  # 首次访问才创建 httpx.Client
print(json.dumps([before, 'httpx' in sys.modules, callable(post)]))
"""
    )
    assert json.loads(out) == [False, True, True]


def test_optional_deps_helpers():
    from crawlo.utils.optional_deps import (
        install_hint,
        is_available,
        lazy_exception,
        require,
    )

    assert is_available('json')
    assert not is_available('crawlo_definitely_missing_pkg')
    with pytest.raises(ImportError, match='pip install crawlo_definitely_missing_pkg'):
        require('crawlo_definitely_missing_pkg')
    assert install_hint('curl_cffi.requests') == 'pip install curl-cffi'

    fake = lazy_exception('crawlo_definitely_missing_pkg', 'Err')
    assert not isinstance(ValueError(), fake)
    real = lazy_exception('json', 'JSONDecodeError')
    assert isinstance(json.JSONDecodeError('m', 'd', 0), real)
    assert issubclass(json.JSONDecodeError, real)
    assert not issubclass(KeyError, real)
