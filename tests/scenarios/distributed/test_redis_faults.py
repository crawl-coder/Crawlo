# -*- coding: UTF-8 -*-
"""SCN-C Redis 故障：运行中冻结 / 停止 / 重启 Redis（保留或丢失数据）、彻底不可用、启动时不可用。

文档约定（docs/guides/configuration/run-modes.md 注意事项 2）：分布式模式启动时 Redis 不可用报错退出；
运行中 Redis 短暂不可用时 worker 告警并退避重试，不计入空闲超时。
"""

import os
import signal
import time

import pytest

from tests.scenarios._scn_c.harness import (
    dist_settings,
    make_project,
    parsed_urls,
    pick_port,
    tree_paths,
    wait_all,
    wait_until,
)

pytestmark = pytest.mark.scenario

N, F = 600, 6
IDLE = 6


def _setup(redis_server, site, workdir, project_name):
    proj = make_project(
        workdir,
        dist_settings(
            project_name,
            redis_server.url,
            DISTRIBUTED_WORKER_IDLE_TIMEOUT=IDLE,
            CONCURRENCY=4,
        ),
    )
    conf = {
        "base": site.base,
        "seeds": [f"/t/0?n={N}&f={F}&d=300"],
        "follow": True,
        "out_dir": str(workdir / "out"),
    }
    return proj, conf


def _missing(site, workdir):
    expected = {site.base + p for p in tree_paths(N, F, "&d=300")}
    return expected - set(parsed_urls(workdir / "out"))


def _assert_all_finished(ws):
    for w in ws:
        assert w.proc.returncode == 0, w.describe()
        assert w.result().get("reason") == "finished", w.describe()


def test_redis_frozen_10s_workers_wait_and_finish(
    redis_server, site, workdir, project_name, spawn
):
    """Redis 冻结 10 秒（SIGSTOP，模拟网络分区 / 卡死，数据不丢；> 空闲超时 6 秒）：
    worker 不按空闲退出，恢复后继续，全部页面不重不漏、以 finished 结束。"""
    proj, conf = _setup(redis_server, site, workdir, project_name)
    ws = spawn(proj, conf, n=3)
    assert wait_until(lambda: site.total("/t/") >= 40, timeout=60)
    redis_server.freeze()
    try:
        time.sleep(10)
        assert all(w.alive() for w in ws), "Redis 冻结期间 worker 退出了"
    finally:
        redis_server.unfreeze()
    wait_all(ws, timeout=180)
    _assert_all_finished(ws)
    assert not _missing(site, workdir)
    parsed = parsed_urls(workdir / "out")
    assert max(parsed.values()) == 1


@pytest.mark.parametrize("legacy", [False, True], ids=["runtime", "legacy"])
def test_redis_client_pause_30s_backlog_not_idle_exit(
    redis_server, site, workdir, project_name, spawn, legacy
):
    """STAB-02：``CLIENT PAUSE 30000``（Redis 卡住 30 秒，读队列超时 / 取不到连接；> 空闲超时 6 秒），
    队列中仍有大量积压：worker 不把读队列失败当作空闲、不以 finished 提前退出，恢复后把积压处理完，
    全部页面不漏。"""
    n, f = 6000, 20
    proj = make_project(
        workdir,
        dist_settings(
            project_name,
            redis_server.url,
            DISTRIBUTED_WORKER_IDLE_TIMEOUT=IDLE,
            CONCURRENCY=1000,
            LEGACY_ENGINE=legacy,
        ),
    )
    conf = {
        "base": site.base,
        "seeds": [f"/t/0?n={n}&f={f}&d=300"],
        "follow": True,
        "out_dir": str(workdir / "out"),
    }
    ws = spawn(proj, conf, n=1)
    # 第三层（约 400 页）抓取期间暂停：此时队列中有上千条积压
    assert wait_until(lambda: site.total("/t/") >= 300, timeout=60)
    redis_server.client().execute_command("CLIENT", "PAUSE", 30000)
    time.sleep(32)
    assert all(w.alive() for w in ws), "Redis 卡住期间 worker 按空闲退出了"
    wait_all(ws, timeout=240)
    _assert_all_finished(ws)
    expected = {site.base + p for p in tree_paths(n, f, "&d=300")}
    missing = expected - set(parsed_urls(workdir / "out"))
    assert not missing, f"漏抓 {len(missing)} 页"


def test_redis_graceful_restart_keep_data(
    redis_server, site, workdir, project_name, spawn
):
    """Redis 优雅重启（SHUTDOWN SAVE 后立即启动，数据保留）：worker 重连后继续，不重不漏。"""
    proj, conf = _setup(redis_server, site, workdir, project_name)
    ws = spawn(proj, conf, n=3)
    assert wait_until(lambda: site.total("/t/") >= 150, timeout=60)
    redis_server.restart(keep_data=True)
    wait_all(ws, timeout=180)
    _assert_all_finished(ws)
    assert not _missing(site, workdir)


