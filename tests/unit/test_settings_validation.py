#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""配置校验（1.7.5）：类型、疑似拼写错误、无效配置项，warn / strict / off 三种模式"""

import pytest

from crawlo.errors import ConfigValidationError
from crawlo.settings.validation import collect_issues, validate_settings


def _kinds(settings):
    return {(i.kind, i.key) for i in collect_issues(settings)}


def test_defaults_pass():
    from crawlo.settings import default_settings

    defaults = {
        k: getattr(default_settings, k) for k in dir(default_settings) if k.isupper()
    }
    assert collect_issues(defaults) == []


@pytest.mark.parametrize(
    "key,value",
    [
        ("CONCURRENCY", 16),
        ("CONCURRENCY", "16"),
        ("CONCURRENCY", 16.0),  # 环境变量注入为字符串
        ("DOWNLOAD_DELAY", 1),
        ("DOWNLOAD_DELAY", "0.5"),
        ("LOG_LEVEL", "DEBUG"),
        ("RANDOMNESS", "yes"),
        ("RANDOMNESS", 0),
        ("PIPELINES", ["crawlo.pipelines.JsonPipeline"]),  # 列表写法
        ("CLOAKBROWSER_HEADLESS", False),  # 浏览器前缀配置
        ("MY_BUSINESS_TABLE", "news"),  # 用户自定义配置
    ],
)
def test_valid_values_accepted(key, value):
    assert collect_issues({key: value}) == []


@pytest.mark.parametrize(
    "key,value",
    [
        ("CONCURRENCY", "abc"),
        ("CONCURRENCY", True),
        ("CONCURRENCY", 1.5),
        ("DOWNLOAD_DELAY", "slow"),
        ("RANDOMNESS", "maybe"),
        ("LOG_LEVEL", 10),
    ],
)
def test_type_mismatch_reported(key, value):
    assert _kinds({key: value}) == {("type", key)}


def test_typo_suggests_known_key():
    issues = collect_issues({"CONCURENCY": 4})
    assert len(issues) == 1 and issues[0].kind == "typo"
    assert "CONCURRENCY" in issues[0].message


def test_ineffective_key_reported_with_replacement():
    issues = collect_issues({"DOWNLOAD_RETRY_TIMES": 9})
    assert issues[0].kind == "ineffective" and "MAX_RETRY_TIMES" in issues[0].message


def test_ineffective_key_at_default_not_reported():
    from crawlo.settings import default_settings

    assert (
        collect_issues({"DOWNLOAD_RETRY_TIMES": default_settings.DOWNLOAD_RETRY_TIMES})
        == []
    )


def test_modes():
    bad = {"CONCURRENCY": "abc"}
    assert len(validate_settings(bad)) == 1  # warn：返回问题，不抛异常
    assert validate_settings({**bad, "SETTINGS_VALIDATION": "off"}) == []
    assert (
        validate_settings({**bad, "SETTINGS_VALIDATION": "strict"})[0].key
        == "CONCURRENCY"
    )


@pytest.mark.asyncio
async def test_crawler_runs_validation_with_custom_settings():
    from crawlo import Spider
    from crawlo.crawler import CrawlerProcess

    class TypoSpider(Spider):
        name = "settings_validation_probe"
        custom_settings = {"SETTINGS_VALIDATION": "strict", "CONCURENCY": 4}

        def start_requests(self):
            return []

    with pytest.raises(ConfigValidationError) as exc:
        await CrawlerProcess().crawl(TypoSpider, settings={"LOG_LEVEL": "ERROR"})
    assert exc.value.errors[0].key == "CONCURENCY"
