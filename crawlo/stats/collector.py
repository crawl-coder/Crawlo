#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""
统计收集器
==========
框架主要入口，负责收集和管理统计信息。

核心组件：
- StatsCollector: 统计收集器
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict
from pprint import pformat

from crawlo.logging import get_logger
from crawlo.stats.backends import StatsBackendFactory


class StatsCollector:
    """
    统计信息收集器

    框架内部通过此类记录抓取指标、错误聚合等信息。
    支持可插拔的存储后端（Memory/Redis/File）。
    """

    def __init__(self, crawler):
        """
        初始化统计收集器

        Args:
            crawler: Crawler 实例
        """
        self.crawler = crawler
        from crawlo.utils.misc import safe_get_config

        self._dump = safe_get_config(self.crawler.settings, 'STATS_DUMP', True, bool)
        self._closed = False  # 防止 close 重复调用
        self._finalized = False  # 速率是否已计算（close_spider 或 close 中只算一次）

        # 创建统计后端
        self.backend = StatsBackendFactory.from_settings(self.crawler.settings)
        self.logger = get_logger(self.__class__.__name__)

    def inc_value(self, key: str, count: int = 1, start: int = 0) -> None:
        """
        增加统计值

        Args:
            key: 统计键
            count: 增加数量
            start: 初始值（如果键不存在）
        """
        if start != 0 and not self.backend.has_key(key):
            self.backend.set_value(key, start + count)
        else:
            self.backend.inc_value(key, count)

    def get_value(self, key: str, default: Any = None) -> Any:
        """获取统计值"""
        return self.backend.get_value(key, default)

    def set_value(self, key: str, value: Any) -> None:
        """设置统计值（Gauge 语义）

        与 get_value / inc_value 对称，方便从扩展中写入 gauge、p99 等非标指标。
        直接代理到 backend.set_value，支持 Memory / Redis / Prometheus 等后端。
        """
        self.backend.set_value(key, value)

    def get_stats(self) -> Dict[str, Any]:
        """获取所有统计信息"""
        return self.backend.get_stats()

    def set_stats(self, stats: Dict[str, Any]) -> None:
        """批量设置统计信息"""
        for k, v in stats.items():
            self.backend.set_value(k, v)

    def clear_stats(self) -> None:
        """清空所有统计信息"""
        self.backend.clear()

    def close_spider(self, spider, reason: str) -> None:
        """
        爬虫关闭时记录信息

        Args:
            spider: Spider 实例
            reason: 关闭原因
        """
        # datetime 已在顶部导入

        self.backend.set_value('reason', reason)
        spider_name = (
            getattr(spider, 'name', None) or spider.__class__.__name__ or '<Unknown>'
        )
        self.backend.set_value('spider_name', spider_name)

        # 记录结束时间
        end_time = datetime.now()
        self.backend.set_value('end_time', end_time.strftime('%Y-%m-%d %H:%M:%S'))

        # 计算并记录性能指标（唯一的速率计算入口）
        self._finalize(end_time)

        # 集成并发监控指标
        self._collect_task_manager_stats()

    def _collect_task_manager_stats(self) -> None:
        """
        收集 TaskManager 并发监控指标

        将并发统计集成到 StatsCollector 中，统一输出格式。
        """
        try:
            # 从 crawler 获取 engine
            engine = getattr(self.crawler, '_engine', None)
            if not engine or not hasattr(engine, 'task_manager'):
                return

            task_manager = engine.task_manager
            if task_manager is None:
                return

            # 获取并发统计
            tm_stats = task_manager.get_stats()

            # 新运行时：TaskManager 只做在途登记（含等槽、回调中的任务），实际下载并发由
            # Limiter 控制，峰值按 Limiter 的下载槽位统计（STAB-12 / EXT-API-06）；现有引擎口径不变
            limiter = getattr(engine, 'limiter', None)
            if getattr(engine, 'is_runtime_engine', False) and limiter is not None:
                limit = int(tm_stats.get('concurrency_limit') or 0) or int(
                    getattr(limiter, 'capacity', 0) or 0
                )
                peak = int(getattr(limiter, 'max_in_use', 0) or 0)
                tm_stats = dict(tm_stats)
                tm_stats['concurrency_limit'] = limit
                tm_stats['max_concurrent_seen'] = peak
                # 运行中经 set_concurrency 调大上限时峰值可能超过初始上限，利用率封顶 100%
                tm_stats['concurrency_utilization'] = min(
                    100.0, round(peak / max(1, limit) * 100, 2)
                )

            # 集成到统计后端
            self.backend.set_value(
                'concurrency_limit', tm_stats.get('concurrency_limit', 0)
            )
            self.backend.set_value(
                'max_concurrent_seen', tm_stats.get('max_concurrent_seen', 0)
            )
            self.backend.set_value(
                'concurrency_utilization', tm_stats.get('concurrency_utilization', 0)
            )

            # 转换响应时间为毫秒
            avg_response_time = tm_stats.get('avg_response_time', 0)
            if avg_response_time:
                self.backend.set_value(
                    'avg_response_time_ms', round(avg_response_time * 1000, 2)
                )
        except Exception as e:
            self.logger.debug(f"Failed to collect task manager stats: {e}")

    def __getitem__(self, item: str) -> Any:
        return self.backend.get_value(item)

    def __setitem__(self, key: str, value: Any) -> None:
        self.backend.set_value(key, value)

    def close(self) -> None:
        """关闭统计收集器并输出统计信息报告"""
        # 幂等保护：防止 close 被重复调用
        if self._closed:
            return
        self._closed = True

        stats: dict = {}
        spider_name: str = 'unknown'

        if self._dump:
            stats = self.backend.get_stats() or {}
            spider_name = stats.get('spider_name', 'unknown')

            # 尝试从 crawler 获取爬虫名称
            if spider_name == 'unknown' and hasattr(self, 'crawler') and self.crawler:
                spider = getattr(self.crawler, 'spider', None)
                if spider and hasattr(spider, 'name'):
                    spider_name = spider.name
                    self.backend.set_value('spider_name', spider_name)

            # 未经 close_spider 直接 close 时补算一次（已算过则跳过）
            if not self._finalized:
                self._finalize(datetime.now())
                stats = self.backend.get_stats() or {}

            # 格式化浮点数
            formatted_stats = {}
            for key, value in stats.items():
                formatted_stats[key] = (
                    round(value, 2) if isinstance(value, float) else value
                )

            # 聚合相似统计项
            optimized_stats = self._aggregate_similar_stats(formatted_stats)
            self.logger.info(f'{spider_name} stats: \n{pformat(optimized_stats)}')

        self.backend.close()

    def _finalize(self, end_time: datetime) -> None:
        """收尾时唯一的速率计算：elapsed_time、items_per_minute、pages_per_minute（STAT-04）"""
        self._finalized = True
        start_time_str = self.backend.get_value('start_time')
        if not start_time_str:
            return
        try:
            start_time = datetime.strptime(start_time_str, '%Y-%m-%d %H:%M:%S')
        except (ValueError, TypeError):
            return
        elapsed_seconds = (end_time - start_time).total_seconds()
        if elapsed_seconds <= 0:
            return
        self.backend.set_value('elapsed_time', f'{elapsed_seconds:.2f}s')
        item_count = self.backend.get_value('item_successful_count', 0) or 0
        response_count = self.backend.get_value('response_received_count', 0) or 0
        self.backend.set_value(
            'items_per_minute', round(item_count / elapsed_seconds * 60, 2)
        )
        self.backend.set_value(
            'pages_per_minute', round(response_count / elapsed_seconds * 60, 2)
        )

    def _aggregate_similar_stats(self, stats: Dict[str, Any]) -> Dict[str, Any]:
        """
        聚合相似的统计项（如 403/404 错误），减少日志冗长度

        Args:
            stats: 原始统计信息

        Returns:
            聚合后的统计信息
        """
        aggregated_stats = {}

        # 按前缀分组聚合
        prefix_groups = {}

        for key, value in stats.items():
            # 识别需要聚合的统计项模式
            if key.startswith('request_ignore_count/status_code/'):
                # 结构化键由 RequestIgnoreMiddleware 在源头写入，直接累加
                prefix_groups.setdefault(key, 0)
                prefix_groups[key] += value

            elif (
                key.startswith('response_status_code/')
                and '/' not in key[len('response_status_code/') :]
                and key != 'response_status_code/success_count'
            ):
                # 聚合单个状态码到分类（如 200, 201 → 2xx）
                status_code_str = key[len('response_status_code/') :]
                try:
                    status_code = int(status_code_str)
                    if 200 <= status_code < 300:
                        agg_key = 'response_status_code/2xx'
                    elif 300 <= status_code < 400:
                        agg_key = 'response_status_code/3xx'
                    elif 400 <= status_code < 500:
                        agg_key = 'response_status_code/4xx'
                    elif 500 <= status_code < 600:
                        agg_key = 'response_status_code/5xx'
                    else:
                        agg_key = f'response_status_code/other/{status_code}'

                    prefix_groups.setdefault(agg_key, 0)
                    prefix_groups[agg_key] += value
                except (ValueError, TypeError):
                    aggregated_stats[key] = value

            else:
                # 不需要聚合的统计项，直接保留
                aggregated_stats[key] = value

        # 合并聚合后的统计项
        aggregated_stats.update(prefix_groups)

        return aggregated_stats


def write_stats_record(directory, spider_name: str, stats: Dict[str, Any]) -> Path:
    """把一次爬取的最终统计写入 ``<directory>/<spider>_<时间戳>.json``（`crawlo stats` 读取此格式）"""
    record_dir = Path(directory)
    record_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now()
    filename = record_dir / f"{spider_name}_{now.strftime('%Y%m%d_%H%M%S')}.json"
    with open(filename, "w", encoding="utf-8") as f:
        json.dump(
            {"spider": spider_name, "timestamp": now.isoformat(), "stats": stats},
            f,
            ensure_ascii=False,
            indent=2,
            default=str,
        )
    return filename