def test_redis_down_10s_keep_data_no_loss(
    redis_server, site, workdir, project_name, spawn
):
    """Redis 停止 10 秒（SHUTDOWN SAVE，数据保留）后恢复：worker 退避重试、不按空闲退出，
    恢复后继续——期望全部页面最终被抓到（至少一次）。"""
    proj, conf = _setup(redis_server, site, workdir, project_name)
    ws = spawn(proj, conf, n=3)
    # 在树的内部节点（有子页）抓取期间断开，使在途请求的子请求入队落在故障窗口内
    assert wait_until(lambda: site.total("/t/") >= 40, timeout=60)
    redis_server.stop(keep_data=True)
    time.sleep(10)
    assert all(w.alive() for w in ws), "Redis 不可用期间 worker 按空闲退出了"
    redis_server.start()
    wait_all(ws, timeout=180)
    # 故障期间 worker 不崩溃、恢复后正常结束
    _assert_all_finished(ws)
    stats = [w.result().get("stats") or {} for w in ws]
    assert sum(int(s.get("queue/backend_unavailable", 0)) for s in stats) >= 3
    missing = _missing(site, workdir)
    assert not missing, f"漏抓 {len(missing)} 页"


@pytest.mark.parametrize("fault", ["client_pause", "sigstop"])
def test_redis_stalled_beyond_socket_timeout_no_loss(
    redis_server, site, workdir, project_name, spawn, fault
):
    """Redis 卡住 35 秒（超过客户端 socket_timeout=30 秒；``CLIENT PAUSE`` 或 SIGSTOP）后恢复（STAB-01）：
    卡住期间发出的去重 SADD 超时，服务端恢复后才执行。此前 redis-py 超时重发的 SADD 返回 0，
    请求被当作重复而丢失；入队写入失败的子请求也被丢弃。期望全部页面最终被抓到（至少一次）。"""
    proj, conf = _setup(redis_server, site, workdir, project_name)
    ws = spawn(proj, conf, n=3)
    assert wait_until(lambda: site.total("/t/") >= 40, timeout=60)
    if fault == "client_pause":
        redis_server.client().execute_command("CLIENT", "PAUSE", 35000, "ALL")
        time.sleep(36)
    else:
        redis_server.freeze()
        try:
            time.sleep(35)
        finally:
            redis_server.unfreeze()
    assert all(w.alive() for w in ws), "Redis 卡住期间 worker 退出了"
    wait_all(ws, timeout=240)
    _assert_all_finished(ws)
    missing = _missing(site, workdir)
    assert not missing, f"漏抓 {len(missing)} 页"


def test_redis_restart_without_data_workers_survive(
    redis_server, site, workdir, project_name, spawn
):
    """Redis 重启且数据全部丢失（队列 / 去重 / 注册表清空）：worker 不崩溃，重连后按空闲超时
    以 finished 结束；未抓的页面随队列一起丢失（预期行为，需要持久化 / HA 的部署自行配置）。"""
    proj, conf = _setup(redis_server, site, workdir, project_name)
    ws = spawn(proj, conf, n=3)
    assert wait_until(lambda: site.total("/t/") >= 100, timeout=60)
    redis_server.restart(keep_data=False)
    wait_all(ws, timeout=120)
    _assert_all_finished(ws)
    fetched = sum(site.counts().values())
    assert fetched < N, "数据丢失后不应还能抓完（否则本用例没有覆盖到故障窗口）"
    for w in ws:
        assert "Traceback" not in (w.result().get("error") or "")


def test_redis_permanently_down_worker_keeps_retrying_until_signal(
    redis_server, site, workdir, project_name, spawn
):
    """Redis 彻底不可用：worker 不按空闲退出（> 3 倍空闲超时仍存活，持续退避重试）；
    收到 SIGTERM 后立即退出，退出码 0、关闭原因 shutdown。"""
    proj, conf = _setup(redis_server, site, workdir, project_name)
    ws = spawn(proj, conf, n=1)
    assert wait_until(lambda: site.total("/t/") >= 30, timeout=60)
    redis_server.stop()
    time.sleep(IDLE * 3 + 5)
    assert ws[0].alive()
    t0 = time.time()
    os.kill(ws[0].pid, signal.SIGTERM)
    code = ws[0].wait(timeout=60)
    assert time.time() - t0 < 30
    res = ws[0].result()
    assert code == 0, ws[0].describe()
    assert res.get("reason") == "shutdown", ws[0].describe()
    assert int((res.get("stats") or {}).get("queue/backend_unavailable", 0)) >= 3


def test_redis_unavailable_at_start_exits_1(site, workdir, project_name, spawn):
    """启动时 Redis 不可用：``crawlo run --mode distributed --json`` 以 1 退出，输出
    ``{"success": false, "error": ...}``，不降级为内存队列。"""
    dead_port = pick_port(range(19390, 19399))
    proj = make_project(
        workdir, dist_settings(project_name, f"redis://127.0.0.1:{dead_port}/0")
    )
    conf = {"base": site.base, "seeds": ["/s/0"]}
    w = spawn(proj, conf, n=1)[0]
    code = w.wait(timeout=60)
    res = w.result()
    assert code == 1, w.describe()
    assert res.get("success") is False, w.describe()
    assert res.get("error"), w.describe()
    assert sum(site.counts().values()) == 0
