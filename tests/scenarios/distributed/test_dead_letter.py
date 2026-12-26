# -*- coding: UTF-8 -*-
"""SCN-C 死信：请求失败超过投递上限进入死信流 → ``crawlo dead-letter list / stats / retry / replay``。

进入死信的条件（``crawlo/queue/task_tracker.py::classify_error``）：连接 / 超时类错误按 RETRY
重新入队，投递次数超过 ``STREAM_DELIVERY_COUNT_LIMIT`` 后转入 ``stream:failed``；HTTP 500 等
``IgnoreRequestError`` 按 ACK 处理、不进死信。
"""

import re
import shutil

import pytest

from tests.scenarios._scn_c.harness import (
    MockSite,
    dist_settings,
    make_project,
    pick_port,
    run_cli,
    wait_all,
)

pytestmark = pytest.mark.scenario


def _dl(action, project, redis_url, *extra):
    res = run_cli(
        ["dead-letter", action, project, "scn", "--redis-url", redis_url, *extra]
    )
    assert res.returncode == 0, res.stdout + res.stderr
    return res.stdout


def _dead_count(project, redis_url):
    out = _dl("stats", project, redis_url)
    m = re.search(r"死信:\s+(\d+)", out)
    assert m, out
    return int(m.group(1))


def _keys(redis_server, project):
    c = redis_server.client()
    base = f"crawlo:{project}:scn"
    return c, f"{base}:stream:tasks", f"{base}:stream:failed"


def test_dead_letter_list_stats_retry_replay(
    redis_server, site, workdir, project_name, spawn
):
    """10 个请求指向不可达端口（连接被拒 → RETRY → 超过投递上限进死信），另 5 个请求返回 500（ACK，
    不进死信）；list / stats 显示 10 条；retry --count 3 移回 3 条、replay 移回其余；目标端口起服务后
    再跑一次 worker，10 个请求全部成功且各只请求一次，死信清零。"""
    dead_port = pick_port(range(19330, 19340))
    proj = make_project(
        workdir,
        dist_settings(
            project_name,
            redis_server.url,
            MAX_RETRY_TIMES=1,
            DOWNLOAD_TIMEOUT=3,
        ),
    )
    conf = {
        "base": site.base,
        "seed_range": [f"http://127.0.0.1:{dead_port}/x/", 0, 10, ""],
        "seeds": [f"/sw/{i}" for i in range(5)],
        "follow": False,
    }
    first = spawn(proj, conf, n=2)
    wait_all(first, timeout=180)
    for w in first:
        assert w.proc.returncode == 0, w.describe()
        assert w.result().get("reason") == "finished", w.describe()

    url = redis_server.url
    assert _dead_count(project_name, url) == 10
    out = _dl("list", project_name, url, "--limit", "50")
    assert "共 10 条" in out, out
    assert out.count("dead_reason") == 10
    # 500 的请求按 ACK 处理（每个只下载 1 + MAX_RETRY_TIMES 次，不重投）
    counts = site.counts()
    assert {k: v for k, v in counts.items() if k.startswith("/sw/")} == {
        f"/sw/{i}": 2 for i in range(5)
    }

    c, tasks_key, failed_key = _keys(redis_server, project_name)
    assert c.xlen(failed_key) == 10
    out = _dl("retry", project_name, url, "--count", "3")
    assert "重新入队 3/3" in out, out
    assert _dead_count(project_name, url) == 7
    assert c.xlen(tasks_key) == 3

    out = _dl("replay", project_name, url, "--max-per-round", "100")
    assert "死信已清空" in out, out
    assert _dead_count(project_name, url) == 0
    assert c.xlen(tasks_key) == 10

    target = MockSite(port=dead_port).start()
    try:
        second = spawn(proj, {"base": site.base, "follow": False}, n=1, prefix="replay")
        wait_all(second, timeout=120)
        assert second[0].result().get("reason") == "finished", second[0].describe()
        got = target.counts()
    finally:
        target.stop()
        shutil.rmtree(target.state_dir, ignore_errors=True)
    assert got == {f"/x/{i}": 1 for i in range(10)}, got
    assert _dead_count(project_name, url) == 0
    assert c.xlen(tasks_key) == 0


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SCN-C-04: crawlo dead-letter list 只打印 dead_reason / retry_count / dead_at，"
        "截断后的 data（含 URL）被计算后丢弃，无法看出是哪个请求进了死信"
    ),
)
def test_dead_letter_list_shows_request_url(
    redis_server, site, workdir, project_name, spawn
):
    dead_port = pick_port(range(19330, 19340))
    proj = make_project(
        workdir,
        dist_settings(
            project_name, redis_server.url, MAX_RETRY_TIMES=0, DOWNLOAD_TIMEOUT=3
        ),
    )
    conf = {
        "base": site.base,
        "seeds": [f"http://127.0.0.1:{dead_port}/only-this-url"],
        "follow": False,
    }
    wait_all(spawn(proj, conf, n=1), timeout=120)
    assert _dead_count(project_name, redis_server.url) == 1
    out = _dl("list", project_name, redis_server.url)
    assert "only-this-url" in out, out


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SCN-C-05: dead-letter retry / replay 以 XADD MAXLEN ~100000 写回主 Stream，主 Stream 超过 "
        "10 万条时会裁掉尚未投递的任务（1.8 起运行时默认不裁剪主 Stream，见 LEGACY_STREAM_TRIM_UNACKED）"
    ),
)
@pytest.mark.parametrize("action", ["retry", "replay"])
def test_dead_letter_requeue_does_not_trim_backlog(redis_server, project_name, action):
    """主 Stream 有 12 万条待处理任务时重放 1 条死信，不应丢掉任何待处理任务。"""
    c, tasks_key, failed_key = _keys(redis_server, project_name)
    backlog = 120_000
    pipe = c.pipeline(transaction=False)
    for i in range(backlog):
        pipe.xadd(tasks_key, {"data": f"task-{i}"})
        if i % 5000 == 4999:
            pipe.execute()
    pipe.execute()
    c.xadd(failed_key, {"data": "dead-1", "dead_reason": "failed", "retry_count": "4"})
    _dl(action, project_name, redis_server.url)
    assert c.xlen(failed_key) == 0
    assert c.xlen(tasks_key) == backlog + 1
