"""
任务执行器（从 scheduling.daemon.executor 上提到 commands 层）

定位：L1（commands 层）的进程级爬虫启动器。
语义等价于 ``crawlo run`` 的守护进程版本：负责根据 ScheduledJob 配置，
调用 L2 的 CrawlerProcess 启动单次爬虫执行，并处理日志重配、并发控制、超时、重试。

旧位置 ``crawlo.scheduling.daemon.executor`` 已改为 re-export facade + DeprecationWarning；
新代码请直接 ``from crawlo.commands.job_executor import JobExecutor``。
"""

import asyncio
import logging
import time
from typing import Any, Dict, Optional, Set

from crawlo.commands.job import ScheduledJob
from crawlo.utils.parsing import format_datetime, format_duration
from crawlo.utils.misc import safe_get_path

#: 请求爬虫停止（以 shutdown 结束）后等待其收尾的上限（秒）；超过后取消任务。
#: 收尾时在途请求已被取消，正常只需关闭组件（下载器 / 管道等各自另有超时）
_STOP_GRACE = 15.0


class _SettingsOverlay:
    """只读视图：先查本次运行的覆盖项，再查项目配置（供 configure_logging 使用，CRON-03）"""

    def __init__(self, base, overrides: Dict[str, Any]):
        self._base = base
        self._overrides = overrides

    def get(self, key: str, default: Any = None) -> Any:
        if key in self._overrides:
            return self._overrides[key]
        getter = getattr(self._base, 'get', None)
        if getter is None:
            return default
        try:
            return getter(key, default)
        except Exception:
            return default


