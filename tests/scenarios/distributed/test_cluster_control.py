# -*- coding: UTF-8 -*-
"""SCN-C 集群控制：``crawlo cluster pause / resume / shutdown / state / reset``（Pub/Sub 即时生效），
shutdown 后再启动的行为（``CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START``）。"""

import time

import pytest

from tests.scenarios._scn_c.harness import (
    dist_settings,
    make_project,
    run_cli,
    wait_all,
    wait_until,
)

pytestmark = pytest.mark.scenario

N = 600


def _cli(action, project, redis_url, *extra, stdin=None):
    res = run_cli(
        ["cluster", action, project, "scn", "--redis-url", redis_url, *extra],
        stdin=stdin,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    return res.stdout


def _control_state(redis_server, project):
    keys = [
        k
        for k in redis_server.client().scan_iter(
            match=f"crawlo:{project}*control:state"
        )
    ]
    assert len(keys) == 1, keys
    value = redis_server.client().get(keys[0])
    return value.decode() if value else None


def _control_project(workdir, project_name, redis_server):
    return make_project(
        workdir,
        dist_settings(
            project_name,
            redis_server.url,
            DISTRIBUTED_WORKER_IDLE_TIMEOUT=60,
            CLUSTER_CONTROL_POLL_INTERVAL=30.0,  # 轮询兜底放慢：验证的是 Pub/Sub 即时生效
            CONCURRENCY=4,
        ),
    )


def _leaf_conf(site, n=N):
    return {
        "base": site.base,
        "seed_range": ["/s/", 0, n, "?d=200"],
        "follow": False,
    }


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SCN-C-02: 新运行时的分布式 worker 把 Stream 中的消息几乎全部读进自己的 PEL（空闲出队路径 "
        "ClusterNode._on_idle → EngineClusterHooks.dispatch 直接建任务，不受派发窗口约束），"
        "pause 只停止继续出队，已囤积的数百个请求照常抓取"
    ),
)
def test_pause_stops_fetching_promptly(
    redis_server, site, workdir, project_name, spawn
):
    """pause（Pub/Sub）后几秒内抓取停止：只允许在途与本轮已读到的请求完成。"""
    proj = _control_project(workdir, project_name, redis_server)
    ws = spawn(proj, _leaf_conf(site), n=3)
    assert wait_until(lambda: site.total("/s/") >= 100, timeout=60)
    _cli("pause", project_name, redis_server.url)
    time.sleep(3)  # 在途请求（200ms）与本轮已读到的请求完成
    paused_at = site.total("/s/")
    time.sleep(4)
    progressed = site.total("/s/") - paused_at
    for w in ws:
        w.terminate()
    assert progressed <= 12, f"pause 后 4 秒内又抓了 {progressed} 页"


def test_pause_resume_shutdown_restart(
    redis_server, site, workdir, project_name, spawn
):
    """pause 状态可见（state）、resume 后继续、shutdown 后全部 worker 以 reason=shutdown 正常退出；
    shutdown 残留下再启动（默认自动清除）会继续抓完剩余页面。"""
    proj = _control_project(workdir, project_name, redis_server)
    conf = _leaf_conf(site)
    ws = spawn(proj, conf, n=3)
    assert wait_until(lambda: site.total("/s/") >= 100, timeout=60)

    # ---- pause ----
    _cli("pause", project_name, redis_server.url)
    out = _cli("state", project_name, redis_server.url)
    assert "paused" in out, out
    assert "3 alive" in out, out
    time.sleep(2)
    for w in ws:
        assert w.alive(), w.describe()
    assert "Cluster control: PAUSED" in ws[0].stderr()

    # ---- resume ----
    paused_at = site.total("/s/")
    _cli("resume", project_name, redis_server.url)
    assert wait_until(lambda: site.total("/s/") >= paused_at + 30, timeout=15), (
        "resume 后没有继续抓取"
    )
    out = _cli("state", project_name, redis_server.url)
    assert "control:state      = running" in out, out

    # ---- shutdown ----
    t0 = time.time()
    _cli("shutdown", project_name, redis_server.url)
    wait_all(ws, timeout=60)
    assert time.time() - t0 < 20
    for w in ws:
        assert w.proc.returncode == 0, w.describe()
        assert w.result().get("reason") == "shutdown", w.describe()
    assert _control_state(redis_server, project_name) == "shutdown"
    fetched = site.total("/s/")
    assert fetched < N

    # ---- 再启动：CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START=True（默认），无其他存活 worker → 清除后继续 ----
    again = spawn(
        proj, conf, n=1, prefix="again", sets={"DISTRIBUTED_WORKER_IDLE_TIMEOUT": 20}
    )
    wait_all(again, timeout=180)
    for w in again:
        assert w.proc.returncode == 0, w.describe()
        assert w.result().get("reason") == "finished", w.describe()
    counts = site.counts()
    leafs = {k: v for k, v in counts.items() if k.startswith("/s/")}
    assert len(leafs) == N, f"shutdown 后再启动没有抓完：{len(leafs)}/{N}"
    # shutdown 时 drain 在途请求后才退出；被预读进 PEL 未派发的消息由新 worker 回收（至少一次）
    assert sum(v - 1 for v in leafs.values()) <= 12


