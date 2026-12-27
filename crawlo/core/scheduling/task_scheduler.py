#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""
Scheduler — 请求调度器

负责请求队列管理、去重过滤、Redis/Memory 双模式自动切换。
"""

import asyncio
import traceback
from typing import Optional, Callable

from crawlo.logging import get_logger
from crawlo.utils.aio import common_call
from crawlo.utils.misc import load_object, safe_get_config
from crawlo.utils.request import set_request
from crawlo.errors import ErrorContext
from crawlo.utils.errors.error_handler import ErrorHandler
from crawlo.utils.request.request_serializer import RequestSerializer
from crawlo.queue.queue_manager import QueueManager
from crawlo.queue.config import QueueConfig
from crawlo.queue.queue_types import QueueType
from crawlo.queue.task_tracker import TaskResult
from crawlo.queue.exceptions import QueueBackendUnavailable, QueueFullTimeout

# ---- 配置常量（统一管理，消除重复） ----
_DEFAULT_QUEUE_TYPE = 'memory'
_DEFAULT_FILTER_CLASS = 'crawlo.filters.MemoryFilter'
_DEFAULT_REDIS_FILTER_CLASS = 'crawlo.filters.AioRedisFilter'
_DEFAULT_DEDUP_MEMORY = 'crawlo.pipelines.MemoryDedupPipeline'
_DEFAULT_DEDUP_REDIS = 'crawlo.pipelines.RedisDedupPipeline'
_DEFAULT_CONCURRENCY = 8
_DEFAULT_DELAY = 1.0
_DEFAULT_DEPTH_PRIORITY = 0


class _EnqueueProgress:
    """一次受保护入队的进度（SCN-B-06）：是否正在等待队列容量 / 等待 Redis 恢复（STAB-01）；
    等容量时被取消、改为不阻塞入队是否成功（STAB-16：成功则照常登记指纹）"""

    __slots__ = ('waiting_capacity', 'waiting_backend', 'put_on_cancel')

    def __init__(self) -> None:
        self.waiting_capacity = False
        self.waiting_backend = False
        self.put_on_cancel = False


# 入队失败且 Redis 队列后端不可达时的重试退避（STAB-01）：1→2→4…≤30 秒，与出队侧一致
_PUT_RETRY_INITIAL_DELAY = 1.0
_PUT_RETRY_MAX_DELAY = 30.0
# 等待期间检查引擎是否在关闭的间隔（秒）
_PUT_RETRY_STOP_CHECK_INTERVAL = 0.5
# 撤销指纹（SREM）的最长等待秒数：关闭路径上不能被卡住的 Redis 拖住
_DISCARD_FINGERPRINT_TIMEOUT = 5.0


# ---- 配置映射：每种队列模式对应的过滤器、去重管道 ----
# source_*：需要被替换的组件，按 _component_matches 规范化后匹配（STAB-09：此前用小写模块名
# 'memory_filter' 等匹配 'crawlo.filters.MemoryFilter' 这类类名路径，永远匹配不上）
_MODE_CONFIG = {
    QueueType.REDIS: {
        'filter_class': _DEFAULT_REDIS_FILTER_CLASS,
        'dedup_pipeline': _DEFAULT_DEDUP_REDIS,
        'source_filter_patterns': ['memoryfilter'],
        'source_dedup_pattern': 'memorydeduppipeline',
    },
    QueueType.REDIS_STREAM: {
        'filter_class': _DEFAULT_REDIS_FILTER_CLASS,
        'dedup_pipeline': _DEFAULT_DEDUP_REDIS,
        'source_filter_patterns': ['memoryfilter'],
        'source_dedup_pattern': 'memorydeduppipeline',
    },
    QueueType.MEMORY: {
        'filter_class': _DEFAULT_FILTER_CLASS,
        'dedup_pipeline': _DEFAULT_DEDUP_MEMORY,
        'source_filter_patterns': ['aioredisfilter', 'redisfilter'],
        'source_dedup_pattern': 'redisdeduppipeline',
    },
}


def _register_after_enqueue(dupe_filter) -> bool:
    """过滤器是否走"先占位、入队成功后再登记"（STAB-16，见 BaseFilter._reserve_fingerprint）"""
    uses = getattr(dupe_filter, '_uses_register_after_enqueue', None)
    return callable(uses) and uses() is True


def _component_matches(path, patterns) -> bool:
    """组件路径是否匹配（不区分大小写、忽略下划线）：``crawlo.filters.MemoryFilter`` 与
    ``crawlo.filters.memory_filter.MemoryFilter`` 都匹配 ``memoryfilter``"""
    if not path or not isinstance(path, str):
        return False
    normalized = path.lower().replace('_', '')
    if isinstance(patterns, str):
        patterns = (patterns,)
    return any(pattern in normalized for pattern in patterns)


class Scheduler:
    #: 出队不等待（QUE-10）：新运行时的组合根设为 True，走 ``QueueManager.try_get``；
    #: 现有引擎保持 False（其主循环依赖出队时最多 10ms 的等待作为空闲节奏）
    nonblocking_get: bool = False
    #: 启用检查点时入队对取消屏蔽（SCN-B-06，见 enqueue_request；__init__ 按 CHECKPOINT_ENABLED 设置）
    _complete_enqueue: bool = False

    def __init__(self, crawler, dupe_filter, stats, priority):
        self.crawler = crawler
        self.queue_manager: Optional[QueueManager] = None
        self.request_serializer = RequestSerializer()
        self.logger = get_logger(self.__class__.__name__)
        self.error_handler = ErrorHandler(self.__class__.__name__)
        self.stats = stats
        self.dupe_filter = dupe_filter
        self.priority = priority
        self._duplicate_filtered_count = 0
        # STAB-01：正在等待 Redis 恢复后重试入队的请求数（只在 0→1 / 1→0 时记日志）
        self._put_retrying = 0
        # SCN-B-06：启用检查点时入队对取消屏蔽（见 enqueue_request）
        self._complete_enqueue = bool(
            crawler is not None
            and safe_get_config(
                getattr(crawler, 'settings', None), 'CHECKPOINT_ENABLED', False, bool
            )
        )

    # ============================
    # Settings helpers (消除 settings 链式访问样板)
    # ============================

    def _get_setting(self, key, default=None):
        if self.crawler and self.crawler.settings is not None:
            try:
                return self.crawler.settings.get(key, default)
            except Exception:
                return default
        return default

    def _set_setting(self, key, value):
        if self.crawler and self.crawler.settings is not None:
            try:
                self.crawler.settings.set(key, value)
            except Exception as e:
                self.logger.debug("Suppressed exception: %s", e)

    # ============================
    # 队列类型属性（消除对 QueueManager._queue_type 的直接访问）
    # ============================

    @property
    def queue_type(self) -> Optional[QueueType]:
        """安全获取当前队列类型"""
        if self.queue_manager and hasattr(self.queue_manager, '_queue_type'):
            return self.queue_manager._queue_type
        return None

    def _is_memory_queue(self) -> bool:
        return self.queue_type == QueueType.MEMORY

    def _is_redis_queue(self) -> bool:
        return self.queue_type in (QueueType.REDIS, QueueType.REDIS_STREAM)

    def _is_stream_queue(self) -> bool:
        return self.queue_type == QueueType.REDIS_STREAM

    @property
    def pending_enqueue_count(self) -> int:
        """正在阻塞等待入队的请求数（委托给 QueueManager）。

        Engine idle 判定通过此属性感知是否有 put 在 block 等待。
        """
        if self.queue_manager and hasattr(self.queue_manager, 'pending_enqueue_count'):
            return self.queue_manager.pending_enqueue_count
        return 0

    # ============================
    # 工厂方法
    # ============================

    @classmethod
    def create_instance(cls, crawler):
        filter_class = safe_get_config(
            getattr(crawler, 'settings', None), 'FILTER_CLASS', _DEFAULT_FILTER_CLASS
        )
        priority = safe_get_config(
            getattr(crawler, 'settings', None),
            'DEPTH_PRIORITY',
            _DEFAULT_DEPTH_PRIORITY,
        )
        filter_cls = load_object(filter_class)
        return cls(
            crawler=crawler,
            dupe_filter=filter_cls.create_instance(crawler),
            stats=getattr(crawler, 'stats', None),
            priority=priority,
        )

    # ============================
    # 初始化
    # ============================

    async def open(self):
        """Initialize scheduler: create queue, resolve mode, apply config"""
        self.logger.debug("Starting scheduler initialization...")
        try:
            self._set_spider_name_on_config()

            # 1. 创建并初始化队列
            queue_config = QueueConfig.from_settings(self.crawler.settings)
            self.queue_manager = QueueManager(queue_config)
            needs_config_update = await self.queue_manager.initialize()

            # 2. 统一解析并应用配置模式
            queue_type_setting = self._get_setting('QUEUE_TYPE', _DEFAULT_QUEUE_TYPE)
            await self._resolve_and_apply_config(
                needs_config_update, queue_type_setting
            )

            # 3. 输出初始化摘要
            self._log_open_summary(queue_type_setting)
        except Exception as e:
            self.logger.error(f"Scheduler initialization failed: {e}")
            self.logger.debug("Detailed error:\n%s", traceback.format_exc())
            raise

    def _set_spider_name_on_config(self):
        """将 spider name 写入 settings 供 RedisKeyManager 使用"""
        if self.crawler.spider:
            spider_name = getattr(self.crawler.spider, 'name', None)
            if spider_name and hasattr(self.crawler.settings, 'set'):
                try:
                    self.crawler.settings.set('SPIDER_NAME', spider_name)
                except Exception as e:
                    self.logger.debug("Suppressed exception: %s", e)

    # ============================
    # 配置模式解析（从 open() 中提取，消除 140 行长方法）
    # ============================

    async def _resolve_and_apply_config(
        self, needs_config_update: bool, queue_type_setting: str
    ):
        """
        一次性完成模式检测和配置切换，替代原来分散的多个私有方法。

        逻辑：
        1. 检测是否需要模式切换（Redis ↔ Memory）
        2. 如果需要，切换过滤器 + 去重管道配置
        3. 重新创建过滤器实例
        """
        if not self.queue_manager:
            return

        # 检测过滤器和队列类型是否匹配
        current_filter = self._get_setting('FILTER_CLASS') or ''
        need_switch = self._detect_mode_mismatch(current_filter)

        if not need_switch and not needs_config_update:
            return  # 配置正确，无需切换

        # 执行配置切换
        switched = self._switch_to_correct_mode(current_filter)

        # 重新创建过滤器实例（无论哪种原因触发切换都需要）
        new_filter_class = self._get_setting('FILTER_CLASS', _DEFAULT_FILTER_CLASS)
        filter_cls = load_object(new_filter_class)
        self.dupe_filter = filter_cls.create_instance(self.crawler)

        # 记录切换日志
        if switched:
            self.logger.warning(
                "Redis queue unavailable, fell back to the in-memory queue; dedup switched to "
                f"{new_filter_class} / {self._get_setting('DEFAULT_DEDUP_PIPELINE')}"
            )

    def _detect_mode_mismatch(self, current_filter: str) -> bool:
        """去重组件是否需要随队列切换（兜底纠正）。

        只在配置要求 Redis 队列（``QUEUE_TYPE`` 为 redis / redis_stream / auto）、而 Redis 不可用
        回退为内存队列时需要：Redis 过滤器此时放行全部请求，Redis 去重管道无法工作，改用内存组件。
        其余组合由配置阶段按 ``QUEUE_TYPE`` 推导、显式设置的值保留（例如"内存队列 + Redis 去重"
        用于跨运行去重，见 dedup-queue.md），调度器不再改写（STAB-09）。
        """
        if not self.queue_manager or not self._is_memory_queue():
            return False
        configured = str(self._get_setting('QUEUE_TYPE') or '').lower()
        if configured not in ('redis', 'redis_stream', 'auto'):
            return False
        config = _MODE_CONFIG[QueueType.MEMORY]
        return _component_matches(
            current_filter, config['source_filter_patterns']
        ) or _component_matches(
            self._get_setting('DEFAULT_DEDUP_PIPELINE'), config['source_dedup_pattern']
        )

    def _switch_to_correct_mode(self, current_filter: str) -> bool:
        """
        切换到当前队列类型对应的正确模式。
        返回是否执行了切换。
        """
        if not self.queue_manager:
            return False

        if self._is_redis_queue():
            return self._apply_mode_config(QueueType.REDIS, current_filter)
        elif self._is_memory_queue():
            return self._apply_mode_config(QueueType.MEMORY, current_filter)
        return False

    def _apply_mode_config(self, target_type: QueueType, current_filter: str) -> bool:
        """
        应用指定模式的配置（过滤器 + 去重管道）。

        Returns:
            bool: 是否执行了任何切换
        """
        config = _MODE_CONFIG.get(target_type)
        if not config:
            return False

        switched = False

        # 切换过滤器
        if _component_matches(current_filter, config['source_filter_patterns']):
            self._set_setting('FILTER_CLASS', config['filter_class'])
            switched = True

        # 切换去重管道
        default_dedup = self._get_setting('DEFAULT_DEDUP_PIPELINE') or ''
        if _component_matches(default_dedup, config['source_dedup_pattern']):
            self._set_setting('DEFAULT_DEDUP_PIPELINE', config['dedup_pipeline'])
            self._swap_dedup_in_pipelines(default_dedup, str(config['dedup_pipeline']))
            switched = True

        if switched:
            self.logger.debug("Configuration updated -> %s mode", target_type.name)

        return switched

    def _swap_dedup_in_pipelines(self, old_pipeline: str, new_pipeline: str):
        """在 PIPELINES 列表中替换去重管道"""
        pipelines = self._get_setting('PIPELINES')
        if isinstance(pipelines, list) and old_pipeline in pipelines:
            idx = pipelines.index(old_pipeline)
            pipelines[idx] = new_pipeline
            self._set_setting('PIPELINES', pipelines)
        elif isinstance(pipelines, dict) and old_pipeline in pipelines:
            priority = pipelines.pop(old_pipeline)
            pipelines[new_pipeline] = priority
            self._set_setting('PIPELINES', pipelines)

    def _log_open_summary(self, queue_type_setting: str):
        """输出调度器初始化完成摘要"""
        status = (
            self.queue_manager.get_status()
            if self.queue_manager
            else {'type': 'unknown', 'health': 'unknown'}
        )
        updated_filter = self._get_setting('FILTER_CLASS', _DEFAULT_FILTER_CLASS)
        self.logger.info(f"enabled filters: {updated_filter}")
        self.logger.debug(
            "Scheduler initialized [Queue type: %s, Status: %s]",
            status['type'],
            status['health'],
        )

    # ---- 向后兼容别名（废弃，内部使用） ----
    def _check_filter_config(self):
        """[deprecated] kept for backward compatibility only"""
        return (
            self._detect_mode_mismatch((self._get_setting('FILTER_CLASS') or ''))
            if self.queue_manager
            else False
        )

    async def _process_filter_updates(self, needs_config_update, updated_configs):
        """[deprecated] no-op, logic merged into _resolve_and_apply_config"""

    def _is_filter_matching_queue_type(self, current_filter_class):
        """[deprecated] use _detect_mode_mismatch instead"""
        return not self._detect_mode_mismatch(current_filter_class)

    def _switch_to_redis_config(self):
        """[deprecated] use _apply_mode_config(QueueType.REDIS) instead"""
        self._apply_mode_config(
            QueueType.REDIS, (self._get_setting('FILTER_CLASS') or '')
        )

    def _switch_to_memory_config(self):
        """[deprecated] use _apply_mode_config(QueueType.MEMORY) instead"""
        self._apply_mode_config(
            QueueType.MEMORY, (self._get_setting('FILTER_CLASS') or '')
        )

    def _switch_config(self, target_type: str):
        """[deprecated] use _apply_mode_config instead"""
        type_map = {'redis': QueueType.REDIS, 'memory': QueueType.MEMORY}
        if target_type in type_map:
            self._apply_mode_config(
                type_map[target_type], (self._get_setting('FILTER_CLASS') or '')
            )

    # ============================
    # 队列操作
    # ============================

    async def next_request(self, *, saturated=None):
        """Get next request from queue

        ``saturated``：跳过这些域名的请求（新运行时传入，QUE-16 / CORE-11；后端不支持时忽略）
        """
        if not self.queue_manager:
            return None
        try:
            if self.nonblocking_get:
                request = await self.queue_manager.try_get(saturated=saturated)
            else:
                request = await (
                    self.queue_manager.get(saturated=saturated)
                    if saturated
                    else self.queue_manager.get()
                )
            # notify 逻辑已下沉到 QueueManager.get（_notify_space_available）
            return self._restore_request(request)
        except Exception as e:
            self.error_handler.handle_error(
                e,
                context=ErrorContext(context="Failed to get next request"),
                raise_error=False,
            )
            return None

    def _restore_request(self, request):
        """反序列化后的请求恢复回调等运行时信息；失败时丢弃该请求并记录日志"""
        if not request:
            return request
        try:
            spider = getattr(self.crawler, 'spider', None)
            return self.request_serializer.restore_after_deserialization(
                request, spider
            )
        except Exception as deser_error:
            self.logger.error(
                f"[队列] 请求反序列化失败: {deser_error} | 请求数据: {repr(request)}"
            )
            return None

    async def next_request_blocking(self, timeout: float = 30.0):
        """阻塞式获取下一个请求（分布式模式专用）"""
        if not self.queue_manager:
            return None
        try:
            # notify 逻辑已下沉到 QueueManager.get_blocking
            request = await self.queue_manager.get_blocking(timeout=timeout)
            # 与 next_request 一致地恢复回调：此前阻塞路径（分布式队列接近空时）跳过这一步，
            # 取到的请求 callback=None，被 spider.parse 处理
            return self._restore_request(request)
        except QueueBackendUnavailable:
            # 队列后端故障（UTILA-B19）：上抛给 ClusterNode 重试退避，不能当作"队列空"
            raise
        except Exception as e:
            self.error_handler.handle_error(
                e, context=ErrorContext(context="阻塞获取请求失败"), raise_error=False
            )
            return None

    async def enqueue_request(self, request, *, block: bool = True):
        """Add request to queue with dedup check.

        ``block=False``（新运行时的子请求，CORE-05）：不受队列上限阻塞、不经满时策略，直接入队。

        准入策略在这里（QUE-04：容量判断从 ``QueueManager.put`` 移到 Scheduler）：
        去重 → 按 ``ENQUEUE_FULL_POLICY`` 等待队列低于上限（``QueueManager.wait_for_capacity``）
        → ``put(..., wait=False)`` 入队；等待超时按策略处理 ``QueueFullTimeout``。
        ``LEGACY_QUEUE_BACKPRESSURE=True`` 时仍由 ``put`` 做等待与背压延迟（旧路径）。

        策略说明（见 ``default_settings.py``）：
            - ``block``            : 无限等待（受 ``ENQUEUE_BLOCK_TIMEOUT`` 上限约束），超时按 drop 处理
            - ``drop_with_counter``: 超时丢弃并递增 ``scheduler/enqueue_dropped_count``（默认）
            - ``raise``            : 超时抛 ``QueueFullTimeout`` 给上层

        启用检查点时入队对取消屏蔽（SCN-B-06）：关闭信号取消种子生成 / 在途任务时，取消可能落在
        去重之后、入队完成之前（Redis 去重的 SADD 已执行），请求的指纹已登记却不在队列中，续爬时
        被去重过滤而漏抓。此时等本次入队完成（去重与入队各是一次有界的往返）再继续上抛取消；
        正在等队列容量（可能长时间阻塞）时不再等待，改为不阻塞入队（队列允许暂时超限）。

        Redis 去重（``AioRedisFilter``）先占位（worker 间互斥、带租期）、入队成功后再登记指纹（STAB-16）：
        进程在入队前被杀（kill -9，屏蔽取消也无能为力）时不会留下"已登记却不在队列中"的指纹，占位到期后
        重放的同一请求照常入队；入队与登记之间被杀只会多一条重复请求（至少一次）。
        """
        if not self._complete_enqueue:
            return await self._enqueue_request(request, block)
        progress = _EnqueueProgress()
        task = asyncio.ensure_future(self._enqueue_request(request, block, progress))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if progress.waiting_capacity:
                task.cancel()  # 只会落在等容量的 await 上，由 _enqueue_request 改为不阻塞入队
            elif progress.waiting_backend:
                task.cancel()  # 等 Redis 恢复可能无限期：放弃入队并撤销指纹（STAB-01）
            await asyncio.wait((task,))
            raise

    async def _enqueue_request(
        self, request, block: bool, progress: Optional['_EnqueueProgress'] = None
    ):
        # 去重检查
        dupe_filter = self.dupe_filter
        claim = None
        # 已登记指纹（"判重即登记"）：入队失败时需要撤销（STAB-01）
        registered = False
        if not request.dont_filter:
            if _register_after_enqueue(dupe_filter):
                # STAB-16：只占位，入队成功后再登记（进程在入队前被杀不会留下孤儿指纹）
                claim = await dupe_filter._reserve_fingerprint(request)
                is_duplicate = claim is None
            elif hasattr(dupe_filter, 'requested_async'):
                is_duplicate = await dupe_filter.requested_async(request)
                registered = True
            else:
                is_duplicate = await common_call(dupe_filter.requested, request)
                registered = True
            if is_duplicate:
                dupe_filter.log_stats(request)
                self._duplicate_filtered_count += 1
                self.logger.debug("Filtered duplicate request: %s", request.url)
                return False

        if claim is None:
            return await self._put_request(request, block, progress, registered)
        enqueued = False
        try:
            enqueued = await self._put_request(request, block, progress, False)
        finally:
            if enqueued or (progress is not None and progress.put_on_cancel):
                await dupe_filter._commit_fingerprint(claim)
            else:
                await dupe_filter._release_fingerprint(claim)
        return enqueued

    # ============================
    # 种子按批入队（PERF-02，框架内部，供新运行时的 SeedFeeder 使用）
    # ============================

    def _supports_seed_batch(self) -> bool:
        """能否按批入队种子：Redis 去重（先占位、入队后登记）+ 支持 pipeline 入队的 Redis 队列。

        启用检查点（``_complete_enqueue``）时不按批：入队对取消屏蔽、``seeds_pending`` 按单个种子
        判定（SCN-B-06），保持逐个入队。其余情况（内存队列、自定义过滤器等）同样逐个入队。
        """
        queue_manager = self.queue_manager
        if self._complete_enqueue or queue_manager is None:
            return False
        supports = getattr(queue_manager, '_supports_put_many', None)
        return (
            callable(supports)
            and supports() is True
            and _register_after_enqueue(self.dupe_filter)
        )

    async def _enqueue_seed_batch(self, requests) -> list:
        """一批种子入队（等价于逐个 ``enqueue_request(request, block=True)``），返回逐个是否入队。

        Redis 往返按批合并（STAB-16 的顺序不变）：一次 pipeline 占位 → 按 ``ENQUEUE_FULL_POLICY``
        等待容量一次 → 一次 pipeline 写入 → 一次 pipeline 登记成功者的指纹、释放失败者的占位。
        写入失败的请求逐个走单个入队的失败处理（STAB-01：后端不可达时等待恢复后重试，否则计
        ``queue/put_failed``）。容量按批判断：调用方（SeedFeeder）按水位余量限制批大小。
        不支持按批时逐个入队。
        """
        requests = list(requests)
        if not requests:
            return []
        queue_manager = self.queue_manager
        if queue_manager is None or not self._supports_seed_batch():
            return [await self.enqueue_request(r, block=True) for r in requests]

        dupe_filter = self.dupe_filter
        results = [False] * len(requests)
        # 去重：一次 pipeline 占位（dont_filter 的请求不去重）
        check = [i for i, r in enumerate(requests) if not r.dont_filter]
        claims: dict = {}
        if check:
            reserved = await dupe_filter._reserve_fingerprints(
                [requests[i] for i in check]
            )
            for i, claim in zip(check, reserved):
                if claim is None:
                    # 统计已在 _reserve_fingerprints 中计入（不再调用 log_stats，避免双计数）
                    self._duplicate_filtered_count += 1
                    self.logger.debug("Filtered duplicate request: %s", requests[i].url)
                else:
                    claims[i] = claim
        pending = [
            i for i in range(len(requests)) if i in claims or requests[i].dont_filter
        ]
        if not pending:
            return results

        succeeded: set = set()
        try:
            for i in pending:
                set_request(requests[i], self.priority)
            policy = self._get_enqueue_full_policy()
            put_timeout = self._resolve_put_timeout(policy)
            try:
                await self._wait_for_capacity(
                    queue_manager, requests[pending[0]], put_timeout, None
                )
            except QueueFullTimeout as e:
                for i in pending:
                    # drop 策略逐个计数并返回 False；raise 策略在 finally 释放全部占位后上抛
                    await self._handle_queue_full_timeout(e, requests[i], policy)
                return results
            written = await queue_manager._put_many(
                [(requests[i], getattr(requests[i], 'priority', 0)) for i in pending]
            )
            failed = []
            for i, ok in zip(pending, written):
                if ok:
                    self._seed_enqueued(requests[i], queue_manager)
                    succeeded.add(i)
                    results[i] = True
                else:
                    failed.append(i)
            # 先登记写入成功的（不等失败者重试：重试可能长时间等待 Redis 恢复，占位会过期）
            await self._settle_claims(claims, succeeded)
            for i in failed:
                request = requests[i]
                if await self._retry_put_until_backend_back(request, False, None):
                    self._seed_enqueued(request, queue_manager)
                    succeeded.add(i)
                    results[i] = True
                elif self.stats is not None:
                    self.stats.inc_value('queue/put_failed')
                await self._settle_claims(claims, succeeded, (i,))
            return results
        finally:
            # 其余（容量超时、被取消、出错）：写入成功的登记，其余释放占位
            await self._settle_claims(claims, succeeded, tuple(claims))

    async def _settle_claims(self, claims: dict, succeeded: set, only=None) -> None:
        """登记已入队请求的指纹、释放未入队请求的占位，并从 ``claims`` 中移除。

        ``only=None`` 时只处理已入队的；否则处理 ``only`` 中的位置（已入队的登记，其余释放）。
        """
        indexes = [i for i in claims if i in succeeded] if only is None else only
        commit: list = []
        release: list = []
        for i in indexes:
            claim = claims.pop(i, None)
            if claim is not None:
                (commit if i in succeeded else release).append(claim)
        if commit:
            await self.dupe_filter._commit_fingerprints(commit)
        if release:
            await self.dupe_filter._release_fingerprints(release)

    def _seed_enqueued(self, request, queue_manager) -> None:
        """一个种子已入队：与 ``_put_request`` 成功分支相同的统计"""
        if getattr(queue_manager, 'use_priority_calculator', False):
            queue_manager._priority_calculator.update_crawl_frequency(request)
        if (
            self.stats is not None
            and not request.meta.get('is_retry', False)
            and not self._get_setting('LEGACY_EVENT_COUNTERS', False)
        ):
            self.stats.inc_value('request_scheduler_count')

    async def _put_request(
        self,
        request,
        block: bool,
        progress: Optional['_EnqueueProgress'],
        registered: bool,
    ) -> bool:
        """入队（去重之后）。``registered``：指纹已登记，入队失败时撤销（STAB-01）"""
        if not self.queue_manager:
            self.logger.error("Queue manager not initialized")
            return False

        set_request(request, self.priority)

        # 根据 ENQUEUE_FULL_POLICY 决定 put 的 timeout
        policy = self._get_enqueue_full_policy()
        put_timeout = self._resolve_put_timeout(policy)

        try:
            legacy_put = getattr(
                self.queue_manager, 'legacy_backpressure', False
            ) or not hasattr(self.queue_manager, 'wait_for_capacity')
            if block and legacy_put:
                success = await self.queue_manager.put(
                    request,
                    priority=getattr(request, 'priority', 0),
                    timeout=put_timeout,
                )
            elif block:
                await self._wait_for_capacity(
                    self.queue_manager, request, put_timeout, progress
                )
                success = await self.queue_manager.put(
                    request, priority=getattr(request, 'priority', 0), wait=False
                )
            else:
                success = await self.queue_manager.put(
                    request, priority=getattr(request, 'priority', 0), block=False
                )
            if not success:
                success = await self._retry_put_until_backend_back(
                    request, registered, progress
                )
            if success and getattr(
                self.queue_manager, 'use_priority_calculator', False
            ):
                self.queue_manager._priority_calculator.update_crawl_frequency(request)
            if (
                success
                and self.stats is not None
                and not request.meta.get('is_retry', False)
                and not self._get_setting('LEGACY_EVENT_COUNTERS', False)
            ):
                # 调度计数在这里直接累加，不再经 REQUEST_SCHEDULED 事件（EXT-04）
                self.stats.inc_value('request_scheduler_count')
            if not success:
                if self.stats is not None:
                    # 已通过去重却没有入队：计数，不再无痕丢失（SCN-C-07）
                    self.stats.inc_value('queue/put_failed')
                if registered:
                    # 撤销指纹，使之后再产出的同一请求还能入队（STAB-01）
                    await self._discard_fingerprint(request)
            return success
        except QueueFullTimeout as e:
            return await self._handle_queue_full_timeout(e, request, policy)

    async def _retry_put_until_backend_back(
        self, request, registered: bool, progress: Optional['_EnqueueProgress']
    ) -> bool:
        """入队失败后：Redis 队列后端不可达时退避等待、恢复后重试，直到入队成功（STAB-01）。

        此前写入重试（约 0.6 秒）仍失败即丢弃请求，而它已通过去重（指纹已登记），本次运行
        不会再入队；回调产出的子请求丢失、父请求照常 ACK。现在等待期间父请求的处理不结束
        （不 ACK、不计空闲），Redis 恢复后子请求入队。后端可达（失败另有原因）时不重试，
        返回 False，由调用方计数并撤销指纹；等待中引擎开始关闭时同样放弃。等待中被取消时
        撤销指纹后继续上抛。
        """
        queue_manager = self.queue_manager
        probe = getattr(queue_manager, '_backend_unreachable', None)
        if queue_manager is None or probe is None or not await probe():
            return False
        priority = getattr(request, 'priority', 0)
        delay = _PUT_RETRY_INITIAL_DELAY
        self._count_backend_unavailable()
        self._put_retrying += 1
        if self._put_retrying == 1:
            self.logger.warning(
                "Queue backend unavailable, holding requests and retrying enqueue "
                "until it recovers: %s",
                request.url,
            )
        if progress is not None:
            progress.waiting_backend = True
        try:
            while True:
                if not await self._sleep_unless_stopping(delay):
                    # 引擎在关闭（关闭会等在途任务结束）：放弃入队，由调用方计数并撤销指纹
                    return False
                delay = min(delay * 2, _PUT_RETRY_MAX_DELAY)
                if await queue_manager.put(request, priority=priority, block=False):
                    return True
                if await probe():
                    self._count_backend_unavailable()
                else:
                    # 后端已恢复仍失败：再试一次后放弃
                    return bool(
                        await queue_manager.put(request, priority=priority, block=False)
                    )
        except asyncio.CancelledError:
            if registered:
                await self._discard_fingerprint(request)
            raise
        finally:
            if progress is not None:
                progress.waiting_backend = False
            self._put_retrying -= 1
            if self._put_retrying == 0:
                self.logger.info("Stopped holding requests for the queue backend")

    def _stopping(self) -> bool:
        engine = getattr(self.crawler, 'engine', None)
        return engine is not None and getattr(engine, 'running', None) is False

    async def _sleep_unless_stopping(self, delay: float) -> bool:
        """等待 ``delay`` 秒；期间引擎停止（关闭信号 / 关键错误）时提前返回 False"""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + delay
        while True:
            if self._stopping():
                return False
            remaining = deadline - loop.time()
            if remaining <= 0:
                return True
            await asyncio.sleep(min(remaining, _PUT_RETRY_STOP_CHECK_INTERVAL))

    def _count_backend_unavailable(self) -> None:
        """与出队侧共用 ``queue/backend_unavailable`` 计数（入队侧每次等待 Redis 恢复计一次）"""
        if self.stats is not None:
            try:
                self.stats.inc_value('queue/backend_unavailable')
            except Exception as e:
                self.logger.debug("Suppressed exception: %s", e)

    async def _discard_fingerprint(self, request) -> None:
        """撤销请求的去重指纹（STAB-01）；失败记 ERROR 并计数 ``queue/dedup_discard_failed``"""
        dupe_filter = self.dupe_filter
        discard = getattr(dupe_filter, '_discard_fingerprint', None)
        get_fp = getattr(dupe_filter, '_get_fingerprint', None)
        if discard is None or get_fp is None:
            return
        try:
            await asyncio.wait_for(
                discard(get_fp(request)), timeout=_DISCARD_FINGERPRINT_TIMEOUT
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self.logger.error(
                f"Failed to discard dedup fingerprint of a request that was not enqueued; "
                f"it will be filtered as duplicate for the rest of this run: "
                f"{request.url} ({type(e).__name__}: {e})"
            )
            if self.stats is not None:
                try:
                    self.stats.inc_value('queue/dedup_discard_failed')
                except Exception as stat_err:
                    self.logger.debug("Suppressed exception: %s", stat_err)

    @staticmethod
    async def _wait_for_capacity(
        queue_manager: QueueManager,
        request,
        timeout,
        progress: Optional['_EnqueueProgress'],
    ) -> None:
        if progress is None:
            await queue_manager.wait_for_capacity(timeout)
            return
        progress.waiting_capacity = True
        try:
            await queue_manager.wait_for_capacity(timeout)
        except asyncio.CancelledError:
            # SCN-B-06：关闭时被取消（见 enqueue_request）：请求已通过去重，不阻塞入队后继续上抛
            progress.waiting_capacity = False
            progress.put_on_cancel = bool(
                await queue_manager.put(
                    request, priority=getattr(request, 'priority', 0), block=False
                )
            )
            raise
        finally:
            progress.waiting_capacity = False

    def _get_enqueue_full_policy(self) -> str:
        """读取入队满策略配置"""
        # 优先从 QueueConfig 读取（已注入），回退到 settings
        if self.queue_manager and hasattr(self.queue_manager, 'config'):
            cfg = self.queue_manager.config
            if hasattr(cfg, 'enqueue_full_policy'):
                return cfg.enqueue_full_policy
        return self._get_setting('ENQUEUE_FULL_POLICY', 'drop_with_counter')

    def _resolve_put_timeout(self, policy: str):
        """根据策略解析 put 的 timeout 参数。

        - ``block``            : ENQUEUE_BLOCK_TIMEOUT（默认 None=无限）
        - ``drop_with_counter``: ENQUEUE_DROP_TIMEOUT（默认 50.0s，匹配旧行为 100×0.5s）
        - ``raise``            : ENQUEUE_DROP_TIMEOUT（同上，需有限超时才有意义）
        """
        if self.queue_manager and hasattr(self.queue_manager, 'config'):
            cfg = self.queue_manager.config
            if policy == 'block':
                return getattr(cfg, 'enqueue_block_timeout', None)
            else:
                # drop_with_counter / raise
                return getattr(cfg, 'enqueue_drop_timeout', 50.0)
        # settings 回退
        if policy == 'block':
            return self._get_setting('ENQUEUE_BLOCK_TIMEOUT', None)
        return self._get_setting('ENQUEUE_DROP_TIMEOUT', 50.0)

    async def _handle_queue_full_timeout(
        self, error: QueueFullTimeout, request, policy: str
    ) -> bool:
        """按 ENQUEUE_FULL_POLICY 处理队列满超时。

        - ``block``            : 理论上不应超时（除非 ENQUEUE_BLOCK_TIMEOUT 非 None），按 drop 兜底
        - ``drop_with_counter``: 记日志 + 递增统计 + return False
        - ``raise``            : 向上抛出
        """
        if policy == 'raise':
            # 不吞错，交给上层决策（显式抛出 error：本函数不在 except 块内，
            # 裸 raise 依赖调用方的异常上下文，脱离后会变成 RuntimeError）
            raise error

        # block / drop_with_counter：记录并丢弃
        self.logger.error(
            f"Queue full timeout (waited {error.waited_seconds:.1f}s, "
            f"size={error.queue_size}/{error.max_size}), dropping request: {request.url}"
        )
        if self.stats is not None:
            try:
                self.stats.inc_value('scheduler/enqueue_dropped_count')
            except Exception as e:
                self.logger.debug("Suppressed exception: %s", e)
        return False

    # ============================
    # 空闲检查
    # ============================

    async def async_idle(self) -> bool:
        """异步精确 idle 检查"""
        if not self.queue_manager:
            return True
        return await self.queue_manager.async_empty()

    # ============================
    # 大小获取
    # ============================

    async def async_size(self):
        """异步获取队列实际大小（推荐用于背压等精确场景）"""
        if not self.queue_manager:
            return 0
        return await self.queue_manager.size()

    def __bool__(self) -> bool:
        """Scheduler 实例永远为真。"""
        return True

    # ============================
    # 生命周期
    # ============================

    async def close(self):
        """Close scheduler"""
        try:
            if self._duplicate_filtered_count > 0:
                self.logger.info(
                    f"Filtered {self._duplicate_filtered_count} duplicate request(s) in total"
                )
            if isinstance(
                closed := getattr(self.dupe_filter, 'closed', None), Callable
            ):
                await closed()
            if self.queue_manager:
                await self.queue_manager.close()
        except Exception as e:
            self.error_handler.handle_error(
                e,
                context=ErrorContext(context="Failed to close scheduler"),
                raise_error=False,
            )

    async def next_request_with_ack(self):
        """
        带 ACK 语义的出队（REDIS_STREAM 模式专用）。

        Returns:
            (request, receipt) 或 (None, None)
            receipt 用于后续 ack_request / nack_request 调用
        """
        if not self.queue_manager:
            return (None, None)

        # Stream 队列：使用带 receipt 的出队（QUE-02：经 QueueManager 公开方法，不再访问 _queue）
        if self._is_stream_queue():
            result = await self.queue_manager.get_with_receipt(timeout=30.0)
            if result:
                request, message_id = result
                if request:
                    try:
                        spider = getattr(self.crawler, 'spider', None)
                        request = self.request_serializer.restore_after_deserialization(
                            request, spider
                        )
                    except Exception as deser_error:
                        self.logger.error(f"[队列] 请求反序列化失败: {deser_error}")
                        return (None, None)
                    return (request, message_id)
            return (None, None)

        # 非 Stream 队列：退化为普通出队，receipt = None
        request = await self.next_request()
        return (request, None)

    async def ack_request(self, request_or_receipt):
        """
        确认请求处理完成。

        REDIS_STREAM 模式：XACK 确认消息
        REDIS ZSET 模式：空操作（任务出队时即认为完成）
        Memory 模式：空操作
        """
        # Stream 队列：XACK
        if self._is_stream_queue():
            if isinstance(request_or_receipt, str) and request_or_receipt:
                # receipt = message_id
                await self.queue_manager.ack(request_or_receipt)
            elif hasattr(request_or_receipt, 'url'):
                # 老式 Request 对象，尝试从 meta 获取 message_id
                message_id = getattr(request_or_receipt, 'meta', {}).get(
                    '__stream_message_id'
                )
                if message_id:
                    await self.queue_manager.ack(message_id)

    async def nack_request(
        self, receipt, reason: str = 'failed', result: TaskResult = TaskResult.RETRY
    ):
        """
        确认请求处理失败。

        REDIS_STREAM 模式：根据 result 决定重试/死信/XACK
        其他模式：空操作
        """
        if not self._is_stream_queue():
            return

        if not receipt:
            return

        if not self.queue_manager:
            return

        await self.queue_manager.nack(receipt, error=reason, result=result)
        """确认请求处理完成（当前为空操作，任务出队时即认为完成）"""
