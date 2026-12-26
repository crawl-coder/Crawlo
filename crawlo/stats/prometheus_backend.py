#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
Prometheus 统计后端
===================
将 Crawlo 框架内部统计 key 自动映射为 Prometheus 指标，
并在指定端口暴露 /metrics 端点供 Prometheus Server 拉取。

使用方式：
    # settings.py
    STATS_BACKEND = 'prometheus'
    PROMETHEUS_METRICS_PORT = 9100      # 设为 0 则自动分配可用端口

依赖：
    pip install crawlo[monitoring]
    # 或 pip install prometheus-client>=0.19.0

映射规则（简单且可预测）：
    - inc_value(key, count) -> Counter（累计型，首次出现时创建）
    - set_value(key, value) -> Gauge（仅数值；字符串值不导出）

STAT-03：
    - get_stats() 返回与 Memory 后端同形的统计镜像（原始 key → 值，含字符串），
      收尾打印 / write_stats_record / checkpoint 都能拿到真实数据；
      端点等元信息改由 get_metrics_info() 提供。
    - 带标签的子指标（metric.labels(...)）只解析一次并缓存，热路径不再每次查标签。
    - 构造时不再绑定端口；/metrics 服务在 open() 时启动。未显式 open() 时，
      第一次写入指标会自动 open（失败只记日志、不影响统计）。
