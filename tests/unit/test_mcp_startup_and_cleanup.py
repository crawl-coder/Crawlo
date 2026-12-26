# -*- coding: utf-8 -*-
"""
MCP 服务器：

1. ``python -m crawlo.mcp.server`` 不再发出 RuntimeWarning（包 ``__init__`` 不预先导入 server）；
2. 服务器事件循环结束时在同一循环里关闭 Fetcher（不再有 Unclosed client session / connector）。
"""

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp")

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_run_server_module_without_runtime_warning():
    env = dict(os.environ, PYTHONPATH=str(REPO_ROOT))
    out = subprocess.run(
        [
            sys.executable,
            "-W",
            "error::RuntimeWarning",
            "-m",
            "crawlo.mcp.server",
            "--help",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert out.returncode == 0, out.stderr
    assert "RuntimeWarning" not in out.stderr


def test_package_exports_still_available():
    import crawlo.mcp as pkg
    from crawlo.mcp.quick_fetcher import QuickFetcher
    from crawlo.mcp.server import main

    assert pkg.QuickFetcher is QuickFetcher
    assert pkg.main is main
    with pytest.raises(AttributeError):
        pkg.no_such_name


def test_fetcher_closed_when_server_loop_ends():
    from crawlo.mcp import server
    from crawlo.utils.app_state import runtime_state

    rctx = runtime_state()
    rctx.mcp_fetcher = None
    rctx.quick_fetcher = None

    async def serve():
        fetcher = await server._get_fetcher()
        session = await fetcher._get_session()
        return fetcher, session

    fetcher, session = asyncio.run(serve())
    assert session.closed
    assert fetcher._session is None
    assert rctx.mcp_fetcher is None
    assert rctx.quick_fetcher is None
