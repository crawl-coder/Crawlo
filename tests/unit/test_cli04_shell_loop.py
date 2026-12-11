#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
CLI-04：crawlo shell 单 loop 后台线程（修 CLI-B6）、读项目 DOWNLOAD_TIMEOUT/MAXSIZE（B18）、
抓取器与 MCP 共用 crawlo.downloader.standalone。

用本地 HTTP 服务器真实下载（不 mock aiohttp），覆盖：
- 原生 Console：同步 fetch() 连续 3 次成功（含旧入口 asyncio.run(shell.start())）；
- IPython：注入假的 IPython.embed，在其中同步 fetch() 3 次、并在 3 个不同事件循环里
  ``await fetch_async()``（%autoawait 的场景）；
- 关闭后无 "Unclosed client session"。
"""

import asyncio
import gc
import sys
import threading
import types
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from crawlo.commands.shell_core import CrawloShell, _DownloaderAdapter, _SimpleFetcher
from crawlo.downloader.standalone import (
    StandaloneConfig,
    StandaloneFetcher,
    setting_value,
)
from crawlo.http.request import Request
from crawlo.settings.setting_manager import SettingManager


class _Handler(BaseHTTPRequestHandler):
    hits = 0

    def do_GET(self):  # noqa: N802
        type(self).hits += 1
        if self.path.startswith('/big'):
            body = b'x' * 4096
        else:
            body = f'<html><title>hit {type(self).hits}</title></html>'.encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Set-Cookie', 'sid=abc; Path=/')
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture(scope='module')
def server_url():
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f'http://127.0.0.1:{httpd.server_address[1]}'
    httpd.shutdown()
    httpd.server_close()


def _close(shell):
    asyncio.run(shell.close())


def _assert_no_unclosed_session(fn):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always', ResourceWarning)
        fn()
        gc.collect()
    leaked = [w for w in caught if 'Unclosed' in str(w.message)]
    assert not leaked, [str(w.message) for w in leaked]


def test_sync_fetch_three_times_basic_console(server_url):
    """原生 Console：namespace['fetch'] 在主线程（无运行中的 loop）连续调用"""

    def scenario():
        shell = CrawloShell()
        ns = shell.get_namespace()
        try:
            for i in range(3):
                resp = ns['fetch'](f'{server_url}/page/{i}')
                assert resp is not None and resp.status == 200
                assert shell.response is resp and ns['response'] is resp
        finally:
            _close(shell)
        assert shell._loop is None

    _assert_no_unclosed_session(scenario)


def test_sync_fetch_three_times_inside_running_loop(server_url, monkeypatch):
    """旧入口 asyncio.run(shell.start(url))：控制台在协程里同步运行（B6 的复现路径）"""
    monkeypatch.setitem(sys.modules, 'IPython', None)  # 强制走原生 Console 分支
    shell = CrawloShell()
    results = []

    def fake_console(url=None):
        ns = shell._user_ns
        for i in range(3):
            results.append(ns['fetch'](f'{server_url}/loop/{i}'))

    shell._start_basic_console = fake_console
    try:
        asyncio.run(shell.start(url=f'{server_url}/prefetch'))
        assert shell._user_ns['response'] is results[-1]
    finally:
        _close(shell)
    assert [r.status for r in results] == [200, 200, 200]


def test_run_basic_console_with_real_interactive_console(server_url, monkeypatch):
    """CrawloShell.run()：真实 code.InteractiveConsole，逐行输入 3 次 fetch"""
    import code

    monkeypatch.setitem(sys.modules, 'IPython', None)
    lines = iter(
        [
            f"r1 = fetch('{server_url}/a')",
            f"r2 = fetch('{server_url}/b')",
            f"r3 = fetch('{server_url}/c')",
            "statuses = [r1.status, r2.status, r3.status]",
        ]
    )

    def raw_input(self, prompt=''):
        try:
            return next(lines)
        except StopIteration:
            raise EOFError

    monkeypatch.setattr(code.InteractiveConsole, 'raw_input', raw_input)
    shell = CrawloShell()
    try:
        shell.run(url=f'{server_url}/pre')
        assert shell._user_ns['statuses'] == [200, 200, 200]
        assert shell._user_ns['response'].status == 200
    finally:
        _close(shell)


def test_ipython_sync_and_autoawait_fetch(server_url, monkeypatch):
    """IPython：embed 中同步 fetch() 3 次；fetch_async 在 3 个不同 loop 中 await"""
    calls = {}

    def embed(user_ns, **kwargs):
        calls['sync'] = [
            user_ns['fetch'](f'{server_url}/i/{i}').status for i in range(3)
        ]
        calls['async'] = [
            asyncio.run(user_ns['fetch_async'](f'{server_url}/j/{i}')).status
            for i in range(3)
        ]

    monkeypatch.setitem(sys.modules, 'IPython', types.SimpleNamespace(embed=embed))
    shell = CrawloShell()
    try:
        shell.run()
    finally:
        _close(shell)
    assert calls == {'sync': [200, 200, 200], 'async': [200, 200, 200]}


def test_async_fetch_from_multiple_asyncio_run(server_url):
    """库用法：多次 asyncio.run(shell.fetch()) 也不再因 session 绑定首个 loop 失败"""
    shell = CrawloShell()
    try:
        for i in range(3):
            resp = asyncio.run(shell.fetch(f'{server_url}/m/{i}'))
            assert resp is not None and resp.status == 200
    finally:
        _close(shell)


def test_shell_reads_project_download_settings():
    """B18：DOWNLOAD_TIMEOUT / DOWNLOAD_MAXSIZE 从 SettingManager / dict 读取"""
    sm = SettingManager()
    sm.set('DOWNLOAD_TIMEOUT', 7)
    sm.set('DOWNLOAD_MAXSIZE', 1234)
    cfg = StandaloneConfig.from_settings(sm)
    assert (cfg.timeout, cfg.max_size) == (7.0, 1234)

    cfg = StandaloneConfig.from_settings(
        {'DOWNLOAD_TIMEOUT': '9', 'DOWNLOAD_MAXSIZE': 0}
    )
    assert cfg.timeout == 9.0 and cfg.max_size == StandaloneConfig().max_size
    assert setting_value(None, 'X', 1) == 1


def test_adapter_applies_settings_to_aiohttp_downloader(server_url):
    sm = SettingManager()
    sm.set('DOWNLOAD_TIMEOUT', 11)
    sm.set('DOWNLOAD_MAXSIZE', 100)
    shell = CrawloShell(settings=sm)
    try:
        resp = shell.sync_fetch(f'{server_url}/big')  # 4096 字节 > 100
        adapter = shell._downloader
        assert isinstance(adapter, _DownloaderAdapter)
        dl = adapter._downloader
        assert dl.max_download_size == 100
        assert dl._timeout_secs == 11
        assert dl.session.timeout.total == 11
        assert resp is None  # 超过 DOWNLOAD_MAXSIZE 被拒绝
    finally:
        _close(shell)


def test_simple_fetcher_is_shared_standalone_fetcher(server_url):
    """回退抓取器即 downloader/standalone.py；session 跨请求复用、Cookie 保持"""

    async def scenario():
        fetcher = _SimpleFetcher({'DOWNLOAD_MAXSIZE': 100})
        assert isinstance(fetcher, StandaloneFetcher)
        try:
            r1 = await fetcher.fetch(Request(url=f'{server_url}/s1'))
            session = fetcher.session
            r2 = await fetcher.fetch(Request(url=f'{server_url}/s2'))
            assert r1.status == r2.status == 200
            assert fetcher.session is session
            assert 'sid' in {c.key for c in session.cookie_jar}
            assert await fetcher.fetch(Request(url=f'{server_url}/big')) is None
        finally:
            await fetcher.close()

    asyncio.run(scenario())


def test_quick_fetcher_uses_shared_session_factory():
    from crawlo.mcp.quick_fetcher import QuickFetcher

    async def scenario():
        fetcher = QuickFetcher()
        try:
            session = await fetcher._get_session()
            assert session.timeout.total == 30 and session.timeout.connect == 15
            assert session.connector.limit == 10
            assert session.connector.limit_per_host == 5
        finally:
            await fetcher.close()

    asyncio.run(scenario())


def test_run_async_rejects_call_from_shell_loop():
    shell = CrawloShell()

    async def inner():
        async def noop():
            return 1

        with pytest.raises(RuntimeError):
            shell._run_async(noop())
        return 'ok'

    try:
        assert shell._run_async(inner()) == 'ok'
    finally:
        _close(shell)
