#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""BOOT-06：统一插件注册表与 load_object 解析顺序"""

import collections
import sys

import pytest

from crawlo.utils import plugins


class _Fake:
    pass


@pytest.fixture
def cleanup():
    added = []
    yield added
    for kind, name in added:
        plugins.unregister(kind, name)


def test_path_with_colon_is_not_shadowed_by_short_name(cleanup):
    """[02 BUG-9]：注册了同名插件后，'collections:OrderedDict' 仍应解析为路径对象"""
    plugins.register("pipeline", "OrderedDict", _Fake, log=False)
    cleanup.append(("pipeline", "OrderedDict"))

    assert plugins.load_object("collections:OrderedDict") is collections.OrderedDict
    assert plugins.load_object("collections.OrderedDict") is collections.OrderedDict
    assert plugins.load_object("OrderedDict") is _Fake  # 裸名查注册表
    assert plugins.load_object("pipeline:OrderedDict") is _Fake


def test_missing_dependency_error_is_preserved(monkeypatch):
    """[10 A7]：模块存在但其依赖缺失时，保留原始 ImportError（指出真正缺的包）"""
    monkeypatch.setitem(sys.modules, "crawlo_probe_broken_mod", None)  # 导入即失败

    with pytest.raises(ImportError) as exc:
        plugins.load_object("crawlo_probe_broken_mod.Thing")
    assert exc.value.__cause__ is not None


def test_missing_attribute_and_unknown_registered_name():
    with pytest.raises(ImportError, match="没有 'Nope'"):
        plugins.load_object("collections.Nope")
    with pytest.raises(ImportError, match="未注册的 middleware"):
        plugins.load_object("middleware:does_not_exist")
    with pytest.raises(ImportError, match="既不是有效路径也不是已注册插件"):
        plugins.load_object("bare_unknown_name")


def test_register_validation():
    with pytest.raises(ValueError):
        plugins.register("unknown_kind", "x", _Fake)
    with pytest.raises(ValueError):
        plugins.register("middleware", "", _Fake)
    with pytest.raises(ValueError):
        plugins.register("middleware", "x", object())  # 非类
    with pytest.raises(ValueError):
        plugins.register("queue_backend", "x", 123)  # 非可调用


def test_legacy_entry_points_share_one_table(cleanup):
    import crawlo.downloader as downloader
    from crawlo import plugin
    from crawlo.queue import queue_manager
    from crawlo.utils.misc import load_object

    assert downloader.DOWNLOADER_MAP is plugins.registry("downloader")
    assert queue_manager._QUEUE_BUILDERS is plugins.registry("queue_backend")
    assert load_object is plugins.load_object

    downloader.register_downloader("probe_dl", _Fake)
    cleanup.append(("downloader", "probe_dl"))
    assert downloader.get_downloader_class("probe_dl") is _Fake
    assert plugins.get("downloader", "probe_dl") is _Fake

    plugin.register_middleware("probe_mw", _Fake)
    cleanup.append(("middleware", "probe_mw"))
    assert plugin.resolve_plugin("middleware:probe_mw") is _Fake
    assert "probe_mw" in plugin.get_registered_names()["middleware"]
    assert plugin.unregister_middleware("probe_mw") is True
    assert plugin.resolve_plugin("probe_mw") is None


def test_iter_spider_classes_forwarded():
    from crawlo.spider.loader import iter_spider_classes
    from crawlo.utils import misc

    with pytest.warns(DeprecationWarning, match='iter_spider_classes'):
        assert misc.iter_spider_classes is iter_spider_classes
    with pytest.raises(AttributeError):
        misc.no_such_name  # noqa: B018
