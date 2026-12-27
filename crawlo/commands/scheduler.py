"""
调度器核心模块（从 scheduling/daemon/scheduler.py + scheduling/__init__.py 的
start_scheduler 合并迁移到 commands/scheduler.py）
"""

import asyncio
import logging
import math
import os
import signal
import time
from datetime import datetime
from typing import Any, Dict, Optional

from crawlo.logging import get_logger
from crawlo.commands.job import ScheduledJob
from crawlo.commands.registry import JobRegistry
from crawlo.commands.job_executor import (
    JobExecutor,
)  # L1 commands 层上提，消除 L4→L2 反向依赖
from crawlo.commands.cleanup import ResourceCleanup
from crawlo.utils.parsing import format_duration

_INTERVAL_UNITS = {'seconds': 1, 'minutes': 60, 'hours': 3600, 'days': 86400}


def _validate_interval(interval) -> None:
    """校验 interval 配置（CRON-04）：只允许 seconds / minutes / hours / days，值为非负数，合计大于 0"""
    if interval is None:
        return
    if not isinstance(interval, dict):
        raise ValueError(
            f"interval 必须是 dict（如 {{'seconds': 30}}），实际为 {interval!r}"
        )
    unknown = sorted(str(k) for k in interval if k not in _INTERVAL_UNITS)
    if unknown:
        raise ValueError(
            f"interval 含未知键 {unknown}，可用的键: seconds / minutes / hours / days"
        )
    total = 0.0
    for key, value in interval.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
            raise ValueError(f"interval 的 {key} 必须是非负数，实际为 {value!r}")
        total += value * _INTERVAL_UNITS[key]
    if total <= 0:
        raise ValueError(f"interval 合计必须大于 0 秒，实际为 {interval!r}")


