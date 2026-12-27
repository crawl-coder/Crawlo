"""CLU-03 测试用：不依赖 Engine 的 EngineHooks 假实现 + ClusterNode 构造辅助。"""

from typing import Any, List, Optional
from unittest.mock import Mock

from crawlo.core.cluster_node import ClusterNode


class FakeHooks:
    """EngineHooks 的可编程假实现：各项状态直接改属性即可。"""

    def __init__(self, *, running: bool = True, scheduler: Any = None, stats=None):
        self.running = running
        self.seeds_done = True
        self.tasks: List[Any] = []  # inflight_tasks() 返回值
        self.pending = 0  # 已派发、尚未登记为任务的请求数
        self.scheduler = scheduler
        self.stats = stats
        self.dispatched: List[Any] = []
        self.enqueued: List[Any] = []
        self.stop_reasons: List[Optional[str]] = []
        self.wake_count = 0
        self.max_concurrency = 8
        self.supports_set_concurrency = (
            True  # False 模拟现有引擎（不支持运行中调整并发）
        )

    def is_running(self) -> bool:
        return self.running

    def seeds_exhausted(self) -> bool:
        return self.seeds_done

    def inflight_tasks(self):
        return [t for t in self.tasks if not t.done()]

    def inflight_count(self) -> int:
        return len(self.inflight_tasks()) + self.pending

    def is_locally_idle(self) -> bool:
        return self.seeds_exhausted() and self.inflight_count() == 0

    def dispatch(self, request) -> None:
        self.dispatched.append(request)

    async def enqueue(self, request) -> None:
        self.enqueued.append(request)
        if self.scheduler is not None:
            await self.scheduler.enqueue_request(request)

    def request_stop(self, reason: Optional[str] = None) -> None:
        self.stop_reasons.append(reason)
        self.running = False

    def wake(self) -> None:
        self.wake_count += 1

    def get_scheduler(self):
        return self.scheduler

    def get_stats(self):
        return self.stats

    def concurrency(self) -> int:
        return self.max_concurrency

    def set_concurrency(self, concurrency: int) -> bool:
        if not self.supports_set_concurrency:
            return False
        self.max_concurrency = concurrency
        return True

    async def start_seed_generation(self):
        """STAB-15：记录接手次数；``seed_task`` 为返回的生成任务（None 模拟没有种子）"""
        self.seed_generation_starts = getattr(self, 'seed_generation_starts', 0) + 1
        self.seeds_done = False
        return getattr(self, 'seed_task', None)


def make_node(settings=None, **hook_kwargs) -> ClusterNode:
    """构造 ClusterNode（FakeHooks + Mock logger），``node.hooks`` 即 FakeHooks。"""
    return ClusterNode(
        settings if settings is not None else {},
        FakeHooks(**hook_kwargs),
        logger=Mock(),
    )
