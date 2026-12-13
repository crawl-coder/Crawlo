"""浏览器下载器并发缺陷回归测试（DL-B10 / DL-B12 / DL-B13）。

CI 不安装浏览器依赖：playwright / DrissionPage 通过 sys.modules 注入桩模块，
浏览器对象全部用 fake 替代，只验证并发与线程语义。
"""

import asyncio
import importlib
import logging
import sys
import threading
import time
import types
from types import SimpleNamespace

import pytest

from crawlo import Request
from crawlo.settings.setting_manager import SettingManager


def _crawler(**settings):
    s = SettingManager()
    for k, v in settings.items():
        s.set(k, v)
    return SimpleNamespace(settings=s, spider=None)


def _import_with_stubs(monkeypatch, module_name, stubs):
    """注入桩模块后导入 module_name；测试结束时恢复 sys.modules。"""
    # 先在无桩环境下导入父包（其导入期会用 find_spec 探测可选依赖）
    pkg_name, _, attr = module_name.rpartition(".")
    pkg = importlib.import_module(pkg_name)
    for name, attrs in stubs.items():
        mod = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(mod, k, v)
        monkeypatch.setitem(sys.modules, name, mod)
    # setitem + delitem：测试结束时先恢复为 None 再删除（或恢复原值），
    # 确保用桩模块导入的版本不残留到其他测试
    monkeypatch.setitem(sys.modules, module_name, None)
    monkeypatch.delitem(sys.modules, module_name)
    monkeypatch.setattr(pkg, attr, None, raising=False)
    monkeypatch.delattr(pkg, attr)
    mod = importlib.import_module(module_name)
    return mod


# ---------------------------------------------------------------- DL-B10


class _FakePage:
    def __init__(self):
        self.closed = False

    async def close(self):
        self.closed = True

    async def goto(self, url, timeout=None):
        return None


class _FakeContext:
    async def new_page(self):
        return _FakePage()

    async def close(self):
        return None


def _playwright_pool_host(monkeypatch, max_pages):
    stub = {
        "playwright": {},
        "playwright.async_api": {"Page": object, "BrowserContext": object},
    }
    pool_mod = _import_with_stubs(
        monkeypatch, "crawlo.downloader.playwright_pool", stub
    )
    ctx_mod = _import_with_stubs(
        monkeypatch, "crawlo.downloader.playwright_context", stub
    )

    class _Host(pool_mod.PagePoolMixin, ctx_mod.ContextProxyMixin):
        def __init__(self):
            self.logger = logging.getLogger("test.playwright")
            self.single_browser_mode = True
            self.max_pages_per_browser = max_pages
            self._page_pool = []
            self._used_pages = set()
            self._page_semaphore = asyncio.Semaphore(max_pages)
            self._page_semaphore_lock = asyncio.Lock()
            self.context = _FakeContext()

        async def _create_context(self, proxy=None):
            self._current_proxy = proxy
            return _FakeContext()

        async def _apply_global_settings(self):
            return None

    return _Host()


def _cloakbrowser_host(max_pages):
    from crawlo.downloader.cloakbrowser_downloader import CloakBrowserDownloader

    dl = CloakBrowserDownloader(_crawler())
    dl.max_pages = max_pages
    dl._page_semaphore = asyncio.Semaphore(max_pages)
    dl._context = _FakeContext()

    async def _create_context(proxy=None):
        return _FakeContext()

    dl._create_context = _create_context
    return dl


async def _assert_waiter_survives_rebuild(host, max_pages):
    held = [await host._get_page() for _ in range(max_pages)]
    waiter = asyncio.create_task(host._get_page())
    await asyncio.sleep(0.01)
    assert not waiter.done(), "页面已占满，等待者应在排队"

    await host._rebuild_context("http://new-proxy:8080")

    # 修复前：新建信号量 + 清空 _used_pages，等待者永远挂起
    new_page = await asyncio.wait_for(waiter, timeout=1.0)
    assert all(p.closed for p in held)

    # 旧页面归还：不在池中，只关闭，不应重复 release
    for p in held:
        await host._release_page(p)
    await host._release_page(new_page)
    # 名额恰好恢复到上限（没有泄漏也没有超发）
    assert host._page_semaphore._value == max_pages
    assert not host._used_pages


