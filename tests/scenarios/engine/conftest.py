"""SCN-B（引擎 / 调度 / 管道 / 生命周期）场景测试的 fixture。

- marker ``scenario`` 在这里注册（不改 pyproject.toml）；
- ``legacy_engine``：每个场景对新运行时（False）与现有引擎（True）各跑一遍；
- ``queue_backend``：队列相关场景对内存队列与 Redis ZSET 队列（auto 模式 Redis 可达时的单机共享队列）各跑一遍；
- Redis 由本组在 19280-19289 端口自起临时 redis-server（不持久化），找不到 redis-server 时跳过 Redis 参数。
"""

import os
import shutil
import subprocess
import time

import pytest

from tests.scenarios.engine._scn_b import Site, free_port, unique

SCN_TMP = os.environ.get("CRAWLO_SCN_B_TMP", "/tmp/crawlo_scn_b")


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "scenario: 发布前的场景 / 边界测试（tests/scenarios，按需 -m scenario 运行）",
    )


_HERE = os.path.dirname(os.path.abspath(__file__))


def pytest_collection_modifyitems(config, items):
    """未用 -m 选中 scenario（且未设 CRAWLO_SCENARIO=1）时跳过本目录用例：
    场景测试约 4 分钟、会起子进程与临时 redis-server，不进入默认的 pytest tests 运行"""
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


@pytest.fixture(params=[False, True], ids=["runtime", "legacy"])
def legacy_engine(request):
    """LEGACY_ENGINE 取值（显式写进每次运行的 settings，不改全局默认值）"""
    return request.param


@pytest.fixture(scope="session")
def scn_tmp():
    os.makedirs(SCN_TMP, exist_ok=True)
    return SCN_TMP


@pytest.fixture(scope="session")
def redis_server(scn_tmp):
    """临时 redis-server（19280-19289），会话结束时关闭"""
    exe = shutil.which("redis-server")
    if not exe:
        pytest.skip("未找到 redis-server")
    port = free_port(19280, 19290)
    data_dir = os.path.join(scn_tmp, f"redis_{port}")
    os.makedirs(data_dir, exist_ok=True)
    proc = subprocess.Popen(
        [
            exe,
            "--port",
            str(port),
            "--bind",
            "127.0.0.1",
            "--save",
            "",
            "--appendonly",
            "no",
            "--dir",
            data_dir,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    import redis

    client = redis.Redis(host="127.0.0.1", port=port)
    deadline = time.monotonic() + 10
    while True:
        try:
            client.ping()
            break
        except Exception:
            if time.monotonic() > deadline or proc.poll() is not None:
                proc.kill()
                pytest.skip("临时 redis-server 启动失败")
            time.sleep(0.05)
    yield {"url": f"redis://127.0.0.1:{port}/0", "port": port, "client": client}
    client.close()
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()


@pytest.fixture(params=["memory", "redis"])
def queue_backend(request):
    """返回该队列后端需要合并进 settings 的配置"""
    if request.param == "memory":
        return {
            "QUEUE_TYPE": "memory",
            "FILTER_CLASS": "crawlo.filters.memory_filter.MemoryFilter",
        }
    redis_info = request.getfixturevalue("redis_server")
    return {
        "QUEUE_TYPE": "redis",
        "FILTER_CLASS": "crawlo.filters.aioredis_filter.AioRedisFilter",
        "REDIS_URL": redis_info["url"],
        # 每个用例独立的项目名 = 独立的 Redis 键空间
        "PROJECT_NAME": unique("scnb"),
    }
