# -*- coding: UTF-8 -*-
"""
定时任务守护进程（crawlo schedule）端到端场景（1.8.1 发布前补测）
==================================================================

每个用例：``crawlo startproject`` 生成真实项目 → 写入场景爬虫 → 子进程运行 ``crawlo schedule``
→ 用本地站点访问计数、爬虫落盘的运行记录（out/runs.jsonl：每轮的统计、FD、线程、RSS）
与守护进程输出核对。端口只用 19400-19449。

1.8.1 修复并由本文件锁定的缺陷：

- CRON-01 第一次任务运行之后 SIGTERM / SIGINT 不再能停止守护进程；
- CRON-02 CRON_JOB_TIMEOUT / 任务 timeout 到期后爬虫并未被终止（两种引擎）；
- CRON-03 任务运行后项目 LOG_LEVEL 丢失（重配日志只带 LOG_FILE）；
- CRON-04 interval 写错键 / 永不触发的任务让守护进程启动即崩溃（OverflowError）；
- CRON-05 同一爬虫配置多个任务时只保留最后一个，且无提示；
- CRON-06 关闭时不等待运行中的任务、不清理连接池（SCHEDULER_GRACEFUL_SHUTDOWN_TIMEOUT 不生效）。
"""

import os
import signal
import time

import pytest

from tests.scenarios.scheduling._cron_harness import (
    Daemon,
    closed_port,
    cli_env,
    crawlo_cmd,
    make_project,
)

pytestmark = pytest.mark.scenario


def _project(workdir, site, name, extra, redis_port=None, **kw):
    port = redis_port or closed_port(exclude=(site.port,))
    return make_project(workdir, name, site, port, extra, **kw)


def _start(daemons, project, **kw):
    d = Daemon(project, **kw)
    daemons.append(d)
    return d


def _jobs(*jobs) -> str:
    return f"CRON_JOBS = {list(jobs)!r}\n"


# --------------------------------------------------------------------------- #
# 1. 基本调度
# --------------------------------------------------------------------------- #


def test_cron_and_interval_jobs_fire_repeatedly(workdir, site, daemons):
    """带秒 cron（每 3 秒）与 interval（每 4 秒）各触发多次，每次都抓到数据、统计每轮独立"""
    proj = _project(
        workdir,
        site,
        "cron_basic",
        _jobs(
            {'spider': 'pages_a', 'cron': '*/3 * * * * *'},
            {'spider': 'pages_b', 'interval': {'seconds': 4}},
        ),
    )
    d = _start(daemons, proj)
    assert d.wait_for(
        lambda: len(d.runs('pages_a')) >= 4 and len(d.runs('pages_b')) >= 3, 30
    ), d.output()[-3000:]
    assert d.proc.poll() is None

    a_runs, b_runs = d.runs('pages_a'), d.runs('pages_b')
    # 每轮统计独立、不累加：pages_a 每轮 5 条，pages_b 每轮 3 条
    assert {r['stats'].get('item_successful_count') for r in a_runs} == {5}
    assert {r['stats'].get('item_successful_count') for r in b_runs} == {3}
    # 输出文件：每轮的数据都落盘（按 run 区分）
    items = d.items('pages_a')
    per_run = {}
    for it in items:
        per_run[it['run']] = per_run.get(it['run'], 0) + 1
    assert all(per_run.get(r['run']) == 5 for r in a_runs)
    # 内存去重每轮重新开始：每个详情页的访问次数 == 轮数
    assert site.count('/item/a/0') >= len(a_runs)
    # 带秒 cron 的触发时刻落在 3 的整数倍秒上（偏差 < 0.5s）
    for r in a_runs:
        frac = r['t0'] % 3
        assert min(frac, 3 - frac) < 0.5, r['t0']
    # interval 两次开始的间隔约 4 秒
    starts = sorted(r['t0'] for r in b_runs)
    gaps = [b - a for a, b in zip(starts, starts[1:])]
    assert all(3.5 < g < 4.8 for g in gaps), gaps
    out = d.output()
    assert "共加载 2 个定时任务" in out
    assert "定时任务完成: pages_a" in out