@pytest.mark.xfail(
    strict=True,
    reason=(
        "SCN-C-03: shutdown 残留下同时启动多个 worker 时，每个 worker 启动检查都看到其他刚注册的 "
        "worker 存活，CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START 不生效，全部以 reason=shutdown 立即退出"
    ),
)
def test_concurrent_restart_after_shutdown_auto_clear(
    redis_server, site, workdir, project_name, spawn
):
    """``crawlo cluster shutdown`` 后同时重启 3 个 worker（例如编排系统整体重启）：
    期望自动清除 shutdown 残留并抓完剩余页面。"""
    proj = _control_project(workdir, project_name, redis_server)
    conf = _leaf_conf(site, n=200)
    first = spawn(proj, conf, n=2)
    assert wait_until(lambda: site.total("/s/") >= 30, timeout=60)
    _cli("shutdown", project_name, redis_server.url)
    wait_all(first, timeout=60)
    again = spawn(
        proj, conf, n=3, prefix="again", sets={"DISTRIBUTED_WORKER_IDLE_TIMEOUT": 20}
    )
    wait_all(again, timeout=180)
    reasons = [w.result().get("reason") for w in again]
    assert "finished" in reasons, reasons
    leafs = [k for k in site.counts() if k.startswith("/s/")]
    assert len(leafs) == 200


def test_shutdown_residue_with_auto_clear_disabled_then_reset(
    redis_server, site, workdir, project_name, spawn
):
    """``CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START=False`` 时 shutdown 残留使新 worker 启动即退出
    （reason=shutdown，不抓取）；``crawlo cluster reset`` 后再启动正常抓完。"""
    proj = make_project(
        workdir,
        dist_settings(
            project_name,
            redis_server.url,
            CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START=False,
            DISTRIBUTED_WORKER_IDLE_TIMEOUT=60,
            CONCURRENCY=4,
        ),
    )
    conf = {
        "base": site.base,
        "seed_range": ["/s/", 0, 200, "?d=200"],
        "follow": False,
    }
    first = spawn(proj, conf, n=1)
    assert wait_until(lambda: site.total("/s/") >= 20, timeout=60)
    _cli("shutdown", project_name, redis_server.url)
    wait_all(first, timeout=60)
    assert first[0].result().get("reason") == "shutdown", first[0].describe()
    before = sum(site.counts().values())

    blocked = spawn(proj, conf, n=1, prefix="blocked")
    wait_all(blocked, timeout=60)
    assert blocked[0].proc.returncode == 0, blocked[0].describe()
    assert blocked[0].result().get("reason") == "shutdown", blocked[0].describe()
    assert sum(site.counts().values()) == before, "shutdown 残留下新 worker 仍在抓取"

    out = _cli("reset", project_name, redis_server.url, stdin="y\n")
    assert "control:state → running" in out, out
    assert _control_state(redis_server, project_name) == "running"

    after = spawn(
        proj, conf, n=1, prefix="after", sets={"DISTRIBUTED_WORKER_IDLE_TIMEOUT": 20}
    )
    wait_all(after, timeout=120)
    assert after[0].result().get("reason") == "finished", after[0].describe()
    leafs = [k for k in site.counts() if k.startswith("/s/")]
    assert len(leafs) == 200
