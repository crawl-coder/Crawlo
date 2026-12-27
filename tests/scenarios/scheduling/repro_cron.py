"""定时任务手工复现脚本（不被 pytest 收集）

用法: python tests/scenarios/scheduling/repro_cron.py <场景名>
在 $CRON_REPRO_DIR（默认 /tmp/rt_cron）下用 crawlo startproject 生成项目、起本地站点（19400-19449），
运行 crawlo schedule 并打印每轮运行记录、站点访问计数与守护进程输出。环境变量 TAIL / DUR / REDIS 见各场景。
场景: basic sigterm_before_first sigterm_idle sigint_idle sigterm_running sigint_running overlap maxconc
      timeout timeout_job fail redis_dedup checkpoint checkpoint_timeout notify leak deprecated loglevel
      monitor sametwice runschedule nojobs badcron defaultjobs
"""
import os, sys, time, json, signal
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..')))
from tests.scenarios.scheduling._cron_harness import *  # noqa: F401,F403

BASE = os.environ.get('CRON_REPRO_DIR', '/tmp/rt_cron')


def show_runs(d, t0):
    for r in d.runs():
        st = r['stats']
        print(json.dumps({k: r.get(k) for k in ('spider', 'run', 'fds', 'threads', 'rss_mb', 'conns')}),
              't0=%.1f t1=%.1f' % (r['t0'] - t0, r['t1'] - t0),
              {k: v for k, v in st.items() if any(s in k for s in ('response', 'item', 'request_count', 'finish', 'dup', 'filter', 'exception', 'error'))})


def run(name, extra, dur, redis=False, sig=None, sig_at=None, mode='auto', wait_exit=40,
        args=("schedule",), keep_redis=None, after=None, cron_enabled=True):
    site = Site().start()
    rs = None
    try:
        if redis:
            rs = RedisServer(os.path.join(BASE, f'redis_{name}'), exclude=(site.port,)).start()
            rport = rs.port
        else:
            rport = closed_port(exclude=(site.port,))
        proj = make_project(os.path.join(BASE, 'projects'), f'p_{name}_x', site, rport, extra, mode=mode, cron_enabled=cron_enabled)
        d = Daemon(proj, args=args)
        t0 = time.time()
        if sig:
            time.sleep(sig_at)
            print(f'--- send {sig} at {time.time()-t0:.1f}s; children={d.children()}')
            d.signal(sig)
            code = d.wait_exit(wait_exit)
            print(f'--- exit code {code} after {time.time()-t0:.1f}s')
            if code is None:
                print('--- still alive; sending second signal')
                d.signal(sig)
                code = d.wait_exit(15)
                print('--- exit2', code, f'{time.time()-t0:.1f}s')
        else:
            code = d.wait_exit(dur)
            print('--- exit code', code)
        show_runs(d, t0)
        print('site counts', dict(site.counts))
        print('hooks', site.hooks)
        if rs:
            print('redis keys', rs.cli('keys', '*'))
        if after:
            after(d, site, rs)
        print('children after', d.children())
        d.kill()
        print('===== daemon output (tail) =====')
        print(d.output()[-int(os.environ.get('TAIL', 6000)):])
        return d
    finally:
        site.stop()
        if rs:
            rs.stop()