class SchedulerDaemon:
    """定时任务守护进程"""

    def __init__(self, settings):
        from crawlo.utils.resource_manager import ResourceManager

        self.settings = settings
        self.running = False
        self._started = False
        self._stop_task: Optional[asyncio.Future] = None
        self._registry = JobRegistry()
        self._sorted_jobs: list = []
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.logger = get_logger("SchedulerDaemon")

        # 资源管理
        self._resource_manager = ResourceManager(name="scheduler_daemon")

        # 任务执行器
        self._executor: Optional[JobExecutor] = None
        self._cleanup = ResourceCleanup(self.logger)

        # 监控统计
        self._stats: Dict[str, Any] = {
            'total_executions': 0,
            'successful_executions': 0,
            'failed_executions': 0,
            'job_stats': {},
        }

        # 资源监控
        self._resource_monitor_task: Optional[asyncio.Task] = None
        self._resource_check_interval = self.settings.get_int(
            'CRON_RESOURCE_CHECK_INTERVAL', 300
        )
        self._resource_monitor_enabled = self.settings.get_bool(
            'CRON_RESOURCE_MONITOR_ENABLED', True
        )
        self._resource_leak_threshold = self.settings.get_int(
            'CRON_RESOURCE_LEAK_THRESHOLD', 3600
        )

        # 从配置加载定时任务
        self._load_jobs_from_settings()

    def _load_jobs_from_settings(self):
        """从配置加载定时任务"""
        if not self.settings.get_bool('CRON_ENABLED', False):
            return

        scheduler_jobs = self.settings.get('CRON_JOBS') or []
        for job_config in scheduler_jobs:
            if job_config.get('enabled', True):
                try:
                    _validate_interval(job_config.get('interval'))
                    job = ScheduledJob(
                        spider_name=job_config['spider'],
                        cron=job_config.get('cron'),
                        interval=job_config.get('interval'),
                        args=job_config.get('args', {}),
                        priority=job_config.get('priority', 0),
                        max_retries=job_config.get('max_retries', 0),
                        retry_delay=job_config.get('retry_delay', 60),
                        timeout=job_config.get('timeout'),
                    )
                    # CRON-04：永不触发的任务（无 cron / interval、永远匹配不到的 cron）报错并跳过，
                    # 此前下次时间为 inf，启动汇总 format_duration(inf) 抛错使守护进程退出
                    if not math.isfinite(job.next_execution_time):
                        raise ValueError(
                            "任务永远不会触发（需要 cron 或 interval；"
                            "cron 表达式在 8 年内没有匹配的时间）"
                        )
                    self._registry.register_job(job)
                    self._stats['job_stats'].setdefault(
                        job.spider_name,
                        {
                            'total': 0,
                            'successful': 0,
                            'failed': 0,
                            'last_execution': None,
                            'last_success': None,
                            'last_failure': None,
                        },
                    )
                except Exception as e:
                    self.logger.error(f"加载定时任务失败: {job_config}, 错误: {e}")

        # 按优先级预排序，供 _check_and_execute_jobs 和 jobs 属性使用
        self._sorted_jobs = sorted(
            self._registry.get_all_jobs(), key=lambda j: j.priority
        )

        # 打印任务汇总信息
        if self._sorted_jobs:
            self.logger.info(f"共加载 {len(self._sorted_jobs)} 个定时任务:")
            for job in self._sorted_jobs:
                cron_expr = job.cron or f"每 {job.interval}s"

                # 解析下次执行时间
                try:
                    next_time_str = datetime.fromtimestamp(
                        job.next_execution_time
                    ).strftime('%Y-%m-%d %H:%M:%S')
                except (OSError, OverflowError, ValueError):
                    next_time_str = "N/A"

                time_diff = job.next_execution_time - time.time()
                if time_diff > 0:
                    remaining = format_duration(time_diff)
                    self.logger.info(
                        f"  {job.spider_name} [{cron_expr}] 下次: {next_time_str} (剩余: {remaining})"
                    )
                else:
                    self.logger.info(
                        f"  {job.spider_name} [{cron_expr}] 下次: {next_time_str} (即将执行)"
                    )

        # CRON-05：同一爬虫可配置多个任务（如不同触发时间、不同 settings 覆盖）；同一爬虫的
        # 任务不会同时运行（共用队列 / 去重键），到点时另一个仍在运行则等其结束后再启动
        counts: Dict[str, int] = {}
        for job in self._sorted_jobs:
            counts[job.spider_name] = counts.get(job.spider_name, 0) + 1
        for spider_name, count in counts.items():
            if count > 1:
                self.logger.info(
                    f"爬虫 {spider_name} 配置了 {count} 个定时任务，它们不会同时运行"
                )

    async def start(self):
        """启动调度守护进程"""
        if self.running:
            self.logger.warning("调度器已在运行中")
            return

        self.running = True
        self._started = True

        # 初始化执行器
        self._executor = JobExecutor(self.settings, self._stats, self.logger)
        self._executor.init_concurrency()
        # 兼容：若 start() 之前已通过 daemon._semaphore = … 显式覆盖，则覆盖到 executor
        _shadow = getattr(self, '_semaphore_override_shadow', None)
        if _shadow is not None:
            self._executor._semaphore = _shadow

        # 设置信号处理器（CRON-01：改用 loop.add_signal_handler；定时任务触发的爬虫不再安装
        # 进程级处理器，信号始终由守护进程处理）
        self._install_signal_handlers()

        # 启动资源监控任务（如果启用）
        if self._resource_monitor_enabled:
            self._resource_monitor_task = asyncio.create_task(self._monitor_resources())
            self.logger.info(f"资源监控已启用 (间隔: {self._resource_check_interval}s)")
        else:
            self.logger.info("资源监控未启用")

        try:
            # 启动调度主循环
            await self._run_scheduler()
        finally:
            # CRON-06：主循环退出后在这里完成收尾（等待运行中的任务、清理连接池）再返回；
            # 此前收尾在信号处理器里 create_task，start() 返回后被 asyncio.run 取消
            try:
                await self.stop()
            finally:
                self._remove_signal_handlers()

    def _install_signal_handlers(self):
        self._signal_count = 0
        self._signal_loop = asyncio.get_running_loop()
        self._signal_fallback: Dict[int, Any] = {}
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                self._signal_loop.add_signal_handler(sig, self._on_signal, sig)
            except (NotImplementedError, RuntimeError, ValueError):
                # Windows 等不支持 add_signal_handler：退回 signal.signal，转到事件循环中处理
                loop = self._signal_loop

                def _fallback(signum, frame, _loop=loop):
                    _loop.call_soon_threadsafe(self._on_signal, signum)

                try:
                    self._signal_fallback[sig] = signal.signal(sig, _fallback)
                except (ValueError, OSError) as e:
                    self.logger.debug(f"无法注册信号处理器 {sig}: {e}")

    def _remove_signal_handlers(self):
        loop = getattr(self, '_signal_loop', None)
        if loop is None:
            return
        for sig in (signal.SIGINT, signal.SIGTERM):
            if sig in self._signal_fallback:
                try:
                    signal.signal(sig, self._signal_fallback[sig])
                except (ValueError, OSError, TypeError):
                    pass
                continue
            try:
                loop.remove_signal_handler(sig)
            except (NotImplementedError, RuntimeError, ValueError):
                pass
        self._signal_loop = None

    def _on_signal(self, signum):
        """第一次信号：停止调度并收尾（等待运行中的任务，见 stop）；第二次：立即强制退出"""
        self._signal_count += 1
        if self._signal_count == 1:
            self.logger.info(
                f"收到信号 {int(signum)}，准备停止调度器（再次发送信号将强制退出）"
            )
            self.running = False
            return
        self.logger.warning(f"再次收到信号 {int(signum)}，强制退出")
        handlers = list(logging.root.handlers) + list(
            getattr(self.logger, 'handlers', [])
        )
        for handler in handlers:
            try:
                handler.flush()
            except (OSError, ValueError):
                pass
        os._exit(1)

    async def _run_scheduler(self):
        """调度主循环 — 按最近任务时间智能 sleep，避免忙轮询"""
        check_interval = self.settings.get_int('CRON_CHECK_INTERVAL', 1)

        self._ensure_executor_ready()
        self.logger.debug(f"调度器主循环启动，最大检查间隔: {check_interval} 秒")

        while self.running:
            try:
                now = time.time()
                min_next = self._get_min_next_execution_time()
                if min_next != float('inf'):
                    sleep_sec = min_next - now
                else:
                    sleep_sec = check_interval
                sleep_sec = max(0.1, min(sleep_sec, check_interval))
                await asyncio.sleep(sleep_sec)
                await self._check_and_execute_jobs()
            except Exception as e:
                self.logger.error(f"调度器运行错误: {e}")
                await asyncio.sleep(check_interval)

        self.logger.info("调度器主循环停止")

    def _get_min_next_execution_time(self):
        """获取所有任务中最近的下次执行时间"""
        if not self._sorted_jobs:
            return float('inf')
        return min(job.get_next_execution_time() for job in self._sorted_jobs)

    async def _check_and_execute_jobs(self):
        """检查并执行定时任务"""
        self._ensure_executor_ready()
        current_time = time.time()

        # 同一爬虫的多个任务不同时运行（CRON-05）
        busy = {job.spider_name for job in self._sorted_jobs if job.is_executing}
        for job in self._sorted_jobs:
            if not self.running:
                break
            if job.spider_name in busy:
                continue
            if job.should_execute(current_time):
                busy.add(job.spider_name)
                job.mark_execution_started()
                self.logger.info(f"调度任务: {job.spider_name}")

                # 使用执行器执行任务
                task = asyncio.create_task(self._executor.execute_with_semaphore(job))
                self._executor.add_task(task)

    async def _monitor_resources(self):
        """监控资源使用情况"""
        try:
            import psutil
        except ImportError:
            self.logger.warning("psutil 未安装，资源监控功能受限")
            return

        import gc

        while self.running:
            try:
                resource_stats = self._resource_manager.get_stats()
                active_resources = resource_stats.get('active_resources', 0)
                active_by_type = resource_stats.get('active_by_type', {})

                # 检测资源泄露
                leaks = self._resource_manager.detect_leaks(
                    max_lifetime=self._resource_leak_threshold
                )
                if leaks:
                    self.logger.warning(f"检测到 {len(leaks)} 个潜在资源泄露")
                    for leak in leaks[:5]:
                        self.logger.warning(
                            f"  - {leak.name} (生命周期: {leak.get_lifetime():.2f}s)"
                        )
                    if len(leaks) > 5:
                        self.logger.warning(
                            f"  ... 还有 {len(leaks) - 5} 个潜在资源泄露未显示"
                        )

                # 获取系统资源使用情况
                process = psutil.Process()
                memory_info = process.memory_info()
                memory_mb = memory_info.rss / 1024 / 1024
                cpu_percent = process.cpu_percent(interval=1)

                self.logger.debug(
                    f"资源监控 - 活跃资源: {active_resources}, "
                    f"内存: {memory_mb:.2f}MB, CPU: {cpu_percent:.1f}%"
                )

                if active_by_type:
                    type_str = ", ".join(
                        [f"{k}: {v}" for k, v in active_by_type.items()]
                    )
                    self.logger.debug(f"资源类型分布 - {type_str}")

                # 执行垃圾回收
                collected = gc.collect()
                self.logger.debug(f"垃圾回收完成 - 回收对象数: {collected}")

                await asyncio.sleep(self._resource_check_interval)

            except asyncio.CancelledError:
                self.logger.info("资源监控任务被取消")
                break
            except Exception as e:
                self.logger.error(f"资源监控错误: {e}")
                import traceback

                traceback.print_exc()
                await asyncio.sleep(self._resource_check_interval)

    async def stop(self):
        """停止调度守护进程：停止调度，等待运行中的任务（至多 SCHEDULER_GRACEFUL_SHUTDOWN_TIMEOUT 秒，
        超时后让任务以 shutdown 结束），再清理资源与连接池。可重复调用，并发调用者等待同一次收尾"""
        if not (self.running or self._started or self._stop_task):
            return  # 从未启动
        self.running = False
        if self._stop_task is None:
            self._stop_task = asyncio.ensure_future(self._do_stop())
        await asyncio.shield(self._stop_task)

    async def _do_stop(self):
        self.logger.info("正在停止定时任务调度器...")

        # 执行资源清理
        await self._cleanup.cleanup_all(
            self._resource_manager,
            self._resource_monitor_task,
            self._executor.running_tasks if self._executor else set(),
            timeout=self.settings.get_float('SCHEDULER_GRACEFUL_SHUTDOWN_TIMEOUT', 60),
            executor=self._executor,
        )

        self.logger.info("定时任务调度器已停止")

    @property
    def jobs(self):
        """获取所有定时任务（按优先级排序）"""
        return self._sorted_jobs

    @property
    def running_tasks(self):
        """获取运行中的任务集合"""
        return self._executor.running_tasks if self._executor else set()

    def _ensure_executor_ready(self):
        """懒初始化 executor（兼容旧调用方不调用 start()，直接 running=True + _run_scheduler()）。

        将 semaphore/executor 的构造从 __init__ 下沉到 start()，本方法补上非 start() 路径。
        如果调用方之前用 setter 显式设置了 ``daemon._semaphore = Semaphore(n)``，这里会把 shadow 值
        覆盖到新建 executor 的 _semaphore（跳过 init_concurrency 的默认值）。
        """
        if self._executor is None:
            self._executor = JobExecutor(self.settings, self._stats, self.logger)
            _shadow = getattr(self, '_semaphore_override_shadow', None)
            if _shadow is None:
                self._executor.init_concurrency()
            else:
                self._executor._semaphore = _shadow

    @property
    def _semaphore(self):
        """获取信号量（兼容性属性，实际存储于 JobExecutor._semaphore）。

        行为：
        - 若 executor 已构造（start() 或 _ensure_executor_ready() 后）→ 返回 executor._semaphore
        - 若显式 set 过 override → 返回 shadow semaphore
        - 否则返回 None（保持旧 ``__init__`` 之后还未启动阶段 == None 的语义）
        """
        if self._executor is not None:
            return self._executor._semaphore
        return getattr(self, '_semaphore_override_shadow', None)

    @_semaphore.setter
    def _semaphore(self, value: asyncio.Semaphore):
        """设置信号量（兼容旧测试在 daemon.start() 之前直接赋值的场景）。

        - 若 executor 已构造 → 直接写入 executor._semaphore，替换其 init_concurrency 默认值
        - 若 executor 尚未构造 → 暂存于 shadow 字段，start() 构造 executor 后同步覆盖
        """
        if self._executor is not None:
            self._executor._semaphore = value
        else:
            self._semaphore_override_shadow = value

    def get_stats(self) -> Dict[str, Any]:
        """获取统计信息"""
        return self._stats.copy()


