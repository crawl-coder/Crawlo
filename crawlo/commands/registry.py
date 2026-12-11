"""
定时任务注册表
"""

import warnings

from typing import Dict, List, Optional
from .job import ScheduledJob


class JobRegistry:
    """定时任务注册表"""

    def __init__(self):
        self._jobs: Dict[str, ScheduledJob] = {}

    def register_job(self, job: ScheduledJob):
        """注册定时任务"""
        self._jobs[job.spider_name] = job

    def unregister_job(self, spider_name: str):
        """注销定时任务"""
        if spider_name in self._jobs:
            del self._jobs[spider_name]

    def get_job(self, spider_name: str) -> Optional[ScheduledJob]:
        """获取定时任务"""
        return self._jobs.get(spider_name)

    def get_all_jobs(self) -> List[ScheduledJob]:
        """获取所有定时任务"""
        return list(self._jobs.values())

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
