"""
MW-06：HybridDownloader 与 DynamicRenderMiddleware 共用 RouteRules（crawlo/http/routing.py）。
- 路由矩阵：URL 模式 / 域名 × 动态 / 协议，两边判定一致；
- ``HYBRID_*`` 路由键作为 ``DYNAMIC_RENDER_*`` 的别名合并，设置时发 DeprecationWarning；
- 结果只取决于 URL，不按域名缓存（[04 B8][05 B15]）。
"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from crawlo import Request
from crawlo.http import routing
from crawlo.http.routing import RouteRules
from crawlo.settings.setting_manager import SettingManager

RULES = {
    "DYNAMIC_RENDER_URL_PATTERNS": [r"/spa/"],
    "DYNAMIC_RENDER_STATIC_PATTERNS": [r"/api/"],
    "DYNAMIC_RENDER_DOMAINS": ["js.example.com"],
    "DYNAMIC_RENDER_STATIC_DOMAINS": ["static.example.com"],
}

# (URL, 期望通道)；None = 未命中，由调用方按默认处理
MATRIX = [
    ("http://a.com/spa/1", "dynamic"),
    ("http://a.com/api/v1", "protocol"),
    ("http://js.example.com/page", "dynamic"),
    ("http://static.example.com/page", "protocol"),
    ("http://js.example.com/api/x", "protocol"),  # URL 模式优先于域名
    ("http://static.example.com/spa/x", "dynamic"),
    ("http://a.com/other", None),
]


def _settings(**values):
    s = SettingManager()
    for k, v in values.items():
        s.set(k, v)
    return s


@pytest.mark.parametrize("url,expected", MATRIX)
def test_route_matrix(url, expected):
    assert RouteRules.from_settings(_settings(**RULES)).match(url) == expected


@pytest.mark.parametrize("url,expected", MATRIX)
async def test_hybrid_and_middleware_agree(url, expected):
    from crawlo.downloader.hybrid_downloader import HybridDownloader
    from crawlo.middleware.dynamic_render_middleware import DynamicRenderMiddleware

    crawler = SimpleNamespace(settings=_settings(**RULES), stats=None, spider=None)
    hybrid = HybridDownloader(crawler)
    middleware = DynamicRenderMiddleware.create_instance(crawler)

    request = Request(url)
    await middleware.process_request(request, Mock())
    marked = (
        "dynamic"
        if request.meta.get("use_dynamic_loader")
        else "protocol"
        if request.meta.get("use_protocol_loader")
        else None
    )
    assert marked == expected
    # 无论中间件是否打标，Hybrid 的判定一致（未命中时 Hybrid 默认走协议）
    assert hybrid._determine_downloader_type(Request(url)) == (expected or "protocol")


def test_hybrid_keys_are_aliases_with_warning(monkeypatch):
    monkeypatch.setattr(routing, "_warned_aliases", set())
    # 设置旧键时 SettingManager 先告警一次（SET-09），读取时 RouteRules 再告警
    with pytest.warns(DeprecationWarning, match="HYBRID_DYNAMIC_DOMAINS"):
        settings = _settings(
            HYBRID_DYNAMIC_DOMAINS=["old.example.com"],
            DYNAMIC_RENDER_DOMAINS=["new.example.com"],
        )
    with pytest.warns(DeprecationWarning, match="HYBRID_DYNAMIC_DOMAINS"):
        rules = RouteRules.from_settings(settings)
    assert rules.match("http://old.example.com/") == "dynamic"
    assert rules.match("http://new.example.com/") == "dynamic"


def test_result_depends_only_on_url():
    rules = RouteRules(dynamic_patterns=[r"/d-"])
    assert rules.match("http://x.com/d-1") == "dynamic"
    assert rules.match("http://x.com/s-1") is None  # 同域其他 URL 不受影响
