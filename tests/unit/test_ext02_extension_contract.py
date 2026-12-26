"""
EXT-02 ExtensionManager 契约：
- 按方法名订阅 async 钩子（含 spider_opened，此前不订阅）；有同名同步方法的扩展报错并跳过（其余扩展照常）；
- 钩子只需声明用到的参数（spider_closed(self) / spider_closed(self, reason) 都能收到通知）；
- 跳过 enabled=False 的实例；支持 from_crawler；
- 订阅幂等（扩展自行订阅过的同一方法不重复订阅）；
- close() 取消订阅并调用扩展的 close()，只执行一次；
- 每个内置扩展都能处理 opened / closed(reason=…)。
"""

from unittest.mock import MagicMock

import pytest

from crawlo.event import CrawlerEvent, Subscriber
from crawlo.extensions import ExtensionManager
from crawlo.settings.setting_manager import SettingManager

_calls = []


class OpenCloseExt:
    def __init__(self, crawler):
        self.closed = 0

    @classmethod
    def create_instance(cls, crawler):
        return cls(crawler)

    async def spider_opened(self):
        _calls.append("opened")

    async def spider_closed(self):  # 不声明 reason 也能被通知
        _calls.append("closed")

    async def item_successful(self, item):  # 只取第一个位置参数
        _calls.append(("item", item))

    async def close(self):
        self.closed += 1


class ReasonExt:
    @classmethod
    def from_crawler(cls, crawler):  # from_crawler 别名
        return cls()

    async def spider_closed(self, reason):
        _calls.append(("reason", reason))


class DisabledExt:
    enabled = False

    @classmethod
    def create_instance(cls, crawler):
        return cls()

    async def spider_closed(self):
        _calls.append("disabled-called")


class SyncHookExt:
    @classmethod
    def create_instance(cls, crawler):
        return cls()

    def spider_opened(self):
        pass


class SelfSubscribingExt:
    @classmethod
    def create_instance(cls, crawler):
        instance = cls()
        crawler.subscriber.subscribe(
            instance.spider_closed, event=CrawlerEvent.SPIDER_CLOSED
        )
        return instance

    async def spider_closed(self, reason=None):
        _calls.append("self-subscribed")


def _crawler(*names):
    crawler = MagicMock()
    settings = SettingManager()
    settings.set("EXTENSIONS", [f"{__name__}.{n}" for n in names])
    crawler.settings = settings
    crawler.subscriber = Subscriber()
    return crawler


@pytest.fixture(autouse=True)
def _reset():
    _calls.clear()


async def test_hooks_subscribed_by_name_with_flexible_signatures():
    crawler = _crawler("OpenCloseExt", "ReasonExt", "DisabledExt")
    manager = ExtensionManager(crawler)
    assert [type(e).__name__ for e in manager.extensions] == [
        "OpenCloseExt",
        "ReasonExt",
    ]

    await crawler.subscriber.notify(CrawlerEvent.SPIDER_OPENED)
    await crawler.subscriber.notify(CrawlerEvent.ITEM_SUCCESSFUL, "it", "spider")
    await crawler.subscriber.notify(CrawlerEvent.SPIDER_CLOSED, reason="finished")
    assert "opened" in _calls and "closed" in _calls
    assert ("item", "it") in _calls and ("reason", "finished") in _calls
    assert "disabled-called" not in _calls


async def test_sync_hook_extension_skipped_others_still_work():
    """同步钩子的扩展被跳过并报 ERROR（指出扩展类名与钩子名），其余扩展照常加载、订阅。
    此前整个 ExtensionManager 建不起来，LogStats 等默认扩展全部失效"""
    from unittest.mock import patch

    crawler = _crawler("SyncHookExt", "OpenCloseExt")
    logger = MagicMock()
    with patch("crawlo.extensions.get_logger", return_value=logger):
        manager = ExtensionManager(crawler)
    assert [type(e).__name__ for e in manager.extensions] == ["OpenCloseExt"]
    errors = [str(c.args[0]) for c in logger.error.call_args_list]
    assert any("SyncHookExt.spider_opened" in m and "async def" in m for m in errors), (
        errors
    )
    await crawler.subscriber.notify(CrawlerEvent.SPIDER_OPENED)
    assert _calls == ["opened"]


async def test_subscription_is_idempotent():
    crawler = _crawler("SelfSubscribingExt")
    manager = ExtensionManager(crawler)
    manager._subscribe_extensions()  # 再次订阅不重复
    await crawler.subscriber.notify(CrawlerEvent.SPIDER_CLOSED, reason="x")
    assert _calls == ["self-subscribed"]


async def test_close_unsubscribes_and_closes_once():
    crawler = _crawler("OpenCloseExt")
    manager = ExtensionManager(crawler)
    extension = manager.extensions[0]
    await manager.close()
    await manager.close()
    assert extension.closed == 1
    await crawler.subscriber.notify(CrawlerEvent.SPIDER_CLOSED, reason="x")
    assert _calls == []


BUILTIN = [
    "crawlo.extensions.LogIntervalExtension",
    "crawlo.extensions.LogStats",
    "crawlo.extensions.CustomLoggerExtension",
    "crawlo.extensions.HealthCheckExtension",
    "crawlo.extensions.MemoryMonitorExtension",
    "crawlo.extensions.MySQLMonitorExtension",
    "crawlo.extensions.RedisMonitorExtension",
    "crawlo.extensions.EventloopLagProbe",
    "crawlo.extensions.RequestRecorderExtension",
]


# 已弃用的内置扩展（b1 核对补警告）：契约照常检查，构造时的弃用警告在此忽略
_DEPRECATED_BUILTIN = {"crawlo.extensions.RedisMonitorExtension"}


@pytest.mark.parametrize(
    "path",
    [
        pytest.param(
            p,
            id=p.rsplit(".", 1)[1],
            marks=[pytest.mark.filterwarnings("ignore::DeprecationWarning")]
            if p in _DEPRECATED_BUILTIN
            else [],
        )
        for p in BUILTIN
    ],
)
async def test_builtin_extensions_handle_opened_and_closed(path, tmp_path):
    from crawlo.stats.collector import StatsCollector
    from crawlo.utils.misc import load_object

    settings = SettingManager()
    settings.set("EXTENSIONS", [path])
    settings.set("LOG_ENABLE_CUSTOM", True)
    settings.set("REQUEST_RECORDER_ENABLED", True)
    settings.set("REQUEST_RECORDER_DIR", str(tmp_path))
    cls = load_object(path)
    if getattr(cls, "config_key", None):
        settings.set(cls.config_key, True)
    crawler = MagicMock()
    crawler.settings = settings
    crawler.subscriber = Subscriber()
    crawler.stats = StatsCollector(crawler)
    crawler.spider = MagicMock(name="spider")
    crawler.spider.name = "contract"

    manager = ExtensionManager(crawler)
    results = await crawler.subscriber.notify(CrawlerEvent.SPIDER_OPENED)
    assert not [r for r in results if isinstance(r, Exception)]
    assert crawler.subscriber._last_notify_result.errors == []
    await crawler.subscriber.notify(CrawlerEvent.SPIDER_CLOSED, reason="finished")
    assert crawler.subscriber._last_notify_result.errors == []
    await manager.close()