def test_disabled_or_outside_project_exits_1(workdir, site):
    import subprocess

    proj = _project(
        workdir,
        site,
        "cron_off",
        "CRON_ENABLED = False\n"
        + _jobs({'spider': 'pages_a', 'interval': {'seconds': 1}}),
    )
    r = subprocess.run(
        crawlo_cmd("schedule"),
        cwd=proj,
        env=cli_env(),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r.returncode == 1
    assert "CRON_ENABLED = True" in r.stdout

    r = subprocess.run(
        crawlo_cmd("schedule"),
        cwd=workdir,
        env=cli_env(),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r.returncode == 1


def test_bad_job_entries_are_skipped_and_valid_job_runs(workdir, site, daemons):
    """非法 cron / 缺 spider 字段：启动时记录错误并跳过；不存在的爬虫名：运行时报错，守护进程不退出"""
    proj = _project(
        workdir,
        site,
        "cron_bad",
        _jobs(
            {'spider': 'pages_a', 'cron': '61 * * * *'},
            {'spider': 'pages_b', 'cron': '* * *'},
            {'interval': {'seconds': 2}},
            {'spider': 'no_such_spider', 'interval': {'seconds': 2}},
            {'spider': 'pages_b', 'interval': {'seconds': 2}},
        ),
    )
    d = _start(daemons, proj)
    assert d.wait_for(lambda: len(d.runs('pages_b')) >= 2, 25), d.output()[-3000:]
    out = d.output()
    assert "value out of range [0-59]" in out
    assert "expected 5 or 6 fields" in out
    assert "加载定时任务失败: {'interval'" in out
    assert "Spider 'no_such_spider' not found in registry" in out
    assert d.proc.poll() is None
    assert d.runs('pages_a') == []


# --------------------------------------------------------------------------- #
# 2. 多次运行的状态隔离
# --------------------------------------------------------------------------- #


def test_redis_dedup_persists_across_runs(workdir, site, daemons, redis_server):
    """auto + Redis：去重指纹跨运行保留（第二轮起详情页全部被过滤），连接池不报跨事件循环错误（STAB-06）"""
    proj = _project(
        workdir,
        site,
        "cron_redis",
        _jobs(
            {'spider': 'pages_a', 'interval': {'seconds': 2}},
            {'spider': 'pages_b', 'interval': {'seconds': 3}},
        ),
        redis_port=redis_server.port,
    )
    before = site.count('/item/a/')  # 站点为会话共享，按增量核对
    d = _start(daemons, proj)
    assert d.wait_for(
        lambda: len(d.runs('pages_a')) >= 4 and len(d.runs('pages_b')) >= 3, 30
    ), d.output()[-3000:]
    a_runs = d.runs('pages_a')
    assert a_runs[0]['stats'].get('item_successful_count') == 5
    for r in a_runs[1:]:
        assert not r['stats'].get('item_successful_count'), r['stats']
        assert r['stats'].get('AioRedisFilter/filtered_count') == 5, r['stats']
    assert site.count('/item/a/') - before == 5  # 每个详情页只抓过一次
    out = d.output()
    assert "attached to a different loop" not in out
    assert "Queue type: redis" in out or "redis" in out.lower()
    keys = redis_server.cli('keys', '*dedup*')
    assert 'pages_a' in keys and 'pages_b' in keys


def test_repeated_runs_do_not_leak_fds_threads_memory(workdir, site, daemons):
    """同一守护进程内反复运行同一爬虫与不同爬虫约 20 轮：FD / 线程 / TCP 连接 / RSS 不持续增长"""
    proj = _project(
        workdir,
        site,
        "cron_leak",
        _jobs(
            {'spider': 'pages_a', 'interval': {'seconds': 1}},
            {'spider': 'pages_b', 'interval': {'seconds': 2}},
        ),
    )
    d = _start(daemons, proj)
    assert d.wait_for(lambda: len(d.runs()) >= 24, 45), d.output()[-3000:]
    runs = d.runs()
    head, tail = runs[2:7], runs[-5:]
    assert max(r['fds'] for r in tail) <= max(r['fds'] for r in head) + 3, [
        r['fds'] for r in runs
    ]

    # asyncio 默认线程池（asyncio_N）按需增长、有上限 min(32, CPU+4)，不计入；其他线程不得增长
    def other_threads(r):
        return len([n for n in r['thread_names'] if not n.startswith('asyncio_')])

    assert max(other_threads(r) for r in tail) <= max(other_threads(r) for r in head), [
        r['thread_names'] for r in tail
    ]
    assert max(r['threads'] for r in runs) <= 1 + min(32, (os.cpu_count() or 1) + 4)
    assert max(r['conns'] for r in tail) <= max(r['conns'] for r in head) + 3
    assert tail[-1]['rss_mb'] - head[0]['rss_mb'] < 15, [r['rss_mb'] for r in runs]
    # 日志文件只有一个（每轮重配日志不新建文件）
    assert len(os.listdir(os.path.join(proj, 'logs'))) == 1


def test_checkpoint_enabled_cleared_after_each_run(workdir, site, daemons):
    proj = _project(
        workdir,
        site,
        "cron_ckpt",
        "CHECKPOINT_ENABLED = True\n"
        + _jobs({'spider': 'pages_a', 'interval': {'seconds': 2}}),
    )
    d = _start(daemons, proj)
    assert d.wait_for(lambda: len(d.runs('pages_a')) >= 3, 25), d.output()[-3000:]
    assert {r['stats'].get('item_successful_count') for r in d.runs('pages_a')} == {5}
    out = d.output()
    assert out.count("Checkpoint cleared") >= 3


def test_notification_follows_spider_custom_settings(workdir, site, daemons):
    """STAB-10：同一守护进程内两个爬虫各用自己 custom_settings 里的 webhook，未配置的爬虫不发送"""
    proj = _project(
        workdir,
        site,
        "cron_notify",
        _jobs(
            {'spider': 'notify', 'interval': {'seconds': 2}},
            {'spider': 'notify2', 'interval': {'seconds': 3}},
            {'spider': 'notify_off', 'interval': {'seconds': 2}},
        ),
    )
    before = len(site.hooks_for('/hook/'))
    d = _start(daemons, proj)
    assert d.wait_for(
        lambda: (
            len(d.runs('notify')) >= 2
            and len(d.runs('notify2')) >= 2
            and len(d.runs('notify_off')) >= 2
        ),
        30,
    ), d.output()[-3000:]
    hooks = site.hooks_for('/hook/')[before:]
    runs_n = {r['run'] for r in d.runs('notify')}
    runs_n2 = {r['run'] for r in d.runs('notify2')}
    by_path = {}
    for h in hooks:
        run_id = h['body']['text']['content'].split('\n')[-1]
        by_path.setdefault(h['path'], set()).add(run_id)
    assert by_path.get('/hook/dingtalk/notify', set()) <= runs_n
    assert by_path.get('/hook/dingtalk/notify2', set()) <= runs_n2
    assert len(by_path.get('/hook/dingtalk/notify', ())) >= 2
    assert len(by_path.get('/hook/dingtalk/notify2', ())) >= 2
    assert set(by_path) <= {'/hook/dingtalk/notify', '/hook/dingtalk/notify2'}


# --------------------------------------------------------------------------- #
# 3. 重叠与并发
# --------------------------------------------------------------------------- #


def test_same_job_never_overlaps(workdir, site, daemons):
    """任务时长（4s）超过间隔（1s）：同一任务不并发，结束后立即补跑一次（不排队累积）"""
    proj = _project(
        workdir,
        site,
        "cron_overlap",
        "SCN_SLOW_MS = 4000\n" + _jobs({'spider': 'slow', 'interval': {'seconds': 1}}),
    )
    d = _start(daemons, proj)
    assert d.wait_for(lambda: len(d.runs('slow')) >= 3, 30), d.output()[-3000:]
    runs = sorted(d.runs('slow'), key=lambda r: r['t0'])
    for a, b in zip(runs, runs[1:]):
        assert b['t0'] >= a['t1'] - 0.05, (a, b)
        assert b['t0'] - a['t1'] < 1.5


def test_max_concurrent_limits_running_spiders(workdir, site, daemons):
    proj = _project(
        workdir,
        site,
        "cron_conc",
        "SCN_SLOW_MS = 3000\nCRON_MAX_CONCURRENT = 1\n"
        + _jobs(
            {'spider': 'slow', 'interval': {'seconds': 1}},
            {'spider': 'slow2', 'interval': {'seconds': 1}},
        ),
    )
    d = _start(daemons, proj)
    assert d.wait_for(lambda: len(d.runs()) >= 4, 30), d.output()[-3000:]
    runs = sorted(d.runs(), key=lambda r: r['t0'])
    for a, b in zip(runs, runs[1:]):
        assert b['t0'] >= a['t1'] - 0.05, "CRON_MAX_CONCURRENT=1 时出现了并发运行"
    assert "最大并发爬虫数: 1" in d.output()


# --------------------------------------------------------------------------- #
# 4. 失败与重试
# --------------------------------------------------------------------------- #


def test_failures_are_retried_and_daemon_survives(workdir, site, daemons):
    """start_requests 抛错按 max_retries 重试（每次触发共 1+2 次）；回调抛错 / 站点不可达不影响守护进程"""
    proj = _project(
        workdir,
        site,
        "cron_fail",
        _jobs(
            {
                'spider': 'boom',
                'interval': {'seconds': 3},
                'max_retries': 2,
                'retry_delay': 1,
            },
            {'spider': 'parse_err', 'interval': {'seconds': 2}},
            {'spider': 'unreach', 'interval': {'seconds': 2}},
        )
        + "DOWNLOAD_TIMEOUT = 2\nMAX_RETRY_TIMES = 0\n",
    )
    d = _start(daemons, proj)

    def boom_calls():
        p = os.path.join(proj, 'out', 'boom_calls.jsonl')
        return sum(1 for _ in open(p)) if os.path.exists(p) else 0

    assert d.wait_for(lambda: boom_calls() >= 6 and len(d.runs('unreach')) >= 2, 40), (
        d.output()[-3000:]
    )
    out = d.output()
    assert "任务 boom 将在 1 秒后重试 (第 1/2 次)" in out
    assert "任务 boom 已达到最大重试次数 (2)，不再重试" in out
    assert "boom in start_requests" in out
    assert len(d.runs('parse_err')) >= 2
    assert all(
        r['stats'].get('spider_exceptions/count') == 1 for r in d.runs('parse_err')
    )
    assert d.proc.poll() is None


# --------------------------------------------------------------------------- #
# 5. 信号与关闭（CRON-01 / CRON-06）
# --------------------------------------------------------------------------- #


def test_sigterm_before_first_job_exits_cleanly(workdir, site, daemons):
    proj = _project(
        workdir,
        site,
        "cron_sig_a",
        _jobs({'spider': 'pages_a', 'interval': {'seconds': 60}}),
    )
    d = _start(daemons, proj)
    assert d.wait_for(lambda: "资源监控未启用" in d.output(), 20)
    d.signal(signal.SIGTERM)
    assert d.wait_exit(15) == 0
    out = d.output()
    assert "定时任务调度器已停止" in out
    assert d.children() == []


@pytest.mark.parametrize(
    "sig", [signal.SIGTERM, signal.SIGINT], ids=["SIGTERM", "SIGINT"]
)
def test_signal_after_first_job_stops_daemon(workdir, site, daemons, sig):
    """CRON-01：任务运行过之后信号仍由守护进程处理（爬虫不再覆盖守护进程的信号处理器）"""
    proj = _project(
        workdir,
        site,
        "cron_sig_b",
        _jobs({'spider': 'pages_a', 'interval': {'seconds': 2}}),
    )
    d = _start(daemons, proj)
    assert d.wait_for(lambda: len(d.runs('pages_a')) >= 2, 20)
    time.sleep(0.5)
    d.signal(sig)
    assert d.wait_exit(15) == 0, "收到信号 15 秒后守护进程仍在运行"
    out = d.output()
    assert "准备停止调度器" in out
    assert "定时任务调度器已停止" in out
    assert "Redis连接池已清理" in out
    assert d.children() == []


def test_sigterm_waits_for_running_job(workdir, site, daemons):
    """CRON-06：收到信号后不再调度新任务，等待运行中的任务正常完成、清理连接池后以 0 退出"""
    proj = _project(
        workdir,
        site,
        "cron_graceful",
        "SCN_SLOW_MS = 5000\n" + _jobs({'spider': 'slow', 'interval': {'seconds': 1}}),
    )
    d = _start(daemons, proj)
    assert d.wait_for(lambda: "调度任务: slow" in d.output(), 20)
    time.sleep(1.5)
    t_sig = time.time()
    d.signal(signal.SIGTERM)
    assert d.wait_exit(20) == 0, d.output()[-3000:]
    runs = d.runs('slow')
    assert len(runs) == 1, runs
    assert runs[0]['reason'] == 'finished'
    assert runs[0]['t1'] > t_sig + 2  # 确实等到了任务完成（约 5 秒）
    out = d.output()
    assert "等待 1 个运行中的任务完成" in out
    assert "所有任务已完成" in out
    assert out.count("调度任务: slow") == 1
    assert "Redis连接池已清理" in out
    assert "定时任务调度器已停止" in out


def test_sigterm_grace_timeout_stops_job_with_shutdown(workdir, site, daemons):
    """CRON-06：等待超过 SCHEDULER_GRACEFUL_SHUTDOWN_TIMEOUT 后任务以 shutdown 结束（在途请求写回检查点）"""
    proj = _project(
        workdir,
        site,
        "cron_grace_tmo",
        "SCN_SLOW_MS = 20000\nDOWNLOAD_TIMEOUT = 30\n"
        "CHECKPOINT_ENABLED = True\nCHECKPOINT_SAVE_ON_SIGNAL = True\n"
        "SCHEDULER_GRACEFUL_SHUTDOWN_TIMEOUT = 2\n"
        + _jobs({'spider': 'slow', 'interval': {'seconds': 1}}),
    )
    d = _start(daemons, proj)
    assert d.wait_for(lambda: "调度任务: slow" in d.output(), 20)
    time.sleep(1)
    t_sig = time.time()
    d.signal(signal.SIGTERM)
    assert d.wait_exit(15) == 0, d.output()[-3000:]
    assert time.time() - t_sig < 10
    runs = d.runs('slow')
    assert len(runs) == 1 and runs[0]['reason'] == 'shutdown', runs
    out = d.output()
    assert "未能在 2 秒内完成，正在停止" in out
    assert "Checkpoint saved: 1 pending requests" in out
    assert "定时任务被中断（调度器停止）: slow" in out
    assert "定时任务完成: slow" not in out
    assert "定时任务调度器已停止" in out


def test_second_signal_forces_exit(workdir, site, daemons):
    proj = _project(
        workdir,
        site,
        "cron_sig_force",
        "SCN_SLOW_MS = 20000\nDOWNLOAD_TIMEOUT = 30\n"
        + _jobs({'spider': 'slow', 'interval': {'seconds': 1}}),
    )
    d = _start(daemons, proj)
    assert d.wait_for(lambda: "调度任务: slow" in d.output(), 20)
    time.sleep(1)
    d.signal(signal.SIGTERM)
    assert d.wait_for(lambda: "等待 1 个运行中的任务完成" in d.output(), 5)
    assert d.proc.poll() is None  # 第一次信号：仍在等待任务完成（默认最多 60 秒）
    t_sig = time.time()
    d.signal(signal.SIGTERM)
    assert d.wait_exit(5) == 1
    assert time.time() - t_sig < 5
    assert "强制退出" in d.output()


# --------------------------------------------------------------------------- #
# 6. 超时、日志与任务配置（CRON-02 ~ CRON-05）
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("legacy", [False, True], ids=["runtime", "legacy"])
def test_job_timeout_terminates_spider(workdir, site, daemons, legacy):
    """CRON-02：CRON_JOB_TIMEOUT=4，页面 20 秒才响应（另有请求在并发槽前等待、下载允许重试）：
    每次运行在 4 秒 + 收尾内以 shutdown 结束；重试同样受超时约束；之后正常触发下一次"""
    proj = _project(
        workdir,
        site,
        "cron_tmo",
        f"LEGACY_ENGINE = {legacy}\n"
        "SCN_SLOW_MS = 20000\nSCN_SLOW_N = 3\nCONCURRENCY = 1\n"
        "DOWNLOAD_TIMEOUT = 15\nMAX_RETRY_TIMES = 3\nCRON_JOB_TIMEOUT = 4\n"
        + _jobs(
            {
                'spider': 'slow_many',
                'interval': {'seconds': 1},
                'max_retries': 1,
                'retry_delay': 1,
            }
        ),
    )
    d = _start(daemons, proj)
    assert d.wait_for(lambda: len(d.runs('slow_many')) >= 3, 45), d.output()[-3000:]
    runs = d.runs('slow_many')
    for r in runs:
        assert r['reason'] == 'shutdown', r
        assert r['t1'] - r['t0'] < 4 + 3, r
        assert not r['stats'].get('item_successful_count'), r['stats']
    out = d.output()
    assert out.count("定时任务超时: slow_many (超时时间: 4秒)") >= 3
    assert "任务 slow_many 将在 1 秒后重试 (第 1/1 次)" in out
    assert "任务 slow_many 已达到最大重试次数 (1)，不再重试" in out
    assert out.count("调度任务: slow_many") >= 2  # 超时后照常触发下一次
    assert "强制取消" not in out
    # 被停止的运行不泄漏连接 / FD
    assert runs[-1]['fds'] <= runs[0]['fds'] + 3, [r['fds'] for r in runs]
    assert d.proc.poll() is None


def test_project_log_level_kept_after_job(workdir, site, daemons):
    """CRON-03：任务运行后项目的 LOG_LEVEL 仍然生效"""
    proj = _project(
        workdir,
        site,
        "cron_loglvl",
        "LOG_LEVEL = 'WARNING'\n"
        + _jobs({'spider': 'pages_a', 'interval': {'seconds': 2}}),
    )
    d = _start(daemons, proj)
    assert d.wait_for(lambda: len(d.runs('pages_a')) >= 2, 20)
    assert " - INFO: " not in d.output()
    assert " - INFO: " not in d.project_log()


def test_never_firing_job_does_not_crash_daemon(workdir, site, daemons):
    """CRON-04：interval 键写错 / 非正数、无触发器、永远匹配不到的 cron：报错并跳过，其他任务照常"""
    proj = _project(
        workdir,
        site,
        "cron_inf",
        _jobs(
            {'spider': 'slow', 'interval': {'second': 2}},
            {'spider': 'slow', 'interval': {'seconds': 0}},
            {'spider': 'slow', 'interval': {'seconds': -5}},
            {'spider': 'slow'},
            {'spider': 'slow', 'cron': '0 0 30 2 *'},
            {'spider': 'pages_a', 'interval': {'seconds': 2}},
        ),
    )
    d = _start(daemons, proj)
    assert d.wait_for(lambda: len(d.runs('pages_a')) >= 2, 20), d.output()[-2000:]
    out = d.output()
    assert "interval 含未知键 ['second']" in out
    assert "interval 合计必须大于 0 秒" in out
    assert "interval 的 seconds 必须是非负数" in out
    assert out.count("任务永远不会触发") == 2
    assert "共加载 1 个定时任务" in out
    assert d.runs('slow') == []
    assert d.proc.poll() is None


def test_two_jobs_for_same_spider_both_run(workdir, site, daemons):
    """CRON-05：同一爬虫的多个任务都加载、各用自己的 settings 覆盖运行，且不同时运行"""
    proj = _project(
        workdir,
        site,
        "cron_dup",
        "SCN_SLOW_MS = 1500\n"
        + _jobs(
            {'spider': 'slow', 'interval': {'seconds': 1}, 'args': {'SCN_JOB': 'j1'}},
            {'spider': 'slow', 'cron': '* * * * * *', 'args': {'SCN_JOB': 'j2'}},
        ),
    )
    d = _start(daemons, proj)
    assert d.wait_for(
        lambda: (
            {r['job'] for r in d.runs('slow')} == {'j1', 'j2'}
            and len(d.runs('slow')) >= 4
        ),
        30,
    ), d.output()[-3000:]
    out = d.output()
    assert "共加载 2 个定时任务" in out
    assert "爬虫 slow 配置了 2 个定时任务，它们不会同时运行" in out
    runs = sorted(d.runs('slow'), key=lambda r: r['t0'])
    for a, b in zip(runs, runs[1:]):
        assert b['t0'] >= a['t1'] - 0.05, (a, b)


# --------------------------------------------------------------------------- #
# 7. 配置兼容
# --------------------------------------------------------------------------- #


def test_deprecated_scheduler_names_still_work(workdir, site, daemons):
    """1.7 写法 SCHEDULER_ENABLED / SCHEDULER_JOBS / SCHEDULER_MAX_CONCURRENT：告警且仍生效"""
    proj = _project(
        workdir,
        site,
        "cron_legacy",
        "del CRON_ENABLED, CRON_JOBS\n"
        "SCHEDULER_ENABLED = True\n"
        "SCHEDULER_JOBS = [{'spider': 'pages_a', 'interval': {'seconds': 2}}]\n"
        "SCHEDULER_MAX_CONCURRENT = 2\n",
        cron_enabled=False,
    )
    d = _start(daemons, proj)
    assert d.wait_for(lambda: len(d.runs('pages_a')) >= 1, 20), d.output()[-3000:]
    out = d.output()
    for old, new in (
        ("SCHEDULER_ENABLED", "CRON_ENABLED"),
        ("SCHEDULER_JOBS", "CRON_JOBS"),
        ("SCHEDULER_MAX_CONCURRENT", "CRON_MAX_CONCURRENT"),
    ):
        assert f"配置项 {old} 已更名为 {new}" in out
    assert "最大并发爬虫数: 2" in out
