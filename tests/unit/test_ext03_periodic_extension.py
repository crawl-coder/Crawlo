"""
EXT-03 PeriodicExtension（替代 BaseMonitorExtension 内核）：
- 每个 crawler 一个实例：两个并发 crawler 的周期扩展都运行（此前经进程级 MonitorManager 去重，
  只有第一个运行）；调度器模式下第二个 job 的监控正常运行（[07 BUG-4]）；
- 关闭时同步输出最终报告（[07 BUG-3]：此前安排成后台任务，logger 已被置 None，从不输出）；
- crawler 结束后可被回收；BaseMonitorExtension 是别名，旧的 _monitor_loop 写法继续可用。
"""

import asyncio
import gc
import weakref
from unittest.mock import MagicMock

from crawlo.event import CrawlerEvent, Subscriber
from crawlo.extensions import ExtensionManager
from crawlo.extensions.base import PeriodicExtension
from crawlo.extensions.monitor.base import BaseMonitorExtension
from crawlo.settings.setting_manager import SettingManager

_ticks = []
_finals = []


class Ticker(PeriodicExtension):
    config_key = 'TICKER_ENABLED'
    default_enabled = True
    interval = 0.01

    async def tick(self):
        _ticks.append(id(self.crawler))

    async def final_tick(self):
        _finals.append(id(self.crawler))


class LegacyLoop(BaseMonitorExtension):
    monitor_id = 'legacy_loop'
    config_key = 'LEGACY_LOOP_ENABLED'
    default_enabled = True

    async def _monitor_loop(self):
        while True:
            _ticks.append('legacy')
            await asyncio.sleep(0.01)


def _crawler(*names, **settings):
    s = SettingManager()
    s.set("EXTENSIONS", [f"{__name__}.{n}" for n in names])
    for k, v in settings.items():
        s.set(k, v)
    return _Crawler(s)


class _Crawler:
    def __init__(self, settings):
        self.settings = settings
        self.subscriber = Subscriber()
        self.stats = None


async def _run(crawler, seconds=0.05):
    manager = ExtensionManager(crawler)
    await crawler.subscriber.notify(CrawlerEvent.SPIDER_OPENED)
    await asyncio.sleep(seconds)
    await crawler.subscriber.notify(CrawlerEvent.SPIDER_CLOSED, reason="finished")
    await manager.close()
    return manager


async def test_two_concurrent_crawlers_both_run():
    _ticks.clear()
    _finals.clear()
    a, b = _crawler("Ticker"), _crawler("Ticker")
    await asyncio.gather(_run(a), _run(b))
    assert {id(a), id(b)} <= set(_ticks)
    assert sorted(_finals) == sorted([id(a), id(b)])  # 每个 crawler 各一次最终报告


async def test_scheduler_mode_second_job_runs():
    _ticks.clear()
    for _ in range(2):  # 调度器模式：同一进程连续两个 job
        crawler = _crawler("Ticker", _INTERNAL_SCHEDULER_TASK=True)
        before = len(_ticks)
        await _run(crawler)
        assert len(_ticks) > before


async def test_legacy_monitor_loop_still_works():
    _ticks.clear()
    await _run(_crawler("LegacyLoop"))
    assert "legacy" in _ticks
    assert BaseMonitorExtension is PeriodicExtension


async def test_health_check_final_report_is_logged(caplog):
    from crawlo.extensions.health_check import HealthCheckExtension

    crawler = _crawler("x")
    crawler.stats = MagicMock()
    crawler.stats.get_stats.return_value = {}
    ext = HealthCheckExtension(crawler)
    calls = []

    async def fake_check():
        calls.append(ext.logger is not None)

    ext._check_health = fake_check
    await ext.spider_opened()
    await ext.spider_closed(reason="finished")
    assert calls == [True]  # 同步执行，logger 仍可用


async def test_crawler_collected_after_close():
    crawler = _crawler("Ticker")
    manager = await _run(crawler)
    ref = weakref.ref(crawler)
    del crawler, manager
    await asyncio.sleep(0)  # 让已取消任务的收尾回调执行
    gc.collect()
    assert ref() is None
