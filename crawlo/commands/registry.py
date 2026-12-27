"""
定时任务注册表
"""

import warnings

from typing import List, Optional
from .job import ScheduledJob


class JobRegistry:
    """定时任务注册表

    同一爬虫可以注册多个任务（CRON-05：此前以爬虫名为键，后注册的任务覆盖先注册的且无提示）。
    ``get_job`` / ``unregister_job`` 按爬虫名操作：分别返回该爬虫最先注册的任务、注销该爬虫的全部任务。
    """

    def __init__(self):
        self._jobs: List[ScheduledJob] = []

    def register_job(self, job: ScheduledJob):
        """注册定时任务（同一任务对象重复注册时忽略）"""
        if not any(existing is job for existing in self._jobs):
            self._jobs.append(job)

    def unregister_job(self, spider_name: str):
        """注销该爬虫的全部定时任务"""
        self._jobs = [job for job in self._jobs if job.spider_name != spider_name]

    def get_job(self, spider_name: str) -> Optional[ScheduledJob]:
        """获取该爬虫最先注册的定时任务"""
        for job in self._jobs:
            if job.spider_name == spider_name:
                return job
        return None

    def get_all_jobs(self) -> List[ScheduledJob]:
        """获取所有定时任务（按注册顺序）"""
        return list(self._jobs)

    def clear(self):
        """清空注册表"""
        self._jobs.clear()


_JOB_REGISTRY: Optional[JobRegistry] = None


def default_job_registry() -> JobRegistry:
    """进程内的定时任务注册表（CLI-09：不再存放在 ApplicationContext / DI 容器中）"""
    global _JOB_REGISTRY
    if _JOB_REGISTRY is None:
        _JOB_REGISTRY = JobRegistry()
    return _JOB_REGISTRY


def get_job_registry() -> JobRegistry:
    """获取定时任务注册表。

    .. deprecated:: 1.8
        请改用 ``default_job_registry()``（计划 2.0 删除）。
    """
    warnings.warn(
        "crawlo.commands.registry.get_job_registry 已弃用，请改用 default_job_registry()"
        "（计划 2.0 删除）",
        DeprecationWarning,
        stacklevel=2,
    )
    return default_job_registry()
