#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
1.7.5 P1 回归（middleware_boot 组）：MW-B2 / MW-B6b / MW-B7 / MW-B8 / MW-B11 / BOOT-B2 / BOOT-B5
"""

import asyncio
import sys
import textwrap
import uuid
from unittest.mock import AsyncMock, Mock, patch

import pytest

from crawlo.http.request import Request
from crawlo.http.response import Response
from crawlo.http.response_adaptive import ResponseAdaptiveMixin
from crawlo.settings.setting_manager import SettingManager
from crawlo.spider import Spider


# ---------------------------------------------------------------------------
# MW-B2：中间件重新调度的请求不得被去重丢弃
# ---------------------------------------------------------------------------
class TestMWB2RescheduledBypassesDedup:
    @pytest.mark.asyncio
    async def test_rescheduled_request_is_dont_filter(self):
        from crawlo.middleware.middleware_manager import MiddlewareManager

        crawler = Mock()
        crawler.settings = {}
        crawler.engine.enqueue_request = AsyncMock()
        crawler.subscriber.notify = AsyncMock()
        original = Request('http://example.com/cf')
        # CF 绕过副本：URL 相同（指纹相同），retry_times == 0
        bypass_copy = original.copy()
        assert bypass_copy.dont_filter is False

        async def download(req):
            return Mock(spec=Response, url=req.url, status=503, request=req)

        manager = MiddlewareManager(crawler, download_func=download)
        manager.methods['process_response'].append(
            lambda req, resp, spider: bypass_copy
        )

        assert await manager.download(original) is None
        crawler.engine.enqueue_request.assert_awaited_once()
        enqueued = crawler.engine.enqueue_request.await_args.args[0]
        assert enqueued.dont_filter is True


# ---------------------------------------------------------------------------
# MW-B6b：ADAPTIVE_* 设置生效；configure_adaptive 不被覆盖
# ---------------------------------------------------------------------------
@pytest.fixture
def clean_adaptive():
    Response._cleanup_adaptive()
    ResponseAdaptiveMixin._adaptive_settings = None
    yield
    Response._cleanup_adaptive()
    ResponseAdaptiveMixin._adaptive_settings = None


class TestMWB6bAdaptiveSettings:
    def test_configure_adaptive_survives_query(self, tmp_path, clean_adaptive):
        db = str(tmp_path / 'manual.db')
        Response.configure_adaptive(storage_file=db, threshold=77)
        storage = Response._adaptive_storage
        matcher = Response._adaptive_matcher

        assert Response._is_adaptive_enabled() is True
        assert Response._adaptive_storage is storage
        assert Response._adaptive_matcher is matcher

    def test_injected_settings_are_used(self, tmp_path, clean_adaptive, monkeypatch):
        monkeypatch.chdir(tmp_path)
        db = str(tmp_path / 'from_settings.db')
        ResponseAdaptiveMixin._adaptive_settings = SettingManager(
            {
                'ADAPTIVE_SQLITE_PATH': db,
                'ADAPTIVE_SIMILARITY_THRESHOLD': 55.0,
                'ADAPTIVE_MAX_FINGERPRINT_ELEMENTS': 4,
            }
        )
        assert Response._is_adaptive_enabled() is True
        assert Response._adaptive_config_key == ('sqlite', db, 55.0)
        assert Response._adaptive_max_fingerprint_elements == 4

    def test_default_threshold_matches_default_settings(
        self, tmp_path, clean_adaptive, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        assert Response._is_adaptive_enabled() is True
        assert Response._adaptive_config_key[2] == 30.0

    @pytest.mark.asyncio
    async def test_crawler_injects_settings(self, clean_adaptive):
        from crawlo.crawler import _crawler as crawler_mod

        class AdaptiveSpider(Spider):
            name = 'mwb6b_spider'

        settings = SettingManager({'ADAPTIVE_SQLITE_PATH': 'x.db'})
        # BOOT-04 起 Crawler 直接构造组件：替换掉组件类本身
        with (
            patch('crawlo.core.engine.Engine', return_value=None),
            patch('crawlo.stats.collector.StatsCollector', return_value=None),
            patch(
                'crawlo.extensions.ExtensionManager.create_instance', return_value=None
            ),
        ):
            crawler = crawler_mod.Crawler(AdaptiveSpider, settings)
            await crawler._initialize_components()
        assert ResponseAdaptiveMixin._adaptive_settings is crawler.settings
        await crawler._cleanup()
        assert ResponseAdaptiveMixin._adaptive_settings is None


# ---------------------------------------------------------------------------
# MW-B7：SpiderResolver 导入 spider_modules 后应能找到新注册的爬虫
# ---------------------------------------------------------------------------
def test_mwb7_resolver_finds_spider_registered_by_module_import(tmp_path, monkeypatch):
    from crawlo.spider.resolver import SpiderResolver

    pkg = f'mwb7_pkg_{uuid.uuid4().hex[:8]}'
    spider_name = f'mwb7_{uuid.uuid4().hex[:8]}'
    (tmp_path / pkg).mkdir()
    (tmp_path / pkg / '__init__.py').write_text(
        textwrap.dedent(f"""
        from crawlo.spider import Spider

        class MWB7Spider(Spider):
            name = {spider_name!r}
    """)
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        cls = SpiderResolver.resolve_spider_class(spider_name, spider_modules=[pkg])
        assert cls.name == spider_name
    finally:
        sys.modules.pop(pkg, None)


# ---------------------------------------------------------------------------
# MW-B8：可变默认值不得在 Item 实例间共享
# ---------------------------------------------------------------------------
def test_mwb8_mutable_field_default_not_shared():
    from crawlo.items import Field, Item

    class TagItem(Item):
        tags = Field(default=[])
        extra = Field(default={})

    a, b = TagItem(), TagItem()
    a['tags'].append('x')
    a['extra']['k'] = 1
    assert b['tags'] == []
    assert b['extra'] == {}
    assert TagItem.FIELDS['tags'].default == []


# ---------------------------------------------------------------------------
# MW-B11：下载器返回 str 类型 header 时附件仍能落盘
# ---------------------------------------------------------------------------
class TestMWB11FileMiddlewareStrHeaders:
    def _middleware(self, tmp_path):
        from crawlo.middleware.file_middleware import FileMiddleware

        crawler = Mock()
        crawler.settings = SettingManager({'ATTACHMENT_DOWNLOAD_DIR': str(tmp_path)})
        return FileMiddleware(crawler)

    @pytest.mark.asyncio
    async def test_str_content_type_saves_file(self, tmp_path):
        mw = self._middleware(tmp_path)
        request = Request('http://example.com/download?id=1')
        response = Mock(
            body=b'%PDF-1.4 data', headers={'Content-Type': 'application/pdf'}
        )

        info = await mw.download_file(response, request)

        assert info is not None and info['success'] is True
        assert info['filename'].endswith('.pdf')
        assert info['content_type'] == 'application/pdf'
        with open(info['filepath'], 'rb') as f:
            assert f.read() == b'%PDF-1.4 data'

    @pytest.mark.asyncio
    async def test_str_content_disposition(self, tmp_path):
        mw = self._middleware(tmp_path)
        request = Request('http://example.com/download?id=2')
        response = Mock(
            body=b'abc',
            headers={
                'content-type': 'text/plain',
                'content-disposition': 'attachment; filename="report.txt"',
            },
        )

        info = await mw.download_file(response, request)

        assert info is not None and info['filename'] == 'report.txt'


# ---------------------------------------------------------------------------
# BOOT-B2：CrawloFramework / create_crawler 的配置合并
# ---------------------------------------------------------------------------
class TestBOOTB2FrameworkSettings:
    def test_create_crawler_keeps_framework_settings(self, tmp_path, monkeypatch):
        from crawlo.crawler import CrawloFramework

        class S(Spider):
            name = 'bootb2_spider'

        monkeypatch.chdir(tmp_path)
        fw = CrawloFramework({'BOOTB2_CUSTOM': 'fw', 'CONCURRENCY': 3})
        assert fw.settings.get('BOOTB2_CUSTOM') == 'fw'

        crawler = fw.create_crawler(S, {'LOG_LEVEL': 'DEBUG'})
        s = crawler.settings
        assert s.get('BOOTB2_CUSTOM') == 'fw'
        assert s.get('CONCURRENCY') == 3
        assert s.get('LOG_LEVEL') == 'DEBUG'
        assert 'attributes' not in s.attributes

        crawler2 = fw.create_crawler(S, SettingManager({'BOOTB2_EXTRA': 1}))
        assert crawler2.settings.get('BOOTB2_EXTRA') == 1
        assert 'attributes' not in crawler2.settings.attributes

    def test_framework_accepts_setting_manager(self, tmp_path, monkeypatch):
        from crawlo.crawler import CrawloFramework

        monkeypatch.chdir(tmp_path)
        fw = CrawloFramework(SettingManager({'BOOTB2_SM': 'yes'}))
        assert fw.settings.get('BOOTB2_SM') == 'yes'
        assert 'attributes' not in fw.settings.attributes


# ---------------------------------------------------------------------------
# BOOT-B5：一个爬虫结束不得强制关闭同一 CrawlerProcess 中的兄弟爬虫
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_bootb5_finished_crawl_does_not_close_sibling():
    from crawlo.crawler import _process as process_mod

    cleanup_calls = []

    class FakeCrawler:
        def __init__(self, spider_cls, settings):
            self.spider_cls = spider_cls
            self._state = 'running'

        async def crawl(self):
            await asyncio.sleep(self.spider_cls.duration)
            self._state = 'closed'

        async def _cleanup(self, reason='finished'):
            cleanup_calls.append((self.spider_cls.name, reason, self._state))
            self._state = 'closed'

        async def close(self):
            if self._state != 'closed':
                await self._cleanup()

    class Fast(Spider):
        name = 'bootb5_fast'
        duration = 0.01

    class Slow(Spider):
        name = 'bootb5_slow'
        duration = 0.2

    process = process_mod.CrawlerProcess(SettingManager({'SPIDER_MODULES': []}))
    with patch.object(process_mod, 'Crawler', FakeCrawler):
        await asyncio.gather(process.crawl(Fast), process.crawl(Slow))

    # Slow 不应在 Fast 结束时被以 shutdown 方式清理
    assert ('bootb5_slow', 'shutdown', 'running') not in cleanup_calls
    assert all(reason != 'shutdown' for _, reason, _ in cleanup_calls)
