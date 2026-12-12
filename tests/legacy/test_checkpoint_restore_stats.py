"""
TEST-11 开关矩阵：CHECKPOINT_RESTORE_STATS 两种取值的行为用例

False（默认，旧行为）：断点续爬时不恢复统计，统计只反映本次运行；
True（新行为）：把检查点中的计数类统计累加回本次统计，时间类键不恢复（CKPT-02）。
"""

from types import SimpleNamespace
from unittest.mock import MagicMock

from crawlo import Request, Spider
from crawlo.checkpoint.manager import CheckpointManager
from crawlo.core.checkpoint_coordinator import CheckpointCoordinator
from crawlo.settings.setting_manager import SettingManager
from crawlo.stats.collector import StatsCollector


class _Spider(Spider):
    name = "test11_ckpt_stats"

    def parse(self, response):
        pass


async def _resume(tmp_path, restore_stats):
    settings = SettingManager()
    settings.set("CHECKPOINT_ENABLED", True)
    settings.set("CHECKPOINT_DIR", str(tmp_path))
    settings.set("CHECKPOINT_RESTORE_STATS", restore_stats)
    CheckpointManager(_Spider.name, settings).storage.save(
        {
            "requests": [Request("http://a.com/r").to_dict()],
            "fingerprints": [],
            "stats": {"response_received_count": 40, "start_time": 123.0},
        }
    )
    crawler = MagicMock()
    crawler.settings = settings
    stats = StatsCollector(crawler)
    stats.set_value("response_received_count", 2)
    spider = _Spider()
    spider.crawler = SimpleNamespace(stats=stats)

    async def enqueue_request(request, **kw):
        return True

    scheduler = SimpleNamespace(enqueue_request=enqueue_request)
    assert await CheckpointCoordinator(settings).resume_from_checkpoint(
        spider, scheduler
    )
    return stats


async def test_false_old_value_does_not_restore_stats(tmp_path):
    stats = await _resume(tmp_path, False)
    assert stats.get_value("response_received_count") == 2


async def test_true_new_value_restores_counters(tmp_path):
    stats = await _resume(tmp_path, True)
    assert stats.get_value("response_received_count") == 42
    assert stats.get_value("start_time") is None  # 时间类不恢复
