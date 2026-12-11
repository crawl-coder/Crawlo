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

from typing import List, Dict, Union

from crawlo.logging import get_logger
from crawlo.event import CrawlerEvent
from crawlo.utils.misc import load_object
from crawlo.utils.aio import common_call
from crawlo.errors import PipelineInitError, InvalidOutputError
from crawlo.items.exceptions import ItemDiscard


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


# 向后兼容别名
get_dedup_pipeline_classes = get_all_dedup_pipeline_classes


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
        self._closed = (
            False  # PipelineManager.close 幂等标记：防重入时 crawler 属性提前被断
        )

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
            if not legacy:
                self._inc('item_successful_count')
            self.crawler.subscriber.emit_nowait(
                CrawlerEvent.ITEM_SUCCESSFUL, item, self.crawler.spider
            )

    async def close(self):
        """关闭所有 pipeline，清理资源（防重复清理 + 防重入 + 破环）。

        注意：Crawler._cleanup → resource_manager.cleanup_all() 会触发本函数，同时
        PipelineManager._cleanup_resources 里注册的 SPIDER_CLOSED 回调/自身注册的
        resource action 有可能重入调用本函数。在第一次还没遍历完 pipeline 时若发生
        重入，第二次的「破环阶段」会把 self.pipelines 里所有 pipeline 的 crawler 属性
        置 None，导致第一次循环后续处理的 pipeline stats 访问失败（AttributeError:
        'NoneType' has no attribute 'inc_value'）。所以本函数先检查 self._closed 做幂等。
        """
        if self._closed:
            return
        self._closed = True

        for pipeline in self.pipelines:
            try:
                # 防重复清理（_on_spider_closed 可能已触发过）
                if getattr(pipeline, '_cleaned_up', False):
                    continue

                # 1. 调用用户的 close_spider（资源尚未释放时调用；
                #    ResourceManagedPipeline 子类也要调用，失败不影响后续资源清理）
                if hasattr(pipeline, 'close_spider'):
                    try:
                        result = pipeline.close_spider(self.crawler.spider)
                        if hasattr(result, '__await__'):
                            await result
                    except Exception as e:
                        self.logger.error(
                            f"Error in {pipeline.__class__.__name__}.close_spider: {e}"
                        )

                # 2. 调用 pipeline 的自定义清理逻辑
                if hasattr(pipeline, '_cleanup_resources'):
                    await pipeline._cleanup_resources()

                # 3. 触发 ResourceManager 清理注册的资源
                if hasattr(pipeline, '_resource_manager'):
                    await pipeline._resource_manager.cleanup_all()
                    if hasattr(pipeline._resource_manager, 'clear'):
                        pipeline._resource_manager.clear()

                pipeline._cleaned_up = True
            except Exception as e:
                self.logger.error(
                    f"Error closing pipeline {pipeline.__class__.__name__}: {e}"
                )

        # 3. 破环：断开 PipelineManager↔Crawler↔Pipeline↔method 引用。
        #    只清「能形成对象环」的引用（crawler / spider / pool / resource_manager 等），
        #    不要清纯数据引用（例如 _stats / _logger）——因为后续 cleanup_all 兜底或
        #    pipeline 的 errback 可能还写 stats / log，一旦置 None 反而 AttributeError。
        #    _stats 和 _logger 是 Crawler 的子对象，它们不会反向引用 Pipeline，所以不构成环。
        self.methods.clear()
        for p in self.pipelines:
            # 断开 pipeline 对 crawler / spider 的反向引用
            for attr in ('crawler', '_crawler', 'spider', '_spider'):
                try:
                    setattr(p, attr, None)
                except Exception as e:
                    self.logger.debug("Suppressed exception: %s", e)
            # 断开通向 ResourceManager / helper / pool 的显式引用（有则清）
            for attr in (
                '_resource_manager',
                '_helper',
                'pool',
                '_pool',
                '_redis_pool',
                'redis',
                '_redis_client',
                '_batch_helper',
                'batch_buffer',
                '_batch',
                '_bulk_queue',
                '_in_flight_tasks',
            ):
                try:
                    val = getattr(p, attr, None)
                    if val is None:
                        continue
                    # list / dict / set 就地清，其他置 None
                    if isinstance(val, (list, dict, set)):
                        val.clear()
                    # 断开引用
                    object.__setattr__(p, attr, None)
                except Exception as e:
                    self.logger.debug("Suppressed exception: %s", e)
        self.pipelines.clear()
        self.crawler = None  # type: ignore[assignment]
        # logger 最后清（如果此时还有后续 log 调用，不要报错）
        self.logger = None  # type: ignore[assignment]
