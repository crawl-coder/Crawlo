# -*- coding: utf-8 -*-
"""
HTTP-06（1.8）：每个 crawler 一份 AdaptiveSelectorService。
- 两个并发 crawler 的配置（存储路径、阈值）互不影响（此前类级全局，后启动的覆盖先启动的）；
- 命中时的指纹保存在后台线程执行，同一键本次运行只提交一次（此前每次命中都同步查询 + 写入）；
- 未绑定服务时沿用类级配置；
- ADAPTIVE_SQLITE_PATH 留空时默认 ~/.crawlo/adaptive/<PROJECT_NAME>.db，当前目录已有旧文件时继续用它。
"""

import asyncio
import os
import threading

import pytest

from crawlo.http.adaptive_service import (
    AdaptiveSelectorService,
    current_adaptive_service,
    resolve_sqlite_path,
)
from crawlo.http.response import Response
from crawlo.settings.setting_manager import SettingManager
from tests.unit.test_http06_adaptive_selector import CHANGED, ORIGINAL, URL


def _service(db, **extra):
    settings = SettingManager()
    settings.set('ADAPTIVE_SQLITE_PATH', str(db))
    settings.set('ADAPTIVE_SIMILARITY_THRESHOLD', 0.0)
    for k, v in extra.items():
        settings.set(k, v)
    return AdaptiveSelectorService(settings)


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Response._cleanup_adaptive()
    yield
    Response._cleanup_adaptive()


async def _crawl_like(service, body):
    """模拟一个 crawler 的任务树：绑定服务后解析页面"""
    current_adaptive_service.set(service)
    response = Response(url=URL, body=body.encode())
    return response.css('li.item', adaptive=True, identifier='news')


async def test_two_crawlers_use_their_own_storage(tmp_path):
    a = _service(tmp_path / 'a.db')
    b = _service(tmp_path / 'b.db', ADAPTIVE_MAX_FINGERPRINT_ELEMENTS=1)
    await asyncio.gather(
        asyncio.create_task(_crawl_like(a, ORIGINAL)),
        asyncio.create_task(_crawl_like(b, ORIGINAL)),
    )
    a.close()
    b.close()
    assert os.path.exists(tmp_path / 'a.db') and os.path.exists(tmp_path / 'b.db')
    # b 只保存 1 个元素的指纹（ADAPTIVE_MAX_FINGERPRINT_ELEMENTS=1），a 保存 3 个
    a2 = _service(tmp_path / 'a.db')
    b2 = _service(tmp_path / 'b.db')
    assert a2.retrieve(URL, 'news_2') is not None
    assert b2.retrieve(URL, 'news_0') is not None
    assert b2.retrieve(URL, 'news_2') is None
    # 各自的存储都能把改版后的页面重定位回来
    got = await _crawl_like(a2, CHANGED)
    texts = {t.strip() for t in got.css('a::text').getall()}
    assert 'Charlie third report' in texts
    a2.close()
    b2.close()


async def test_save_runs_off_event_loop_and_only_once(tmp_path, monkeypatch):
    service = _service(tmp_path / 's.db')
    assert service.enabled
    threads = []
    real_save = service.storage.save
    real_retrieve = service.storage.retrieve

    def save(*a, **k):
        threads.append(threading.current_thread().name)
        return real_save(*a, **k)

    lookups = []

    def retrieve(*a, **k):
        lookups.append(1)
        return real_retrieve(*a, **k)

    monkeypatch.setattr(service.storage, 'save', save)
    monkeypatch.setattr(service.storage, 'retrieve', retrieve)
    current_adaptive_service.set(service)
    for _ in range(20):
        Response(url=URL, body=ORIGINAL.encode()).css(
            'li.item', adaptive=True, identifier='news'
        )
    service.close()
    assert threads and all(name.startswith('crawlo-adaptive') for name in threads)
    assert len(threads) == 3  # 3 个元素各保存一次，此后的 19 次命中不再提交
    assert len(lookups) == 3  # 此前每次命中都先查询（20 × 3 次）


def test_default_path_is_not_cwd(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    settings = SettingManager()
    settings.set('PROJECT_NAME', 'my proj')
    path = resolve_sqlite_path(settings)
    assert path == str(tmp_path / 'home' / '.crawlo' / 'adaptive' / 'my_proj.db')
    # 当前目录已有 1.8 之前的默认文件：继续使用，保留已学到的指纹
    (tmp_path / 'adaptive_fingerprints.db').write_bytes(b'')
    assert resolve_sqlite_path(settings) == 'adaptive_fingerprints.db'
    settings.set('ADAPTIVE_SQLITE_PATH', '/explicit.db')
    assert resolve_sqlite_path(settings) == '/explicit.db'


def test_without_service_class_level_still_works(tmp_path):
    Response.configure_adaptive(storage_file=str(tmp_path / 'manual.db'))
    r1 = Response(url=URL, body=ORIGINAL.encode())
    assert len(r1.css('li.item', adaptive=True, identifier='news')) == 3
    r2 = Response(url=URL, body=CHANGED.encode())
    texts = {
        t.strip()
        for t in r2.css('li.item', adaptive=True, identifier='news')
        .css('a::text')
        .getall()
    }
    assert 'Bravo second story' in texts