if __name__ == '__main__':
    sc = sys.argv[1]
    J_BASIC = "CRON_JOBS=[{'spider':'pages_a','cron':'*/5 * * * * *'},{'spider':'pages_b','interval':{'seconds':7}}]\n"
    if sc == 'basic':
        run('basic', J_BASIC, 32)
    elif sc == 'sigterm_before_first':
        run('sig0', "CRON_JOBS=[{'spider':'pages_a','interval':{'seconds':30}}]\n", 0, sig=signal.SIGTERM, sig_at=3)
    elif sc == 'sigterm_idle':
        run('sig1', "CRON_JOBS=[{'spider':'pages_a','interval':{'seconds':4}}]\n", 0, sig=signal.SIGTERM, sig_at=6)
    elif sc == 'sigint_idle':
        run('sig2', "CRON_JOBS=[{'spider':'pages_a','interval':{'seconds':4}}]\n", 0, sig=signal.SIGINT, sig_at=6)
    elif sc == 'sigterm_running':
        run('sig3', "SCN_SLOW_MS=10000\nCRON_JOBS=[{'spider':'slow','interval':{'seconds':2}}]\n", 0, sig=signal.SIGTERM, sig_at=5)
    elif sc == 'sigint_running':
        run('sig4', "SCN_SLOW_MS=10000\nCRON_JOBS=[{'spider':'slow','interval':{'seconds':2}}]\n", 0, sig=signal.SIGINT, sig_at=5)
    elif sc == 'overlap':
        # 任务 8s，间隔 2s：is_executing 互斥 → 不并发，结束后立即补一次
        run('overlap', "SCN_SLOW_MS=8000\nCRON_JOBS=[{'spider':'slow','interval':{'seconds':2}}]\n", 30)
    elif sc == 'maxconc':
        run('maxconc', "SCN_SLOW_MS=6000\nCRON_MAX_CONCURRENT=1\nCRON_JOBS=[{'spider':'slow','interval':{'seconds':2}},{'spider':'slow2','interval':{'seconds':2}},{'spider':'slow3','interval':{'seconds':2}}]\n", 25)
    elif sc == 'timeout':
        run('timeout', "SCN_SLOW_MS=20000\nCRON_JOB_TIMEOUT=4\nCRON_JOBS=[{'spider':'slow','interval':{'seconds':3}}]\n", int(os.environ.get('DUR',25)))
    elif sc == 'timeout_job':
        run('timeoutjob', "SCN_SLOW_MS=20000\nCRON_JOBS=[{'spider':'slow','interval':{'seconds':3},'timeout':3,'max_retries':1,'retry_delay':1}]\n", 30)
    elif sc == 'fail':
        run('fail', "CRON_JOBS=[{'spider':'boom','interval':{'seconds':4},'max_retries':2,'retry_delay':1},{'spider':'parse_err','interval':{'seconds':5}},{'spider':'unreach','interval':{'seconds':6}},{'spider':'nope','interval':{'seconds':5},'max_retries':1,'retry_delay':1}]\n", 30)
    elif sc == 'redis_dedup':
        run('rdedup', "CRON_JOBS=[{'spider':'pages_a','interval':{'seconds':3}},{'spider':'pages_b','interval':{'seconds':4}}]\n", 22, redis=True)
    elif sc == 'checkpoint':
        run('ckpt', "CHECKPOINT_ENABLED=True\nCRON_JOBS=[{'spider':'pages_a','interval':{'seconds':3}}]\n", 15,
            after=lambda d, s, r: os.system(f'find {d.project} -iname "*checkpoint*" -o -name "*.ckpt*" | head; ls -la {d.project}'))
    elif sc == 'checkpoint_timeout':
        run('ckpttmo', "CHECKPOINT_ENABLED=True\nSCN_SLOW_MS=20000\nCRON_JOBS=[{'spider':'slow','interval':{'seconds':3},'timeout':3}]\n", 16,
            after=lambda d, s, r: os.system(f'find {d.project} -iname "*checkpoint*" | head; find {d.project} -name "*.json" -newer {d.project}/crawlo.cfg | grep -v out | head'))
    elif sc == 'notify':
        run('notify', "CRON_JOBS=[{'spider':'notify','interval':{'seconds':3}},{'spider':'notify2','interval':{'seconds':4}},{'spider':'notify_off','interval':{'seconds':5}}]\n", 16,
            after=lambda d, s, r: os.system(f'cat {d.project}/out/notify.jsonl'))
    elif sc == 'leak':
        run('leak', "CRON_JOBS=[{'spider':'pages_a','interval':{'seconds':2}},{'spider':'pages_b','interval':{'seconds':3}}]\n", int(os.environ.get('DUR', 60)), redis=bool(os.environ.get('REDIS')))
    elif sc == 'deprecated':
        run("depr", "del CRON_ENABLED, CRON_JOBS\nSCHEDULER_ENABLED=True\nSCHEDULER_JOBS=[{'spider':'pages_a','interval':{'seconds':3}}]\nSCHEDULER_MAX_CONCURRENT=2\nSCHEDULER_CHECK_INTERVAL=1\n", 9, cron_enabled=False)
    elif sc == 'loglevel':
        run('loglvl', "LOG_LEVEL='WARNING'\nCRON_JOBS=[{'spider':'pages_a','interval':{'seconds':3}}]\n", 10)
    elif sc == 'monitor':
        run('monitor', "CRON_RESOURCE_MONITOR_ENABLED=True\nCRON_RESOURCE_CHECK_INTERVAL=2\nCRON_RESOURCE_LEAK_THRESHOLD=1\nLOG_LEVEL='DEBUG'\nCRON_JOBS=[{'spider':'pages_a','interval':{'seconds':3}}]\n", 10)
    elif sc == 'sametwice':
        run('same', "CRON_JOBS=[{'spider':'pages_a','interval':{'seconds':3}},{'spider':'pages_a','cron':'*/4 * * * * *','args':{'CONCURRENCY':2}}]\n", 12)
    elif sc == 'runschedule':
        run('runsch', "CRON_JOBS=[{'spider':'pages_a','interval':{'seconds':3}}]\n", 0, args=("run", "schedule"), sig=signal.SIGTERM, sig_at=2)
    elif sc == 'nojobs':
        run('nojobs', "CRON_JOBS=[]\n", 6)
    elif sc == 'badcron':
        run('badcron', "CRON_JOBS=[{'spider':'pages_a','cron':'61 * * * *'},{'spider':'pages_b','cron':'* * *'},{'interval':{'seconds':2}},{'spider':'slow','interval':{'second':2}}]\n", 6)
    elif sc == 'defaultjobs':
        run('defjobs', "del CRON_JOBS\n", 6)