def start_scheduler(project_root: str = None):
    """启动定时任务调度器

    Args:
        project_root: 项目根目录路径

    Returns:
        未启用定时任务（CRON_ENABLED 不为 True）时返回 False，否则运行到守护进程停止后返回 True
    """
    import os
    import time
    import asyncio
    from datetime import datetime

    from crawlo.commands._project import load_settings_optional
    from crawlo.logging import configure_logging, get_logger

    # 指定项目根目录时先切换过去，再加载一次项目 settings（CLI-02：此前先按当前目录
    # 加载一次用于配置日志、切换目录后再加载一次，两次可能不是同一个项目）
    if project_root:
        project_root = os.path.abspath(project_root)
        if not os.path.isdir(project_root):
            raise RuntimeError(f"项目目录不存在: {project_root}")
        os.chdir(project_root)

    _, settings = load_settings_optional()
    try:
        configure_logging(settings)
    except Exception:
        configure_logging()

    logger = get_logger("SchedulerStarter")
    if project_root:
        logger.info(f"切换到项目目录: {project_root}")

    if not settings.get_bool('CRON_ENABLED', False):
        logger.info("定时任务未启用，如需启用请在配置中设置 CRON_ENABLED = True")
        return False

    # 初始化调度器（加载任务配置）
    daemon = SchedulerDaemon(settings)

    # 打印启动概览
    logger.info(
        f"调度器启动 - 时间: {datetime.fromtimestamp(time.time()).strftime('%Y-%m-%d %H:%M:%S')}, 任务数: {len(daemon.jobs)}"
    )

    try:
        asyncio.run(daemon.start())
    except KeyboardInterrupt:
        logger.info("接收到中断信号，正在停止调度器...")
    except Exception as e:
        logger.error(f"调度器运行出错: {e}")
        import traceback

        logger.debug(f"详细错误信息:\n{traceback.format_exc()}")
    return True
