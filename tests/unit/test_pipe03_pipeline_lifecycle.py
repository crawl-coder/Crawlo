"""
PIPE-03 PipelineManager 生命周期：
- ``open()`` 统一调用各管道的 ``open_spider``，只执行一次（现有引擎的 Processor 与新运行时都经它）；
- ``close()`` 幂等：close_spider → 刷新批量数据 / _cleanup_resources → ResourceManager；
- 关闭后不再"破环"（管道的 crawler 等引用保持可用），crawler 结束后仍可被回收；
- ``_on_spider_closed`` 为弃用别名。
"""

import asyncio
import gc
import weakref
from unittest.mock import MagicMock

import pytest

from crawlo.pipelines.base_pipeline import ResourceManagedPipeline
from crawlo.pipelines.manager import PipelineManager
from crawlo.settings.setting_manager import SettingManager

_events = []


class Recorder:
    def __init__(self, crawler):
        self.crawler = crawler

    @classmethod
    def from_crawler(cls, crawler):
        return cls(crawler)

    async def open_spider(self, spider):
        _events.append(("open", spider.name))

    async def process_item(self, item, spider):
        return item

    async def close_spider(self, spider):
        _events.append(("close", spider.name))


class Batching(ResourceManagedPipeline):
    async def _initialize_resources(self):
        pass

    async def _cleanup_resources(self):
        _events.append("cleanup")

    async def _flush_batch(self, spider):
        _events.append(("flush", len(self.batch_buffer)))
        self.batch_buffer.clear()

    async def process_item(self, item, spider):
        return item


class _Crawler:
    def __init__(self, *pipelines):
        self.settings = SettingManager()
        self.settings.set(
            "PIPELINES", {f"{__name__}.{p}": i for i, p in enumerate(pipelines, 10)}
        )
        self.settings.set("DEFAULT_DEDUP_PIPELINE", None)
        self.settings.set("PIPELINE_USE_BATCH", True)
        self.spider = MagicMock()
        self.spider.name = "pipe03"
        self.stats = MagicMock()
        self.subscriber = MagicMock()


@pytest.fixture(autouse=True)
def _reset():
    _events.clear()


async def test_open_once_and_close_idempotent():
    crawler = _Crawler("Recorder")
    manager = await PipelineManager.from_crawler(crawler)
    await manager.open()
    await manager.open()
    await manager.close()
    await manager.close()
    assert _events == [("open", "pipe03"), ("close", "pipe03")]


async def test_processor_open_uses_manager_open():
    from crawlo.core.processor import Processor

    crawler = _Crawler("Recorder")
    crawler.middleware_manager = None
    processor = Processor(crawler)
    await processor.open()
    await processor.pipelines.open()  # 再次调用不重复
    assert _events == [("open", "pipe03")]


async def test_close_flushes_batch_and_keeps_references():
    crawler = _Crawler("Batching")
    manager = await PipelineManager.from_crawler(crawler)
    pipeline = manager.pipelines[0]
    pipeline.batch_buffer.extend([1, 2, 3])
    await manager.close()
    assert ("flush", 3) in _events and "cleanup" in _events
    # 不再破环：关闭后的回调仍能访问 crawler / settings
    assert pipeline.crawler is crawler and pipeline.settings is crawler.settings
    assert manager.crawler is crawler


async def test_crawler_collected_without_cycle_breaking():
    crawler = _Crawler("Recorder", "Batching")
    manager = await PipelineManager.from_crawler(crawler)
    await manager.open()
    await manager.close()
    ref = weakref.ref(crawler)
    del crawler, manager
    await asyncio.sleep(0)
    gc.collect()
    assert ref() is None


async def test_on_spider_closed_is_deprecated_alias():
    crawler = _Crawler("Batching")
    manager = await PipelineManager.from_crawler(crawler)
    with pytest.warns(DeprecationWarning, match="_on_spider_closed"):
        await manager.pipelines[0]._on_spider_closed()
    assert "cleanup" in _events
