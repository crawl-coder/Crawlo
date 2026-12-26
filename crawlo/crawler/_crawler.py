#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
Crawler 单爬虫控制器子模块。

包含：
- CrawlerState (Enum)：状态枚举
- CrawlerMetrics (dataclass)：性能指标容器
- Crawler：单爬虫控制器（组件初始化 / 生命周期 / 清理）
"""

from __future__ import annotations

import asyncio
import inspect
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any, Dict, Optional, Type

from crawlo.errors import NotConfigured
from crawlo.event import CrawlerEvent
from crawlo.http.response_adaptive import ResponseAdaptiveMixin
from crawlo.core.application import initialize_framework, is_framework_ready
from crawlo.settings.setting_manager import SettingManager
from crawlo.utils.resource_manager import ResourceManager, ResourceType
from crawlo.logging import get_logger
from crawlo.spider import get_global_spider_registry  # noqa: F401 (re-used by callers)

if TYPE_CHECKING:
    from crawlo.spider import Spider


class CrawlerState(Enum):
    """Crawler state enumeration"""

    CREATED = "created"
    INITIALIZING = "initializing"
    READY = "ready"
    RUNNING = "running"
    CLOSING = "closing"
    CLOSED = "closed"
    ERROR = "error"


@dataclass
class CrawlerMetrics:
    """Crawler performance metrics"""

    start_time: Optional[float] = None
    end_time: Optional[float] = None
    initialization_duration: float = 0.0
    crawl_duration: float = 0.0
    request_count: int = 0
    success_count: int = 0
    error_count: int = 0

    def get_total_duration(self) -> float:
        if self.start_time and self.end_time:
            return self.end_time - self.start_time
        return 0.0

    def get_success_rate(self) -> float:
        total = self.success_count + self.error_count
        return (self.success_count / total * 100) if total > 0 else 0.0


class Crawler:
    """Core spider controller

    Features:
    1. Clear state management
    2. Dependency injection
    3. Component-based architecture
    4. Comprehensive error handling
    5. Unified resource management
    """

    def __init__(
        self, spider_cls: Type['Spider'], settings: Optional['SettingManager'] = None
    ) -> None:
        self._spider_cls: Type['Spider'] = spider_cls
        self._settings: Optional['SettingManager'] = settings
        self._state: CrawlerState = CrawlerState.CREATED
        self._state_lock: asyncio.Lock = asyncio.Lock()

        # Components
        self._spider: Optional['Spider'] = None
        self._engine: Any = None
        self._stats: Any = None
        self._subscriber: Any = None
        self._extension: Any = None

        # 运行结束后保留的结果（cleanup 会断开 _stats 等引用，这两项供 `crawlo run` 判定退出码与 --json 输出）
        self.close_reason: Optional[str] = None
        self.final_stats: Optional[Dict[str, Any]] = None
        # 关闭时检查点是否保存成功（STAB-05）：None 表示本次未尝试保存（未启用检查点、
        # 未开启 CHECKPOINT_SAVE_ON_SIGNAL 或不是 shutdown 关闭）；False 时 `crawlo run` 以 1 退出
        self.checkpoint_saved: Optional[bool] = None

        # Metrics
        self._metrics: CrawlerMetrics = CrawlerMetrics()

        # Resource manager
        self._resource_manager: ResourceManager = ResourceManager(
            name=f"crawler.{spider_cls.__name__ if spider_cls else 'unknown'}"
        )

        # Ensure framework is initialized
        self._ensure_framework_ready()

        # 配置校验：类型 / 疑似拼写错误 / 无效配置项（SETTINGS_VALIDATION 控制）
        self._validate_settings()

        self._logger = get_logger(
            f'crawler.{spider_cls.__name__ if spider_cls else "unknown"}'
        )

    def _validate_settings(self) -> None:
        from crawlo.settings.validation import (
            format_issues,
            settings_validation_mode,
            validate_settings,
        )

        issues = validate_settings(self._settings)
        if issues and settings_validation_mode(self._settings) == 'strict':
            from crawlo.errors import ConfigValidationError

            raise ConfigValidationError(format_issues(issues), errors=issues)

    def _ensure_framework_ready(self) -> None:
        """Ensure framework is ready"""
        if not is_framework_ready():
            try:
                # crawl(settings=...) 传入的键必须以"运行时自定义配置"身份
                # （最高优先级）参与框架级初始化：QUEUE_TYPE / RUN_MODE 等
                # 框架启动键在 SettingsInitializer 阶段读取，若只传 settings
                # 对象，会被 project 默认配置整体覆盖回默认值（例如
                # QUEUE_TYPE='auto'），导致用户显式指定失效。
                custom: Optional[dict] = None
                if isinstance(self._settings, SettingManager):
                    custom = dict(self._settings.attributes)
                elif isinstance(self._settings, dict):
                    custom = self._settings
                self._settings = initialize_framework(self._settings, **(custom or {}))
            except Exception:
                if not self._settings:
                    self._settings = SettingManager()

        if isinstance(self._settings, dict):
            settings_manager = SettingManager()
            settings_manager.update_attributes(self._settings)
            self._settings = settings_manager

    @property
    def state(self) -> CrawlerState:
        return self._state

    @property
    def spider(self) -> Optional['Spider']:
        return self._spider

    @property
    def stats(self) -> Any:
        return self._stats

    @property
    def metrics(self) -> CrawlerMetrics:
        # 兼容：在 close() 末尾的破环阶段 _metrics 会被置 None，这时仍
        # 需要对外（CrawlerProcess.get_metrics / 监控等）返回一个空 metrics
        # 对象，避免 AttributeError: 'NoneType' has no attribute 'error_count'
        return self._metrics or CrawlerMetrics()

    @property
    def settings(self) -> Optional['SettingManager']:
        return self._settings

    @property
    def engine(self) -> Any:
        return self._engine

    @property
    def subscriber(self) -> Any:
        return self._subscriber

    @property
    def extension(self) -> Any:
        return self._extension

    @extension.setter
    def extension(self, value: Any) -> None:
        self._extension = value

    def _create_extension(self) -> Any:
        """Create Extension manager (backward compatibility)"""
        if self._extension is None:
            try:
                from crawlo.extensions import ExtensionManager

                self._extension = ExtensionManager.create_instance(self)
            except Exception as e:
                if isinstance(e, NotConfigured):
                    self._logger.info(f"Extension manager not created (disabled): {e}")
                else:
                    self._logger.warning(f"Failed to create extension manager: {e}")
        return self._extension

    async def close(self) -> None:
        await self._cleanup()

    async def crawl(self) -> None:
        from crawlo.utils.redis.pool import _crawl_finished, _crawl_started

        logger = self._logger
        logger.debug("Starting crawl task")
        _crawl_started()
        try:
            async with self._lifecycle_manager():
                await self._initialize_components()
                await self._run_crawler()
        except asyncio.CancelledError:
            logger.info("Crawl task cancelled (Ctrl+C)")
            raise
        except Exception as e:
            logger.error(f"Crawl task execution failed: {e}")
            raise
        finally:
            # 本循环最后一个爬取结束时释放进程级共享 Redis 连接池（STAB-06）
            try:
                await _crawl_finished()
            except Exception as e:
                logger.debug(f"Release shared Redis pools failed: {e}")
            logger.info("Crawl task completed")

    @asynccontextmanager
    async def _lifecycle_manager(self):
        self._metrics.start_time = time.time()
        cleaned_up = False
        failed = False
        try:
            yield
        except asyncio.CancelledError:
            self._logger.info("Crawler task cancelled, starting resource cleanup...")
            cleaned_up = True
            await self._cleanup(reason='shutdown')
            raise
        except Exception as e:
            failed = True
            await self._handle_error(e)
            raise
        finally:
            # 先在 cleanup 前写 end_time（确保 metrics 此时仍可用；cleanup 内部会幂等
            # 保留已有 end_time，不会覆盖），再 cleanup 破引用环，二次 close 不做事
            if self._metrics is not None:
                self._metrics.end_time = time.time()
            if not cleaned_up:
                # 关闭原因以引擎记录为准（关键错误、种子失败时为 error，CORE-02）
                engine = getattr(self, '_engine', None)
                reason = engine.close_reason if engine is not None else 'finished'
                await self._cleanup(reason='error' if failed else reason)

    async def _initialize_components(self) -> None:
        """Initialize components"""
        async with self._state_lock:
            if self._state != CrawlerState.CREATED:
                raise RuntimeError(f"Cannot initialize from state {self._state}")
            self._state = CrawlerState.INITIALIZING

        init_start = time.time()

        try:
            # 直接构造组件（BOOT-04：不再经组件注册表）
            from crawlo.core.runtime.builder import build_engine
            from crawlo.event import Subscriber
            from crawlo.stats.collector import StatsCollector

            self._subscriber = Subscriber()
            self._spider = self._create_spider()
            # adaptive 选择器读取本 crawler 的 ADAPTIVE_* 设置（MW-B6b）；类级配置只作为
            # 未绑定服务时（crawler 之外构造 Response）的回退
            ResponseAdaptiveMixin._adaptive_settings = self._settings
            # 每个 crawler 一份自适应选择器服务，绑定到本 crawler 的任务树（HTTP-06）
            from crawlo.http.adaptive_service import (
                AdaptiveSelectorService,
                current_adaptive_service,
            )

            self._adaptive_service = AdaptiveSelectorService(self._settings)
            current_adaptive_service.set(self._adaptive_service)
            # 通知系统按本 crawler 的 settings（含 custom_settings）取配置（STAB-10）
            from crawlo.utils import alerting

            alerting._crawler_settings.set(self._settings)
            # 编码检测的 GB18030 安全阀判定（HTTP-02）
            from crawlo.http._encoding import EncodingDetector

            EncodingDetector.legacy_gb18030_valve = bool(
                self._settings.get_bool('LEGACY_ENCODING_GB18030_VALVE', False)
            )

            # 按 LEGACY_ENGINE 选择现有引擎或新运行时（CORE-13）
            self._engine = build_engine(self)
            if self._engine and hasattr(self._engine, 'close'):
                self._resource_manager.register(
                    self._engine,
                    lambda e: e.close() if hasattr(e, 'close') else None,
                    ResourceType.OTHER,
                    name="engine",
                )

            self._stats = StatsCollector(self)
            self._create_extension()

            self._metrics.initialization_duration = time.time() - init_start

            async with self._state_lock:
                self._state = CrawlerState.READY

            self._logger.debug(
                f"Crawler components initialized successfully in {self._metrics.initialization_duration:.2f}s"
            )

        except Exception as e:
            async with self._state_lock:
                self._state = CrawlerState.ERROR
            raise RuntimeError(f"Component initialization failed: {e}")

    def _create_spider(self) -> 'Spider':
        if not self._spider_cls:
            raise ValueError("Spider class not provided")
        if not hasattr(self._spider_cls, 'name'):
            raise ValueError("Spider class must have 'name' attribute")
        spider = self._spider_cls()
        if hasattr(spider, 'crawler'):
            spider.crawler = self  # type: ignore
        return spider

    async def _run_crawler(self) -> None:
        async with self._state_lock:
            if self._state != CrawlerState.READY:
                raise RuntimeError(f"Cannot run from state {self._state}")
            self._state = CrawlerState.RUNNING

        crawl_start = time.time()
        try:
            if self._engine:
                await self._engine.start_spider(self._spider)
            else:
                raise RuntimeError("Engine not initialized")

            self._metrics.crawl_duration = time.time() - crawl_start
            self._logger.debug(
                f"Crawler completed successfully in {self._metrics.crawl_duration:.2f}s"
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._metrics.crawl_duration = time.time() - crawl_start
            raise RuntimeError(f"Crawler execution failed: {e}")

    async def _handle_error(self, error: Exception) -> None:
        async with self._state_lock:
            self._state = CrawlerState.ERROR
        self._metrics.error_count += 1
        self._logger.error(f"Crawler error: {error}", exc_info=True)

    async def _cleanup(self, reason: str = 'finished') -> None:
        async with self._state_lock:
            if self._state == CrawlerState.CLOSED:
                return  # 幂等：避免 CrawlerProcess 兜底清理时二次执行（字段已置None）
            if self._state not in [CrawlerState.CLOSING, CrawlerState.CLOSED]:
                self._state = CrawlerState.CLOSING
        if getattr(self, 'close_reason', None) is None:  # 测试中可能经 __new__ 构造
            self.close_reason = reason

        try:
            self._logger.debug("Starting Crawler resource cleanup...")
            cleanup_result = await self._resource_manager.cleanup_all()
            self._logger.debug(
                f"Resource cleanup completed: {cleanup_result['success']} succeeded, "
                f"{cleanup_result['errors']} failed, duration {cleanup_result['duration']:.2f}s"
            )
            self._record_checkpoint_result()

            await self._cleanup_stats(reason)

            # 自适应选择器：等待后台写入完成并关闭存储（HTTP-06）
            adaptive = getattr(self, '_adaptive_service', None)
            if adaptive is not None:
                self._adaptive_service = None
                try:
                    await asyncio.to_thread(adaptive.close)
                except Exception as e:
                    self._logger.debug(f"Adaptive selector close failed: {e}")

            if self.subscriber:
                await self.subscriber.notify(CrawlerEvent.SPIDER_CLOSED, reason=reason)

            # 扩展在 SPIDER_CLOSED 之后关闭：取消订阅并调用各扩展的 close()（EXT-02）
            extension_close = getattr(self._extension, 'close', None)
            if extension_close is not None:
                try:
                    result = extension_close()
                    if inspect.isawaitable(result):
                        await result
                except Exception as e:
                    self._logger.warning(f"Extension manager close failed: {e}")

            # 解除通知配置绑定（仅当仍是本 crawler 的 settings，STAB-10）
            from crawlo.utils import alerting

            if alerting._crawler_settings.get() is self._settings:
                alerting._crawler_settings.set(None)

            # 先记录 end_time（metrics 仍可用），再进入 CLOSED + 破环
            if self._metrics is not None:
                self._metrics.end_time = self._metrics.end_time or time.time()

            async with self._state_lock:
                self._state = CrawlerState.CLOSED

            self._logger.debug(f"Crawler cleanup completed (reason={reason})")

            self._close_logger_handlers()

            # 破引用环：防止 Crawler↔Engine↔Pipeline↔Spider↔Stats 等环形引用导致
            # CPython 循环垃圾回收无法释放（尤其是协程 frame / cell / closure function
            # 参与构成的环）。先清引擎再清顶层字段。
            try:
                # 注意：此处为异步方法，同步代码无需 await
                self._cleanup_engine_sync(reason)
            except Exception as e:
                get_logger(__name__).debug("Suppressed exception: %s", e)
            self._spider = None
            self._engine = None
            self._stats = None
            self._subscriber = None
            self._extension = None
            # metrics: 保留 end_time 但断开引用
            self._metrics = None
            # ResourceManager 在 cleanup_all 后清空内部表防止 dict 引用链
            rm = getattr(self, '_resource_manager', None)
            if rm is not None and hasattr(rm, 'clear'):
                try:
                    rm.clear()
                except Exception as e:
                    get_logger(__name__).debug("Suppressed exception: %s", e)
            self._resource_manager = None  # type: ignore[assignment]
            if ResponseAdaptiveMixin._adaptive_settings is self._settings:
                ResponseAdaptiveMixin._adaptive_settings = None
            self._settings = None
            # logger 最后再清，确保上面日志都可用
            self._logger = None  # type: ignore[assignment]

        except Exception as e:
            # 破环失败不应阻塞 close 流程
            safe_log = getattr(self, '_logger', None)
            try:
                if safe_log is not None:
                    safe_log.error(f"Cleanup error: {e}")
            except Exception as e:
                get_logger(__name__).debug("Suppressed exception: %s", e)
            try:
                self._close_logger_handlers()
            except Exception as e:
                get_logger(__name__).debug("Suppressed exception: %s", e)
            # 即使异常也尽最大努力破环
            for attr in (
                '_spider',
                '_engine',
                '_stats',
                '_subscriber',
                '_extension',
                '_metrics',
                '_resource_manager',
                '_settings',
                '_logger',
            ):
                try:
                    object.__setattr__(self, attr, None)
                except Exception as e:
                    get_logger(__name__).debug("Suppressed exception: %s", e)

    def _record_checkpoint_result(self) -> None:
        """引擎关闭后取检查点保存结果（引擎引用随后断开，STAB-05）"""
        coordinator = getattr(getattr(self, '_engine', None), '_checkpoint', None)
        saved = getattr(coordinator, 'saved', None)
        if isinstance(saved, bool):
            self.checkpoint_saved = saved

    def _cleanup_engine_sync(self, reason: str) -> None:
        """断开引擎引用（破环专用；引擎由 Engine.crawl 的 finally 关闭）"""
        if not self._engine:
            return
        # 异步 close 无法在同步代码里调用；这里只做引用断开
        self._engine = None

    async def _cleanup_stats(self, reason: str) -> None:
        if not self._stats:
            return
        if hasattr(self._stats, 'close_spider'):
            try:
                self._stats.close_spider(self._spider, reason=reason)
            except Exception as e:
                self._logger.warning(f"Stats close_spider failed: {e}")
        if hasattr(self._stats, 'get_stats'):
            try:
                self.final_stats = dict(self._stats.get_stats())
            except Exception as e:
                self._logger.debug(f"Failed to snapshot final stats: {e}")
        self._record_stats()
        if hasattr(self._stats, 'close'):
            try:
                close_result = self._stats.close()
                if asyncio.iscoroutine(close_result):
                    await close_result
            except Exception as e:
                self._logger.warning(f"Stats cleanup failed: {e}")

    def _record_stats(self) -> None:
        """STATS_RECORD_DIR 已设置时把最终统计写入文件（`crawlo run` 默认写到项目 logs/stats，供 `crawlo stats` 查看）"""
        record_dir = (
            self._settings.get('STATS_RECORD_DIR')
            if self._settings is not None
            else None
        )
        if not record_dir or not hasattr(self._stats, 'get_stats'):
            return
        try:
            from crawlo.stats.collector import write_stats_record

            spider_name = getattr(self._spider, 'name', None) or 'unknown'
            path = write_stats_record(record_dir, spider_name, self._stats.get_stats())
            self._logger.debug(f"Stats saved to {path}")
        except Exception as e:
            self._logger.warning(f"Failed to save stats record: {e}")

    def _close_logger_handlers(self) -> None:
        try:
            if self._logger:
                from crawlo.logging.factory import is_shared_file_handler

                for handler in self._logger.handlers[:]:
                    try:
                        # 共享文件 handler 还被其他 logger 使用，只摘下不关闭（LOG-02）
                        if not is_shared_file_handler(handler):
                            handler.close()
                        self._logger.removeHandler(handler)
                    except Exception as e:
                        get_logger(__name__).debug("Suppressed exception: %s", e)
        except Exception as e:
            get_logger(__name__).debug("Suppressed exception: %s", e)


__all__ = [
    'CrawlerState',
    'CrawlerMetrics',
    'Crawler',
    'initialize_framework',
    'is_framework_ready',
    'get_logger',
]
