"""同一进程多个 Crawler 的配置隔离（1.8.0 发布前测试：Redis 队列请求串到别的爬虫）。

无 custom_settings、未传 ``crawl(settings=...)`` 的爬虫之前共用 CrawlerProcess 的同一个
SettingManager；调度器 ``_set_spider_name_on_config`` 写入的 ``SPIDER_NAME`` 被后启动的爬虫覆盖，
``RedisKeyManager.from_settings`` / ``AioRedisFilter`` 取到别的爬虫名。端到端回归（真实 Redis、
新运行时与旧引擎）见 ``tests/scenarios/engine/test_scn_b_scheduling.py``。
"""

from types import SimpleNamespace

from crawlo import Spider
from crawlo.crawler import CrawlerProcess
from crawlo.settings.setting_manager import SettingManager
from crawlo.utils.redis.keys import RedisKeyManager


class _Alpha(Spider):
    name = 'iso_alpha'


class _Beta(Spider):
    name = 'iso_beta'


def _process():
    return CrawlerProcess(
        SettingManager({'PROJECT_NAME': 'iso', 'QUEUE_TYPE': 'redis'})
    )


def test_each_crawler_gets_own_settings_copy():
    proc = _process()
    a = proc._merge_settings(None, _Alpha)
    b = proc._merge_settings(None, _Beta)
    assert a is not b
    assert a is not proc._settings and b is not proc._settings
    # 运行时写入（调度器写 SPIDER_NAME）只影响自己
    a.set('SPIDER_NAME', _Alpha.name)
    b.set('SPIDER_NAME', _Beta.name)
    assert RedisKeyManager.from_settings(a).spider_name == _Alpha.name
    assert RedisKeyManager.from_settings(b).spider_name == _Beta.name
    assert 'SPIDER_NAME' not in proc._settings.attributes
    # 进程级配置照常继承
    assert a.get('PROJECT_NAME') == 'iso' and b.get('QUEUE_TYPE') == 'redis'


def test_framework_create_crawler_settings_isolated():
    from crawlo.crawler._framework import CrawloFramework

    fw = CrawloFramework.__new__(CrawloFramework)
    fw._settings = SettingManager({'PROJECT_NAME': 'iso'})
    a = fw._merge_settings(None)
    b = fw._merge_settings(None)
    assert a is not b and a is not fw._settings
    a.set('SPIDER_NAME', 'x')
    assert b.get('SPIDER_NAME') is None


def test_redis_filter_key_uses_own_spider_name():
    """settings 里残留别的爬虫名时，去重键仍取本 crawler 的 spider 名"""
    from crawlo.filters.aioredis_filter import AioRedisFilter

    settings = SettingManager(
        {
            'PROJECT_NAME': 'iso',
            'SPIDER_NAME': 'someone_else',
            'REDIS_URL': 'redis://127.0.0.1:1/0',
        }
    )
    crawler = SimpleNamespace(
        settings=settings, stats=None, spider=SimpleNamespace(name=_Alpha.name)
    )
    f = AioRedisFilter.create_instance(crawler)
    assert f.redis_key == RedisKeyManager('iso', _Alpha.name).get_dedup_request_key()
