"""定时任务（crawlo schedule）端到端场景测试的 fixture。

- marker ``scenario`` 在这里注册（与 tests/scenarios/engine 一致，不改 pyproject.toml）；
- 未用 ``-m scenario``（且未设 ``CRAWLO_SCENARIO=1``）时跳过本目录用例；
- 本地站点与临时 redis-server 只用 19400-19449 端口；每个用例用 ``crawlo startproject``
  生成真实项目，以子进程运行 ``crawlo schedule``，结束时 SIGKILL 整个进程组。
"""

import os
import shutil
import tempfile

import pytest

from tests.scenarios.scheduling._cron_harness import RedisServer, Site

_HERE = os.path.dirname(os.path.abspath(__file__))


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "scenario: 发布前的场景 / 边界测试（tests/scenarios，按需 -m scenario 运行）",
    )


def pytest_collection_modifyitems(config, items):
    if "scenario" in (config.getoption("markexpr") or "") or os.environ.get(
        "CRAWLO_SCENARIO"
    ) in ("1", "true", "yes"):
        return
    skip = pytest.mark.skip(reason="场景测试：用 -m scenario 或 CRAWLO_SCENARIO=1 运行")
    for item in items:
        if str(item.fspath).startswith(_HERE):
            item.add_marker(skip)


@pytest.fixture(scope="session")
def site():
    s = Site().start()
    yield s
    s.stop()


@pytest.fixture
def workdir():
    d = tempfile.mkdtemp(prefix="crawlo_cron_scn_")
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def redis_server(workdir, site):
    if not shutil.which("redis-server"):
        pytest.skip("未找到 redis-server")
    rs = RedisServer(os.path.join(workdir, "redis"), exclude=(site.port,)).start()
    yield rs
    rs.stop()


@pytest.fixture
def daemons():
    """收集本用例启动的守护进程，结束时确保全部杀掉"""
    started = []
    yield started
    for d in started:
        d.kill()