class JobExecutor:
    """定时任务执行器（L1 commands 层，替代 crawlo.scheduling.daemon.executor.JobExecutor）。

    与旧类 API 完全兼容：``__init__(settings, stats, logger)`` + ``init_concurrency``
    + ``execute_with_semaphore(job)`` + ``execute_job(job)`` + ``add_task(task)``
    + ``running_tasks`` 属性。
    """

    def __init__(self, settings, stats: Dict[str, Any], logger: logging.Logger):
        self.settings = settings
        self._stats = stats
        self.logger = logger
        self._semaphore: Optional[asyncio.Semaphore] = None
        self._running_tasks: Set[asyncio.Task] = set()
        # 运行中任务的 CrawlerProcess（id(job) -> process），用于超时 / 停止时请求爬虫关闭
        self._processes: Dict[int, Any] = {}
        self._stopping = False
        self._stop_event = asyncio.Event()
        # 守护进程停止时被要求以 shutdown 结束的运行（id(job)），结束后不计为成功
        self._interrupted: Set[int] = set()

    async def execute_job(self, job: ScheduledJob):
        """执行单个任务（失败按 max_retries 重试；首次运行与每次重试各自受超时约束）

        Args:
            job: 定时任务对象
        """
        try:
            # 更新统计信息
            self._stats['total_executions'] += 1
            job_stats = self._job_stats(job)
            job_stats['total'] += 1
            job_stats['last_execution'] = time.time()

            # 获取超时配置：优先使用任务级 timeout，其次全局 CRON_JOB_TIMEOUT
            timeout = (
                job.timeout
                if job.timeout is not None
                else self.settings.get_int('CRON_JOB_TIMEOUT', 7200)
            )

            retrying = False
            while True:
                try:
                    await self._run_with_timeout(job, timeout)
                except asyncio.TimeoutError:
                    self.logger.error(
                        f"定时任务超时: {job.spider_name} (超时时间: {timeout}秒)"
                    )
                except Exception as e:
                    if retrying:
                        self.logger.error(f"任务 {job.spider_name} 重试失败: {e}")
                    else:
                        self.logger.error(f"执行定时任务失败 {job.spider_name}: {e}")
                        import traceback

                        traceback.print_exc()
                else:
                    if id(job) in self._interrupted:
                        # 守护进程停止时被要求以 shutdown 结束：不计为成功
                        self._interrupted.discard(id(job))
                        self.logger.warning(
                            f"定时任务被中断（调度器停止）: {job.spider_name}"
                        )
                        return
                    # 更新成功统计
                    self._stats['successful_executions'] += 1
                    job_stats['successful'] += 1
                    job_stats['last_success'] = time.time()
                    if retrying:
                        job.current_retries = 0
                        self.logger.info(f"任务 {job.spider_name} 重试成功")
                    # 记录任务完成和下次运行信息
                    self._log_task_completion(job)
                    return

                # 更新失败统计
                self._stats['failed_executions'] += 1
                job_stats['failed'] += 1
                job_stats['last_failure'] = time.time()

                # 守护进程正在停止时不再重试
                if job.current_retries < job.max_retries and not self._stopping:
                    job.current_retries += 1
                    self.logger.info(
                        f"任务 {job.spider_name} 将在 {job.retry_delay} 秒后重试 "
                        f"(第 {job.current_retries}/{job.max_retries} 次)"
                    )
                    if await self._sleep_unless_stopping(job.retry_delay):
                        retrying = True
                        continue
                    self.logger.info(
                        f"调度器正在停止，取消任务 {job.spider_name} 的重试"
                    )
                elif not self._stopping:
                    self.logger.error(
                        f"任务 {job.spider_name} 已达到最大重试次数 ({job.max_retries})，不再重试"
                    )
                self._log_task_completion(job)
                return
        finally:
            job.mark_execution_finished()

    def _job_stats(self, job: ScheduledJob) -> Dict[str, Any]:
        """按爬虫名汇总的统计（同一爬虫的多个任务共用一项，CRON-05）"""
        return self._stats['job_stats'].setdefault(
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

    async def _run_with_timeout(self, job: ScheduledJob, timeout: float):
        """运行一次任务；超时后先让爬虫以 shutdown 结束，收尾超过上限再取消（CRON-02）

        超时抛出 ``asyncio.TimeoutError``；本协程被取消（守护进程强制停止）时同样先停止爬虫。
        """
        job_task = asyncio.ensure_future(self._run_spider_job(job))
        try:
            done, _ = await asyncio.wait({job_task}, timeout=timeout)
        except asyncio.CancelledError:
            await self._stop_job_task(job, job_task)
            raise
        if done:
            return job_task.result()
        self.logger.warning(
            f"定时任务 {job.spider_name} 运行超过 {timeout} 秒，正在停止"
        )
        await self._stop_job_task(job, job_task)
        raise asyncio.TimeoutError()

    async def _stop_job_task(self, job: ScheduledJob, job_task: asyncio.Future):
        """停止一次运行：请求爬虫以 shutdown 结束（取消在途请求、保存检查点、关闭组件），
        超过 _STOP_GRACE 秒仍未结束再取消任务"""
        if job_task.done():
            return
        process = self._processes.get(id(job))
        request_shutdown = getattr(process, '_request_shutdown', None)
        if callable(request_shutdown) and not getattr(
            process, '_shutdown_requested', False
        ):
            # 已请求过停止（守护进程停止收尾超时后取消本任务）时直接取消，不再重复等待
            request_shutdown()
            await asyncio.wait({job_task}, timeout=_STOP_GRACE)
        if not job_task.done():
            if callable(request_shutdown):
                self.logger.warning(
                    f"定时任务 {job.spider_name} 未能在 {_STOP_GRACE:g} 秒内停止，强制取消"
                )
            job_task.cancel()
            await asyncio.wait({job_task}, timeout=_STOP_GRACE)
        if job_task.done() and not job_task.cancelled():
            job_task.exception()  # 取走异常，避免 "exception was never retrieved"

    async def _sleep_unless_stopping(self, delay: float) -> bool:
        """等待 delay 秒；期间守护进程开始停止则提前返回 False"""
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
        except asyncio.TimeoutError:
            return True
        return False

    async def _run_spider_job(self, job: ScheduledJob):
        """运行爬虫任务"""
        job_args = dict(job.args)

        # 添加调度器内部标识，用于区分定时任务触发的爬虫执行
        job_args['_INTERNAL_SCHEDULER_TASK'] = True

        # 确保使用爬虫的特定日志配置
        project_log_file = safe_get_path(self.settings, 'LOG_FILE', None)
        if project_log_file:
            job_args['LOG_FILE'] = project_log_file
        elif not job_args.get('LOG_FILE'):
            job_args['LOG_FILE'] = 'logs/crawlo.log'

        # 重新配置日志系统：项目配置 + 本任务覆盖项（CRON-03：此前只用任务覆盖项配置，
        # 项目的 LOG_LEVEL 等日志配置在第一次任务运行后被重置为默认值）
        from crawlo.logging import configure_logging, LoggerFactory
        # logging 已在顶部导入

        for handler in logging.root.handlers[:]:
            logging.root.removeHandler(handler)

        configure_logging(_SettingsOverlay(self.settings, job_args))
        LoggerFactory.clear_cache()

        # 导入 CrawlerProcess（L1 commands → L2 crawler_process，合法向下依赖）
        from crawlo.crawler import CrawlerProcess

        process = CrawlerProcess()
        self._processes[id(job)] = process

        try:
            await process.crawl(job.spider_name, settings=job_args)
        finally:
            # 连接池将在调度器完全停止时统一关闭
            if self._processes.get(id(job)) is process:
                del self._processes[id(job)]

    def _log_task_completion(self, job: ScheduledJob):
        """记录任务完成和下次运行信息"""
        next_time = job.trigger.get_next_time(time.time())
        current_time = time.time()
        time_diff = next_time - current_time

        next_time_str = format_datetime(next_time)

        if time_diff > 0:
            time_str = format_duration(time_diff)
            self.logger.info(
                f"定时任务完成: {job.spider_name}, 下次运行时间: {next_time_str} (距离: {time_str})\n"
            )
        else:
            self.logger.info(
                f"定时任务完成: {job.spider_name}, 下次运行时间: {next_time_str} (即将执行)\n"
            )

    def init_concurrency(self):
        """初始化并发控制"""
        max_concurrent = self.settings.get_int('CRON_MAX_CONCURRENT', 3)
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self.logger.info(f"最大并发爬虫数: {max_concurrent}")

    async def execute_with_semaphore(self, job: ScheduledJob):
        """使用信号量控制的任务执行"""
        async with self._semaphore:
            if self._stopping:
                # 守护进程停止期间排队等待并发槽的任务不再启动
                job.mark_execution_finished()
                return
            await self.execute_job(job)

    async def shutdown(self, timeout: float):
        """停止：不再启动新任务、不再重试；运行中的任务等待至多 timeout 秒，
        超时后让爬虫以 shutdown 结束（保存检查点等正常关闭逻辑照常执行），仍不结束再取消（CRON-06）"""
        self._stopping = True
        self._stop_event.set()
        tasks = {t for t in self._running_tasks if not t.done()}
        if not tasks:
            return
        self.logger.info(
            f"等待 {len(tasks)} 个运行中的任务完成（最多 {timeout:g} 秒）..."
        )
        _, pending = await asyncio.wait(tasks, timeout=timeout)
        if not pending:
            self.logger.info("所有任务已完成")
            return
        self.logger.warning(
            f"{len(pending)} 个任务未能在 {timeout:g} 秒内完成，正在停止（以 shutdown 结束）"
        )
        self.request_shutdown_all()
        _, pending = await asyncio.wait(pending, timeout=_STOP_GRACE)
        if pending:
            self.logger.warning(
                f"{len(pending)} 个任务未能在 {_STOP_GRACE:g} 秒内停止，强制取消"
            )
            for task in pending:
                task.cancel()
            await asyncio.wait(pending, timeout=_STOP_GRACE)

    def request_shutdown_all(self):
        """请求所有运行中的爬虫以 shutdown 结束（不等待）"""
        self._stopping = True
        self._stop_event.set()
        for job_id, process in list(self._processes.items()):
            request_shutdown = getattr(process, '_request_shutdown', None)
            if callable(request_shutdown):
                self._interrupted.add(job_id)
                request_shutdown()

    @property
    def running_tasks(self) -> Set[asyncio.Task]:
        return self._running_tasks

    def add_task(self, task: asyncio.Task):
        """添加运行中的任务"""
        self._running_tasks.add(task)
        task.add_done_callback(self._running_tasks.discard)
