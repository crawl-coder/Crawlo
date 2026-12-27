"""复现：即使绕开 CRON-01（屏蔽 CrawlerProcess 的信号处理器），SIGTERM 时正在运行的任务也得不到
ResourceCleanup._wait_for_tasks 承诺的 30 秒收尾——stop() 是信号处理器里 create_task 出来的，
主循环 ≤1s 后退出、start() 返回，asyncio.run 随即取消所有剩余任务（含 stop 本身与运行中的任务）。

用法: python repro_graceful.py
"""
import os, signal, sys, threading, time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..')))
from tests.scenarios.scheduling._cron_harness import Site, closed_port, make_project

site = Site().start()
proj = make_project(os.environ.get('CRON_REPRO_DIR', '/tmp/rt_cron') + '/projects', 'p_graceful_x', site, closed_port(exclude=(site.port,)),
                    "SCN_SLOW_MS = 8000\nCRON_JOBS = [{'spider': 'slow', 'interval': {'seconds': 1}}]\n")
sys.path.insert(0, proj)

from crawlo.utils.concurrency import process_utils

process_utils.ProcessSignalHandler.setup_signal_handlers = lambda self: None  # 绕开 CRON-01

from crawlo.commands.scheduler import start_scheduler

t0 = time.time()


def killer():
    time.sleep(4)
    print(f'>>> SIGTERM at {time.time()-t0:.1f}s（slow 任务约在 1s 开始、9s 结束）', flush=True)
    os.kill(os.getpid(), signal.SIGTERM)


threading.Thread(target=killer, daemon=True).start()
start_scheduler(proj)
print(f'>>> start_scheduler returned at {time.time()-t0:.1f}s', flush=True)
runs = os.path.join(proj, 'out', 'runs.jsonl')
print('>>> 完成的运行记录数:', sum(1 for _ in open(runs)) if os.path.exists(runs) else 0)
site.stop()
