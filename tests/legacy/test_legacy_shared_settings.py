#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
TEST-11 开关矩阵：LEGACY_SHARED_SETTINGS 新旧两种取值的行为用例（BOOT-03，[02 BUG-12]）

在项目目录中创建两个无参 ``CrawlerProcess()``：

- False（1.8 默认）：各自持有 Application 与全局配置的独立副本，改一个不影响另一个、
  也不改写 ``initialize_framework()`` 返回的全局配置；
- True（1.7 行为）：都使用 ``Application.default()``，共享并可互相改写同一 SettingManager 对象。
"""

import pytest

from crawlo.core import application as app_mod
from crawlo.core.application import Application, initialize_framework
from crawlo.crawler import CrawlerProcess


@pytest.fixture
def project(tmp_path, monkeypatch):
    def _make(legacy):
        # 两种取值用不同包名，避免 sys.modules 中缓存的 settings 模块串用
        name = f"shared_pkg_{str(legacy).lower()}"
        pkg = tmp_path / name
        pkg.mkdir()
        (tmp_path / "crawlo.cfg").write_text(
            f"[settings]\ndefault = {name}.settings\n", encoding="utf-8"
        )
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "settings.py").write_text(
            f"PROJECT_NAME = '{name}'\nCONCURRENCY = 8\nSPIDER_MODULES = []\n"
            f"LOG_LEVEL = 'ERROR'\nLEGACY_SHARED_SETTINGS = {legacy!r}\n",
            encoding="utf-8",
        )
        monkeypatch.chdir(tmp_path)
        monkeypatch.syspath_prepend(str(tmp_path))
        # 切换到临时项目：清掉此前加载的项目配置
        app_mod.reset_global_context()

    yield _make
    app_mod.reset_global_context()


def test_default_false_processes_have_own_settings(project):
    project(False)
    p1, p2 = CrawlerProcess(), CrawlerProcess()

    assert p1._settings is not p2._settings
    assert not p1.app.is_default and p1.app is not p2.app

    p1._settings.set("CONCURRENCY", 3)
    assert p2._settings.get_int("CONCURRENCY") == 8
    assert initialize_framework().get_int("CONCURRENCY") == 8


def test_legacy_true_processes_share_global_settings(project):
    project(True)
    p1, p2 = CrawlerProcess(), CrawlerProcess()

    assert p1._settings is p2._settings is initialize_framework()
    assert p1.app is p2.app is Application.default()

    p1._settings.set("CONCURRENCY", 3)
    assert p2._settings.get_int("CONCURRENCY") == 3