async def test_dl_b10_playwright_rebuild_does_not_strand_waiters(monkeypatch):
    host = _playwright_pool_host(monkeypatch, max_pages=2)
    await _assert_waiter_survives_rebuild(host, 2)


async def test_dl_b10_cloakbrowser_rebuild_does_not_strand_waiters():
    host = _cloakbrowser_host(max_pages=2)
    await _assert_waiter_survives_rebuild(host, 2)


# ---------------------------------------------------------------- DL-B12


async def test_dl_b12_drissionpage_downloads_do_not_overlap(monkeypatch):
    mod = _import_with_stubs(
        monkeypatch,
        "crawlo.downloader.drissionpage_downloader",
        {"DrissionPage": {"ChromiumPage": object, "ChromiumOptions": object}},
    )
    dl = mod.DrissionPageDownloader(_crawler())
    dl.page = object()

    state = {"active": 0, "max": 0}
    guard = threading.Lock()

    def _download_sync(request):
        with guard:
            state["active"] += 1
            state["max"] = max(state["max"], state["active"])
        time.sleep(0.05)
        with guard:
            state["active"] -= 1
        return request.url

    dl._download_sync = _download_sync
    results = await asyncio.gather(
        dl.download(Request(url="https://a.example.com/")),
        dl.download(Request(url="https://b.example.com/")),
        dl.download(Request(url="https://c.example.com/")),
    )
    assert results == [
        "https://a.example.com/",
        "https://b.example.com/",
        "https://c.example.com/",
    ]
    assert state["max"] == 1, "共用标签页的同步下载不应重叠执行"


# ---------------------------------------------------------------- DL-B13


async def test_dl_b13_camoufox_uses_single_browser_thread(monkeypatch):
    from crawlo.downloader.camoufox_downloader import CamoufoxDownloader

    threads = {"create": set(), "download": set(), "close": set()}

    class _Page:
        url = "https://example.com/"

        def goto(self, url, wait_until=None):
            threads["download"].add(threading.get_ident())
            time.sleep(0.01)
            return None

        def content(self):
            threads["download"].add(threading.get_ident())
            return "<html></html>"

        def close(self):
            threads["close"].add(threading.get_ident())

    class _BrowserInstance:
        def new_page(self):
            threads["create"].add(threading.get_ident())
            return _Page()

    class _Camoufox:
        def __init__(self, **config):
            threads["create"].add(threading.get_ident())

        def __enter__(self):
            return _BrowserInstance()

        def __exit__(self, *exc):
            threads["close"].add(threading.get_ident())

    monkeypatch.setitem(
        sys.modules, "camoufox", types.SimpleNamespace(Camoufox=_Camoufox)
    )
    monkeypatch.setitem(sys.modules, "camoufox.addons", None)

    dl = CamoufoxDownloader(_crawler())
    reqs = [Request(url=f"https://example.com/{i}") for i in range(8)]
    responses = await asyncio.gather(*(dl.download(r) for r in reqs))
    assert all(r is not None and r.status == 200 for r in responses)

    # 代理切换触发重启：关闭与重建也必须在同一线程
    proxied = Request(url="https://example.com/p")
    proxied.proxy = "http://proxy:1"
    await dl.download(proxied)
    await dl.close()

    all_threads = threads["create"] | threads["download"] | threads["close"]
    assert threads["create"] and threads["download"] and threads["close"]
    assert len(all_threads) == 1, f"同步 API 对象被跨线程使用: {threads}"
    assert threading.get_ident() not in all_threads
    assert dl._executor is None
