#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
按 ``LEGACY_ENGINE`` 构造引擎（CORE-13）
======================================
Engine 只在这里构造：``Crawler`` 与（已弃用的）``crawlo.core.factories`` 都调用 :func:`build_engine`。
"""


def use_legacy_engine(settings) -> bool:
    """``LEGACY_ENGINE`` 的取值（缺省 True：a2 期间默认运行现有引擎）"""
    if settings is None:
        return True
    getter = getattr(settings, "get_bool", None)
    if getter is not None:
        return bool(getter("LEGACY_ENGINE", True))
    from crawlo.utils.coerce import parse_bool

    value = settings.get("LEGACY_ENGINE", True) if hasattr(settings, "get") else True
    parsed = parse_bool(value)
    return True if parsed is None else parsed


def build_engine(crawler):
    """按 ``crawler.settings`` 的 ``LEGACY_ENGINE`` 构造现有引擎或新运行时"""
    if use_legacy_engine(getattr(crawler, "settings", None)):
        from crawlo.core.engine import Engine

        return Engine(crawler)
    from crawlo.core.runtime.engine import RuntimeEngine

    return RuntimeEngine(crawler)


class RuntimeBuilder:
    """新运行时的单一组合根（BOOT-13，方案 3.14.3）

    按依赖顺序构造并打开组件，同时把关闭函数登记到 :class:`LifecycleStack`：

    1. Scheduler（队列 + 去重）
    2. 下载器（注入唯一的 MiddlewareManager；下载器不再自建）
    3. 管道（PipelineManager + 各管道 ``open_spider``）
    4. MiddlewareManager（中间件 ``open`` 钩子；赋值 ``crawler.middleware_manager``）

    关闭为后进先出：中间件 → 管道 → 下载器 → （集群）→ 调度器。
    除此之外的位置不再构造这些组件（现有引擎的构造路径保持不变）。
    """

    def __init__(self, engine):
        self.engine = engine

    async def open_components(self, stack) -> None:
        from crawlo.core.processor import Processor
        from crawlo.core.scheduling.task_scheduler import Scheduler
        from crawlo.middleware.middleware_manager import MiddlewareManager
        from crawlo.pipelines.manager import PipelineManager

        engine = self.engine
        crawler = engine.crawler
        settings = engine.settings

        # 1. 调度器
        scheduler = Scheduler.create_instance(crawler)
        # 出队不等待：派发循环在队列为空时等待唤醒事件（QUE-10）
        scheduler.nonblocking_get = True
        engine.scheduler = scheduler
        await stack.enter(
            "scheduler", getattr(scheduler, "open", None), scheduler.close, timeout=5.0
        )

        # 2. 唯一的中间件管理器 + 下载器（注入后再 open，下载器不再自建管理器）
        middleware = MiddlewareManager.create_instance(crawler)
        crawler.middleware_manager = middleware
        engine.middleware_manager = middleware
        # 重试退避先释放并发槽；同时表示支持 RETRY_QUEUE_MODE='requeue'（MW-04）
        middleware.backoff_hook = engine.retry_backoff
        downloader_cls = engine._get_downloader_cls()
        downloader = downloader_cls(crawler)
        downloader.middleware = middleware
        # 并发由 Limiter 统一控制：协议下载器不再创建自己的信号量（DL-03）
        downloader.concurrency_managed = True
        engine.downloader = downloader
        await stack.enter(
            f"downloader.{downloader_cls.__name__}",
            getattr(downloader, "aopen", None) or downloader.open,
            downloader.close,
            timeout=settings.get_float("DOWNLOADER_CLOSE_TIMEOUT", 30.0),
        )

        # 3. 管道（Processor 只作为 pipelines 的持有者保留，公开方法不变；输出不经其队列）
        processor = Processor(crawler)
        engine.processor = processor
        pipelines = await PipelineManager.from_crawler(crawler)
        processor.pipelines = pipelines

        async def open_pipelines():
            if crawler.spider and hasattr(pipelines, "pipelines"):
                for pipeline in pipelines.pipelines:
                    if hasattr(pipeline, "open_spider"):
                        await pipeline.open_spider(crawler.spider)

        await stack.enter("pipelines", open_pipelines, pipelines.close)

        # 4. 中间件 open 钩子（最后打开、最先关闭：关闭时下载与管道都已停止使用中间件）
        await stack.enter("middleware_manager", middleware.open, middleware.close)

        if not getattr(crawler, "extension", None):
            crawler.extension = crawler._create_extension()


__all__ = ["RuntimeBuilder", "build_engine", "use_legacy_engine"]
