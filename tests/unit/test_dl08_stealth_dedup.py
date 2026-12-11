#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""DL-08：stealth 脚本去重、删除 console.log 与 cdc_ 段。"""

import pytest

from crawlo.downloader import stealth_scripts as ss
from crawlo.downloader.stealth_scripts import drissionpage, navigator

ALL_SCRIPTS = {
    "NAVIGATOR_STEALTH_SCRIPT": ss.NAVIGATOR_STEALTH_SCRIPT,
    "CHROME_RUNTIME_SCRIPT": ss.CHROME_RUNTIME_SCRIPT,
    "WEBGL_STEALTH_SCRIPT": ss.WEBGL_STEALTH_SCRIPT,
    "CANVAS_STEALTH_SCRIPT": ss.CANVAS_STEALTH_SCRIPT,
    "DRISSIONPAGE_STEALTH_SCRIPT": ss.DRISSIONPAGE_STEALTH_SCRIPT,
    "DRISSIONPAGE_ADVANCED_SCRIPT": ss.DRISSIONPAGE_ADVANCED_SCRIPT,
}


def test_drissionpage_basic_is_alias_of_navigator():
    # 单一来源：DrissionPage 基础脚本就是 navigator 脚本对象本身
    assert (
        drissionpage.DRISSIONPAGE_STEALTH_SCRIPT is navigator.NAVIGATOR_STEALTH_SCRIPT
    )
    assert ss.DRISSIONPAGE_STEALTH_SCRIPT is ss.NAVIGATOR_STEALTH_SCRIPT


def test_playwright_and_drissionpage_basic_inject_same_text():
    # Playwright（get_stealth_scripts）与 DrissionPage 的 basic 级别注入完全相同的脚本
    assert ss.get_stealth_scripts("basic") == ss.NAVIGATOR_STEALTH_SCRIPT
    assert ss.get_drissionpage_stealth_script("basic") == ss.NAVIGATOR_STEALTH_SCRIPT


def test_playwright_stealth_mixin_uses_shared_entry_point():
    from crawlo.downloader import stealth

    assert stealth.get_stealth_scripts is ss.get_stealth_scripts


def test_drissionpage_downloader_uses_shared_entry_point():
    dp = pytest.importorskip("crawlo.downloader.drissionpage_downloader")
    assert dp.get_drissionpage_stealth_script is ss.get_drissionpage_stealth_script


@pytest.mark.parametrize("name", sorted(ALL_SCRIPTS))
def test_no_console_log_and_no_cdc(name):
    script = ALL_SCRIPTS[name]
    assert "console.log" not in script
    assert "cdc_" not in script


@pytest.mark.parametrize("level", ["basic", "advanced"])
def test_combined_scripts_clean(level):
    for script in (
        ss.get_stealth_scripts(level),
        ss.get_drissionpage_stealth_script(level),
    ):
        assert "console." not in script
        assert "cdc_" not in script
        assert "webdriver" in script


def test_levels_behaviour_unchanged():
    assert ss.get_stealth_scripts("none") == ""
    assert ss.get_drissionpage_stealth_script("none") == ""
    adv = ss.get_stealth_scripts("advanced")
    for part in (
        ss.NAVIGATOR_STEALTH_SCRIPT,
        ss.CHROME_RUNTIME_SCRIPT,
        ss.WEBGL_STEALTH_SCRIPT,
        ss.CANVAS_STEALTH_SCRIPT,
    ):
        assert part in adv
    dp_adv = ss.get_drissionpage_stealth_script("advanced")
    assert dp_adv == "\n\n".join(
        [ss.DRISSIONPAGE_STEALTH_SCRIPT, ss.DRISSIONPAGE_ADVANCED_SCRIPT]
    )
