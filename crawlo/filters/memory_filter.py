#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""
Memory Filter Implementation
================
Provides efficient request deduplication based on memory.

Supported Filters:
- MemoryFilter: Pure memory deduplication, best performance
- MemoryFileFilter: Memory + file persistence, supports restart recovery
"""

import asyncio
import os
import random
import time
import warnings
from weakref import WeakSet
from typing import Set, TextIO, Optional, Dict, Any

from crawlo.filters import BaseFilter
from crawlo.logging import get_logger
from crawlo.utils.misc import safe_get_config


class MemoryFilter(BaseFilter):
    """
    Efficient memory-based request deduplication filter

    Features:
    - High Performance: O(1) lookup with Python set()
    - Memory Optimized: Supports weak reference temporary storage
    - Statistics: Provides detailed performance stats
    - 无锁：所有集合操作之间没有 await，单事件循环内天然原子（QUE-09）

    容量上限（``MEMORY_FILTER_MAX_CAPACITY``）：默认只告警、不删除指纹；
    ``LEGACY_MEMORY_FILTER_EVICT=True`` 恢复旧的随机淘汰（会导致重复抓取）。

    Use Cases:
    - Single-machine crawler
    - Small to medium datasets
    - High performance requirements
    """

    def __init__(self, crawler):
        """
        Initialize memory filter

        :param crawler: Crawler instance for configuration
        """
        self.fingerprints: Set[str] = set()  # 主指纹存储
        self._temp_weak_refs = WeakSet()  # 弱引用临时存储

        # 安全初始化日志和统计
        debug = False
        if crawler and crawler.settings is not None:
            debug = safe_get_config(crawler.settings, 'FILTER_DEBUG', False, bool)
        else:
            debug = False

        logger = get_logger(self.__class__.__name__)
        super().__init__(logger, getattr(crawler, 'stats', None), debug)

        # Performance counters
        self._dupe_count = 0
        self._unique_count = 0

        # Safely get memory optimization configuration
        max_capacity = safe_get_config(
            crawler.settings, 'MEMORY_FILTER_MAX_CAPACITY', 1000000, int
        )
        cleanup_threshold = safe_get_config(
            crawler.settings, 'MEMORY_FILTER_CLEANUP_THRESHOLD', 0.8, float
        )

        self._max_capacity = max_capacity
        self._cleanup_threshold = cleanup_threshold
        # 达到容量上限时是否随机淘汰旧指纹（旧行为，会重复抓取）；默认只告警
        self._legacy_evict = safe_get_config(
            crawler.settings, 'LEGACY_MEMORY_FILTER_EVICT', False, bool
        )
        self._capacity_warned = False

        # 去重指纹可配置纳入的 header / meta（默认空 = 不参与，见 BaseFilter._get_fingerprint）
        self._dupe_include_headers = (
            safe_get_config(crawler.settings, 'DUPEFILTER_INCLUDE_HEADERS', [], list)
            if crawler and crawler.settings is not None
            else []
        )
        self._dupe_include_meta = (
            safe_get_config(crawler.settings, 'DUPEFILTER_INCLUDE_META', [], list)
            if crawler and crawler.settings is not None
            else []
        )

    # ---------------- 原子"检查并添加"（BaseFilter.requested* 的唯一写入点） ----------------

    def _add_nowait(self, fp: str) -> bool:
        """检查并添加指纹：True = 新加入，False = 已存在"""
        if fp in self.fingerprints:
            return False
        if len(self.fingerprints) >= self._max_capacity:
            self._on_capacity_reached()
        self.fingerprints.add(fp)
        self._unique_count += 1
        if self.debug:
            self.logger.debug("Added fingerprint: %s...", fp[:20])
        return True

    def _record_duplicate(self, request) -> None:
        super()._record_duplicate(request)
        self._dupe_count += 1

    def _on_capacity_reached(self) -> None:
        """达到容量上限：默认只告警一次；LEGACY_MEMORY_FILTER_EVICT=True 时随机淘汰"""
        if self._legacy_evict:
            self._cleanup_old_fingerprints()
            return
        if not self._capacity_warned:
            self._capacity_warned = True
            self.logger.warning(
                f"MemoryFilter reached MEMORY_FILTER_MAX_CAPACITY="
                f"{self._max_capacity}; fingerprints are kept (no eviction), "
                f"memory keeps growing. Raise the capacity, use a Redis/file "
                f"filter, or set LEGACY_MEMORY_FILTER_EVICT=True to restore "
                f"random eviction (causes re-crawling)."
            )

    def add_fingerprint(self, fp: str) -> None:
        """
        Add request fingerprint (sync method, for backward compatibility only)

        :param fp: Request fingerprint string
        :raises TypeError: If fingerprint is not string type
        :deprecated: Use add_fingerprint_async
        """
        warnings.warn(
            "add_fingerprint() is deprecated, use add_fingerprint_async() instead",
            DeprecationWarning,
            stacklevel=2,
        )
        if not isinstance(fp, str):
            raise TypeError(f"Fingerprint must be string type, got {type(fp)}")
        self._add_nowait(fp)

    async def add_fingerprint_async(self, fp: str) -> None:
        """
        Async add request fingerprint

        :param fp: Request fingerprint string
        :raises TypeError: If fingerprint is not string type
        """
        if not isinstance(fp, str):
            raise TypeError(f"Fingerprint must be string type, got {type(fp)}")
        self._add_nowait(fp)

    def _cleanup_old_fingerprints(self) -> None:
        """Clean old fingerprints to free memory（仅 LEGACY_MEMORY_FILTER_EVICT=True）"""
        cleanup_count = int(len(self.fingerprints) * (1 - self._cleanup_threshold))
        if cleanup_count > 0:
            # Random cleanup some fingerprints (simple strategy)
            fingerprints_list = list(self.fingerprints)
            to_remove = random.sample(fingerprints_list, cleanup_count)  # nosec B311
            self.fingerprints.difference_update(to_remove)
            self.logger.info(f"Cleaned {cleanup_count} old fingerprints")

    def requested(self, request) -> bool:
        """
        Check if request is duplicate (sync method, for backward compatibility only)

        :param request: Request object
        :return: Whether duplicate
        :deprecated: Use requested_async
        """
        warnings.warn(
            "MemoryFilter.requested() is deprecated, use requested_async() instead",
            DeprecationWarning,
            stacklevel=2,
        )
        return super().requested(request)

    # requested_async：使用 BaseFilter 默认实现（_add → 统计单点）

    def __contains__(self, item: str) -> bool:
        """
        支持 in 操作符检查（同步方法）

        :param item: 要检查的指纹
        :return: 是否已存在
        """
        # 简单的同步实现
        return item in self.fingerprints

    async def contains_async(self, item: str) -> bool:
        """
        异步支持 in 操作符检查

        :param item: 要检查的指纹
        :return: 是否已存在
        """
        return item in self.fingerprints

    @property
    def stats_summary(self) -> Dict[str, Any]:
        """Get filter statistics"""
        return {
            'filter_type': 'MemoryFilter',
            'capacity': len(self.fingerprints),
            'max_capacity': self._max_capacity,
            'duplicates': self._dupe_count,
            'uniques': self._unique_count,
            'total_processed': self._dupe_count + self._unique_count,
            'duplicate_rate': f"{self._dupe_count / max(1, self._dupe_count + self._unique_count) * 100:.2f}%",
            'memory_usage': self._estimate_memory(),
            'capacity_usage': f"{len(self.fingerprints) / self._max_capacity * 100:.2f}%",
        }

    def _estimate_memory(self) -> str:
        """Estimate memory usage (approximate)"""
        if not self.fingerprints:
            return "0 MB"

        avg_item_size = sum(len(x) for x in self.fingerprints) / len(self.fingerprints)
        total = len(self.fingerprints) * (avg_item_size + 50)  # 50字节额外开销

        if total < 1024:
            return f"{total:.1f} B"
        elif total < 1024 * 1024:
            return f"{total / 1024:.1f} KB"
        else:
            return f"{total / (1024 * 1024):.2f} MB"

    def clear(self) -> None:
        """
        Clear all fingerprint data
        """
        self.fingerprints.clear()
        self._dupe_count = 0
        self._unique_count = 0
        self._capacity_warned = False
        if self.debug:
            self.logger.debug("已清空所有指纹")

    async def clear_async(self) -> None:
        """
        Async clear all fingerprint data
        """
        self.clear()

    def close(self) -> None:
        """Close filter (clean resources)"""
        self.clear()

    # Compatible with old async interface
    async def closed(self):
        """Compatible async interface"""
        self.close()


class MemoryFileFilter(BaseFilter):
    """
    基于内存的请求指纹过滤器，支持文件持久化

    落盘策略 ``FILTER_FSYNC``（QUE-09，修 [03 B19]：旧版每条指纹同步 fsync 阻塞事件循环）：

    - ``'interval'``（默认）：写入缓冲，至多每 ``FSYNC_INTERVAL`` 秒 flush+fsync 一次
      （有运行中事件循环时由定时回调保证最后一批也在 1s 内落盘）；进程崩溃最多丢失约 1s 的指纹
    - ``'always'``：每条指纹 flush+fsync（旧行为，最安全、最慢）
    - ``'close'``：只在关闭时 flush+fsync（最快；崩溃可能丢失整个运行期间未刷出的指纹）

    丢失指纹的后果只是重启后重复抓取，不会丢请求。
    """

    FSYNC_MODES = ('interval', 'always', 'close')
    DEFAULT_FSYNC_MODE = 'interval'
    # 'interval' 模式的落盘间隔（秒）
    FSYNC_INTERVAL: float = 1.0

    def __init__(self, crawler):
        """
        初始化过滤器
        :param crawler: 爬虫框架Crawler对象，用于获取配置
        """
        self.fingerprints: Set[str] = set()  # 主存储集合
        self._file: Optional[TextIO] = None  # 文件句柄
        self._dirty = False  # 有已写入但未 fsync 的指纹
        self._last_sync = time.monotonic()
        self._sync_handle: Optional[asyncio.TimerHandle] = None

        debug = crawler.settings.get_bool("FILTER_DEBUG", False)
        logger = get_logger(self.__class__.__name__)
        super().__init__(logger, crawler.stats, debug)

        mode = crawler.settings.get("FILTER_FSYNC", self.DEFAULT_FSYNC_MODE)
        mode = str(mode or self.DEFAULT_FSYNC_MODE).strip().lower()
        if mode not in self.FSYNC_MODES:
            self.logger.warning(
                f"Invalid FILTER_FSYNC={mode!r}, expected one of "
                f"{self.FSYNC_MODES}; falling back to {self.DEFAULT_FSYNC_MODE!r}"
            )
            mode = self.DEFAULT_FSYNC_MODE
        self._fsync_mode = mode

        # 初始化文件存储
        request_dir = crawler.settings.get("REQUEST_DIR")
        if request_dir:
            self._init_file_store(request_dir)

    def _init_file_store(self, request_dir: str) -> None:
        """初始化文件存储（同步方法，仅用于初始化）"""
        try:
            os.makedirs(request_dir, exist_ok=True)
            file_path = os.path.join(request_dir, 'request_fingerprints.txt')

            # 读取现有指纹
            if os.path.exists(file_path):
                with open(file_path, 'r', encoding='utf-8') as f:
                    self.fingerprints.update(line.strip() for line in f if line.strip())

            # 以追加模式打开文件
            self._file = open(file_path, 'a+', encoding='utf-8')
            self.logger.info(
                f"Initialized fingerprint file: {file_path} "
                f"(FILTER_FSYNC={self._fsync_mode!r})"
            )

        except Exception as e:
            self.logger.error(f"Failed to init file store: {str(e)}")
            raise

    # ---------------- 原子"检查并添加"（BaseFilter.requested* 的唯一写入点） ----------------

    def _add_nowait(self, fp: str) -> bool:
        """检查并添加指纹：True = 新加入，False = 已存在"""
        if fp in self.fingerprints:
            return False
        self.fingerprints.add(fp)
        self._persist_fp(fp)
        return True

    def add_fingerprint(self, fp: str) -> None:
        """
        添加指纹（同步方法，仅用于向后兼容）
        :param fp: 请求指纹字符串
        :deprecated: 请使用 add_fingerprint_async
        """
        warnings.warn(
            "MemoryFileFilter.add_fingerprint() is deprecated, use add_fingerprint_async() instead",
            DeprecationWarning,
            stacklevel=2,
        )
        self._add_nowait(fp)

    async def add_fingerprint_async(self, fp: str) -> None:
        """
        异步添加指纹
        :param fp: 请求指纹字符串
        """
        self._add_nowait(fp)

    # ---------------- 落盘 ----------------

    def _persist_fp(self, fp: str) -> None:
        """持久化指纹到文件（按 FILTER_FSYNC 策略落盘）"""
        if not self._file or self._file.closed:
            return
        try:
            self._file.write(f"{fp}\n")
        except (IOError, OSError, ValueError) as e:
            self.logger.error(f"Failed to persist fingerprint: {str(e)}")
            return
        self._dirty = True
        if self._fsync_mode == 'always':
            self._sync()
        elif self._fsync_mode == 'interval':
            elapsed = time.monotonic() - self._last_sync
            if elapsed >= self.FSYNC_INTERVAL:
                self._sync()
            else:
                self._schedule_sync(self.FSYNC_INTERVAL - elapsed)

    def _schedule_sync(self, delay: float) -> None:
        """有运行中事件循环时，安排一次延迟落盘（保证最后一批也在间隔内落盘）"""
        if self._sync_handle is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # 无事件循环：由下一次写入或 close() 落盘
        self._sync_handle = loop.call_later(delay, self._timer_sync)

    def _timer_sync(self) -> None:
        self._sync_handle = None
        if self._dirty:
            self._sync()

    def _cancel_scheduled_sync(self) -> None:
        handle, self._sync_handle = self._sync_handle, None
        if handle is not None:
            handle.cancel()

    def _sync(self) -> None:
        """flush + fsync"""
        self._last_sync = time.monotonic()
        if not self._file or self._file.closed:
            self._dirty = False
            return
        try:
            self._file.flush()
            os.fsync(self._file.fileno())
            self._dirty = False
        except (IOError, OSError, ValueError) as e:
            self.logger.error(f"Failed to sync fingerprint file: {str(e)}")

    def flush(self) -> None:
        """立即把缓冲中的指纹落盘"""
        self._cancel_scheduled_sync()
        self._sync()

    def __contains__(self, item: str) -> bool:
        """
        支持 in 操作符检查（同步方法）
        :param item: 要检查的指纹
        :return: 是否已存在
        """
        return item in self.fingerprints

    async def contains_async(self, item: str) -> bool:
        """
        异步支持 in 操作符检查
        :param item: 要检查的指纹
        :return: 是否已存在
        """
        return item in self.fingerprints

    def close(self) -> None:
        """关闭资源（同步方法）：落盘并关闭文件"""
        self._cancel_scheduled_sync()
        file = self._file
        if file and not file.closed:
            try:
                self._sync()
            finally:
                file.close()
            self.logger.info(f"Closed fingerprint file: {file.name}")

    async def close_async(self) -> None:
        """异步关闭资源"""
        self.close()

    async def _close_file(self) -> None:
        """关闭文件（兼容旧内部接口）"""
        self.close()

    def __del__(self):
        """析构函数双保险"""
        try:
            self.close()
        except Exception as e:  # 析构阶段不抛异常
            logger = getattr(self, 'logger', None)
            if logger is not None:
                logger.debug("Error closing fingerprint file in __del__: %s", e)

    # 兼容异步接口
    async def closed(self):
        """标准的关闭入口"""
        self.close()
