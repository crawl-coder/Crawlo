#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
故障转移管理器

监听集群中 Worker 的心跳状态，检测崩溃节点并回收其未完成的任务。

工作流程：
1. 周期性执行一轮检测（ClusterNode 维护循环持有维护锁时调用 run_check；
   单独使用时 check_and_recover 自行获取故障检测锁，避免多节点同时检测）
2. 检测心跳超时的 Worker（先检测，后清理）
3. 初次检测标记为 suspect（不刷新心跳），等待二次确认（suspect_timeout）
4. 二次确认且心跳仍未恢复 → 只回收该 Worker 自己 consumer 的 PEL，原子重新入队
5. 注销崩溃 Worker；清理已无注册信息的过期心跳

安全冗余：
- 初次检测仅标记 suspect，不立即回收（防网络抖动）；心跳恢复时 suspect → running
- 只回收死亡 consumer 的消息：活着但很慢的 Worker 的任务不会被重复执行
- 去重过滤器 + 幂等下载作为最后防线
"""

import time
from typing import List, Optional

from crawlo.logging import get_logger
from crawlo.cluster.registry import WorkerRegistry, worker_consumer_matcher
from crawlo.cluster.lock import DistributedLock


class FailoverManager:
    """
    故障转移管理器。

    每个 Worker 运行一个实例，通过分布式锁确保同一时刻只有一个 Worker 执行故障检测。

    使用示例：
        manager = FailoverManager(registry, stream_queue, lock, redis_client)
        async def failover_loop():
            while running:
                await manager.check_and_recover()
                await asyncio.sleep(30)  # 每 30s 检测一次
    """

    def __init__(
        self,
        registry: WorkerRegistry,
        stream_queue,
        lock: DistributedLock,
        redis_client,
        suspect_timeout: int = 30,
        failover_interval: int = 30,
    ):
        """
        初始化故障转移管理器。

        Args:
            registry: WorkerRegistry 实例
            stream_queue: RedisStreamQueue 实例（用于 claim_pending）
            lock: 故障检测专用分布式锁
            redis_client: Redis 异步客户端
            suspect_timeout: suspect 二次确认等待时间（秒）
            failover_interval: 故障检测间隔（秒）
        """
        self._registry = registry
        self._stream_queue = stream_queue
        self._lock = lock
        self._redis = redis_client
        self._suspect_timeout = suspect_timeout
        self._failover_interval = failover_interval

        self.logger = get_logger(self.__class__.__name__)

    # ---- 公开属性 ----

    @property
    def failover_interval(self) -> int:
        """故障检测间隔（秒）"""
        return self._failover_interval

    # ---- 故障检测主方法 ----

    async def check_and_recover(self) -> dict:
        """
        执行一轮故障检测与恢复。

        使用分布式锁确保同一时刻只有一个 Worker 执行。ClusterNode 的维护循环已持有
        统一的维护锁时直接调用 :meth:`run_check`（CLU-05）。

        Returns:
            恢复统计 {"dead_workers": N, "claimed_tasks": M}
        """
        # 获取故障检测锁
        holder = await self._lock.acquire(timeout=self._failover_interval)
        if not holder:
            return {"dead_workers": 0, "claimed_tasks": 0}

        try:
            return await self.run_check()
        finally:
            await self._lock.release(holder)

    async def run_check(self) -> dict:
        """执行一轮检测与恢复，不加锁（调用方须已持有维护锁 / 故障检测锁）。

        顺序：先检测、再清理（[08 B3]）——先清理 >2×timeout 的心跳会让这些死节点永远检测不到。

        Returns:
            {"dead_workers": N, "claimed_tasks": M, "suspect_marked": K}
        """
        stats = {"dead_workers": 0, "claimed_tasks": 0, "suspect_marked": 0}

        try:
            # 1. 检测心跳超时的 Worker（必须先于清理，否则 >2×timeout 的死节点永远检测不到）
            dead_worker_ids = await self._registry.detect_dead_workers()

            for worker_id in dead_worker_ids:
                await self._handle_suspected_worker(worker_id, stats)

            # 2. 清理过期且已无注册信息的孤儿心跳记录
            await self._cleanup_expired_heartbeats()

        except Exception as e:
            self.logger.error(f"Failover check failed: {e}")

        if stats["dead_workers"] > 0 or stats["claimed_tasks"] > 0:
            self.logger.info(
                f"Failover round: dead={stats['dead_workers']}, "
                f"claimed={stats['claimed_tasks']}, suspect={stats['suspect_marked']}"
            )

        return stats

    # ---- 内部方法 ----

    async def _cleanup_expired_heartbeats(self):
        """清理过期的 Worker 心跳记录"""
        try:
            # 心跳超时远长于 worker_timeout，清理更旧的数据
            # 只删除注册表 HASH 中已不存在的条目：仍注册的死节点要留给检测/回收流程
            deadline = time.time() - self._registry.worker_timeout * 2
            heartbeats_key = self._registry.heartbeats_key
            stale = await self._redis.zrangebyscore(heartbeats_key, 0, deadline)
            for field in stale or []:
                field_str = (
                    field.decode("utf-8") if isinstance(field, bytes) else str(field)
                )
                if not await self._redis.hexists(
                    self._registry._workers_key, field_str
                ):
                    await self._redis.zrem(heartbeats_key, field_str)
        except Exception as e:
            self.logger.debug(f"Failed to clean up stale heartbeats: {e}")

    async def _heartbeat_resumed(self, worker_id: str) -> bool:
        """确认回收前重读心跳：检测之后 worker 又发来心跳（GC 停顿 / 网络抖动恢复）则不回收"""
        try:
            score = await self._redis.zscore(
                self._registry.heartbeats_key, f"worker:{worker_id}"
            )
        except Exception as e:
            self.logger.debug(f"Heartbeat re-check failed for {worker_id}: {e}")
            return False
        if score is None:
            return False
        return float(score) > time.time() - self._registry.worker_timeout

    async def _handle_suspected_worker(self, worker_id: str, stats: dict):
        """
        处理疑似崩溃的 Worker。

        初次检测：标记 suspect（不刷新心跳，[08 B2]）
        二次确认：suspect 超过 suspect_timeout 且心跳仍未恢复 → 回收其 consumer 的任务 + 注销

        注意：跳过 stopping 状态的 Worker（正在优雅退出，不应回收其任务）。
        """
        worker_info = await self._registry.get_worker_info(worker_id)

        if not worker_info:
            return

        current_status = worker_info.get("status", "")

        # stopping 状态的 Worker 正在 drain 在途任务，不应被回收
        if current_status == WorkerRegistry.STATUS_STOPPING:
            return

        if current_status == WorkerRegistry.STATUS_SUSPECT:
            # 二次确认：检查是否超过 suspect 等待期
            suspect_since = worker_info.get("suspect_since", 0)
            now = time.time()

            if now - suspect_since >= self._suspect_timeout:
                if await self._heartbeat_resumed(worker_id):
                    return
                # 正式回收
                claimed = await self._claim_worker_tasks(worker_id, worker_info)
                await self._registry.deregister(worker_id)

                stats["dead_workers"] += 1
                stats["claimed_tasks"] += claimed

                self.logger.warning(
                    f"Worker {worker_id} confirmed dead: "
                    f"recovered {claimed} pending tasks"
                )
        else:
            # 初次检测：标记 suspect，不立即回收
            await self._registry.update_status(
                worker_id,
                WorkerRegistry.STATUS_SUSPECT,
                suspect_since=time.time(),
            )
            stats["suspect_marked"] += 1
            self.logger.info(
                f"Worker {worker_id} marked suspect (first detection, "
                f"will confirm in {self._suspect_timeout}s)"
            )

    #: 单个死亡 worker 每个 Stream 最多回收的消息数（PEL 规模约为其并发数，远小于此值）
    _CLAIM_BATCH = 10000

    async def _resolve_consumers(
        self, dead_worker_id: str, worker_info: Optional[dict]
    ) -> List[str]:
        """死亡 worker 对应的 Stream consumer 名。

        注册信息带 ``consumer`` 字段（1.8 起）时直接使用；旧版 worker 没有该字段时，
        按 :func:`worker_consumer_matcher` 的命名规则在 Consumer Group 中查找。
        """
        info = dict(worker_info or {})
        info.setdefault("id", dead_worker_id)
        if info.get("consumer"):
            return [str(info["consumer"])]

        matches = worker_consumer_matcher(info)
        names: List[str] = []
        queue = self._stream_queue
        for stream_key in dict.fromkeys((queue.high_stream, queue.stream)):
            try:
                consumers = await self._redis.xinfo_consumers(
                    stream_key, queue.group_name
                )
            except Exception as e:
                self.logger.debug(f"XINFO CONSUMERS failed on {stream_key}: {e}")
                continue
            for c in consumers or []:
                raw = c.get("name", c.get(b"name")) if isinstance(c, dict) else None
                if raw is None:
                    continue
                name = raw.decode() if isinstance(raw, bytes) else str(raw)
                if matches(name) and name not in names:
                    names.append(name)
        return names

    async def _claim_worker_tasks(
        self, dead_worker_id: str, worker_info: Optional[dict] = None
    ) -> int:
        """
        回收崩溃 Worker 的未完成任务。

        只处理该 Worker 自己的 consumer 的 PEL（[08 B5]）：XPENDING 按 consumer 过滤 →
        每条消息在一个 Lua 中 XCLAIM + XACK/XDEL + XADD（retry_count+1，超限进死信），
        与主动扫描 / 启动孤儿回收共用 ``RedisStreamQueue.recover_pending``。
        活着但单任务很慢的 Worker 的消息不会被回收。

        Returns:
            回收的任务数量（含进死信的）
        """
        queue = self._stream_queue
        if not hasattr(queue, 'recover_pending'):
            self.logger.warning(
                "Stream queue does not support recover_pending, cannot recover tasks"
            )
            return 0

        total_claimed = 0
        try:
            consumers = await self._resolve_consumers(dead_worker_id, worker_info)
            if not consumers:
                self.logger.warning(
                    f"Failover: no stream consumer found for dead worker {dead_worker_id}; "
                    f"its pending tasks are left to the idle stale-pending scan"
                )
                return 0
            total_claimed = await queue.recover_pending(
                min_idle_ms=0,
                count=self._CLAIM_BATCH,
                consumers=consumers,
                reason="failover",
                origin=dead_worker_id,
            )
        except Exception as e:
            self.logger.error(f"Claim worker tasks failed for {dead_worker_id}: {e}")

        if total_claimed > 0:
            self.logger.info(
                f"Failover: recovered {total_claimed} tasks from dead worker {dead_worker_id}, "
                f"re-enqueued for processing"
            )

        return total_claimed

    # ---- 死信管理 ----

    async def get_dead_letter_stats(self) -> dict:
        """查询死信队列状态"""
        stats = {"total": 0}
        try:
            info = await self._redis.xinfo_stream(self._stream_queue.failed_stream)
            stats["total"] = info.get("length", 0)
        except Exception as e:
            self.logger.debug(f"Failed to read dead letter stats: {e}")
        return stats

    async def retry_dead_letters(self, count: int = 10) -> int:
        """
        重新处理死信队列中的消息。

        读取死信 Stream → 重新 XADD 到低优先级队列 → XACK 死信。

        Returns:
            重试的消息数量
        """
        retried = 0
        try:
            msgs = await self._redis.xrange(
                self._stream_queue.failed_stream, count=count
            )
            for msg_id, fields in msgs:
                # 复制字段，重置 retry_count
                new_fields = {k: v for k, v in fields.items() if k != b"retry_count"}
                new_fields[b"retry_count"] = b"0"
                new_fields[b"reenqueued_at"] = str(time.time()).encode()

                await self._redis.xadd(
                    self._stream_queue.stream,
                    new_fields,
                    maxlen=self._stream_queue.max_length,
                    approximate=True,
                )
                await self._redis.xdel(self._stream_queue.failed_stream, msg_id)
                retried += 1
        except Exception as e:
            self.logger.error(f"Retry dead letters failed: {e}")

        if retried > 0:
            self.logger.info(f"Retried {retried} messages from dead letter queue")

        return retried


__all__ = [
    "FailoverManager",
]
