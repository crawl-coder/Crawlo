# -*- coding: UTF-8 -*-
"""tests/cli 公共夹具：本地 aiohttp 服务器 + 以子进程方式运行真实的 crawlo 命令

这里的测试不 mock ``initialize_framework``（TEST-03）：每条命令都在独立子进程里、
以临时项目目录为 cwd 运行，与用户在终端里执行 ``crawlo ...`` 等价。
"""

import asyncio
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from aiohttp import web

REPO_ROOT = Path(__file__).resolve().parents[2]
PAGE_HTML = (
    '<html><head><title>Crawlo TEST-03</title></head>'
    '<body><div class="item">a</div><a href="/next">next</a></body></html>'
)


class LocalServer:
    """后台线程里运行的 aiohttp 服务器，记录收到的请求路径"""

    def __init__(self):
        self.paths = []
        self.url = None
        self._loop = asyncio.new_event_loop()
        self._runner = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)

    async def _handle(self, request):
        self.paths.append(request.path)
        return web.Response(text=PAGE_HTML, content_type='text/html')

    def _serve(self):
        asyncio.set_event_loop(self._loop)
        app = web.Application()
        app.router.add_get('/{tail:.*}', self._handle)
        self._runner = web.AppRunner(app, access_log=None)
        self._loop.run_until_complete(self._runner.setup())
        site = web.TCPSite(self._runner, '127.0.0.1', 0)
        self._loop.run_until_complete(site.start())
        port = site._server.sockets[0].getsockname()[1]  # noqa: SLF001
        self.url = f'http://127.0.0.1:{port}'
        self._ready.set()
        self._loop.run_forever()
        self._loop.run_until_complete(self._runner.cleanup())
        self._loop.close()

    def start(self):
        self._thread.start()
        assert self._ready.wait(10), 'local aiohttp server did not start'
        return self

    def stop(self):
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(10)


@pytest.fixture(scope='session')
def local_server():
    server = LocalServer().start()
    yield server
    server.stop()


def cli_env():
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith('CRAWLO_') and k not in ('PYTHONPATH', 'REDIS_URL')
    }
    env.update(
        PYTHONPATH=str(REPO_ROOT),
        PYTHONDONTWRITEBYTECODE='1',
        PYTHONIOENCODING='utf-8',
        NO_COLOR='1',
        COLUMNS='200',
        TERM='dumb',
    )
    return env


# 子进程解释器参数：弃用告警视为错误（TEST-03：生成的项目不应触发框架的弃用路径）
STRICT_WARNINGS = ('-W', 'error::DeprecationWarning')


def run_crawlo(*args, cwd, timeout=60, check=True, pyflags=()):
    """以子进程运行 ``crawlo <args>``（sys.executable -m crawlo.cli），返回 CompletedProcess"""
    proc = subprocess.run(
        [sys.executable, *pyflags, '-m', 'crawlo.cli', *args],
        cwd=str(cwd),
        env=cli_env(),
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        raise AssertionError(
            f"crawlo {' '.join(args)} exited {proc.returncode}\n"
            f"--- stdout ---\n{proc.stdout[-4000:]}\n--- stderr ---\n{proc.stderr[-4000:]}"
        )
    return proc


def run_python(code, *args, cwd, timeout=60, pyflags=()):
    """在项目目录里用 sys.executable 运行一段 Python（项目根在 sys.path 上）"""
    proc = subprocess.run(
        [sys.executable, *pyflags, '-c', code, *args],
        cwd=str(cwd),
        env=cli_env(),
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"python -c failed ({proc.returncode})\n--- stdout ---\n{proc.stdout[-4000:]}"
            f"\n--- stderr ---\n{proc.stderr[-4000:]}"
        )
    return proc
