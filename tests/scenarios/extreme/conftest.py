# -*- coding: UTF-8 -*-
"""SCN-C 极限规模测试的 fixture 与 marker（与 distributed/conftest.py 相同的注册，便于单独运行本目录）。

marker（不改 pyproject.toml，在此注册）：

- ``scenario``：场景测试（多进程 + 临时 Redis + 本地 mock 站点，单个用例数秒到一分钟）；
- ``extreme``：极限规模测试（见 ``tests/scenarios/extreme``，CI 默认不跑）。

运行（耗时数十分钟，CI 默认不跑；结果写到 ``$SCN_C_TMP/reports/*.json``）::

    python -m pytest tests/scenarios/extreme -m extreme -q -s -p no:cacheprovider
"""

import shutil
import uuid
from pathlib import Path

import pytest

from tests.scenarios._scn_c.harness import (
    MockSite,
    RedisServer,
    Worker,
    new_workdir,
    stop_all,
)


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "scenario: 场景测试（多进程 / 临时 Redis / 本地 mock 站点）"
    )
    config.addinivalue_line(
        "markers", "extreme: 极限规模测试（耗时长，CI 默认不跑；-m extreme 单独运行）"
    )


def pytest_collection_modifyitems(config, items):
    """极限测试只在显式选择（``-m extreme``）时运行，避免 ``pytest tests/scenarios`` 意外跑上一个小时"""
    if "extreme" in (config.option.markexpr or ""):
        return
    skip = pytest.mark.skip(reason="极限测试默认不跑：使用 -m extreme 显式选择")
    here = Path(__file__).resolve().parent
    for item in items:
        if here in Path(str(item.fspath)).resolve().parents:
            item.add_marker(skip)


@pytest.fixture
def redis_server():
    if shutil.which("redis-server") is None:
        pytest.skip("redis-server 不可用")
    server = RedisServer().start()
    try:
        yield server
    finally:
        server.stop()
        shutil.rmtree(server.workdir, ignore_errors=True)


@pytest.fixture
def site():
    s = MockSite(procs=4).start()
    try:
        yield s
    finally:
        s.stop()
        shutil.rmtree(s.state_dir, ignore_errors=True)


@pytest.fixture
def workdir(request):
    path = new_workdir(request.node.name[:40])
    yield path
    if not request.session.testsfailed:
        shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def project_name():
    return f"scn_{uuid.uuid4().hex[:8]}"


@pytest.fixture
def workers():
    """收集测试中启动的 Worker，结束时全部 kill（防止残留子进程）"""
    started = []
    yield started
    stop_all(started)


@pytest.fixture
def spawn(workers):
    def _spawn(project_dir, conf, n=1, prefix="w", **kwargs):
        new = []
        for i in range(n):
            w = Worker(project_dir, conf, name=f"{prefix}{len(workers)}", **kwargs)
            w.start()
            workers.append(w)
            new.append(w)
        return new

    return _spawn
