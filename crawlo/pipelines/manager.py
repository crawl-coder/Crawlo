#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""
Pipeline 管理器
===============
支持字典格式（带优先级）和列表格式（向后兼容）。

配置格式：
    # 推荐：字典格式（数字越小越先执行）
    PIPELINES = {
        'crawlo.pipelines.MemoryDedupPipeline': 100,  # 去重，最先执行
        'crawlo.pipelines.ConsolePipeline': 500,      # 输出
        'myproject.pipelines.MySQLPipeline': 800,     # 存储，最后执行
    }

    # 兼容：列表格式（按顺序执行）
    PIPELINES = [
        'crawlo.pipelines.MemoryDedupPipeline',
        'crawlo.pipelines.ConsolePipeline',
    ]
"""

import warnings
from typing import List, Dict, Union

from crawlo.logging import get_logger
from crawlo.event import CrawlerEvent
from crawlo.utils.misc import load_object
from crawlo.utils.aio import common_call
from crawlo.errors import PipelineInitError, InvalidOutputError
from crawlo.items.exceptions import ItemDiscard
from crawlo.pipelines.base_pipeline import (
    _commit_deferred_fingerprints,
    _deferred_fingerprints,
    _release_deferred_fingerprints,
)


def get_builtin_dedup_pipeline_classes():
    """获取内置型去重管道类名（短路径）

    内置型：由 DEFAULT_DEDUP_PIPELINE 配置，框架自动管理
    - MemoryDedupPipeline / RedisDedupPipeline
    """
    return [
        'crawlo.pipelines.MemoryDedupPipeline',
        'crawlo.pipelines.RedisDedupPipeline',
    ]


def get_manual_dedup_pipeline_classes():
    """获取手动型去重管道类名（短路径）

    手动型：由用户在 PIPELINES 中显式配置，框架不自动插入/移除
    - BloomDedupPipeline / MySQLDedupPipeline
    """
    return [
        'crawlo.pipelines.BloomDedupPipeline',
        'crawlo.pipelines.MySQLDedupPipeline',
        'crawlo.pipelines.DatabaseDedupPipeline',
    ]


def get_all_dedup_pipeline_classes():
    """获取所有已知的去重管道类名（内置型 + 手动型）"""
    return get_builtin_dedup_pipeline_classes() + get_manual_dedup_pipeline_classes()


def __getattr__(name: str):
    # 向后兼容别名（b1 核对补警告）：经模块 __getattr__ 提供，访问时发 DeprecationWarning
    if name == 'get_dedup_pipeline_classes':
        warnings.warn(
            "crawlo.pipelines.manager.get_dedup_pipeline_classes 已弃用（计划 2.0 删除）："
            "请改用 get_all_dedup_pipeline_classes()",
            DeprecationWarning,
            stacklevel=2,
        )
        return get_all_dedup_pipeline_classes
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def normalize_pipelines_config(config: Union[Dict, List, None]) -> List[tuple]:
    """
    将管道配置标准化为 (path, priority) 元组列表

    Args:
        config: 管道配置（字典/列表）

    Returns:
        List[tuple]: 按优先级排序的 (path, priority) 列表
    """
    if not config:
        return []

    if isinstance(config, dict):
        # 验证字典格式配置
        _validate_pipeline_priorities(config)

        # 字典格式：按优先级排序（数字越小越先执行）
        items = [(path, priority) for path, priority in config.items()]
        items.sort(key=lambda x: x[1])  # 升序，数字小的先执行
        return items
    else:
        # 列表格式：保持顺序，默认优先级 500
        return [
            (path, 500 + i) for i, path in enumerate(config) if isinstance(path, str)
        ]


def _validate_pipeline_priorities(config: dict):
    """
    验证管道优先级配置

    Args:
        config: 字典格式的管道配置

    Raises:
        ValueError: 优先级配置无效
    """
    logger = get_logger('PipelineManager')
    priorities = {}

    for path, priority in config.items():
        # 验证优先级类型
        if not isinstance(priority, (int, float)):
            raise ValueError(
                f"Pipeline priority must be numeric, got {type(priority).__name__} "
                f"for {path}: {priority}"
            )

        # 验证优先级范围
        if priority < 0:
            raise ValueError(
                f"Pipeline priority must be non-negative, got {priority} for {path}"
            )

        # 检查重复优先级
        if priority in priorities:
            logger.warning(
                f"Duplicate pipeline priority {priority}: "
                f"{priorities[priority]} and {path}"
            )
        else:
            priorities[priority] = path


class PipelineManager:
    def __init__(self, crawler):
        self.crawler = crawler
        self.pipelines: List = []
        self.methods: List = []
        self._closed = False  # close() 幂等
        self._opened = False  # open() 幂等

        self.logger = get_logger(self.__class__.__name__)
        # 支持字典和列表两种格式
        self.pipelines_settings = self.crawler.settings.get('PIPELINES') or {}
        self.dedup_pipeline = self.crawler.settings.get('DEFAULT_DEDUP_PIPELINE')

        # 添加调试信息
        self.logger.debug(f"PIPELINES from settings: {self.pipelines_settings}")

    async def _initialize(self):
        """异步初始化管道"""
        # 标准化配置
        pipelines = normalize_pipelines_config(self.pipelines_settings)

        # 处理去重管道
        if self.dedup_pipeline:
            # 只移除内置型去重管道（Memory/Redis），保留手动型（Bloom/MySQL）
            builtin_dedup_classes = get_builtin_dedup_pipeline_classes()
            pipelines = [
                (p, pri) for p, pri in pipelines if p not in builtin_dedup_classes
            ]
            # 在开头插入内置去重管道（最高优先级：1）
            pipelines.insert(0, (self.dedup_pipeline, 1))
            self.logger.debug(f"{self.dedup_pipeline} inserted with priority 1")

        await self._add_pipelines(pipelines)
        self._add_methods()

    @classmethod
    async def from_crawler(cls, *args, **kwargs):
        o = cls(*args, **kwargs)
        await o._initialize()
        return o

    async def _add_pipelines(self, pipelines: List[tuple]):
        """加载并初始化管道"""
        for pipeline_path, priority in pipelines:
            try:
                pipeline_cls = load_object(pipeline_path)
                if not hasattr(pipeline_cls, 'from_crawler'):
                    raise PipelineInitError(
                        "Pipeline init failed, must inherit from `BasePipeline` or have a `from_crawler` method"
                    )
                # 处理同步和异步的from_crawler方法
                result = pipeline_cls.from_crawler(self.crawler)
                # 检查是否是协程对象
                if hasattr(result, '__await__'):
                    instance = await result
                else:
                    instance = result
                self.pipelines.append(instance)
            except Exception as e:
                self.logger.error(f"Failed to load pipeline {pipeline_path}: {e}")
                raise

        if pipelines:
            # 显示加载的管道及优先级（类似中间件的多行字典格式）
            if len(pipelines) == 1:
                pipeline_path, priority = pipelines[0]
                self.logger.info(
                    f"enabled pipelines: {{{pipeline_path!r}: {priority}}}"
                )
            else:
                formatted_output = '{\n'
                for i, (pipeline_path, priority) in enumerate(pipelines):
                    is_last = i == len(pipelines) - 1
                    comma = ',' if not is_last else ''
                    formatted_output += f"  {pipeline_path!r}: {priority}{comma}\n"
                formatted_output += '}'
                self.logger.info(f"enabled pipelines:\n{formatted_output}")

    def _add_methods(self):
        for pipeline in self.pipelines:
            if hasattr(pipeline, 'process_item'):
                self.methods.append(pipeline.process_item)

    def _legacy_counters(self) -> bool:
        settings = getattr(self.crawler, 'settings', None)
        try:
            return bool(settings and settings.get_bool('LEGACY_EVENT_COUNTERS', False))
        except Exception:
            return False

    def _inc(self, key: str) -> None:
        stats = getattr(self.crawler, 'stats', None)
        if stats is not None:
            stats.inc_value(key)

    async def process_item(self, item):
        legacy = self._legacy_counters()
        # STAB-13：去重管道在本条数据处理期间只检查、不登记；整条管道链成功后才登记指纹，
        # 被丢弃 / 出错 / 取消（含进程被杀）时不登记，重抓的同内容数据不会被当作重复
        pending: list = []
        token = _deferred_fingerprints.set(pending)
        try:
            await self._run_chain(item, legacy, pending)
        finally:
            _deferred_fingerprints.reset(token)
            _release_deferred_fingerprints(pending)

    async def _run_chain(self, item, legacy: bool, pending: list):
        try:
            for method in self.methods:
                try:
                    item = await common_call(method, item, self.crawler.spider)
                    if item is None:
                        raise InvalidOutputError(
                            f"{method.__qualname__} return None is not supported."
                        )
                except ItemDiscard as exc:
                    self.logger.debug(f"Item discarded by pipeline: {exc}")
                    if not legacy:
                        self._inc('item_discard_count')
                    self.crawler.subscriber.emit_nowait(
                        CrawlerEvent.ITEM_DISCARD, item, exc, self.crawler.spider
                    )
                    # 重新抛出异常，确保上层调用者也能捕获到，并停止执行后续管道
                    raise
        except ItemDiscard:
            # 异常已经被处理和通知，这里只需要重新抛出
            raise
        except Exception as exc:
            # 其他异常此前既不记 stats 也不发事件（PIPE-10）
            self._inc('item_error_count')
            self.crawler.subscriber.emit_nowait(
                CrawlerEvent.ITEM_ERROR, item, exc, self.crawler.spider
            )
            raise
        else:
            await _commit_deferred_fingerprints(pending)
            if not legacy:
                self._inc('item_successful_count')
            self.crawler.subscriber.emit_nowait(
                CrawlerEvent.ITEM_SUCCESSFUL, item, self.crawler.spider
            )

    async def open(self) -> None:
        """调用各管道的 ``open_spider(spider)``（PIPE-03：统一入口，只执行一次；
        此前现有引擎的 Processor 与新运行时的组合根各自遍历调用）"""
        if self._opened:
            return
        self._opened = True
        spider = getattr(self.crawler, 'spider', None)
        if spider is None:
            return
        for pipeline in self.pipelines:
            opener = getattr(pipeline, 'open_spider', None)
            if opener is None:
                continue
            try:
                result = opener(spider)
                if hasattr(result, '__await__'):
                    await result
            except Exception as e:
                self.logger.error(
                    f"Failed to open pipeline {pipeline.__class__.__name__}: {e}"
                )
                raise

    async def close(self):
        """关闭所有 pipeline（幂等）：依次调用 ``close_spider`` → ``_cleanup_resources`` →
        管道自己的 ResourceManager 清理。

        PIPE-03：不再在关闭后"破环"（把各管道的 crawler / spider / 连接池等引用置 None）。
        crawler 结束时 PipelineManager 随之释放，引用链自然断开；此前的破环使关闭之后仍在执行的
        回调访问到 None，为此还需要一套 ``_Stub*`` 空对象兜底。
        """
        if self._closed:
            return
        self._closed = True

        spider = getattr(self.crawler, 'spider', None)
        for pipeline in self.pipelines:
            try:
                if getattr(pipeline, '_cleaned_up', False):
                    continue

                # 1. 用户的 close_spider（资源尚未释放时调用；失败不影响后续资源清理）
                if hasattr(pipeline, 'close_spider'):
                    try:
                        result = pipeline.close_spider(spider)
                        if hasattr(result, '__await__'):
                            await result
                    except Exception as e:
                        self.logger.error(
                            f"Error in {pipeline.__class__.__name__}.close_spider: {e}"
                        )

                # 2. ResourceManagedPipeline：刷新批量数据 → _cleanup_resources → ResourceManager
                closer = getattr(pipeline, '_close_pipeline', None)
                if closer is not None:
                    await closer()
                else:
                    # 其他管道：自定义清理逻辑 + ResourceManager 中注册的资源
                    if hasattr(pipeline, '_cleanup_resources'):
                        await pipeline._cleanup_resources()
                    if hasattr(pipeline, '_resource_manager'):
                        await pipeline._resource_manager.cleanup_all()
                if hasattr(getattr(pipeline, '_resource_manager', None), 'clear'):
                    pipeline._resource_manager.clear()

                pipeline._cleaned_up = True
            except Exception as e:
                self.logger.error(
                    f"Error closing pipeline {pipeline.__class__.__name__}: {e}"
                )