"""

from __future__ import annotations

import atexit
import logging
import re
import threading
from typing import Any, Dict, Optional

from crawlo.stats.backends import StatsBackend

try:
    from prometheus_client import Counter, Gauge, CollectorRegistry
    from prometheus_client.exposition import start_http_server

    PROMETHEUS_AVAILABLE = True
except ImportError:
    PROMETHEUS_AVAILABLE = False

logger = logging.getLogger(__name__)

# 任何非 [a-zA-Z0-9_] 字符统一替换为下划线。
# 覆盖：斜杠、连字符、点（hostname）、括号、中文 reason 等。
_INVALID_CHARS = re.compile(r'[^a-zA-Z0-9_]')
# Prometheus 标签名规则
_LABEL_NAME = re.compile(r'^[a-zA-Z_][a-zA-Z0-9_]*$')


def _sanitize_metric_name(key: str, prefix: str = "crawlo") -> str:
    """将框架 key 转换为合法 Prometheus 指标名。

    示例：
        'response_received_count'              -> 'crawlo_response_received_count'
        'downloader/exception_count'           -> 'crawlo_downloader_exception_count'
        'offsite_request_count/www.example.com'-> 'crawlo_offsite_request_count_www_example_com'
        'request_ignore_count/reason/状态码 403'-> 'crawlo_request_ignore_count_reason_403'
    """
    name = _INVALID_CHARS.sub('_', key.lower())
    while '__' in name:
        name = name.replace('__', '_')
    name = name.strip('_')
    return f"{prefix}_{name}"


class PrometheusStatsBackend(StatsBackend):
    """Prometheus 统计后端

    映射规则（简单且可预测，不做后缀猜测）：
        - inc_value(key, count)  -> Counter（累计型，key 首次出现时创建）
        - set_value(key, value)  -> Gauge（仅当 value 可转为 float；字符串值只进镜像）

    为什么不做后缀自动判型：
        框架 key 命名并不统一（如 'response_total_bytes' 用 inc_value，
        'avg_response_time_ms' 用 set_value），靠后缀猜类型既不可靠也无必要——
        调用方已通过选择 inc_value / set_value 表达了语义。

    生命周期：
        构造只做校验与初始化，不监听端口；open() 启动 /metrics HTTP 服务（幂等），
        close() 停止服务。未调用 open() 时首次写入指标会自动 open。
    """

    def __init__(
        self,
        prefix: str = "crawlo",
        port: int = 9100,
        labels: Optional[Dict[str, str]] = None,
        registry: Optional[CollectorRegistry] = None,
    ):
        if not PROMETHEUS_AVAILABLE:
            raise ImportError(
                "prometheus-client is required for PrometheusStatsBackend.\n"
                "Install: pip install crawlo[monitoring]"
            )

        self._prefix = prefix
        self._labels = labels or {'spider': 'default', 'worker_id': 'default'}
        self._registry = registry or CollectorRegistry()

        # 提前校验标签名合法性，避免创建 Counter/Gauge 时才崩溃
        # Prometheus 标签名必须匹配 [a-zA-Z_][a-zA-Z0-9_]*
        for label_name in self._labels:
            if not _LABEL_NAME.match(label_name):
                raise ValueError(
                    f"Invalid Prometheus label name: {label_name!r}. "
                    "Label names must match [a-zA-Z_][a-zA-Z0-9_]*. "
                    f"Candidate fix: check PROMETHEUS_LABELS in settings."
                )

        # 线程锁保护下列字典的并发访问（调用方始终先持锁再调 _*_child）
        self._lock = threading.Lock()

        # 指标对象缓存；值为 None 表示该 key 因指标名非法被跳过
        self._counters: Dict[str, Optional[Counter]] = {}
        self._gauges: Dict[str, Optional[Gauge]] = {}
        # 带标签子指标缓存（STAT-03）：原始 key → labels(...) 子对象（None 表示跳过）。
        # 以原始 key 为索引，热路径命中缓存时连 _sanitize_metric_name 也省掉。
        self._counter_children: Dict[str, Any] = {}
        self._gauge_children: Dict[str, Any] = {}
        # 统计镜像（STAT-03）：原始 key → 值，与 MemoryStatsBackend.get_stats() 同形，
        # 字符串值（start_time / reason 等）也保留，供收尾速率计算与打印。
        self._mirror: Dict[str, Any] = {}

        # HTTP server 在 open() 中启动（port=0 时由系统分配可用端口）
        self._httpd = None
        self._port = port
        self._opened = False
        self._open_failed = False
        self._atexit_registered = False

    # ── 生命周期 ──────────────────────────────────────

    def open(self) -> None:
        """启动 /metrics HTTP 服务（幂等）。端口被占用等错误会抛 OSError。"""
        if self._opened:
            return
        with self._lock:
            if self._opened:
                return
            port = self._port
            try:
                # 版本兼容：部分 prometheus_client 版本中 start_http_server 返回 None，
                # 此时无法通过返回值获取实际端口。若 port=0，先找一个空闲端口再启动。
                if port == 0:
                    port = self._find_free_port()
                    self._port = port

                started = start_http_server(port, registry=self._registry)
                # 版本差异：新版返回 (WSGIServer, Thread)，旧版返回 None
                server = started[0] if isinstance(started, tuple) else started
                self._httpd = server
                # 若拿得到 server_address，则解析实际端口
                if server is not None:
                    srv = getattr(server, 'server', server)
                    if hasattr(srv, 'server_address'):
                        self._port = srv.server_address[1]
            except OSError as e:
                logger.error(
                    f"Failed to start Prometheus HTTP server on port {port}: {e}"
                )
                raise
            self._opened = True
            self._open_failed = False
            if not self._atexit_registered:
                atexit.register(self.close)
                self._atexit_registered = True
        logger.info(
            f"Prometheus metrics endpoint started on "
            f"http://localhost:{self._port}/metrics "
            f"(labels={self._labels})"
        )

    def _ensure_open(self) -> None:
        """首次写入时自动 open；失败只记一次日志，统计照常写入镜像。"""
        if self._opened or self._open_failed:
            return
        try:
            self.open()
        except OSError:
            self._open_failed = True

    @property
    def is_open(self) -> bool:
        """/metrics 服务是否已启动"""
        return self._opened

    @staticmethod
    def _find_free_port() -> int:
        """查找一个空闲端口（用于 port=0 自动分配场景）"""
        import socket as _socket

        with _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM) as s:
            s.bind(('', 0))
            return s.getsockname()[1]

    def _label_names(self):
        """返回当前标签键列表（用于创建 Counter/Gauge 时注册 labelnames）"""
        return list(self._labels.keys())

    def _get_or_create_counter(self, name: str, key: str) -> Optional[Counter]:
        # 调用方必须已持 lock
        if name not in self._counters:
            try:
                self._counters[name] = Counter(
                    name,
                    f'Auto-generated from "{key}"',
                    self._label_names(),
                    registry=self._registry,
                )
            except ValueError:
                # 指标名仍不合法或与已有指标冲突（_sanitize_metric_name 已处理，此处兜底）
                logger.debug(f"Skip non-prometheus metric key (invalid name): {key}")
                self._counters[name] = None
        return self._counters[name]

    def _get_or_create_gauge(self, name: str, key: str) -> Optional[Gauge]:
        # 调用方必须已持 lock
        if name not in self._gauges:
            try:
                self._gauges[name] = Gauge(
                    name,
                    f'Auto-generated from "{key}"',
                    self._label_names(),
                    registry=self._registry,
                )
            except ValueError:
                logger.debug(f"Skip non-prometheus metric key (invalid name): {key}")
                self._gauges[name] = None
        return self._gauges[name]

    def _counter_child(self, key: str):
        # 调用方必须已持 lock；返回缓存的带标签子 Counter（None 表示跳过）
        try:
            return self._counter_children[key]
        except KeyError:
            metric = self._get_or_create_counter(
                _sanitize_metric_name(key, self._prefix), key
            )
            child = metric.labels(**self._labels) if metric is not None else None
            self._counter_children[key] = child
            return child

    def _gauge_child(self, key: str):
        # 调用方必须已持 lock；返回缓存的带标签子 Gauge（None 表示跳过）
        try:
            return self._gauge_children[key]
        except KeyError:
            metric = self._get_or_create_gauge(
                _sanitize_metric_name(key, self._prefix), key
            )
            child = metric.labels(**self._labels) if metric is not None else None
            self._gauge_children[key] = child
            return child

    # ── StatsBackend 接口实现 ──────────────────────────

    def inc_value(self, key: str, count: int = 1) -> None:
        try:
            amount = float(count)
        except (TypeError, ValueError):
            return
        if not self._opened:
            self._ensure_open()
        with self._lock:
            child = self._counter_child(key)
            if child is not None and amount >= 0:
                # Prometheus Counter 只能增加；负增量只记入镜像
                child.inc(amount)
            current = self._mirror.get(key, 0)
            if not isinstance(current, (int, float)) or isinstance(current, bool):
                current = 0
            self._mirror[key] = current + (
                count if isinstance(count, (int, float)) else amount
            )

    def set_value(self, key: str, value: Any) -> None:
        # 所有值都进镜像（与 Memory 后端一致）；仅数值映射为 Gauge，
        # 字符串值（reason / spider_name / start_time 等）不导出，Prometheus 不表达文本
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            numeric = None
        if isinstance(value, str):
            # '42' 这类数字字符串同样只进镜像，保持旧版"字符串不导出"的语义
            numeric = None
        if numeric is not None and not self._opened:
            self._ensure_open()
        with self._lock:
            self._mirror[key] = value
            if numeric is not None:
                child = self._gauge_child(key)
                if child is not None:
                    child.set(numeric)

    def get_value(self, key: str, default: Any = None) -> Any:
        with self._lock:
            return self._mirror.get(key, default)

    def get_stats(self) -> Dict[str, Any]:
        """返回统计镜像的副本（原始 key → 值），与 MemoryStatsBackend 同形。

        端点、标签、指标个数等元信息见 get_metrics_info()。
        """
        with self._lock:
            return dict(self._mirror)

    def get_metrics_info(self) -> Dict[str, Any]:
        """/metrics 端点与指标注册情况（1.8 之前由 get_stats() 返回）"""
        with self._lock:
            return {
                'metrics_endpoint': f'http://localhost:{self._port}/metrics',
                'port': self._port,
                'opened': self._opened,
                'labels': dict(self._labels),
                'counter_count': sum(
                    1 for v in self._counters.values() if v is not None
                ),
                'gauge_count': sum(1 for v in self._gauges.values() if v is not None),
            }

    def clear(self) -> None:
        """从注册表注销所有指标并清空镜像，避免清空后再次 inc/set 时报
        'Duplicated timeseries'。"""
        with self._lock:
            for metric in list(self._counters.values()):
                if metric is not None:
                    try:
                        self._registry.unregister(metric)
                    except Exception as e:
                        logger.debug(f"unregister counter failed: {e}")
            for metric in list(self._gauges.values()):
                if metric is not None:
                    try:
                        self._registry.unregister(metric)
                    except Exception as e:
                        logger.debug(f"unregister gauge failed: {e}")
            self._counters.clear()
            self._gauges.clear()
            self._counter_children.clear()
            self._gauge_children.clear()
            self._mirror.clear()

    def _set_if(self, key: str, value: Any, better) -> None:
        try:
            v = float(value)
        except (TypeError, ValueError):
            return
        if isinstance(value, str):
            return
        if not self._opened:
            self._ensure_open()
        # 读-比-写 全程持锁，避免并发 max_value / min_value 竞态条件
        with self._lock:
            current = self._mirror.get(key)
            if not isinstance(current, (int, float)) or isinstance(current, bool):
                current = None
            if current is None or better(v, current):
                self._mirror[key] = value
                child = self._gauge_child(key)
                if child is not None:
                    child.set(v)

    def max_value(self, key: str, value: Any) -> None:
        self._set_if(key, value, lambda new, cur: new > cur)

    def min_value(self, key: str, value: Any) -> None:
        self._set_if(key, value, lambda new, cur: new < cur)

    def append_value(self, key: str, value: Any) -> None:
        """Prometheus 指标模型不表达列表；忽略以避免对非数值转 float 报错。"""
        logger.debug(
            f"append_value ignored for '{key}' (Prometheus models scalars only)"
        )

    def close(self) -> None:
        """停止内嵌 HTTP server 线程并释放端口（幂等）。"""
        httpd = getattr(self, '_httpd', None)
        if httpd is not None:
            shutdown = getattr(httpd, 'shutdown', None)
            if callable(shutdown):
                try:
                    shutdown()
                except Exception as e:
                    logger.debug(f"Prometheus HTTP server shutdown failed: {e}")
            server_close = getattr(httpd, 'server_close', None)
            if callable(server_close):
                try:
                    server_close()
                except Exception as e:
                    logger.debug(f"Prometheus HTTP server close failed: {e}")
            self._httpd = None
        self._opened = False
        logger.debug("PrometheusStatsBackend closed (port=%s).", self._port)
