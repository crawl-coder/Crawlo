#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
Worker 注册中心

管理集群中所有 Worker 节点的注册、心跳、注销和状态查询。
基于 Redis HASH（注册表）+ ZSET（心跳）实现。

Key 设计：
    crawlo:{project}:{spider}:registry:workers     HASH   Worker 注册表
    crawlo:{project}:{spider}:registry:heartbeats  ZSET   心跳时间戳（score=timestamp）
"""

import json
import time
from typing import Any, Callable, Dict, List, Optional

from crawlo.logging import get_logger
from crawlo.utils.redis.keys import ClusterKeys, RedisKeyManager


class WorkerRegistry:
    """
    Worker 注册中心。

    使用示例：
        registry = WorkerRegistry(redis_client, key_manager)
        worker_id = await registry.register({
            'host': '192.168.1.10',
            'pid': 12345,
            'concurrency': 16,
        })
        await registry.heartbeat(worker_id)
        await registry.deregister(worker_id)
    """

    # Worker 状态常量
    STATUS_RUNNING = "running"
    STATUS_IDLE = "idle"
    STATUS_STOPPING = "stopping"
    STATUS_SUSPECT = "suspect"  # 疑似崩溃，等待二次确认

    def __init__(
        self,
        redis_client,
        key_manager: RedisKeyManager,
        worker_timeout: int = 90,
        auto_deregister: bool = True,
    ):
        """
        初始化 Worker 注册中心。

        Args:
            redis_client: Redis 异步客户端
            key_manager: Redis Key 管理器
            worker_timeout: Worker 心跳超时（秒），超过则判定为崩溃
            auto_deregister: 是否在检测到崩溃后自动注销
        """
        self._redis = redis_client
        self._key_manager = key_manager
        self._worker_timeout = worker_timeout
        self._auto_deregister = auto_deregister
        self.logger = get_logger(self.__class__.__name__)

        # Key
        keys = ClusterKeys.of(key_manager)
        self._workers_key = keys.registry_workers
        self._heartbeats_key = keys.registry_heartbeats

    # ---- 公开属性（供 FailoverManager 等外部组件使用） ----

    @property
    def worker_timeout(self) -> int:
        """Worker 心跳超时（秒）"""
        return self._worker_timeout

    @property
    def heartbeats_key(self) -> str:
        """心跳 ZSET 的 Redis key"""
        return self._heartbeats_key

    # ---- 注册 / 注销 ----

    async def register(self, worker_info: Dict[str, Any]) -> str:
        """
        注册 Worker，返回 worker_id。

        自动生成唯一 worker_id，写入注册表，记录初始心跳。

        Args:
            worker_info: Worker 信息字典，需包含 host/pid/concurrency 等

        Returns:
            worker_id: 分配的 Worker 唯一标识
        """
        import socket
        import os

        # 生成 worker_id（如果调用方未提供）
        worker_id = worker_info.get("id") or self._generate_worker_id()

        # 补全字段
        info = {
            "id": worker_id,
            "host": worker_info.get("host", socket.gethostname()),
            "pid": worker_info.get("pid", os.getpid()),
            "concurrency": worker_info.get("concurrency", 0),
            "started_at": worker_info.get(
                "started_at", time.strftime("%Y-%m-%dT%H:%M:%S")
            ),
            "status": self.STATUS_RUNNING,
            "tasks_completed": 0,
            "tasks_failed": 0,
            "tasks_processing": 0,
            "last_heartbeat": time.time(),
        }
        # Stream consumer 名（CLU-05）：failover 只回收死亡 worker 自己的 PEL，
        # 主动扫描跳过存活 worker 的 consumer；未提供时按 worker_id 推导（见 worker_consumer_matcher）
        if worker_info.get("consumer"):
            info["consumer"] = str(worker_info["consumer"])

        # HSET 注册表
        await self._redis.hset(
            self._workers_key,
            f"worker:{worker_id}",
            json.dumps(info, ensure_ascii=False),
        )

        # ZADD 心跳
        await self._redis.zadd(
            self._heartbeats_key,
            {f"worker:{worker_id}": time.time()},
        )

        self.logger.info(
            f"Worker registered: {worker_id} (host={info['host']}, pid={info['pid']})"
        )
        return worker_id

    async def deregister(self, worker_id: str):
        """
        正常注销 Worker。
        从注册表和心跳中移除。
        """
        field = f"worker:{worker_id}"

        await self._redis.hdel(self._workers_key, field)
        await self._redis.zrem(self._heartbeats_key, field)

        self.logger.info(f"Worker deregistered: {worker_id}")

    # ---- 心跳 ----

    async def heartbeat(self, worker_id: str, extra: Optional[Dict[str, Any]] = None):
        """
        发送心跳，更新最后活跃时间和可选状态字段。

        Args:
            worker_id: Worker ID
            extra: 额外更新的字段（如 tasks_completed, tasks_processing 等）
        """
        field = f"worker:{worker_id}"
        now = time.time()

        # 更新心跳 ZSET
        await self._redis.zadd(self._heartbeats_key, {field: now})

        # 更新注册表中的心跳时间戳
        worker_info = await self._get_worker_info_raw(field)
        if worker_info:
            worker_info["last_heartbeat"] = now
            # 被标 suspect 的 worker 恢复心跳 → 回到 running（[08 B9]：否则之后只要
            # 错过一次心跳就会跳过 suspect 观察期被立即回收）
            if worker_info.get("status") == self.STATUS_SUSPECT:
                worker_info["status"] = self.STATUS_RUNNING
                worker_info.pop("suspect_since", None)
                self.logger.info(
                    f"Worker {worker_id} heartbeat resumed, suspect -> running"
                )
            if extra:
                worker_info.update(extra)
            await self._redis.hset(
                self._workers_key,
                field,
                json.dumps(worker_info, ensure_ascii=False),
            )

    async def update_status(self, worker_id: str, status: str, **extra):
        """
        更新 Worker 状态（running/idle/suspect/stopping）。

        只改注册表中的状态字段，不刷新心跳（心跳只由 :meth:`heartbeat` 写入）。

        Args:
            worker_id: Worker ID
            status: 新状态
            **extra: 额外字段（如 suspect_since）
        """
        field = f"worker:{worker_id}"
        worker_info = await self._get_worker_info_raw(field)
        if worker_info:
            worker_info["status"] = status
            worker_info.update(extra)
            await self._redis.hset(
                self._workers_key,
                field,
                json.dumps(worker_info, ensure_ascii=False),
            )
        # 不刷新心跳（[08 B2]）：failover 标 suspect 时若刷新死节点心跳，
        # 下一轮检测不到它，确认死亡要再多等一个 worker_timeout

    # ---- 查询 ----

    async def get_active_workers(self) -> List[Dict[str, Any]]:
        """
        获取活跃 Worker 列表（心跳未超时）。

        只读、无副作用（[08 B4]）：此前带 ZREMRANGEBYSCORE 清理过期心跳，
        leader 检查 / monitor 调用后 failover 就再也检测不到这些死节点。
        过期心跳的清理由 FailoverManager 在检测之后完成。

        Returns:
            活跃 Worker 信息列表
        """
        deadline = time.time() - self._worker_timeout

        # 获取存活的心跳记录
        alive = await self._redis.zrangebyscore(self._heartbeats_key, deadline, "+inf")

        if not alive:
            return []

        # 一次 HMGET 批量获取 Worker 信息
        fields = [
            field.decode("utf-8") if isinstance(field, bytes) else str(field)
            for field in alive
        ]
        raws = await self._redis.hmget(self._workers_key, fields)
        workers = []
        for raw in raws or []:
            info = self._decode_info(raw)
            if info:
                workers.append(info)

        return workers

    async def get_worker_info(self, worker_id: str) -> Optional[Dict[str, Any]]:
        """
        获取指定 Worker 的详细信息。

        Args:
            worker_id: Worker ID

        Returns:
            Worker 信息字典，不存在时返回 None
        """
        field = f"worker:{worker_id}"
        return await self._get_worker_info_raw(field)

    async def get_worker_count(self) -> int:
        """获取当前注册的 Worker 总数（含超时未清理的）"""
        return await self._redis.hlen(self._workers_key)

    async def detect_dead_workers(self, timeout: Optional[int] = None) -> List[str]:
        """
        检测崩溃 Worker（心跳超时）。

        返回 worker_id 列表（不含 "worker:" 前缀）。
        注意：此方法不做清理，只做检测。清理由 check_and_recover() 完成。

        Args:
            timeout: 超时阈值（秒），None 则使用初始化时设置的 worker_timeout

        Returns:
            崩溃的 worker_id 列表
        """
        ttl = timeout or self._worker_timeout
        now = time.time()
        deadline = now - ttl

        # 获取超时的心跳记录
        dead = await self._redis.zrangebyscore(self._heartbeats_key, 0, deadline)

        dead_ids = []
        for entry in dead:
            entry_str = (
                entry.decode("utf-8") if isinstance(entry, bytes) else str(entry)
            )
            # 去掉 "worker:" 前缀
            worker_id = (
                entry_str.replace("worker:", "", 1)
                if entry_str.startswith("worker:")
                else entry_str
            )
            dead_ids.append(worker_id)

        return dead_ids

    # ---- 内部方法 ----

    def _generate_worker_id(self) -> str:
        """生成唯一的 Worker ID"""
        import socket
        import os
        import uuid

        host = socket.gethostname()
        pid = os.getpid()
        uid = uuid.uuid4().hex[:8]
        return f"{host}-{pid}-{uid}"

    async def _get_worker_info_raw(self, field: str) -> Optional[Dict[str, Any]]:
        """从 Redis HASH 读取 Worker 信息（原始字段名）"""
        raw = await self._redis.hget(self._workers_key, field)
        return self._decode_info(raw)

    @staticmethod
    def _decode_info(raw: Any) -> Optional[Dict[str, Any]]:
        """解析注册表中的 JSON 值（空值 / 损坏数据返回 None）"""
        if not raw:
            return None
        raw_str = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        try:
            info = json.loads(raw_str)
        except (TypeError, ValueError):
            return None
        return info if isinstance(info, dict) else None


def worker_consumer_matcher(worker_info: Dict[str, Any]) -> Callable[[str], bool]:
    """返回判断 Stream consumer 是否属于该 worker 的谓词（CLU-05）。

    - 注册信息带 ``consumer`` 字段（1.8 起注册时写入）：精确匹配；
    - 旧版 worker 没有该字段：按自动生成的命名规则推导——worker_id 为
      ``{host}-{pid}-{uid}``、consumer 为 ``worker-{host}-{pid}-{uid2}``（同进程同 host/pid），
      匹配前缀 ``worker-{host}-{pid}-``；worker_id 不符合该格式（倒数第二段不是 pid）时
      不匹配任何 consumer。
    """
    consumer = worker_info.get("consumer")
    if consumer:
        name = str(consumer)
        return lambda c: c == name
    worker_id = str(worker_info.get("id") or "")
    head, sep, _uid = worker_id.rpartition("-")
    host, sep2, pid = head.rpartition("-")
    if not sep or not sep2 or not host or not pid.isdigit():
        return lambda c: False
    prefix = f"worker-{head}-"
    return lambda c: c.startswith(prefix)


__all__ = [
    "WorkerRegistry",
    "worker_consumer_matcher",
]
