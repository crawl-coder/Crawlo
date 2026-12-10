#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
Queue 模块修复验证测试
"""

import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock


def _memory_qm_with_semaphore(value=2):
    from crawlo.queue.config import QueueConfig
    from crawlo.queue.queue_manager import QueueManager
    from crawlo.queue.queue_types import QueueType

    qm = QueueManager(QueueConfig(max_queue_size=100))
    qm._queue = MagicMock()
    qm._queue.put = AsyncMock()
    qm._queue_type = QueueType.MEMORY
    qm._queue_semaphore = asyncio.Semaphore(value)
    qm._backpressure_controller = MagicMock(enabled=False, active=False)
    qm.size = AsyncMock(return_value=0)
    return qm


class TestQueueManagerSemaphore:
    """QueueManager.put 失败时信号量既不泄漏也不多释放"""

    @pytest.mark.asyncio
    async def test_failure_after_acquire_releases_once(self):
        from crawlo.http.request import Request

        qm = _memory_qm_with_semaphore(2)
        qm._queue.put.side_effect = RuntimeError("backend down")

        await qm.put(Request("http://example.com/a", dont_filter=True))

        assert qm._queue_semaphore._value == 2

    @pytest.mark.asyncio
    async def test_failure_before_acquire_does_not_release(self):
        from crawlo.http.request import Request

        qm = _memory_qm_with_semaphore(2)
        qm.size = AsyncMock(side_effect=RuntimeError("size failed"))

        await qm.put(Request("http://example.com/b", dont_filter=True))

        assert qm._queue_semaphore._value == 2  # 未获取就不释放，不会涨到 3


# 其余旧用例（DiskQueue 排序 SQL、time.time、导入失败日志、淘汰迭代器写法、
# 背压配置方法提取）只断言源码文本：DiskQueue 优先级与淘汰容量由下方行为测试覆盖，
# 其余为写法约束，已删除（TEST-01）。


@pytest.mark.asyncio
async def test_disk_queue_priority_semantic_integration():
    """集成测试：DiskQueue 优先级语义"""
    try:
        from crawlo.queue.backends.disk import DiskQueue, DiskQueueConfig
        import tempfile
        import os

        # 创建临时目录
        with tempfile.TemporaryDirectory() as tmpdir:
            config = DiskQueueConfig(path=tmpdir, name='test_queue', max_size=100)

            queue = DiskQueue(config)
            await queue.open()

            # 测试优先级：数值越小越优先
            await queue.put("low_priority", priority=10)
            await queue.put("high_priority", priority=1)
            await queue.put("medium_priority", priority=5)

            # 出队顺序应该是：high -> medium -> low
            item1 = await queue.get(timeout=0.1)
            item2 = await queue.get(timeout=0.1)
            item3 = await queue.get(timeout=0.1)

            assert item1 == "high_priority", f"Expected high_priority, got {item1}"
            assert item2 == "medium_priority", f"Expected medium_priority, got {item2}"
            assert item3 == "low_priority", f"Expected low_priority, got {item3}"

            await queue.close()
    except ImportError:
        pytest.skip("DiskQueue dependencies not available")


@pytest.mark.asyncio
async def test_priority_calculator_eviction_efficiency():
    """测试 PriorityCalculator URL 淘汰"""
    from crawlo.queue.priority_calculator import PriorityCalculator
    from unittest.mock import Mock

    # 创建子类修改常量（使用足够大的值确保 int(MAX_URLS * 0.1) >= 1）
    class TestPriorityCalculator(PriorityCalculator):
        MAX_URLS = 20  # 设置容量，淘汰数量 = int(20 * 0.1) = 2

    calc = TestPriorityCalculator()

    # 填充 URL 统计，超过容量
    for i in range(30):
        request = Mock()
        request.url = f"http://example.com/page{i}"
        calc.update_stats(request)

    # 验证不超过最大容量
    assert len(calc.url_stats) <= calc.MAX_URLS, (
        f"Expected <= {calc.MAX_URLS}, got {len(calc.url_stats)}"
    )


if __name__ == '__main__':
    pytest.main([__file__, '-v'])
