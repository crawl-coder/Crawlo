# -*- coding: utf-8 -*-
"""
REDIS_URL 为主配置（SET-09）：设置了 REDIS_URL 时，以下读取方此前只按 REDIS_HOST / REDIS_PORT 分项连接，
会连到默认的 127.0.0.1:6379（rc1 长跑中发现：分布式 worker 的 item 指纹写到了另一个 Redis）：
- RedisDedupPipeline；
- auto 模式启动时的 Redis 可用性探测；
- 自适应选择器的 Redis 存储后端（每 crawler 服务与类级配置两条路径）。
"""

from types import SimpleNamespace

import pytest

from crawlo.settings.setting_manager import SettingManager

URL = "redis://:secret@10.1.2.3:6390/5"


def _settings(**kv):
    s = SettingManager()
    for k, v in kv.items():
        s.set(k, v)
    return s


async def test_redis_dedup_pipeline_uses_redis_url(monkeypatch):
    from crawlo.pipelines.dedup import redis as mod

    seen = []

    class _Pool:
        async def get_connection(self):
            class _C:
                async def ping(self):
                    return True

            return _C()

    def fake_get_redis_pool(url, **kw):
        seen.append(url)
        return _Pool()

    monkeypatch.setattr(mod, "get_redis_pool", fake_get_redis_pool)
    crawler = SimpleNamespace(settings=_settings(REDIS_URL=URL), spider=None)
    pipeline = mod.RedisDedupPipeline.from_crawler(crawler)
    await pipeline._ensure_redis_connection()
    assert seen == [URL]


async def test_redis_dedup_pipeline_falls_back_to_parts(monkeypatch):
    from crawlo.pipelines.dedup import redis as mod

    seen = []

    class _Pool:
        async def get_connection(self):
            class _C:
                async def ping(self):
                    return True

            return _C()

    monkeypatch.setattr(
        mod, "get_redis_pool", lambda url, **kw: seen.append(url) or _Pool()
    )
    crawler = SimpleNamespace(
        settings=_settings(REDIS_HOST="10.9.9.9", REDIS_PORT=6391), spider=None
    )
    await mod.RedisDedupPipeline.from_crawler(crawler)._ensure_redis_connection()
    assert seen and "10.9.9.9:6391" in seen[0]


def test_auto_mode_probe_uses_redis_url(monkeypatch):
    import redis

    from crawlo import project

    seen = []

    class _Client:
        def ping(self):
            return True

        def close(self):
            pass

    monkeypatch.setattr(
        redis.Redis,
        "from_url",
        classmethod(lambda cls, url, **kw: seen.append(url) or _Client()),
    )
    assert project._is_redis_available(_settings(REDIS_URL=URL)) is True
    assert URL in seen


def test_adaptive_service_redis_backend_uses_redis_url(monkeypatch):
    from crawlo.http import adaptive_service
    import crawlo.utils.adaptive_selector as selector

    captured = {}

    class _Storage:
        def __init__(self, **kw):
            captured.update(kw)

    monkeypatch.setattr(selector, "FingerprintStorage", _Storage)
    service = adaptive_service.AdaptiveSelectorService(
        _settings(REDIS_URL=URL, ADAPTIVE_STORAGE_BACKEND="redis")
    )
    assert service.enabled
    assert captured["redis_url"] == URL
    service.close()


@pytest.mark.parametrize("settings", [None, {}])
def test_adaptive_redis_url_helpers_tolerate_missing_settings(settings):
    from crawlo.http.adaptive_service import _redis_url
    from crawlo.http.response_adaptive import _redis_url_of

    assert isinstance(_redis_url(settings), str)
    assert isinstance(_redis_url_of(settings), str)


def test_crawlo_config_auto_probes_redis_url(monkeypatch):
    from crawlo.core.config import factories

    seen = []
    monkeypatch.setattr(
        factories,
        "_probe_redis",
        lambda host, port, password, db, username=None: (
            seen.append((host, port, password, db)) or False
        ),
    )
    from crawlo.core.config import CrawloConfig

    CrawloConfig.auto(project_name="p", redis_url=URL)
    assert seen == [("10.1.2.3", 6390, "secret", 5)]
