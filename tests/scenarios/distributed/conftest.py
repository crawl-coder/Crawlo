# -*- coding: UTF-8 -*-
"""SCN-C 分布式场景测试的 fixture 与 marker。

marker（不改 pyproject.toml，在此注册）：

- ``scenario``：场景测试（多进程 + 临时 Redis + 本地 mock 站点，单个用例数秒到一分钟）；
- ``extreme``：极限规模测试（见 ``tests/scenarios/extreme``，CI 默认不跑）。

运行::

    python -m pytest tests/scenarios/distributed -m scenario -q -p no:cacheprovider
"""

import shutil
import uuid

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
    s = MockSite().start()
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
