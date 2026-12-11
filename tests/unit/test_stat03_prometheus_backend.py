# -*- coding: UTF-8 -*-
"""STAT-03：Prometheus 后端

- get_stats() 返回统计镜像（原始 key → 值，含字符串），元信息走 get_metrics_info()
- 带标签子指标只解析一次（缓存）
- 构造不绑定端口；open() 启动 /metrics（幂等），首次写入自动 open，自动 open 失败不影响统计
"""

import socket
import urllib.request
from types import SimpleNamespace
from unittest.mock import patch

import pytest

prometheus_client = pytest.importorskip("prometheus_client")

from crawlo.stats.prometheus_backend import PrometheusStatsBackend  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("", 0))
        return s.getsockname()[1]


def _port_is_bindable(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("", port))
        except OSError:
            return False
        return True


@pytest.fixture
def backend():
    b = PrometheusStatsBackend(port=0)
    yield b
    b.close()


# ── 生命周期：server 启动移到 open ─────────────────────────


def test_constructor_does_not_bind_port():
    port = _free_port()
    b = PrometheusStatsBackend(port=port)
    try:
        assert b.is_open is False
        assert _port_is_bindable(port), "构造后端不应占用端口"
    finally:
        b.close()


def test_open_serves_metrics_and_is_idempotent(backend):
    backend.open()
    backend.open()  # 幂等
    assert backend.is_open
    backend.inc_value("response_received_count", 3)
    port = backend.get_metrics_info()["port"]
    with urllib.request.urlopen(f"http://localhost:{port}/metrics", timeout=5) as r:
        body = r.read().decode()
    assert "crawlo_response_received_count_total" in body


def test_close_releases_port():
    port = _free_port()
    b = PrometheusStatsBackend(port=port)
    b.open()
    assert not _port_is_bindable(port)
    b.close()
    assert b.is_open is False
    assert _port_is_bindable(port)


def test_first_write_auto_opens(backend):
    assert backend.is_open is False
    backend.inc_value("x")
    assert backend.is_open is True


def test_string_only_writes_do_not_open(backend):
    backend.set_value("start_time", "2026-01-01 00:00:00")
    assert backend.is_open is False


def test_auto_open_failure_keeps_stats():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(("", 0))
        blocker.listen(1)
        busy = blocker.getsockname()[1]
        b = PrometheusStatsBackend(port=busy)
        try:
            b.inc_value("item_successful_count", 2)  # 不抛
            b.inc_value("item_successful_count", 3)
            assert b.is_open is False
            assert b.get_value("item_successful_count") == 5
            with pytest.raises(OSError):
                b.open()  # 显式 open 仍然报错
        finally:
            b.close()


# ── get_stats 返回镜像 ─────────────────────────────────────


def test_get_stats_is_mirror_of_all_values(backend):
    backend.inc_value("response_received_count", 2)
    backend.inc_value("response_received_count")
    backend.set_value("start_time", "2026-01-01 00:00:00")
    backend.set_value("avg_response_time_ms", 12.5)
    backend.max_value("max_depth", 3)
    backend.max_value("max_depth", 1)
    backend.min_value("min_latency", 5)
    backend.min_value("min_latency", 2)
    assert backend.get_stats() == {
        "response_received_count": 3,
        "start_time": "2026-01-01 00:00:00",
        "avg_response_time_ms": 12.5,
        "max_depth": 3,
        "min_latency": 2,
    }
    # 字符串值不导出为指标
    info = backend.get_metrics_info()
    assert info["counter_count"] == 1
    assert info["gauge_count"] == 3


def test_get_stats_returns_copy(backend):
    backend.inc_value("a")
    snap = backend.get_stats()
    snap["a"] = 999
    assert backend.get_value("a") == 1


def test_metrics_info_shape(backend):
    info = backend.get_metrics_info()
    assert info["metrics_endpoint"] == f"http://localhost:{info['port']}/metrics"
    assert info["opened"] is False
    assert set(info) >= {"labels", "counter_count", "gauge_count"}


def test_clear_resets_mirror_and_metrics(backend):
    backend.inc_value("a", 4)
    backend.set_value("b", 1.0)
    backend.clear()
    assert backend.get_stats() == {}
    backend.inc_value("a", 2)  # 不报 Duplicated timeseries
    assert backend.get_stats() == {"a": 2}


def test_negative_increment_does_not_raise(backend):
    backend.inc_value("pending", 3)
    backend.inc_value("pending", -1)  # Counter 不能减；只记镜像
    assert backend.get_value("pending") == 2


def test_set_then_inc_same_key_matches_memory_semantics(backend):
    # StatsCollector.inc_value(start=...) 首次走 set_value，后续走 inc_value
    backend.set_value("retry_count", 10)
    backend.inc_value("retry_count", 1)
    assert backend.get_value("retry_count") == 11


# ── 子指标缓存 ─────────────────────────────────────────────


def test_labelled_child_resolved_once(backend):
    calls = []
    real = prometheus_client.Counter.labels

    def spy(self, *a, **kw):
        calls.append(kw)
        return real(self, *a, **kw)

    with patch.object(prometheus_client.Counter, "labels", spy):
        for _ in range(100):
            backend.inc_value("request_count")
    assert len(calls) == 1
    assert backend.get_value("request_count") == 100


# ── 与 StatsCollector 联动（B17） ───────────────────────────


def test_collector_close_sees_real_stats_and_rates():
    from crawlo.settings.setting_manager import SettingManager
    from crawlo.stats.collector import StatsCollector

    settings = SettingManager()
    settings.set("STATS_BACKEND", "prometheus")
    settings.set("PROMETHEUS_METRICS_PORT", 0)
    crawler = SimpleNamespace(settings=settings, spider=SimpleNamespace(name="s"))
    collector = StatsCollector(crawler)
    try:
        assert isinstance(collector.backend, PrometheusStatsBackend)
        collector.set_value("start_time", "2026-01-01 00:00:00")
        collector.inc_value("item_successful_count", 6)
        collector.inc_value("response_received_count", 6)
        collector.close_spider(crawler.spider, "finished")
        stats = collector.get_stats()
        assert stats["item_successful_count"] == 6
        assert stats["reason"] == "finished"
        assert "elapsed_time" in stats
        assert "items_per_minute" in stats
    finally:
        collector.close()
