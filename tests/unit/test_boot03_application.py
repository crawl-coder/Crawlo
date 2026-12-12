#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
BOOT-03：Application（settings + 资源 + close）与配置隔离

- 同一解释器中两个无参 ``CrawlerProcess()`` 持有各自的 Application / 配置副本，
  不同 CONCURRENCY 互不影响，也不改写框架全局配置（修 [02 BUG-12]：此前在项目目录中
  所有无参 CrawlerProcess 拿到 ``initialize_framework()`` 缓存的同一 SettingManager）；
- ``get_global_context()`` / ``initialize_framework()`` 是 ``Application.default()`` 的兼容视图；
- ``Application.close()`` 释放登记的资源，独立实例不触碰进程级共享连接池；
- ``default_container`` / ``Container`` / ``inject`` / ``Scope`` / ``create_context`` 访问即弃用警告，
  构造 ``ApplicationContext()`` 不再写全局容器。

项目夹具只在模块开始 / 结束各重置一次框架状态（切换到临时项目所必需）；模块内各用例
修改各自 CrawlerProcess 的配置，无需逐用例 ``reset_*``，可按任意顺序运行。
"""

import asyncio
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from crawlo import Spider
from crawlo.core import application as app_mod
from crawlo.core.application import Application, ApplicationContext
from crawlo.crawler import CrawlerProcess
from crawlo.settings.setting_manager import SettingManager

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    """临时 Crawlo 项目（CONCURRENCY=8）；模块级切换 cwd / sys.path 并重置一次框架状态。"""
    root = tmp_path_factory.mktemp("boot03proj")
    pkg = root / "boot03_pkg"
    pkg.mkdir()
    (root / "crawlo.cfg").write_text(
        "[settings]\ndefault = boot03_pkg.settings\n", encoding="utf-8"
    )
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "settings.py").write_text(
        "PROJECT_NAME = 'boot03_pkg'\nCONCURRENCY = 8\nSPIDER_MODULES = []\n"
        "LOG_LEVEL = 'ERROR'\nSTATS_DUMP = False\n",
        encoding="utf-8",
    )
    mp = pytest.MonkeyPatch()
    mp.chdir(root)
    mp.syspath_prepend(str(root))
    app_mod.reset_global_context()
    yield root
    app_mod.reset_global_context()
    mp.undo()


def _probe_spider(name, seen):
    def start_requests(self):
        seen[name] = self.crawler.settings.get_int("CONCURRENCY")
        return []

    return type("_Probe", (Spider,), {"name": name, "start_requests": start_requests})


# ---------------------------------------------------------------- 配置隔离


def test_two_processes_have_independent_settings(project):
    from crawlo.core.application import initialize_framework

    p1, p2 = CrawlerProcess(), CrawlerProcess()

    assert p1.app is not p2.app
    assert p1.app.settings is not p2.app.settings
    assert p1.app.settings.get("PROJECT_NAME") == "boot03_pkg"  # 副本含项目配置

    p1.app.settings.set("CONCURRENCY", 2)
    assert p2.app.settings.get_int("CONCURRENCY") == 8
    assert initialize_framework().get_int("CONCURRENCY") == 8  # 全局配置未被改写


@pytest.mark.asyncio
async def test_two_processes_run_with_different_concurrency(project):
    """验收：同一解释器两个 CrawlerProcess 不同 CONCURRENCY 并发运行互不影响。"""
    seen = {}
    p1, p2 = CrawlerProcess(), CrawlerProcess()
    p1.app.settings.set("CONCURRENCY", 2)
    p2.app.settings.set("CONCURRENCY", 5)

    await asyncio.gather(
        p1.crawl(_probe_spider("boot03_probe_a", seen)),
        p2.crawl(_probe_spider("boot03_probe_b", seen)),
    )

    assert seen == {"boot03_probe_a": 2, "boot03_probe_b": 5}


def test_new_process_not_affected_by_earlier_mutation(project):
    """前面用例改过的 CONCURRENCY 不会泄漏到新的 CrawlerProcess（无需 reset_*）。"""
    p = CrawlerProcess()
    assert p.app.settings.get_int("CONCURRENCY") == 8
    p.app.settings.set("CONCURRENCY", 1)
    assert CrawlerProcess().app.settings.get_int("CONCURRENCY") == 8


def test_explicit_settings_object_is_used_as_is():
    settings = SettingManager()
    process = CrawlerProcess(settings)
    assert process.app.settings is settings
    assert process._settings is settings
    assert not process.app.is_default


# ---------------------------------------------------------------- 兼容视图


def test_default_application_is_compat_view(project):
    from crawlo.core.application import get_global_context, initialize_framework

    app = Application.default()
    assert app.is_default
    assert app is Application.default()
    assert app.context is get_global_context()
    assert app.settings is initialize_framework()


def test_reset_replaces_default_application():
    before = Application.default()
    ctx_before = app_mod.get_global_context()
    app_mod.reset_global_context()
    try:
        after = Application.default()
        assert after is not before
        assert app_mod.get_global_context() is not ctx_before
        assert after.context is app_mod.get_global_context()
    finally:
        app_mod.set_global_context(ctx_before)


def test_own_application_context_falls_back_to_default_context():
    """BOOT-05 之前，独立 Application 的 context 仍是默认上下文"""
    assert Application(SettingManager()).context is app_mod.get_global_context()


# ---------------------------------------------------------------- close()


class _SyncRes:
    def __init__(self, order, name):
        self.order, self.name = order, name

    def close(self):
        self.order.append(self.name)


class _AsyncRes(_SyncRes):
    async def close(self):
        self.order.append(self.name)


class _BrokenRes:
    def close(self):
        raise RuntimeError("boom")


@pytest.mark.asyncio
async def test_close_releases_resources_lifo_and_is_idempotent(monkeypatch):
    calls = []

    async def _fake_force_close():
        calls.append("pools")

    from crawlo.core.resource_scope import ResourceScope

    monkeypatch.setattr(ResourceScope, "_force_close_all_pools", _fake_force_close)

    order = []
    app = Application(SettingManager())
    first = app.add_resource(_SyncRes(order, "a"))
    app.add_resource(_BrokenRes())  # 单个资源失败不影响其余资源释放
    app.add_resource(_AsyncRes(order, "b"))
    assert first.name == "a"

    await app.close()
    await app.close()

    assert order == ["b", "a"]
    assert app.closed
    assert calls == []  # 独立实例不关闭进程级共享连接池


@pytest.mark.asyncio
async def test_default_close_cleans_context_and_pools(monkeypatch):
    calls = []

    async def _fake_force_close():
        calls.append("pools")

    from crawlo.core.resource_scope import ResourceScope

    monkeypatch.setattr(ResourceScope, "_force_close_all_pools", _fake_force_close)

    saved = app_mod.get_global_context()
    ctx = ApplicationContext()
    app_mod.set_global_context(ctx)
    try:
        order = []
        ctx.add_resource(_SyncRes(order, "ctx-res"))
        await Application.default().close()
        assert order == ["ctx-res"]
        assert calls == ["pools"]
    finally:
        app_mod.set_global_context(saved)


# ---------------------------------------------------------------- 弃用的 DI 容器


@pytest.mark.parametrize(
    "name", ["default_container", "Container", "inject", "Scope", "create_context"]
)
def test_container_symbols_warn_on_access(name):
    with pytest.warns(DeprecationWarning, match=name):
        obj = getattr(app_mod, name)
    assert obj is not None


def test_constructing_context_does_not_register_in_container():
    before = app_mod._default_container.registered_types()
    ApplicationContext()
    assert app_mod._default_container.registered_types() == before


def test_star_import_and_framework_import_do_not_warn():
    """``from crawlo.core.application import *`` 与常规框架导入不触发弃用警告（子进程严格模式）"""
    code = textwrap.dedent(
        """
        import sys
        sys.path.insert(0, %r)
        import warnings
        warnings.simplefilter("error", DeprecationWarning)
        from crawlo.core.application import *  # noqa: F401,F403
        import crawlo
        from crawlo.crawler import CrawlerProcess
        from crawlo.extensions.notifications.channels import get_dingtalk_channel
        from crawlo.utils.redis.pool import get_redis_manager
        get_dingtalk_channel()
        get_redis_manager()
        CrawlerProcess()
        print("OK")
        """
        % str(ROOT)
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(ROOT),
    )
    assert result.returncode == 0, result.stderr
    assert "OK" in result.stdout
