#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""
Crawlo Filter Module
================
Provides multiple request deduplication filter implementations.

Filter Types:
- MemoryFilter: Memory-based deduplication, suitable for standalone mode
- AioRedisFilter: Redis-based distributed deduplication, suitable for distributed mode
- MemoryFileFilter: Memory + file persistence, suitable for restart recovery scenarios

Core Interface:
- BaseFilter: Base class for all filters
- requested_async(): Main method for checking request duplication (QUE-08)
- requested(): Sync interface (frozen)
"""

import inspect
from abc import ABC, abstractmethod
from typing import Any, Iterable, List, Optional, Sequence, Set

from crawlo.utils.request.fingerprint import generate_request_fingerprint


class BaseFilter(ABC):
    """
    Request Deduplication Filter Base Class

    Provides unified deduplication interface and statistics functionality.
    All filter implementations should inherit from this class.
    """

    def __init__(self, logger, stats, debug: bool = False):
        """
        Initialize filter

        :param logger: Logger instance
        :param stats: Statistics storage
        :param debug: Enable debug logging
        """
        self.logger = logger
        self.stats = stats
        self.debug = debug
        self._request_count = 0
        self._duplicate_count = 0
        # 最近一次已由 requested* 计数的重复请求（见 log_stats）
        self._counted_request = None
        # 已占位、正在入队（尚未登记）的指纹（STAB-16，见 _reserve_fingerprint）
        self._pending_fingerprints: Set[str] = set()

    @classmethod
    def create_instance(cls, *args, **kwargs) -> 'BaseFilter':
        return cls(*args, **kwargs)

    # ---- 检查点（CKPT-02）----

    def snapshot(self) -> Optional[Set[str]]:
        """导出当前指纹集合（检查点保存时使用）。

        默认实现读取内存中的 ``fingerprints`` 集合；指纹不在本进程内存中的过滤器
        （如 Redis 过滤器，数据已持久化在 Redis）返回 None。
        """
        fingerprints = getattr(self, 'fingerprints', None)
        if isinstance(fingerprints, set):
            return set(fingerprints)
        return None

    def restore(self, fingerprints: Iterable[str]) -> bool:
        """恢复指纹（检查点加载时使用）；不支持时返回 False"""
        target = getattr(self, 'fingerprints', None)
        if not isinstance(target, set):
            return False
        target.update(fingerprints)
        return True

    def _get_fingerprint(self, request) -> str:
        """
        Get request fingerprint (internal helper method)

        默认仅 method + 规范化 URL + body 参与指纹（与 Scrapy 一致），
        headers/meta 不参与——避免随机 UA、按请求变化的 Cookie、
        download_slot 等导致同一 URL 去重失效。

        需要把特定 header/meta 纳入指纹时，由子类从 settings 读取
        ``DUPEFILTER_INCLUDE_HEADERS`` / ``DUPEFILTER_INCLUDE_META``
        并写入 ``self._dupe_include_headers`` / ``self._dupe_include_meta``。

        Subclasses can call this method directly to avoid duplicate implementation.

        :param request: Request object
        :return: Request fingerprint string
        """
        include_headers = getattr(self, '_dupe_include_headers', None)
        include_meta = getattr(self, '_dupe_include_meta', None) or []
        if not include_headers and not include_meta and hasattr(request, 'fingerprint'):
            # 默认指纹由 Request 按输入缓存，同一请求多次判重只计算一次（HTTP-05）
            return request.fingerprint()
        headers = dict(request.headers) if hasattr(request, 'headers') else {}
        meta = {}
        if include_meta and hasattr(request, 'meta') and request.meta:
            meta = {k: request.meta[k] for k in include_meta if k in request.meta}
        return generate_request_fingerprint(
            request.method,
            request.url,
            request.body or b'',
            headers,
            meta,
            include_headers,
        )

    # ------------------------------------------------------------------
    # 去重主入口（QUE-08）
    #
    # 语义："检查并添加"必须是原子的一步——由 ``_add(fp)`` 的返回值
    # （True=新加入，False=已存在）决定是否重复，不再"先 in 再 add"。
    # 统计只在 ``_record_request`` / ``_record_duplicate`` 一处完成（[03 B13]）。
    # ------------------------------------------------------------------

    def requested(self, request) -> bool:
        """
        Check if request is duplicate (sync interface, frozen)

        :param request: Request object
        :return: True if duplicate, False if new request
        """
        fp = self._get_fingerprint(request)
        return self._finish_requested(request, self._add_nowait(fp))

    async def requested_async(self, request) -> bool:
        """
        异步判重（框架唯一调用入口）

        默认实现：``fp → added = await self._add(fp) → return not added``，
        统计在基类完成。子类只需实现原子的 ``_add`` / ``_add_nowait``。

        兼容：只重写了同步 ``requested``、未实现 ``_add`` 的旧自定义子类，
        委托给其 ``requested``（Scheduler 以前对它们走的就是同步路径）。

        :param request: Request object
        :return: True if duplicate, False if new request
        """
        cls = type(self)
        if (
            cls.requested is not BaseFilter.requested
            and cls._add is BaseFilter._add
            and cls._add_nowait is BaseFilter._add_nowait
        ):
            result = self.requested(request)
            if inspect.isawaitable(result):
                result = await result
            return bool(result)

        fp = self._get_fingerprint(request)
        added = await self._add(fp)
        return self._finish_requested(request, added)

    async def _add(self, fp: str) -> bool:
        """
        原子地"检查并添加"指纹（异步）

        :return: True = 新加入（非重复），False = 已存在（重复）
        """
        return self._add_nowait(fp)

    def _add_nowait(self, fp: str) -> bool:
        """
        原子地"检查并添加"指纹（同步，不得 await）

        默认基于 ``__contains__`` + ``add_fingerprint`` 实现；两步之间没有
        await，单事件循环内即原子。内存类过滤器应重写为直接操作集合。
        """
        if fp in self:
            return False
        self.add_fingerprint(fp)
        return True

    async def _discard_fingerprint(self, fp: str) -> Optional[bool]:
        """撤销一次登记的指纹（STAB-01：请求通过去重后入队失败时由调度器调用）。

        默认实现从内存中的 ``fingerprints`` 集合移除；没有该集合的过滤器返回 None（不支持撤销）。

        :return: True = 已撤销，None = 不支持；失败时抛出异常
        """
        fingerprints = getattr(self, 'fingerprints', None)
        if isinstance(fingerprints, set):
            fingerprints.discard(fp)
            return True
        return None

    # ------------------------------------------------------------------
    # 先占位、入队成功后再登记（STAB-16，框架内部协议，供调度器使用）
    #
    # 指纹持久化在进程外（Redis）时，"判重即登记"后、入队前进程被杀（kill -9）会留下
    # "已登记却不在队列中"的指纹：父请求回收重抓 / 种子接手重跑时该请求被过滤而永久漏抓。
    # 这类过滤器把 ``_register_after_enqueue`` 设为 True，调度器改为
    # ``_reserve_fingerprint``（检查并占位，不登记）→ 入队 → 成功后 ``_commit_fingerprint``
    # 登记并释放占位 / 失败时 ``_release_fingerprint`` 只释放占位。占位使并发产出的同一请求
    # 只有一个入队；入队与登记之间被杀只会多一条重复请求（至少一次），不会丢。
    # 内存类过滤器（指纹随进程消失）保持原子的"检查并添加"。
    # ------------------------------------------------------------------

    _register_after_enqueue: bool = False

    def _uses_register_after_enqueue(self) -> bool:
        """是否走"先占位、入队后登记"；重写了 ``requested_async`` 的自定义子类仍走旧路径"""
        cls = type(self)
        return (
            bool(cls._register_after_enqueue)
            and cls.requested_async is BaseFilter.requested_async
        )

    async def _reserve_fingerprint(self, request) -> Optional[Any]:
        """检查请求是否重复，不登记；新请求占位并返回占位句柄（交回 ``_commit_fingerprint`` /
        ``_release_fingerprint``），重复返回 None（统计同 requested_async）"""
        fp = self._get_fingerprint(request)
        self._record_request()
        claim = await self._claim_fingerprint(fp)
        if claim is not None:
            return claim
        self._record_duplicate(request)
        return None

    # ---- 批量版本（PERF-02：种子按批入队）。默认逐个调用单个版本；Redis 过滤器用 pipeline ----

    async def _reserve_fingerprints(
        self, requests: Sequence[Any]
    ) -> List[Optional[Any]]:
        """``_reserve_fingerprint`` 的批量版本：返回与 ``requests`` 一一对应的占位句柄（重复为 None）。

        同一批内指纹相同的请求只有第一个占位成功（与逐个调用一致）。
        """
        fps = [self._get_fingerprint(request) for request in requests]
        for _ in requests:
            self._record_request()
        claims = await self._claim_fingerprints(fps)
        for request, claim in zip(requests, claims):
            if claim is None:
                self._record_duplicate(request)
        return claims

    async def _claim_fingerprints(self, fps: Sequence[str]) -> List[Optional[Any]]:
        return [await self._claim_fingerprint(fp) for fp in fps]

    async def _commit_fingerprints(self, claims: Sequence[Any]) -> None:
        for claim in claims:
            await self._commit_fingerprint(claim)

    async def _release_fingerprints(self, claims: Sequence[Any]) -> None:
        for claim in claims:
            await self._release_fingerprint(claim)

    async def _claim_fingerprint(self, fp: str) -> Optional[Any]:
        """原子地"未登记且未被占位则占位"；返回占位句柄，失败返回 None。默认实现为进程内占位"""
        pending = self._pending()
        if fp in pending or fp in self:
            return None
        pending.add(fp)
        return fp

    async def _commit_fingerprint(self, claim: Any) -> None:
        """入队成功后登记指纹并释放占位"""
        try:
            await self._add(claim)
        finally:
            self._pending().discard(claim)

    async def _release_fingerprint(self, claim: Any) -> None:
        """入队失败 / 被取消：只释放占位（指纹本就未登记）"""
        self._pending().discard(claim)

    def _pending(self) -> Set[str]:
        # 未调用 BaseFilter.__init__ 的子类按需创建
        pending = getattr(self, '_pending_fingerprints', None)
        if pending is None:
            pending = self._pending_fingerprints = set()
        return pending

    def _finish_requested(self, request, added: bool) -> bool:
        """根据 ``_add`` 结果完成统计，返回是否重复"""
        self._record_request()
        if added:
            return False
        self._record_duplicate(request)
        return True

    def _record_request(self) -> None:
        self._request_count += 1

    def _record_duplicate(self, request) -> None:
        """统计单点：重复数 + ``{self}/filtered_count``"""
        self._duplicate_count += 1
        self._inc_filtered_stat(request)
        # 标记"本请求已计数"：调用方（旧版 Scheduler）紧接着再调
        # log_stats(request) 时不会重复计数（[03 B13]）
        self._counted_request = request

    def _inc_filtered_stat(self, request) -> None:
        if self.debug:
            self.logger.debug("Filtered duplicate request: %s", request)
        if self.stats is not None:
            self.stats.inc_value(f'{self}/filtered_count')

    @abstractmethod
    def add_fingerprint(self, fp: str) -> None:
        """
        Add request fingerprint (must be implemented by subclass)

        :param fp: Request fingerprint string
        """
        pass

    @abstractmethod
    def __contains__(self, item: str) -> bool:
        """
        Check if fingerprint exists (supports in operator)

        :param item: Fingerprint to check
        :return: Whether exists
        """
        pass

    def log_stats(self, request) -> None:
        """
        Log statistics (frozen)

        ``requested`` / ``requested_async`` 已在基类计数；对刚被它们计过数的
        同一请求再次调用时不重复计数（修 [03 B13] 双计数）。
        直接调用（未经 requested*）时仍计数一次，保持旧行为。

        :param request: Duplicate request object
        """
        if request is not None and getattr(self, '_counted_request', None) is request:
            self._counted_request = None
            return
        self._inc_filtered_stat(request)

    def get_stats(self) -> dict:
        """
        Get filter statistics

        :return: Statistics dictionary
        """
        return {
            'total_requests': self._request_count,
            'duplicate_requests': self._duplicate_count,
            'unique_requests': self._request_count - self._duplicate_count,
            'duplicate_rate': f"{self._duplicate_count / max(1, self._request_count) * 100:.2f}%",
        }

    def reset_stats(self) -> None:
        """Reset statistics"""
        self._request_count = 0
        self._duplicate_count = 0

    def close(self) -> None:
        """Close filter and clean resources"""
        pass

    def __str__(self) -> str:
        return f'{self.__class__.__name__}'


# Export all available filters
__all__ = ['BaseFilter']

# Dynamically import concrete implementations
try:
    from .memory_filter import MemoryFilter, MemoryFileFilter

    __all__.extend(['MemoryFilter', 'MemoryFileFilter'])
except ImportError:
    MemoryFilter = None
    MemoryFileFilter = None

try:
    from .aioredis_filter import AioRedisFilter

    __all__.append('AioRedisFilter')
except ImportError:
    AioRedisFilter = None

# Provide convenient filter mapping
FILTER_MAP = {
    'memory': MemoryFilter,
    'memory_file': MemoryFileFilter,
    'redis': AioRedisFilter,
    'aioredis': AioRedisFilter,  # 别名
}

# Filter out unavailable filters
FILTER_MAP = {k: v for k, v in FILTER_MAP.items() if v is not None}


def get_filter_class(name: str):
    """Get filter class by name"""
    if name in FILTER_MAP:
        return FILTER_MAP[name]
    raise ValueError(
        f"Unknown filter type: {name}. Available types: {list(FILTER_MAP.keys())}"
    )
