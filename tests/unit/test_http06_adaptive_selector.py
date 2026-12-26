# -*- coding: utf-8 -*-
"""HTTP-06：自适应选择器——id 后缀错位 [10 A1]、settings 未传入 [10 A2][05 B6b]、
find_similar AttributeError [05 B6]，以及重新初始化时旧存储泄漏、误导性告警。
"""

import logging
import os

import pytest

from crawlo.http.response import Response
from crawlo.http.response_adaptive import ResponseAdaptiveMixin
from crawlo.settings.setting_manager import SettingManager

ORIGINAL = """
<html><body><ul class="news">
  <li class="item"><a href="/a1">Alpha headline first</a></li>
  <li class="item"><a href="/a2">Bravo second story</a></li>
  <li class="item"><a href="/a3">Charlie third report</a></li>
</ul><h1 class="title">Main page title here</h1></body></html>
"""
CHANGED = """
<html><body><ul class="feed">
  <li class="entry"><a href="/a1">Alpha headline first</a></li>
  <li class="entry"><a href="/a2">Bravo second story</a></li>
  <li class="entry"><a href="/a3">Charlie third report</a></li>
</ul><h1 class="heading">Main page title here</h1></body></html>
"""
URL = 'https://http06.example/list.html'


@pytest.fixture
def adaptive_settings(tmp_path, monkeypatch):
    """模拟 Crawler 注入 settings（不调用 configure_adaptive）；CWD 指向另一个空目录"""
    from crawlo.logging.manager import LogManager

    cwd = tmp_path / 'cwd'
    cwd.mkdir()
    # 全局日志配置可能残留相对 LOG_FILE（如 'logs/crawlo.log'），chdir 后会在 cwd 里建 logs/
    config = LogManager().config
    old_file_path = config.file_path if config else None
    if config and config.file_path and not os.path.isabs(config.file_path):
        config.file_path = str(tmp_path / 'logs' / 'crawlo.log')
    monkeypatch.chdir(cwd)
    Response._cleanup_adaptive()
    db = str(tmp_path / 'from_settings.db')
    ResponseAdaptiveMixin._adaptive_settings = SettingManager(
        {
            'ADAPTIVE_SQLITE_PATH': db,
            'ADAPTIVE_SIMILARITY_THRESHOLD': 0.0,
        }
    )
    yield db, cwd
    Response._cleanup_adaptive()
    ResponseAdaptiveMixin._adaptive_settings = None
    if config and old_file_path is not None:
        config.file_path = old_file_path


def test_all_three_elements_relocated_using_injected_settings(adaptive_settings):
    db, cwd = adaptive_settings
    r1 = Response(url=URL, body=ORIGINAL.encode())
    assert len(r1.css('li.item', adaptive=True, identifier='news')) == 3

    r2 = Response(url=URL, body=CHANGED.encode())
    assert len(r2.css('li.item')) == 0
    relocated = r2.css('li.item', adaptive=True, identifier='news')
    texts = {t.strip() for t in relocated.css('a::text').getall()}
    assert {
        'Alpha headline first',
        'Bravo second story',
        'Charlie third report',
    } <= texts

    # 指纹写到 ADAPTIVE_SQLITE_PATH，而不是 CWD 下的默认文件（忽略无关的日志目录）
    assert os.path.exists(db)
    assert [p for p in os.listdir(cwd) if os.path.isfile(cwd / p)] == []
    assert Response._adaptive_config_key == ('sqlite', db, 0.0)


def test_single_result_legacy_key_without_suffix(adaptive_settings):
    r1 = Response(url=URL, body=ORIGINAL.encode())
    assert len(r1.css('h1.title', adaptive=True, identifier='title')) == 1
    # 单结果存为 'title'（不带 _0 后缀）
    assert r1._retrieve_element_fingerprint('title') is not None
    assert r1._retrieve_element_fingerprint('title_0') is None

    r2 = Response(url=URL, body=CHANGED.encode())
    got = r2.css('h1.title', adaptive=True, identifier='title')
    assert got.css('::text').get().strip() == 'Main page title here'


def test_find_similar_does_not_raise_and_handles_suffixed_ids(adaptive_settings):
    r1 = Response(url=URL, body=ORIGINAL.encode())
    r1.css('li.item', adaptive=True, identifier='news')
    assert not hasattr(r1, 'selector')

    r2 = Response(url=URL, body=CHANGED.encode())
    similar = r2.find_similar('news', threshold=10)
    assert len(similar) > 0
    assert r2.find_similar('missing-id') == []


def test_reinit_with_new_settings_closes_previous_storage(tmp_path, adaptive_settings):
    assert Response._is_adaptive_enabled() is True
    old = Response._adaptive_storage
    closed = []
    real_close = old.close
    old.close = lambda: (closed.append(True), real_close())

    ResponseAdaptiveMixin._adaptive_settings = SettingManager(
        {'ADAPTIVE_SQLITE_PATH': str(tmp_path / 'second.db')}
    )
    assert Response._is_adaptive_enabled() is True
    assert Response._adaptive_storage is not old
    assert closed == [True]


def test_configure_adaptive_closes_previous_storage(tmp_path, adaptive_settings):
    assert Response._is_adaptive_enabled() is True
    old = Response._adaptive_storage
    closed = []
    real_close = old.close
    old.close = lambda: (closed.append(True), real_close())

    Response.configure_adaptive(storage_file=str(tmp_path / 'manual.db'))
    assert closed == [True]
    # 手动配置不被注入的 settings 覆盖
    manual = Response._adaptive_storage
    assert Response._is_adaptive_enabled() is True
    assert Response._adaptive_storage is manual


def test_init_failure_warns_once_without_misleading_setting_name(
    tmp_path, monkeypatch, caplog
):
    import crawlo.utils.adaptive_selector as adp

    Response._cleanup_adaptive()
    ResponseAdaptiveMixin._adaptive_settings = SettingManager(
        {'ADAPTIVE_SQLITE_PATH': str(tmp_path / 'x.db')}
    )
    calls = []

    class _Boom:
        def __init__(self, **kwargs):
            calls.append(kwargs)
            raise OSError('disk full')

    monkeypatch.setattr(adp, 'FingerprintStorage', _Boom)
    try:
        r = Response(url=URL, body=ORIGINAL.encode())
        with caplog.at_level(logging.WARNING):
            for _ in range(3):
                assert len(r.css('li.item', adaptive=True, identifier='n')) == 3
                assert len(r.css('li.nothing', adaptive=True, identifier='z')) == 0
        assert len(calls) == 1  # 同一配置失败后不再每次重试
        assert 'ADAPTIVE_SELECTOR_ENABLED' not in caplog.text
        assert 'disk full' in caplog.text
    finally:
        Response._cleanup_adaptive()
        ResponseAdaptiveMixin._adaptive_settings = None


def test_find_similar_on_non_html_returns_empty(adaptive_settings):
    r1 = Response(url=URL, body=ORIGINAL.encode())
    r1.css('li.item', adaptive=True, identifier='news')
    r2 = Response(url=URL, body=b'')
    assert list(r2.find_similar('news')) == []
