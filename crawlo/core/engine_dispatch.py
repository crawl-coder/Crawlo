#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""
Engine 调度派发子模块（组合模式）

RequestDispatcher 封装 Engine 的主循环与请求派发逻辑，将「调度算法」从 Engine 骨架中解耦：
- 主循环 _run_main_loop()            → run_main_loop()
- 派发请求 _dispatch_requests()       → dispatch_requests()
- 组件空闲检查 / 退出判断              → check_components_idle() / should_exit() / check_all_idle() / exit_fast()

Engine 主骨架保留同名薄代理方法，对外签名 100% 兼容。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Optional

from crawlo.utils.misc import safe_get_config
from crawlo.core.engine_helpers import has_pending_enqueues

if TYPE_CHECKING:
    from crawlo.core.engine import Engine


class RequestDispatcher:
    """请求派发器（组合持有 Engine）。

    负责：
      1. 主爬取循环的「批量取请求 → 派发 → idle 检测 → 退出检查」状态机；
      2. 将请求列表按并发上限派发为 fire-and-forget 的 background 任务；
      3. 所有退出相关的组件 idle 一致性检查（standalone / auto 模式的正常退出判据）。
    """

    def __init__(self, engine: "Engine"):
        self.engine = engine
        self._logger = engine.logger
        self._settings = engine.settings
        self._cluster_node = engine._cluster_node
        self._cluster_state = self._cluster_node.state
        # 运行态属性（Engine 主骨架的属性，保持单点存储，Dispatcher 只是代理）
        self._running = lambda: engine.running
        self._start_requests_source = lambda: engine._start_requests_source
        self._request_available = lambda: engine._request_available
        self._slot_available = asyncio.Event()

    def _notify_slot_available(self, _task=None) -> None:
        """后台任务结束时唤醒因在途上限而等待的派发循环。"""
        self._slot_available.set()

    def _current_max_inflight(self) -> int:
        """按动态信号量当前值计算在途上限，避免动态加并发被固定值抵消。"""
        task_manager = self.engine.task_manager
        base = max(getattr(task_manager, '_concurrency_limit', 8), 1)
        semaphore = getattr(task_manager, 'semaphore', None)
        dynamic = getattr(semaphore, 'current_value', base)
        return max(base + 3, int(dynamic) + 3)

    # ------------------------------------------------------------------
    # 主循环（对应旧 Engine._run_main_loop）
    # ------------------------------------------------------------------
    async def run_main_loop(self):
        """主爬取循环：获取请求 → 流控 → 派发 → 空闲检测"""
        engine = self.engine
        loop_count = 0
        last_exit_check = 0
        last_component_states = None
        batch_size = max(engine.task_manager._concurrency_limit, 10)
        idle_count = 0
        exit_check_interval, min_ci, max_ci = 10, 5, 20
        node = self._cluster_node
        distributed = (
            safe_get_config(self._settings, 'RUN_MODE', 'standalone') == 'distributed'
        )

        while self._running():
            loop_count += 1

            if node.control_enabled:
                if not await node.check_control_state():
                    break
                if node.paused:
                    await asyncio.sleep(0.5)
                    continue

            limit = batch_size
            if distributed:
                # STAB-08（同新运行时 SCN-C-02）：分布式出队即进入本 Worker 的 PEL，
                # 按"在途 + 已出队未派发 ≤ 2×CONCURRENCY"限额出队；没有余量时不出队（含空闲阻塞出队）
                limit = min(batch_size, self._distributed_room())
                if limit <= 0:
                    await self._wait_slot_change()
                    continue

            # 批量获取请求
            requests = []
            for _ in range(limit):
                if request := await engine._get_next_request():
                    requests.append(request)
                else:
                    break

            if requests:
                idle_count = 0
                if distributed:
                    node.mark_active()  # 结束空闲期（STAB-02）
                await self.dispatch_requests(requests, self._current_max_inflight())
                if distributed:
                    # 让派发包装任务先运行、计入 _crawl_pending，下一轮的出队余量才准确
                    await asyncio.sleep(0)
                exit_check_interval = min(exit_check_interval + 1, max_ci)
            else:
                idle_count += 1
                if distributed and self._start_requests_source() is None:
                    if await node.on_idle(idle_count):
                        break
                    # on_idle 读到请求时以后台任务派发：让出一次事件循环使其计入 _crawl_pending
                    await asyncio.sleep(0)
                    continue

                if idle_count == 1:
                    should_exit, last_component_states = await self.should_exit(
                        last_component_states
                    )
                    if should_exit:
                        await asyncio.sleep(0.001)
                        if await self.check_all_idle():
                            break
                    last_exit_check = loop_count
                exit_check_interval = max(exit_check_interval - 1, min_ci)

            if loop_count - last_exit_check >= exit_check_interval:
                should_exit, last_component_states = await self.should_exit(
                    last_component_states
                )
                if should_exit:
                    break
                last_exit_check = loop_count

            if requests:
                await asyncio.sleep(0.000001)
            else:
                try:
                    await asyncio.wait_for(
                        self._request_available().wait(),
                        timeout=0.5 if idle_count > 10 else 0.1,
                    )
                    self._request_available().clear()
                except asyncio.TimeoutError:
                    pass

        self._logger.debug("主爬取循环结束，总共执行了 %s 次", loop_count)

    def _distributed_room(self) -> int:
        """分布式模式还能出队的请求数（STAB-08，与新运行时的 SCN-C-02 一致）。

        分布式出队的消息在本 Worker 处理完之前一直留在它的 PEL 中。现有引擎此前按批（CONCURRENCY 条）
        出队、派发在途上限只看等待并发槽的包装任务，PEL 中囤积约 3×CONCURRENCY 条：暂停 / 动态
        限速不及时生效、其他 Worker 拿不到活、kill -9 后大量消息等心跳超时才回收。这里按
        ``在途请求（task_manager）+ 已派发等待并发槽（_crawl_pending）≤ 2×CONCURRENCY`` 限额。
        """
        engine = self.engine
        task_manager = engine.task_manager
        if task_manager is None:
            return 2 * max(safe_get_config(self._settings, 'CONCURRENCY', 8, int), 1)
        concurrency = max(int(getattr(task_manager, '_concurrency_limit', 8) or 8), 1)
        running = sum(1 for t in list(task_manager.current_task) if not t.done())
        held = running + int(getattr(engine, '_crawl_pending', 0) or 0)
        return 2 * concurrency - held

    async def _wait_slot_change(self) -> None:
        """等待请求结束 / 派发包装任务结束（兜底 1 秒后返回，由主循环复查暂停与停止）"""
        self._slot_available.clear()
        if self._distributed_room() > 0:
            return
        try:
            await asyncio.wait_for(self._slot_available.wait(), timeout=1.0)
        except asyncio.TimeoutError:
            pass

    # ------------------------------------------------------------------
    # 派发（对应旧 Engine._dispatch_requests）
    # ------------------------------------------------------------------
    async def dispatch_requests(self, requests, max_inflight):
        """派发请求，控制并发流控"""
        engine = self.engine
        self._request_available().clear()
        for req in requests:
            while len(engine._background_tasks) >= max_inflight:
                if not getattr(engine, '_fc_logged', False):
                    self._logger.debug(
                        "[流控] 在途=%s/%s，等待释放后派发",
                        len(engine._background_tasks),
                        max_inflight,
                    )
                    engine._fc_logged = True
                # 先清事件再复核，避免任务完成通知落在检查与等待之间
                self._slot_available.clear()
                if len(engine._background_tasks) < max_inflight:
                    break
                await self._slot_available.wait()
            engine._fc_logged = False
            engine._create_background_task(engine._crawl(req))

    # ------------------------------------------------------------------
    # 组件空闲 / 退出判断（对应旧 Engine._check_components_idle 等）
    # ------------------------------------------------------------------
    async def check_components_idle(
        self, include_background: bool = False
    ) -> tuple[bool, bool, bool, bool, bool]:
        """统一检查各组件是否空闲

        Returns:
            (scheduler_idle, downloader_idle, task_manager_done, processor_idle, background_tasks_done)
        """
        engine = self.engine
        scheduler_idle = False
        downloader_idle = False
        task_manager_done = False
        processor_idle = False
        background_tasks_done = False

        if engine.scheduler is not None:
            scheduler_idle = await engine.scheduler.async_idle()
        if engine.downloader is not None:
            downloader_idle = engine.downloader.idle()
        if engine.task_manager is not None:
            task_manager_done = engine.task_manager.all_done()
        if engine.processor is not None:
            processor_idle = await engine.processor.idle_async()
        if include_background:
            background_tasks_done = len(engine._background_tasks) == 0

        return (
            scheduler_idle,
            downloader_idle,
            task_manager_done,
            processor_idle,
            background_tasks_done,
        )

    async def exit_fast(self) -> bool:
        """快速退出检查（4 组件，不含 background_tasks，有 pending enqueue 时不退出）"""
        s, d, t, p, _ = await self.check_components_idle(include_background=False)
        return s and d and t and p and not has_pending_enqueues(self.engine.scheduler)

    async def check_all_idle(self) -> bool:
        """二次确认所有组件是否仍然空闲（用于瞬时空闲误判）"""
        return await self.exit_fast()

    async def should_exit(
        self, last_component_states=None
    ) -> tuple[bool, Optional[tuple]]:
        """检查是否应该退出（5 组件 + start_requests 判断）

        standalone / auto 模式：队列空 + 所有组件空闲 → 正常退出
        distributed 模式：不因队列空退出，由 BZPOPMIN 超时 + idle_timeout 决定
        """
        engine = self.engine
        run_mode = safe_get_config(self._settings, 'RUN_MODE', 'standalone')
        if run_mode == 'distributed':
            return False, None

        if self._start_requests_source() is None:
            s, d, t, p, bg = await self.check_components_idle(include_background=True)
            current_states = (s, d, t, p, bg)

            if current_states != last_component_states:
                self._logger.debug(
                    "组件状态变化 - Scheduler: %s, Downloader: %s, TaskManager: %s, Processor: %s, BackgroundTasks: %s",
                    s,
                    d,
                    t,
                    p,
                    bg,
                )

            if (
                s
                and d
                and t
                and p
                and bg
                and not has_pending_enqueues(engine.scheduler)
            ):
                self._logger.info("All components are idle, preparing to exit")
                return True, current_states
        else:
            self._logger.debug("start_requests 不为 None，不退出")
            current_states = None

        return False, current_states


__all__ = ['RequestDispatcher']
