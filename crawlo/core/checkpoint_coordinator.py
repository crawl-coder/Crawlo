#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
CheckpointCoordinator — 检查点协调组件

职责：封装 Engine 中检查点恢复/保存/清除三段逻辑，用组合替代 mixin。
Engine 持有 ``self._checkpoint = CheckpointCoordinator(settings, logger)``，
不再直接管理 CheckpointManager 的实例化与编排。

注意：本组件只负责检查点的编排（是否启用、何时保存/清除、恢复到调度器），
底层序列化/存储仍由 ``crawlo.checkpoint.CheckpointManager`` 完成。
"""

import asyncio
from typing import Any, Awaitable, Dict, Optional

from crawlo.checkpoint import CheckpointManager
from crawlo.logging import get_logger
from crawlo.utils.misc import safe_get_config


class CheckpointCoordinator:
    """检查点协调器：封装恢复/保存/清除三段流程。

    从 Engine 抽出，用组合方式注入 Engine，避免 Engine 承担过多职责。

    Args:
        settings: 配置对象
        logger: 可选日志器，未提供时创建独立实例
    """

    def __init__(self, settings: Any, logger: Optional[Any] = None):
        self._settings = settings
        self._logger = logger or get_logger('CheckpointCoordinator')
        # SCN-B-06：已出队、尚未处理完的请求（id -> Request，保持出队顺序）。
        # 关闭时它们可能被取消（在途 / 派发器预取 / 现有引擎整批出队的剩余），
        # 其指纹却已在去重集合中；保存检查点前交回队列，使其进入检查点的待处理请求。
        # 仅在启用检查点时登记，未启用时不产生任何开销。
        self._track_unfinished = bool(
            safe_get_config(settings, 'CHECKPOINT_ENABLED', False, bool)
        )
        self._unfinished: Dict[int, Any] = {}
        # SCN-B-06：start_requests 是否尚未耗尽（关闭时种子生成被取消，余下的种子既不在队列
        # 也不在指纹中）。保存为检查点的 ``seeds_pending``，续爬时恢复后仍执行 start_requests，
        # 已处理 / 已在检查点中的种子由恢复的指纹过滤
        self._seeds_pending = False
        # 关闭时检查点的保存结果（STAB-05）：None 未尝试，True 成功，False 失败；
        # Crawler 在引擎关闭后读取为 ``checkpoint_saved``，`crawlo run` 据此判定退出码
        self.saved: Optional[bool] = None

    # ------------------------------------------------------------------
    # 未完成请求登记（SCN-B-06）
    # ------------------------------------------------------------------

    def request_dequeued(self, request: Any) -> None:
        """引擎从调度器取出请求时调用"""
        if self._track_unfinished and request is not None:
            self._unfinished[id(request)] = request

    async def dequeue(self, fetch: Awaitable[Any]) -> Any:
        """执行一次出队（``fetch``：调度器 ``next_request()`` 协程）并登记取出的请求。

        启用检查点时出队对取消屏蔽：关闭信号取消爬取任务时，取消可能落在出队 await 中途——
        后端已取出请求（Redis ZSET 的出队 Lua 已执行、指纹已在去重集合中），请求却还没交给
        引擎，既不在队列也不在未完成登记里，续爬时被去重过滤而漏抓。此时等出队完成、登记
        取出的请求（保存检查点时由 :meth:`_requeue_unfinished` 交回队列），再继续上抛取消。
        未启用检查点时直接出队，不产生额外开销。
        """
        if not self._track_unfinished:
            return await fetch
        task = asyncio.ensure_future(fetch)
        try:
            request = await asyncio.shield(task)
        except asyncio.CancelledError:
            try:
                # asyncio.wait 被再次取消时不会取消 task；那时改由完成回调登记
                await asyncio.wait((task,))
            except asyncio.CancelledError:
                task.add_done_callback(self._register_dequeued)
                raise
            self._register_dequeued(task)
            raise
        self.request_dequeued(request)
        return request

    def _register_dequeued(self, task: 'asyncio.Future[Any]') -> None:
        if not task.cancelled() and task.exception() is None:
            self.request_dequeued(task.result())

    def request_finished(self, request: Any) -> None:
        """请求处理结束（成功或已走失败处理 / errback）时调用；被取消的请求不调用"""
        if self._unfinished:
            self._unfinished.pop(id(request), None)

    def track_seeds(self, source: Any, is_async: bool) -> Any:
        """包装 start_requests 的迭代源，以便得知种子是否已全部产出（未启用检查点时原样返回）"""
        if not self._track_unfinished or source is None:
            return source
        self._seeds_pending = True
        return self._wrap_async_seeds(source) if is_async else self._wrap_seeds(source)

    def _wrap_seeds(self, source: Any) -> Any:
        yield from source
        self._seeds_pending = False

    async def _wrap_async_seeds(self, source: Any) -> Any:
        try:
            async for item in source:
                yield item
        finally:
            aclose = getattr(source, 'aclose', None)
            if aclose is not None:
                await aclose()
        self._seeds_pending = False

    async def _requeue_unfinished(self, scheduler: Any) -> int:
        """把已出队未完成的请求直接放回队列（绕过去重：其指纹已登记），返回放回数量"""
        if not self._unfinished:
            return 0
        pending = list(self._unfinished.values())
        self._unfinished.clear()
        queue_manager = getattr(scheduler, 'queue_manager', None)
        if queue_manager is None:
            return 0
        returned = 0
        for request in pending:
            if '__stream_message_id' in (getattr(request, 'meta', None) or {}):
                # Redis Stream：未 ACK 的消息留在 PEL 中由空闲回收重投，再放回会重复
                continue
            try:
                if await queue_manager.put(
                    request, priority=getattr(request, 'priority', 0), block=False
                ):
                    returned += 1
            except Exception as e:
                self._logger.warning(
                    f"Failed to requeue unfinished request "
                    f"{getattr(request, 'url', '?')} for checkpoint: {e}"
                )
        if returned:
            self._logger.info(
                f"Requeued {returned} dequeued-but-unfinished requests for checkpoint"
            )
        return returned

    async def resume_from_checkpoint(self, spider: Any, scheduler: Any) -> bool:
        """尝试从检查点恢复爬取状态。

        恢复成功时调用方应跳过 start_requests（由调用方设置 ``_start_requests_source = None``）。
        检查点保存时 start_requests 尚未耗尽（``seeds_pending``）时，恢复请求与指纹后返回 False，
        由调用方照常执行 start_requests（已处理的种子被恢复的指纹过滤，SCN-B-06）。

        Args:
            spider: 爬虫实例（用于恢复 callback）
            scheduler: 调度器实例（用于重新入队请求与恢复指纹）

        Returns:
            bool: 是否成功从检查点恢复
        """
        try:
            checkpoint_mgr = CheckpointManager(spider.name, self._settings)
            if not checkpoint_mgr.enabled or not await checkpoint_mgr.has_checkpoint():
                return False

            checkpoint = await checkpoint_mgr.load()
            if checkpoint is None:
                return False

            # 恢复请求到调度器
            requests_data = checkpoint.get('requests', [])
            restored_count = 0
            # SCN-B-06：持久化队列（Redis 等，不支持 snapshot）中的待处理请求本就保留在队列里，
            # 检查点中的同一批请求再入队会重复处理；队列非空时视为已在队列中、跳过重新入队
            in_queue = bool(requests_data) and await self._requests_persisted_in_queue(
                scheduler
            )
            if in_queue:
                self._logger.info(
                    f"{len(requests_data)} checkpoint requests are still persisted in the "
                    "queue backend, not re-enqueued"
                )
                restored_count = len(requests_data)
                requests_data_to_enqueue = []
            else:
                requests_data_to_enqueue = requests_data
            for req_data in requests_data_to_enqueue:
                try:
                    request = checkpoint_mgr.restore_request(req_data, spider)
                    if request and scheduler is not None:
                        # 设置 dont_filter=True 避免被过滤器拦截
                        request.dont_filter = True
                        await scheduler.enqueue_request(request)
                        restored_count += 1
                except Exception as e:
                    self._logger.debug("Failed to restore request: %s", e)

            # 恢复去重指纹
            fingerprints = checkpoint.get('fingerprints', set())
            if fingerprints and scheduler is not None:
                checkpoint_mgr.restore_fingerprints(fingerprints, scheduler)

            # 恢复计数类统计（CKPT-02，默认关闭：续爬的统计只反映本次运行）
            if safe_get_config(
                self._settings, 'CHECKPOINT_RESTORE_STATS', False, bool
            ) and (restored_count or fingerprints):
                crawler = getattr(spider, 'crawler', None)
                checkpoint_mgr.restore_stats(
                    checkpoint.get('stats') or {}, getattr(crawler, 'stats', None)
                )

            if checkpoint.get('seeds_pending'):
                self._logger.info(
                    f"Resumed from checkpoint: {restored_count}/{len(requests_data)} requests "
                    f"restored, {len(fingerprints)} fingerprints recovered; start_requests "
                    "was not exhausted, running it again (seen seeds are filtered)"
                )
                return False

            # 关键修复：只有当真的恢复了请求 OR 恢复了指纹时才算恢复成功
            # 否则（空 checkpoint：0 请求、0 指纹）应返回 False，让 start_requests 正常执行
            if restored_count == 0 and not fingerprints:
                self._logger.info(
                    "Checkpoint file exists but no requests/fingerprints to restore, "
                    "treating as no-resume so start_requests will execute normally"
                )
                return False

            self._logger.info(
                f"Resumed from checkpoint: {restored_count}/{len(requests_data)} requests restored, "
                f"{len(fingerprints)} fingerprints recovered"
            )
            return True

        except Exception as e:
            self._logger.warning(f"Failed to resume from checkpoint: {e}")
            return False

    @staticmethod
    async def _requests_persisted_in_queue(scheduler: Any) -> bool:
        """队列后端不支持快照（数据持久化在后端，如 Redis）且当前非空"""
        queue_manager = getattr(scheduler, 'queue_manager', None)
        exporter = getattr(queue_manager, 'pending_requests', None)
        if queue_manager is None or not callable(exporter):
            return False
        try:
            if exporter() is not None:  # 内存队列等可快照的后端：不持久化
                return False
            return int(await queue_manager.size() or 0) > 0
        except Exception:
            return False

    async def save_checkpoint(
        self,
        scheduler: Any,
        spider: Any,
        stats: Any,
        save_on_signal: bool,
    ) -> Optional[bool]:
        """保存检查点（仅在 shutdown 触发时调用）。

        Args:
            scheduler: 调度器实例
            spider: 爬虫实例
            stats: 统计收集器
            save_on_signal: 是否由信号触发（``CHECKPOINT_SAVE_ON_SIGNAL``）

        Returns:
            未启用检查点 / 未开启 ``save_on_signal`` 时为 None（不保存）；否则为是否保存成功，
            同时记录在 :attr:`saved`。此前保存失败（目录不可写、磁盘满）只记一条日志，
            调用方无从得知断点未保存（STAB-05）。
        """
        spider_name = spider.name if spider else 'unknown'
        try:
            checkpoint_mgr = CheckpointManager(spider_name, self._settings)

            if not checkpoint_mgr.enabled:
                return None

            if not save_on_signal:
                return None

            await self._requeue_unfinished(scheduler)
            if self._seeds_pending:
                checkpoint_mgr._extra_data['seeds_pending'] = True
            ok = bool(await checkpoint_mgr.save(scheduler, stats))
            error = None if ok else 'see the previous error for the cause'

        except Exception as e:
            ok, error = False, f"{type(e).__name__}: {e}"

        self.saved = ok
        if not ok:
            self._logger.error(
                f"Checkpoint NOT saved on shutdown for spider '{spider_name}' "
                f"({error}); the crawl cannot be resumed from this point, "
                "crawlo run exits with code 1"
            )
        return ok

    async def clear_checkpoint(self, spider: Any) -> None:
        """清除检查点（爬取正常完成后调用）。

        Args:
            spider: 爬虫实例
        """
        try:
            spider_name = spider.name if spider else 'unknown'
            checkpoint_mgr = CheckpointManager(spider_name, self._settings)

            if checkpoint_mgr.enabled:
                await checkpoint_mgr.clear()

        except Exception as e:
            self._logger.debug("Failed to clear checkpoint: %s", e)
