# -*- coding: utf-8 -*-
"""
Pipeline基类 - 提供统一的资源管理
====================================

Pipeline体系说明：
- BasePipeline: 基础抽象类，定义Pipeline接口规范
- ResourceManagedPipeline: 提供资源管理功能的基类（推荐）
- DedupPipeline: 去重Pipeline基类，统一去重逻辑
- FileBasedPipeline: 文件操作专用基类

与 PipelineManager 的关系：
- base_pipeline.py: 定义单个Pipeline的实现规范（本文件）
- pipeline_manager.py: 协调多个Pipeline的执行流程
- 两者分工明确，互相配合，不是重复设计

使用方法:
    # 简单场景 - 直接继承BasePipeline
    class SimplePipeline(BasePipeline):
        @classmethod
        def from_crawler(cls, crawler):
            return cls()

        async def process_item(self, item, spider):
            return item

    # 复杂场景 - 使用ResourceManagedPipeline（推荐）
    class MyPipeline(ResourceManagedPipeline):
        async def _initialize_resources(self):
            # 初始化资源
            pass

        async def _cleanup_resources(self):
            # 清理资源
            pass

        async def process_item(self, item, spider):
            # 处理逻辑
            return item
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import time
import warnings
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Optional, Any, Callable

from crawlo.items import Item
from crawlo.pipelines.interfaces import (
    Spider,
)  # 下层协议（PIPE-08：不再导入 crawlo.spider）
from crawlo.items.exceptions import ItemDiscard
from crawlo.logging import get_logger
from crawlo.utils.optional_deps import is_available as _dep_available, lazy_module
from crawlo.utils.resource_manager import ResourceManager, ResourceType
from crawlo.utils.request.fingerprint import FingerprintGenerator

# aiofiles 按需导入（DEP-02）：只检查是否安装，首次使用时才真正 import
aiofiles = lazy_module('aiofiles', 'aiofiles 异步文件写入')
AIOFILES_AVAILABLE = _dep_available('aiofiles')

# STAB-13：PipelineManager 处理一条数据期间，去重管道把"已检查、待登记"的指纹放进这个列表，
# 由管道链成功结束时登记（``_commit_deferred_fingerprints``）、丢弃 / 出错 / 取消时撤销
# （``_release_deferred_fingerprints``）。不在管道链中（直接调用 ``process_item``）时为 None，立即登记。
_deferred_fingerprints: contextvars.ContextVar[Optional[list]] = contextvars.ContextVar(
    'crawlo_deferred_item_fingerprints', default=None
)


class BasePipeline(ABC):
    """
    Pipeline基础抽象类

    所有Pipeline都应继承此基类，确保统一的接口规范。
    简单场景可直接使用，复杂场景建议使用ResourceManagedPipeline。
    """

    @classmethod
    @abstractmethod
    def from_crawler(cls, crawler):
        """从Crawler创建Pipeline实例"""
        raise NotImplementedError("子类必须实现from_crawler方法")

    @abstractmethod
    async def process_item(
        self, item: Item, spider: Spider, **kwargs
    ) -> Optional[Item]:
        """处理Item的核心方法"""
        raise NotImplementedError("子类必须实现process_item方法")

    @classmethod
    def create_instance(cls, crawler):
        """兼容旧版本的创建方法，内部调用from_crawler

        .. deprecated:: 1.8
            PipelineManager 只调用 ``from_crawler``，计划 2.0 删除。
        """
        warnings.warn(
            f"{cls.__name__}.create_instance() 已弃用（计划 2.0 删除）：请改用 "
            "from_crawler(crawler)（PipelineManager 只调用 from_crawler）",
            DeprecationWarning,
            stacklevel=2,
        )
        return cls.from_crawler(crawler)


class ResourceManagedPipeline(BasePipeline):
    """
    资源管理Pipeline基类

    提供统一的资源管理功能，自动注册到ResourceManager

    特性：
    - 自动资源清理
    - LIFO清理顺序
    - 异常容错
    - 批量数据刷新
    """

    def __init__(self, crawler):
        """
        初始化Pipeline

        Args:
            crawler: Crawler实例
        """
        self._crawler_ref = crawler
        self._settings_ref = crawler.settings if crawler is not None else None
        self.logger = get_logger(self.__class__.__name__)
        # 资源管理器
        self._resource_manager = ResourceManager(
            name=f"pipeline.{self.__class__.__name__}"
        )

        # 初始化标志
        self._initialized = False
        self._init_lock = asyncio.Lock()

        # 批量缓冲区（子类可选使用）
        self.batch_buffer = []
        self.batch_size = self.settings.get_int('PIPELINE_BATCH_SIZE', 100)
        self.use_batch = self.settings.get_bool('PIPELINE_USE_BATCH', False)

        # 防重复清理标志（PipelineManager.close 与已弃用的 _on_spider_closed 共用）
        self._cleaned_up = False

        self.logger.debug(f"{self.__class__.__name__} 已初始化")

    # ---- crawler / settings / stats（PIPE-03：关闭后不再破环，不需要 Stub 兜底）----

    @property
    def crawler(self):
        return self._crawler_ref

    @crawler.setter
    def crawler(self, value):
        self._crawler_ref = value
        if value is not None:
            self._settings_ref = getattr(value, 'settings', self._settings_ref)

    @property
    def settings(self):
        return self._settings_ref

    @settings.setter
    def settings(self, value):
        self._settings_ref = value

    @property
    def stats(self):
        """便捷属性：self.stats 等价于 self.crawler.stats"""
        return getattr(self._crawler_ref, 'stats', None)

    async def _ensure_initialized(self):
        """确保资源已初始化（DCL 模式）"""
        return await self._ensure_lazy_init(
            '_initialized', '_init_lock', self._initialize_resources
        )

    @classmethod
    def from_crawler(cls, crawler):
        """从 Crawler 创建实例（默认实现）"""
        return cls(crawler)

    async def _ensure_lazy_init(self, flag_attr: str, lock_attr: str, init_coro):
        """
        通用的 DCL 懒初始化辅助方法。

        消除旧 Connectable/Database/CacheBased Pipeline 基类中重复的
        _ensure_xxx_initialized 样板代码（该类族已于 P2-5 移除）。
        """
        if getattr(self, flag_attr, False):
            return
        async with getattr(self, lock_attr):
            if not getattr(self, flag_attr, False):
                await init_coro()
                setattr(self, flag_attr, True)

    @abstractmethod
    async def _initialize_resources(self):
        """
        初始化资源（子类实现）

        示例：
            # 初始化数据库连接池
            self.pool = await create_pool(...)

            # 注册到资源管理器
            self._resource_manager.register(
                resource=self.pool,
                cleanup_func=self._close_pool,
                resource_type=ResourceType.PIPELINE,
                name="db_pool"
            )
        """

    @abstractmethod
    async def _cleanup_resources(self):
        """
        清理资源（子类实现）

        通常由ResourceManager自动调用，但也可以手动实现额外清理逻辑
        """

    async def _flush_batch(self, spider: Spider):
        """
        刷新批量缓冲区（子类可重写）

        Args:
            spider: Spider实例
        """
        if not self.batch_buffer:
            return

        self.logger.warning(
            f"批量缓冲区还有 {len(self.batch_buffer)} 条数据，"
            f"但未实现 _flush_batch 方法"
        )

    async def process_item_batched(
        self, item: Item, spider: Spider, insert_func: Callable
    ):
        """
        通用的批量处理辅助方法

        Args:
            item: 数据项
            spider: 爬虫对象
            insert_func: 执行批量插入的异步函数，接收 list[dict]

        .. deprecated:: 1.8
            框架内置管道不使用它，计划 2.0 删除。
        """
        warnings.warn(
            "ResourceManagedPipeline.process_item_batched() 已弃用（计划 2.0 删除）：批量写入请继承 "
            "GenericSQLPipeline / GenericDocumentPipeline（内置缓冲与刷新），"
            "或在 process_item 中自行缓冲",
            DeprecationWarning,
            stacklevel=2,
        )
        if not self.use_batch:
            # 如果没开启批量，直接处理（需要子类自己实现单条逻辑，或者这里抛异常）
            return item

        self.batch_buffer.append(item)

        if len(self.batch_buffer) >= self.batch_size:
            await self._flush_buffer_internal(spider, insert_func)

        return item

    async def _flush_buffer_internal(self, spider, insert_func):
        """内部刷新逻辑，处理锁和异常"""
        if not self.batch_buffer:
            return

        # 拷贝引用并清空原 buffer，防止在 await 期间新数据进入导致重复提交或丢失
        items_to_save = self.batch_buffer[:]
        self.batch_buffer = []

        try:
            await insert_func(items_to_save)
        except Exception as e:
            self.logger.error(f"批量刷新失败: {e}")
            # 可选：失败后放回缓冲区或丢弃
            # self.batch_buffer.extend(items_to_save)

    async def _on_spider_closed(self, **kwargs):
        """刷新批量数据并清理资源。

        1.8 起已弃用（PIPE-03）：关闭由 ``PipelineManager.close()`` 统一完成（调用 close_spider /
        _cleanup_resources / ResourceManager），本方法保留为兼容别名，计划 2.0 删除。
        """
        import warnings

        warnings.warn(
            f"{type(self).__name__}._on_spider_closed() 已弃用：管道由 PipelineManager.close() 统一关闭",
            DeprecationWarning,
            stacklevel=2,
        )
        await self._close_pipeline()

    async def _close_pipeline(self) -> None:
        """刷新批量数据 → 子类 ``_cleanup_resources`` → ResourceManager 清理（只执行一次）。

        由 ``PipelineManager.close()`` 在调用 ``close_spider`` 之后调用（PIPE-03）。
        """
        if self._cleaned_up:
            return
        self._cleaned_up = True
        try:
            # 1. 刷新批量数据
            if self.use_batch and self.batch_buffer:
                spider = self.crawler.spider
                self.logger.info(f"准备刷新批量数据，spider={spider}")
                await self._flush_batch(spider)

            # 2. 调用子类的清理方法（包含资源清理和可能的二次批量刷新）
            await self._cleanup_resources()

            # 3. 使用资源管理器统一清理
            cleanup_result = await self._resource_manager.cleanup_all()

            # 4. 记录清理结果
            if cleanup_result and cleanup_result.get('success', 0) > 0:
                self.logger.info(
                    f"资源清理完成: 成功 {cleanup_result.get('success', 0)} 个, "
                    f"失败 {cleanup_result.get('errors', 0)} 个"
                )

            if cleanup_result and cleanup_result.get('errors'):
                self.logger.warning(f"清理时出现错误: {cleanup_result.get('errors')}")

        except Exception as e:
            self.logger.error(f"资源清理失败: {e}", exc_info=True)

    def register_resource(
        self,
        resource: Any,
        cleanup_func: Callable,
        resource_type: ResourceType = ResourceType.OTHER,
        name: Optional[str] = None,
    ):
        """
        注册需要清理的资源

        Args:
            resource: 资源对象
            cleanup_func: 清理函数
            resource_type: 资源类型
            name: 资源名称
        """
        self._resource_manager.register(
            resource=resource,
            cleanup_func=cleanup_func,
            resource_type=resource_type,
            name=name or str(id(resource)),
        )
        self.logger.debug(f"注册资源: {name} ({resource_type})")


class DedupPipeline(ResourceManagedPipeline):
    """
    去重Pipeline基类

    提供统一的去重功能：
    - 统一的指纹生成
    - 统一的去重逻辑
    - 统一的资源管理
    - 统一的统计信息
    - 性能监控
    """

    # 指纹版本号，用于算法变更时的兼容性
    FINGERPRINT_VERSION = 1

    def __init__(self, crawler):
        super().__init__(crawler)
        self.dropped_count = 0
        self.processed_count = 0
        self.debug_mode = self.settings.get_bool('DEDUP_DEBUG', False)
        # 数据指纹：1.8 默认沿用旧算法；False 时嵌套结构稳定排序（UTIL-07）
        self._legacy_item_fp = self.settings.get_bool('LEGACY_ITEM_FINGERPRINT', True)

    async def _initialize_resources(self):
        """初始化资源（子类实现）"""
        # 记录初始化统计
        self.crawler.stats.inc_value('dedup/initialization_count')

    async def _cleanup_resources(self):
        """清理资源（子类实现）"""
        # 记录清理统计
        self.crawler.stats.inc_value('dedup/cleanup_count')

    async def process_item(self, item: Item, spider: Spider) -> Item:
        """
        处理数据项，进行去重检查

        Args:
            item: 要处理的数据项
            spider: 爬虫实例

        Returns:
            处理后的数据项或抛出 ItemDiscard 异常
        """
        start_time = time.time()
        self.processed_count += 1

        try:
            # 生成数据项指纹
            fingerprint = self._generate_item_fingerprint(item)

            deferred = _deferred_fingerprints.get()
            if deferred is not None and self._can_defer_record():
                # STAB-13：经管道链处理时只检查（进程内占位），整条管道链成功后才登记，
                # 避免"指纹已登记、数据未写出"时进程被杀，重抓的同内容数据被当作重复丢弃
                added = await self._claim_fingerprint(fingerprint)
                if added:
                    deferred.append((self, fingerprint))
            else:
                # 检查并记录指纹（PIPE-04：后端可一次往返完成）
                added = await self._add_if_absent(fingerprint)

            if not added:
                # 如果已存在，丢弃这个数据项
                self.dropped_count += 1
                self.logger.debug(f"Dropping duplicate item: {fingerprint}")
                self.crawler.stats.inc_value('dedup/dropped_count')
                raise ItemDiscard(f"Duplicate item: {fingerprint}")
            else:
                self.logger.debug(f"Processing new item: {fingerprint}")
                self.crawler.stats.inc_value('dedup/new_count')
                return item

        except ItemDiscard:
            # 重新抛出ItemDiscard异常，确保管道管理器能正确处理
            duration = time.time() - start_time
            self.crawler.stats.inc_value('dedup/process_discard_time', duration)
            raise
        except Exception as e:
            duration = time.time() - start_time
            self.crawler.stats.inc_value('dedup/process_error_time', duration)
            self.logger.error(f"Error processing item: {e}")
            # 在错误时继续处理，避免丢失数据
            self.crawler.stats.inc_value('dedup/process_error_count')
            return item
        finally:
            # 记录处理时间
            duration = time.time() - start_time
            self.crawler.stats.inc_value('dedup/process_time', duration)
            if self.debug_mode:
                self.logger.debug(f"Dedup pipeline process time: {duration:.4f}s")

    def _generate_item_fingerprint(self, item: Item) -> str:
        """
        生成数据项指纹（带版本号）

        基于数据项的所有字段生成唯一指纹，用于去重判断。
        指纹格式: v{version}:{hash}

        Args:
            item: 数据项

        Returns:
            指纹字符串
        """
        # 未经 __init__ 构造的实例（如测试或子类绕过初始化）沿用旧算法
        raw_fingerprint = FingerprintGenerator.item_fingerprint(
            item, legacy=getattr(self, '_legacy_item_fp', True)
        )
        return f"v{self.FINGERPRINT_VERSION}:{raw_fingerprint}"

    async def _add_if_absent(self, fingerprint: str) -> bool:
        """
        指纹不存在时记录之（PIPE-04）

        Returns:
            True 表示新指纹（已记录，数据项放行）；False 表示重复（数据项丢弃）。

        默认实现依次调用 ``_check_fingerprint_exists`` 与 ``_record_fingerprint``
        （两次往返，旧子类只实现这两个钩子仍可用）；内置后端改写为一次往返：
        Redis ``SADD`` 返回值、MySQL ``INSERT IGNORE`` 的 rowcount。
        """
        if await self._check_fingerprint_exists(fingerprint):
            return False
        await self._record_fingerprint(fingerprint)
        return True

    @property
    def _inflight_fingerprints(self) -> set:
        """本进程中已检查、尚未登记（数据还在管道链中）的指纹（STAB-13）"""
        inflight = self.__dict__.get('_inflight_fps')
        if inflight is None:
            inflight = self.__dict__['_inflight_fps'] = set()
        return inflight

    def _can_defer_record(self) -> bool:
        """能否拆成"检查 → 链尾登记"两步（STAB-13）

        需要实现了 ``_check_fingerprint_exists``；子类自行改写了 ``_add_if_absent``
        （内置去重管道之外）时，其检查与登记逻辑无法拆开，保持立即登记。
        """
        cls = type(self)
        if cls._check_fingerprint_exists is DedupPipeline._check_fingerprint_exists:
            return False
        if cls._record_fingerprint is DedupPipeline._record_fingerprint:
            return False
        add = cls._add_if_absent
        return add is DedupPipeline._add_if_absent or getattr(
            add, '__module__', ''
        ).startswith('crawlo.pipelines.')

    async def _claim_fingerprint(self, fingerprint: str) -> bool:
        """检查指纹（不登记）：True 表示放行（已在本进程占位），False 表示重复（STAB-13）

        进程内占位在第一个 ``await`` 之前完成，并发到达的同内容数据只有一条放行。
        """
        inflight = self._inflight_fingerprints
        if fingerprint in inflight:
            return False
        inflight.add(fingerprint)
        try:
            exists = await self._check_fingerprint_exists(fingerprint)
        except BaseException:
            inflight.discard(fingerprint)
            raise
        if exists:
            inflight.discard(fingerprint)
            return False
        return True

    async def _commit_fingerprint(self, fingerprint: str) -> None:
        """数据通过整条管道链后登记指纹并解除占位（STAB-13）；登记失败只记录，数据已写出"""
        try:
            await self._record_fingerprint(fingerprint)
        except Exception as e:
            self.logger.error(f"Error recording fingerprint {fingerprint}: {e}")
            self.crawler.stats.inc_value('dedup/process_error_count')
        finally:
            self._inflight_fingerprints.discard(fingerprint)

    def _release_fingerprint(self, fingerprint: str) -> None:
        """数据被下游丢弃 / 出错 / 取消：解除占位，不登记（STAB-13）"""
        self._inflight_fingerprints.discard(fingerprint)

    def _uses_legacy_hooks(self, owner: type) -> bool:
        """子类改写了 ``owner`` 的 check/record 钩子时，应走默认两步实现以保留其行为"""
        cls = type(self)
        return (
            cls._check_fingerprint_exists is not owner._check_fingerprint_exists
            or cls._record_fingerprint is not owner._record_fingerprint
        )

    async def _check_fingerprint_exists(self, fingerprint: str) -> bool:
        """
        检查指纹是否已存在（旧钩子；新子类可只实现 ``_add_if_absent``）

        Args:
            fingerprint: 数据项指纹

        Returns:
            是否存在
        """
        raise NotImplementedError("子类必须实现 _check_fingerprint_exists 方法")

    async def _record_fingerprint(self, fingerprint: str) -> None:
        """
        记录指纹（旧钩子；新子类可只实现 ``_add_if_absent``）

        Args:
            fingerprint: 数据项指纹
        """
        raise NotImplementedError("子类必须实现 _record_fingerprint 方法")


async def _commit_deferred_fingerprints(pending: list) -> None:
    """管道链成功结束：登记各去重管道待登记的指纹（STAB-13）"""
    while pending:
        pipeline, fingerprint = pending.pop(0)
        await pipeline._commit_fingerprint(fingerprint)


def _release_deferred_fingerprints(pending: list) -> None:
    """管道链未成功结束：撤销各去重管道的占位，不登记（STAB-13）"""
    while pending:
        pipeline, fingerprint = pending.pop()
        pipeline._release_fingerprint(fingerprint)


class FileBasedPipeline(ResourceManagedPipeline):
    """
    文件型Pipeline基类

    提供文件操作的通用功能：
    - 自动创建目录
    - 文件句柄管理
    - 自动刷新缓冲区
    """

    def __init__(self, crawler):
        super().__init__(crawler)
        self.file_handle: Optional[Any] = None
        self.file_path: Optional[Path] = None
        self._file_lock = asyncio.Lock()
        # 子类（如 CsvPipeline 依赖同步 csv.writer）可置 True 强制使用同步文件对象
        self._use_sync_io: bool = False

    def _get_file_path(
        self, config_key: str, default_prefix: str, extension: str
    ) -> Path:
        """
        获取输出文件路径

        Args:
            config_key: 配置键名
            default_prefix: 默认前缀
            extension: 文件扩展名

        Returns:
            Path对象
        """
        from datetime import datetime

        file_path = (
            self.settings.get(config_key)
            or getattr(self.crawler.spider, config_key.lower(), None)
            or f"output/{self.crawler.spider.name}_{default_prefix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.{extension}"
        )

        path = Path(file_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    async def _open_file(self, mode: str = 'w', **kwargs):
        """
        打开文件并注册到资源管理器

        Args:
            mode: 文件打开模式
            **kwargs: 传递给open()的其他参数
        """
        if self.file_handle is not None:
            return

        # 使用独立的 _init_lock（而非 _file_lock）做 DCL，避免 process_item 已持有
        # _file_lock 时再次进入 _open_file 造成不可重入锁死锁。
        async with self._init_lock:
            if self.file_handle is None:
                if self.file_path is None:
                    raise ValueError("文件路径未设置")

                # 如果安装了aiofiles，使用异步文件操作（除非子类强制要求同步 I/O）
                if AIOFILES_AVAILABLE and not self._use_sync_io:
                    self.file_handle = await aiofiles.open(
                        self.file_path,
                        mode,
                        encoding=kwargs.get('encoding', 'utf-8'),
                        **{k: v for k, v in kwargs.items() if k != 'encoding'},
                    )
                else:
                    # 回退到同步文件操作
                    self.file_handle = open(
                        self.file_path,
                        mode,
                        encoding=kwargs.get('encoding', 'utf-8'),
                        **{k: v for k, v in kwargs.items() if k != 'encoding'},
                    )

                # 注册文件句柄到资源管理器
                self.register_resource(
                    resource=self.file_handle,
                    cleanup_func=self._close_file,
                    resource_type=ResourceType.OTHER,  # 使用OTHER类型
                    name=str(self.file_path),
                )

                self.logger.info(f"文件已打开: {self.file_path}")

    async def _close_file(self, file_handle):
        """关闭文件句柄"""
        if file_handle:
            # 如果是aiofiles文件对象，异步关闭
            if (
                AIOFILES_AVAILABLE
                and hasattr(file_handle, 'close')
                and inspect.iscoroutinefunction(file_handle.close)
            ):
                await file_handle.close()
                self.logger.info(f"文件已异步关闭: {self.file_path}")
            # 否则使用同步关闭
            elif hasattr(file_handle, 'closed') and not file_handle.closed:
                file_handle.close()
                self.logger.info(f"文件已同步关闭: {self.file_path}")

    async def _initialize_resources(self):
        """初始化文件资源"""
        # 子类应该调用 _open_file() 来打开文件

    async def _cleanup_resources(self):
        """清理由ResourceManager管理的资源"""
        # 文件句柄由ResourceManager自动清理
