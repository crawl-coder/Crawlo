#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
回归：Spider.custom_settings 必须生效

文档承诺的优先级（docs/faq/configuration.md）：项目 settings.py <
Spider.custom_settings < 运行时 crawl(settings=...)。此前 CrawlerProcess
从未合并 custom_settings，爬虫里声明的配置被静默忽略。
"""

import pytest

from crawlo import Spider
from crawlo.crawler import CrawlerProcess
from crawlo.settings.setting_manager import SettingManager

# 显式注入框架默认配置，避免 CrawlerProcess 从 examples/*/crawlo.cfg 发现示例项目配置
# 并启用 CI 未安装的 MySQLPipeline。


def _make_spider(custom):
    seen = {}

    class _Spider(Spider):
        name = "custom_settings_probe"
        custom_settings = custom

        def start_requests(self):
            settings = self.crawler.settings
            seen["probe"] = settings.get("PROBE_KEY")
            seen["delay"] = settings.get("DOWNLOAD_DELAY")
            return []

    return _Spider, seen


@pytest.mark.asyncio
async def test_custom_settings_applied():
    spider_cls, seen = _make_spider({"PROBE_KEY": "from-spider", "DOWNLOAD_DELAY": 0})

    await CrawlerProcess(SettingManager()).crawl(
        spider_cls, settings={"LOG_LEVEL": "ERROR"}
    )

    assert seen == {"probe": "from-spider", "delay": 0}


@pytest.mark.asyncio
async def test_runtime_settings_override_custom_settings():
    spider_cls, seen = _make_spider({"PROBE_KEY": "from-spider", "DOWNLOAD_DELAY": 0})

    await CrawlerProcess(SettingManager()).crawl(
        spider_cls, settings={"LOG_LEVEL": "ERROR", "PROBE_KEY": "from-runtime"}
    )

    assert seen["probe"] == "from-runtime"
    assert seen["delay"] == 0


def test_custom_settings_not_mutated():
    custom = {"PROBE_KEY": "from-spider"}
    spider_cls, _ = _make_spider(custom)

    CrawlerProcess(SettingManager())._merge_settings(
        {"PROBE_KEY": "from-runtime"}, spider_cls
    )

    assert custom == {"PROBE_KEY": "from-spider"}
