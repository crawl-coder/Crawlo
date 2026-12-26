"""
CKPT-02 检查点：
- 队列 / 去重过滤器以 ``snapshot()`` / ``restore()`` 导出与恢复——保存检查点不再从队列逐个取出
  再放回（放回失败即丢请求，并与派发循环竞争）；
- 请求只以 ``Request.to_dict()`` 格式保存，恢复后回调、params、优先级一致；
- ``SchedulerLike`` 协议替代此前指向 commands 层的注解；
- ``CHECKPOINT_RESTORE_STATS=True`` 时恢复计数类统计。
"""

from types import SimpleNamespace
from typing import Protocol
from unittest.mock import MagicMock

import pytest

from crawlo import Request, Spider
from crawlo.checkpoint.manager import CheckpointManager, SchedulerDaemon, SchedulerLike
from crawlo.settings.setting_manager import SettingManager


class _Spider(Spider):
    name = "ckpt02"

    def parse_item(self, response):
        pass


async def _memory_qm():
    from crawlo.queue.config import QueueConfig
    from crawlo.queue.queue_manager import QueueManager

    qm = QueueManager(QueueConfig(queue_type="memory", settings=SettingManager()))
    await qm.initialize()
    return qm


def _settings(tmp_path, **extra):
    s = SettingManager()
    s.set("CHECKPOINT_ENABLED", True)
    s.set("CHECKPOINT_DIR", str(tmp_path))
    for k, v in extra.items():
        s.set(k, v)
    return s


@pytest.mark.asyncio
async def test_memory_queue_snapshot_does_not_dequeue():
    qm = await _memory_qm()
    try:
        for i, prio in enumerate([5, 1, 3]):
            await qm.put(Request(f"http://a.com/{i}"), priority=prio)
        pending = qm.pending_requests()
        assert [r.url for r in pending] == [
            "http://a.com/1",
            "http://a.com/2",
            "http://a.com/0",
        ]
        assert await qm.size() == 3  # 未出队
        assert (await qm.get()).url == "http://a.com/1"
    finally:
        await qm.close()


@pytest.mark.asyncio
async def test_save_uses_snapshot_and_roundtrips_to_dict(tmp_path):
    qm = await _memory_qm()
    spider = _Spider()
    request = Request(
        "http://a.com/x",
        callback=spider.parse_item,
        params={"q": "1"},
        priority=7,
    )
    await qm.put(request, priority=-7)

    calls = []
    real_get = qm.get

    async def counting_get(**kw):
        calls.append(1)
        return await real_get(**kw)

    qm.get = counting_get

    class _Filter:
        def snapshot(self):
            return {"fp1", "fp2"}

        def restore(self, fingerprints):
            return True

    dupe_filter = _Filter()
    scheduler = SimpleNamespace(queue_manager=qm, dupe_filter=dupe_filter)
    manager = CheckpointManager("ckpt02", _settings(tmp_path))
    try:
        assert await manager.save(scheduler, None)
        assert calls == []  # 不再 get/put 往返
        assert await qm.size() == 1

        data = await manager.load()
        assert set(data["fingerprints"]) == {"fp1", "fp2"}
        saved = data["requests"][0]
        assert saved.get("_v")  # Request.to_dict() 格式
        restored = manager.restore_request(saved, spider)
        assert restored.url == request.url
        assert restored.callback.__name__ == "parse_item"
        assert restored.priority == request.priority  # 往返一致（内部存储为取负值）
    finally:
        await qm.close()


def test_filter_snapshot_and_restore():
    from crawlo.filters.memory_filter import MemoryFilter

    crawler = MagicMock()
    crawler.settings = SettingManager()
    f = MemoryFilter(crawler)
    f.fingerprints.update({"a", "b"})
    snap = f.snapshot()
    assert snap == {"a", "b"} and snap is not f.fingerprints
    other = MemoryFilter(crawler)
    assert other.restore({"x"}) is True
    assert other.fingerprints == {"x"}

    manager = CheckpointManager("ckpt02")
    scheduler = SimpleNamespace(queue_manager=None, dupe_filter=other)
    assert manager.restore_fingerprints({"y"}, scheduler)
    assert manager._extract_fingerprints(scheduler) == {"x", "y"}


def test_scheduler_like_protocol():
    assert SchedulerDaemon is SchedulerLike
    assert issubclass(SchedulerLike, Protocol)


@pytest.mark.asyncio
@pytest.mark.parametrize("restore_stats", [False, True])
async def test_restore_stats_switch(tmp_path, restore_stats):
    from crawlo.core.checkpoint_coordinator import CheckpointCoordinator
    from crawlo.stats.collector import StatsCollector

    settings = _settings(tmp_path, CHECKPOINT_RESTORE_STATS=restore_stats)
    manager = CheckpointManager("ckpt02", settings)
    manager.storage.save(
        {
            "requests": [Request("http://a.com/r").to_dict()],
            "fingerprints": [],
            "stats": {
                "response_received_count": 40,
                "start_time": 123.0,
                "finish_reason": "shutdown",
            },
        }
    )

    crawler = MagicMock()
    crawler.settings = settings
    stats = StatsCollector(crawler)
    stats.set_value("response_received_count", 2)
    spider = _Spider()
    spider.crawler = SimpleNamespace(stats=stats)
    scheduler = MagicMock()

    async def enqueue_request(request, **kw):
        return True

    scheduler.enqueue_request = enqueue_request
    assert await CheckpointCoordinator(settings).resume_from_checkpoint(
        spider, scheduler
    )
    expected = 42 if restore_stats else 2
    assert stats.get_value("response_received_count") == expected
    assert stats.get_value("start_time") is None  # 时间类不恢复
