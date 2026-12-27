#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
基于 Redis Streams + Consumer Groups 的分布式队列

相比 ZSET 方案的改进：
- Consumer Group 原生支持多 Consumer 负载均衡
- XACK 确认机制：任务处理完成后才从 Stream 移除
- XCLAIM/XAUTOCLAIM：崩溃 Worker 的未完成任务自动回收
- XPENDING：可查询处理中的任务状态

优先级设计（与 Memory/Redis ZSET 队列口径一致）：
- priority 作为消息字段存储，数值越小越优先
- 出队采用 FIFO 语义（Stream 天然有序），先入队的先被消费
- seed URL 先入队自然先被消费

Redis 版本要求：基础功能 5.0+，XAUTOCLAIM 需要 6.2+。
低版本自动降级为 XPENDING + XCLAIM 手动 fallback。
"""

import asyncio
import json
from collections import deque
import msgpack

from crawlo.queue.legacy_pickle import is_legacy_pickle, legacy_queue_hint
import time
import uuid
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    Iterable,
    List,
    Optional,
    Sequence,
    Tuple,
)

from crawlo.logging import get_logger
from crawlo.queue.exceptions import QueueBackendUnavailable
from crawlo.queue.task_tracker import TaskResult
from crawlo.utils.redis.keys import ClusterKeys
from crawlo.utils.redis._stream import (
    detect_redis_version,
    supports_xautoclaim,
    create_consumer_group_safe,
    stream_read,
    claim_pending_manual,
    get_pending_count,
    is_read_timeout,
)


def _stream_id_tuple(stream_id: Any) -> Tuple[int, int]:
    """把 Stream 消息 ID（'ms-seq'，str 或 bytes）转为可数值比较的 (ms, seq)。"""
    if isinstance(stream_id, bytes):
        stream_id = stream_id.decode()
    ms, _, seq = str(stream_id).partition('-')
    return int(ms), int(seq or 0)


def _next_stream_id(stream_id: Any) -> str:
    """紧随其后的 Stream ID（XPENDING 翻页的起点；不依赖 Redis 6.2+ 的 '(' 排他区间）"""
    ms, seq = _stream_id_tuple(stream_id)
    return f"{ms}-{seq + 1}"


def _as_str(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


#: 存活 consumer 检查器：返回 ``is_live(consumer_name) -> bool``；返回 None 表示不区分
LiveConsumerChecker = Callable[[], Awaitable[Optional[Callable[[str], bool]]]]


# XREADGROUP BLOCK 必须短于客户端 socket_timeout：否则客户端先超时放弃这次读取，
# 服务端却可能已把消息投递给该 consumer，消息永远停在 pending 里，只能等 XCLAIM
# 回收后再次丢失（QUE-B28）。redis-py 8 默认 socket_timeout=5s，而空闲阻塞读可达 30s。
_MAX_BLOCK_MS = 30000
_SOCKET_TIMEOUT = 35.0

# 连接池（SCN-C-07）：阻塞池——连接用尽时排队等待（最多 _POOL_TIMEOUT 秒），而不是立即报
# "Too many connections"（此前非阻塞池在高并发下耗尽，XADD 失败丢子请求、ACK 失败消息卡在 PEL）
_POOL_MAX_CONNECTIONS = 50
_POOL_TIMEOUT = 20.0
# XADD / ACK 遇到 Redis 错误时的重试间隔（秒）：短暂故障（连接重置、等待连接超时）重试后多半成功；
# 重试仍失败时 put 返回 False（调度器计 queue/put_failed），ack 抛 QueueBackendUnavailable
# （调用方计 scheduler/ack_failure_count）
_WRITE_RETRY_DELAYS = (0.1, 0.5)
# 批量读取（PERF-04）：一次读取没有读满时（流已读空），之后这段时间内的非阻塞读取直接返回 None、
# 不访问 Redis；连续读空时按倍数退避到上限。阻塞读取不受影响（新消息到达即返回）
_EMPTY_READ_BACKOFF_MIN = 0.01
_EMPTY_READ_BACKOFF_MAX = 0.05


class RedisStreamQueue:
    """
    基于 Redis Streams 的分布式队列。

    使用单 Stream + priority 消息字段，与 Memory/Redis ZSET 队列的优先级口径一致：
    - priority 数值越小越优先
    - 出队 FIFO 语义

    Redis Key 命名：
        crawlo:{project}:{spider}:stream:tasks    — 任务队列
        crawlo:{project}:{spider}:stream:failed   — 死信队列
        crawlo:{project}:{spider}:group:workers   — Consumer Group

    消息格式（每条消息 = 一个 Request）：
        {
            "data": <serialized_request>,
            "priority": <int>,
            "enqueued_at": <timestamp>,
            "retry_count": <int>,
        }
    """

    # 类级别：已输出过版本日志的流名称集合（避免多个实例重复日志）
    _version_logged: set = set()

    def __init__(
        self,
        redis_url: str,
        project_name: str = "default",
        spider_name: Optional[str] = None,
        consumer_name: Optional[str] = None,
        max_length: int = 100000,
        consumer_idle_timeout: int = 60000,
        delivery_count_limit: int = 3,
        block_timeout: int = 5000,
        serialization_format: str = "msgpack",
        stream_compact: bool = True,
        priority_enabled: bool = True,
        sentinel_urls: Optional[List[str]] = None,
        sentinel_service: str = "mymaster",
        cluster_enabled: bool = False,
        cluster_nodes: Optional[List[str]] = None,
    ):
        """
        初始化 Redis Stream Queue。

        Args:
            redis_url: Redis 连接 URL
            project_name: 项目名称
            spider_name: 爬虫名称
            consumer_name: Consumer 名称（None 则自动生成）
            max_length: Stream 最大长度（近似修剪）
            consumer_idle_timeout: Consumer 空闲超时（ms），超时后任务可被回收
            delivery_count_limit: 最大投递次数，超过则进死信
            block_timeout: XREADGROUP 阻塞超时（ms）
            serialization_format: 序列化格式（msgpack | json；pickle 会归一化为 msgpack）
            sentinel_urls: Sentinel 地址列表（空 = 直连模式）
            sentinel_service: Sentinel 监控的 Master 名称
            cluster_enabled: 是否使用 Redis Cluster（优先于直连）
            cluster_nodes: Cluster 节点列表（host:port），空则从 redis_url 解析
        """
        self.redis_url = redis_url
        self.project_name = project_name
        self.spider_name = spider_name or "default"
        self._max_length = max_length
        self._consumer_idle_timeout = consumer_idle_timeout
        self._delivery_count_limit = delivery_count_limit
        self._block_timeout = block_timeout
        self._serialization_format = (
            serialization_format
            if serialization_format in ('json', 'msgpack')
            else 'msgpack'
        )
        self._stream_compact = stream_compact
        self._sentinel_urls = sentinel_urls or []
        self._sentinel_service = sentinel_service
        self._cluster_enabled = cluster_enabled or self.redis_url.startswith(
            ('redis-cluster://', 'rediss-cluster://')
        )
        self._cluster_nodes = cluster_nodes or []
        self._is_cluster = False

        # Consumer 标识
        self._consumer_name = consumer_name or self._generate_consumer_name()

        # Redis 客户端（延迟初始化；redis-py 异步客户端类型标注较弱，使用 Any）
        self._redis: Any = None
        self._connected = False

        # Stream keys：主 Stream + 可选高优 Stream + 死信 Stream
        # priority_enabled=True  → 双 Stream（priority < 0 → 高优）
        # priority_enabled=False → 单 Stream（所有 priority → 同一个）
        # 键名统一来自 ClusterKeys（CLU-02）
        keys = ClusterKeys.from_namespace(f"{project_name}:{self.spider_name}")
        self._stream = keys.stream_tasks
        self._priority_enabled = priority_enabled
        self._high_stream = keys.stream_tasks_high if priority_enabled else self._stream
        self._failed_stream = keys.stream_failed
        # 旧版 pickle 数据隔离区（等待 `crawlo migrate-queue` 迁移）
        self._legacy_stream = keys.stream_legacy
        self._group_name = keys.consumer_group

        # 兼容旧代码的别名
        self._low_stream = self._stream

        # 版本检测标志
        self._redis_version: Any = None
        self._has_xautoclaim = False

        # message_id → stream_key 映射（支持双 Stream 的 ACK/NACK）
        self._message_stream: dict = {}
        # Lua 脚本以 EVALSHA 执行（QUE-05）：按脚本文本缓存 redis-py Script 对象，客户端重建后重新注册
        self._scripts: dict = {}
        # 一次 XREADGROUP 读两个流时多读到的消息（已投递给本 consumer，下次出队优先返回）
        self._read_buffer: deque = deque()
        # 批量读取的条数上限（PERF-04）：新运行时分布式派发循环按就绪窗口空位设置，None 时每次读 1 条
        # （现有引擎与其他调用方的行为不变）。多读到的消息进 _read_buffer，已在本 consumer 的 PEL 中
        self._read_budget: Optional[int] = None
        # 批量读取没有读满后，非阻塞读取暂停到这个时刻（time.monotonic()）
        self._empty_until = 0.0
        self._empty_streak = 0
        # 主动回收时判断 consumer 是否仍存活（CLU-05，由 ClusterNode 按注册表注入）
        self._live_consumer_checker: Optional[LiveConsumerChecker] = None

        self.logger = get_logger(self.__class__.__name__)

    # ---- 公开属性（供 FailoverManager 等外部组件使用） ----

    @property
    def group_name(self) -> str:
        """Consumer Group 名称"""
        return self._group_name

    #: 是否按 ``max_length`` 裁剪主 Stream（QUE-06）。主 Stream 中的消息在 ACK 时已逐条删除，
    #: 剩下的都是未投递 / 未确认的任务，裁剪即丢任务（[03 B20]），因此默认不裁剪；
    #: ``LEGACY_STREAM_TRIM_UNACKED=True`` 时由 QueueManager 设为 True 恢复旧行为。死信流始终按上限裁剪
    trim_unacked: bool = False
    #: 进入高优流的用户优先级下限（QUE-05，修 [03 B10]）：用户标度 ``priority >= 阈值``
    #: （内部值 ``<= -阈值``）才进高优流。此前只要内部值 < 0 就进高优流，而默认
    #: ``DEPTH_PRIORITY=1`` 会把所有请求的内部值减到 ≤ -1，双流形同虚设。
    #: 由 QueueManager 按 ``STREAM_HIGH_PRIORITY_THRESHOLD``（默认 100 = RequestPriority.HIGH）设置
    high_priority_threshold: int = 100

    @property
    def _main_stream_maxlen(self) -> int:
        """XADD 主 Stream 时的 MAXLEN（0 = 不裁剪）"""
        return self._max_length if self.trim_unacked else 0

    @property
    def max_length(self) -> int:
        """Stream 最大长度"""
        return self._max_length

    @property
    def high_stream(self) -> str:
        """高优 Stream key"""
        return self._high_stream

    @property
    def stream(self) -> str:
        """主 Stream key"""
        return self._stream

    @property
    def failed_stream(self) -> str:
        """死信 Stream key"""
        return self._failed_stream

    @property
    def consumer_name(self) -> str:
        """本实例在 Consumer Group 中的 consumer 名（注册到 WorkerRegistry，供 failover 定位 PEL）"""
        return self._consumer_name

    @property
    def consumer_idle_timeout(self) -> int:
        """Consumer 空闲超时（ms）"""
        return self._consumer_idle_timeout

    @property
    def delivery_count_limit(self) -> int:
        """最大投递次数上限"""
        return self._delivery_count_limit

    # -------------------------------
    # 连接管理
    # -------------------------------

    async def connect(self, sentinel_urls: Optional[List[str]] = None):
        """
        连接到 Redis 并初始化 Consumer Group。

        支持两种模式：
        - 直连：使用 redis_url 直接连接单 Redis 实例
        - Sentinel：通过 sentinel_urls 列表连接 Redis Sentinel 集群自动发现 Master

        Args:
            sentinel_urls: Sentinel 地址列表，如 ['redis://10.0.0.1:26379', 'redis://10.0.0.2:26379']
                          为空则使用构造函数中传入的 sentinel_urls / 直连模式
        """
        sentinel_urls = (
            sentinel_urls if sentinel_urls is not None else self._sentinel_urls
        )
        if self._connected:
            await self._ensure_consumer_groups()
            return

        import redis.asyncio as aioredis

        if self._cluster_enabled:
            # Cluster 模式：Redis Cluster 不支持 XREADGROUP BLOCK，读取走轮询回退
            self._redis = await self._create_cluster_client()
            self._is_cluster = True
            self.logger.info(
                f"Redis Cluster mode: {len(self._cluster_nodes) or 'url-derived'} node(s)"
            )
        elif sentinel_urls:
            # Sentinel 模式：自动发现 Master，故障转移时自动切换
            sentinels = []
            for url in sentinel_urls:
                from urllib.parse import urlparse

                parsed = urlparse(url)
                sentinels.append((parsed.hostname, parsed.port or 26379))

            self._sentinel = aioredis.Sentinel(
                sentinels,
                socket_connect_timeout=3,
                socket_keepalive=True,
            )
            self._redis = self._sentinel.master_for(
                self._sentinel_service or "mymaster",
                db=0,
                decode_responses=False,
                max_connections=50,
                health_check_interval=30,
                retry_on_timeout=True,
                socket_timeout=_SOCKET_TIMEOUT,
            )
            self.logger.info(f"Sentinel mode: {len(sentinels)} sentinel(s)")
        else:
            # 直连模式
            self._redis = aioredis.from_url(
                self.redis_url,
                decode_responses=False,
                max_connections=_POOL_MAX_CONNECTIONS,
                health_check_interval=30,
                retry_on_timeout=True,
                socket_timeout=_SOCKET_TIMEOUT,
            )
            self._use_blocking_pool(aioredis)

        # 检测 Redis 版本（首次连接输出 INFO，后续仅 debug 避免重复日志）
        try:
            self._redis_version = await detect_redis_version(self._redis)
            self._has_xautoclaim = await supports_xautoclaim(self._redis)
            msg = (
                f"Redis {self._redis_version[0]}.{self._redis_version[1]}.{self._redis_version[2]} "
                f"connected (XAUTOCLAIM {'supported' if self._has_xautoclaim else 'unsupported'})"
            )
            if self._stream not in self._version_logged:
                self._version_logged.add(self._stream)
                self.logger.info(msg)
            else:
                self.logger.debug(msg)
        except Exception:
            self.logger.warning("Failed to detect Redis version, assuming 5.0+")
            self._has_xautoclaim = False

        # 创建 Consumer Group（幂等操作）
        await self._ensure_consumer_groups()

        # 标记已连接（_recover_orphan_pending 内部调用 claim_pending 需要 _connected=True）
        self._connected = True

        # 回收孤儿 pending 消息（上一轮运行遗留的已读未 ACK 消息）
        await self._recover_orphan_pending()
        self.logger.debug(
            f"Consumer '{self._consumer_name}' connected to group '{self._group_name}'"
        )

    async def _create_cluster_client(self):
        """创建 Redis Cluster 客户端（redis-py async cluster）。"""
        from redis.asyncio.cluster import RedisCluster, ClusterNode

        nodes = self._cluster_nodes or self._parse_cluster_nodes_from_url()
        if len(nodes) == 1:
            host, port = nodes[0]
            return RedisCluster(
                host=host,
                port=port,
                decode_responses=False,
                socket_connect_timeout=5,
                socket_timeout=30,
            )
        startup_nodes = [ClusterNode(host, port) for host, port in nodes]
        return RedisCluster(
            startup_nodes=startup_nodes,
            decode_responses=False,
            socket_connect_timeout=5,
            socket_timeout=30,
        )

    def _parse_cluster_nodes_from_url(self) -> List[Tuple[str, int]]:
        """从 redis-cluster:// 或 rediss-cluster:// URL 解析节点。"""
        from urllib.parse import urlparse

        parsed = urlparse(self.redis_url)
        netloc = parsed.netloc
        if '@' in netloc:
            netloc = netloc.rsplit('@', 1)[1]
        nodes = []
        for item in netloc.split(','):
            if ':' in item:
                host, port = item.rsplit(':', 1)
                try:
                    nodes.append((host, int(port)))
                except ValueError:
                    nodes.append((host, 6379))
            elif item:
                nodes.append((item, 6379))
        return nodes

    async def _ensure_consumer_groups(self):
        """确保 Consumer Group 存在（幂等，安全重复调用）"""
        streams = {self._stream, self._high_stream}  # 去重：priority 关闭时两者相同
        for stream in streams:
            ok = await create_consumer_group_safe(
                self._redis, stream, self._group_name, self._consumer_name
            )
            if not ok:
                self.logger.warning(f"Failed to ensure consumer group on {stream}")

    def _use_blocking_pool(self, aioredis: Any) -> None:
        """把直连客户端的默认（非阻塞）连接池换成同参数的阻塞池（SCN-C-07）。

        连接用尽时排队等待最多 ``_POOL_TIMEOUT`` 秒，而不是立即报 "Too many connections"。
        只替换 redis-py 原生的 ``ConnectionPool``（尚未建立任何连接）；其他实现（如测试替身）保持不变。
        """
        client = self._redis
        pool: Any = getattr(client, "connection_pool", None)
        if client is None or type(pool) is not aioredis.ConnectionPool:
            return
        client.connection_pool = aioredis.BlockingConnectionPool(
            max_connections=pool.max_connections,
            timeout=_POOL_TIMEOUT,
            connection_class=pool.connection_class,
            **pool.connection_kwargs,
        )

    async def close(self):
        """关闭连接"""
        if self._redis:
            await self._redis.aclose()
            self._redis = None
            self._connected = False
        self.logger.debug("Stream queue connection closed")

    def _get_message_stream(self, message_id: str) -> str:
        """根据 message_id 返回正确的 Stream key（支持双 Stream）"""
        return self._message_stream.pop(message_id, self._stream)

    #: 回执中流名与消息 ID 的分隔符（消息 ID 形如 ``1700000000000-0``，不含该字符）
    _RECEIPT_SEP = "|"

    def _make_receipt(self, stream_key: str, message_id: str) -> str:
        """回执自带流名（QUE-05）：跨进程 / 重启后 ack、nack 仍能定位到正确的流"""
        return f"{stream_key}{self._RECEIPT_SEP}{message_id}"

    def _resolve_receipt(self, receipt: str) -> Tuple[str, str]:
        """回执 → (流名, 消息 ID)；兼容只有消息 ID 的旧写法（按本进程记录的映射，缺省主流）"""
        if self._RECEIPT_SEP in receipt:
            stream_key, _, message_id = receipt.rpartition(self._RECEIPT_SEP)
            self._message_stream.pop(message_id, None)
            return stream_key, message_id
        return self._get_message_stream(receipt), receipt

    async def _eval(self, lua: str, keys: List[str], args: List[Any]) -> Any:
        """以 EVALSHA 执行 Lua 脚本（首次 / 脚本缓存被清空时 redis-py 自动退回 EVAL）"""
        script = self._scripts.get(lua)
        if (
            script is None
            or getattr(script, "registered_client", None) is not self._redis
        ):
            script = self._redis.register_script(lua)
            self._scripts[lua] = script
        return await script(keys=keys, args=args)

    async def _recover_orphan_pending(self):
        """
        启动时回收两个 Stream 的孤儿 pending 消息。

        仅在「重启恢复」场景触发：Consumer Group 存在但无活跃消费者
        （上一轮 Worker 已全部退出）。并发启动场景跳过——
        此时其他 Worker 正在处理消息，不应回收其 pending。

        策略：
        1. 检查 Consumer Group 是否有活跃消费者，有则跳过
        2. XPENDING 检查是否有 pending 消息
        3-4. 经 :meth:`recover_pending`：每条消息在一个 Lua 中 XCLAIM → XACK+XDEL → XADD 重新入队
        5. 重新入队的消息可被任何 Worker 通过 XREADGROUP 正常消费
        """
        # 检查是否为并发启动：若任一流存在活跃消费者（idle < threshold），跳过回收
        idle_threshold = getattr(self, '_orphan_idle_threshold_ms', 30000)
        for check_stream in {self._stream, self._high_stream}:
            try:
                consumers = await self._redis.xinfo_consumers(
                    check_stream, self._group_name
                )
                if consumers:
                    active = [
                        c
                        for c in consumers
                        if (
                            c.get('idle', c.get(b'idle', 0))
                            if isinstance(c, dict)
                            else 0
                        )
                        < idle_threshold
                    ]
                    if active:
                        self.logger.debug(
                            f"Active consumers detected in group '{self._group_name}' "
                            f"(stream={check_stream}, idle<{idle_threshold}ms), skipping orphan recovery"
                        )
                        return
            except Exception as e:
                self.logger.debug("Suppressed exception: %s", e)

        streams = {self._stream, self._high_stream}  # 去重：priority 关闭时两者相同
        for stream in streams:
            await self._recover_stream_orphans(stream)

    async def _reenqueue_claimed_message(
        self,
        stream_key: str,
        msg_id: str,
        reason: str = "orphan",
        *,
        claim_min_idle_ms: Optional[int] = None,
        origin: Optional[str] = None,
    ) -> int:
        """
        将 pending 消息重新入队（[XCLAIM +] XACK + XDEL + XADD）。

        通过 Lua 脚本原子执行：
        0. ``claim_min_idle_ms`` 非 None 时先 XCLAIM（JUSTID）到本 consumer：
           消息已被 ACK、或期间被原 consumer 重新投递 / 被别的 Worker 抢先回收
           （idle 不足）时 XCLAIM 不返回 → 跳过，不重复入队（CLU-05）
        1. XRANGE 读取原始 fields
        2. XACK + XDEL 移除原消息
        3. retry_count +1，超限则返回死信字段
        4. 否则 XADD 重新入队，任何 Worker 可通过 XREADGROUP 消费

        Args:
            stream_key: Stream key
            msg_id: 消息 ID
            reason: 回收原因（orphan / stale / failover），写入死信日志字段
            claim_min_idle_ms: 在脚本内先 XCLAIM 的最小 idle（ms）；None = 调用方已 claim
            origin: 来源 worker（failover 时写入 ``failover_from`` 字段）

        Returns:
            1: 重新入队成功
            0: 超过投递上限，进死信
            -2: 消息已不存在（被其他 Worker 处理）
            -3: 未 claim 到（已不在 PEL 或 idle 不足），跳过
            -1: 异常
        """
        try:
            # ARGV[7]='1'：超限时不在此摘除，交给原子死信脚本（非 Cluster，QUE-05）
            atomic_dead_letter = not self._is_cluster
            result = await self._eval(
                (
                    "if ARGV[8] ~= '' then "
                    "  local c = redis.call('XCLAIM', KEYS[1], ARGV[2], ARGV[9], ARGV[8], ARGV[1], 'JUSTID') "
                    "  if #c == 0 then return {-3, 0} end "
                    "end "
                    "local msgs = redis.call('XRANGE', KEYS[1], ARGV[1], ARGV[1], 'COUNT', 1) "
                    "if #msgs == 0 then redis.call('XACK', KEYS[1], ARGV[2], ARGV[1]); return {-2, 0} end "
                    "local flat = msgs[1][2]; local fields = {} "
                    "for i = 1, #flat, 2 do fields[flat[i]] = flat[i + 1] end "
                    "local rc = 1; if fields['retry_count'] then rc = tonumber(fields['retry_count']) + 1 end "
                    "if rc >= tonumber(ARGV[5]) and ARGV[7] == '1' then return {0, rc} end "
                    "redis.call('XACK', KEYS[1], ARGV[2], ARGV[1]) "
                    "redis.call('XDEL', KEYS[1], ARGV[1]) "
                    "if rc >= tonumber(ARGV[5]) then return {0, rc, flat} end "
                    "fields['retry_count'] = tostring(rc) "
                    "fields['reenqueued_at'] = ARGV[3] "
                    "fields['recovered_orphan'] = ARGV[4] "
                    "if ARGV[10] ~= '' then fields['failover_from'] = ARGV[10] end "
                    "local nf = {}; for k, v in pairs(fields) do nf[#nf+1]=k; nf[#nf+1]=v end "
                    "if tonumber(ARGV[6]) > 0 then redis.call('XADD', KEYS[1], 'MAXLEN', '~', tonumber(ARGV[6]), '*', unpack(nf)) "
                    "else redis.call('XADD', KEYS[1], '*', unpack(nf)) end "
                    "return {1, rc}"
                ),
                [stream_key],
                [
                    msg_id,
                    self._group_name,
                    str(time.time()),
                    "true",
                    str(self._delivery_count_limit),
                    str(self._main_stream_maxlen),
                    "1" if atomic_dead_letter else "0",
                    "" if claim_min_idle_ms is None else str(max(0, claim_min_idle_ms)),
                    self._consumer_name,
                    origin or "",
                ],
            )
            if result and len(result) >= 2:
                action = int(result[0])
                if action == 0 and atomic_dead_letter:
                    ok = await self._escalate_to_dead_letter(
                        self._make_receipt(stream_key, msg_id),
                        f"{reason} pending, max retries exceeded",
                        retry_count=int(result[1]),
                    )
                    return 0 if ok else -1
                if action == 0:
                    # 超限进死信
                    flat = result[2]
                    dead_fields = {}
                    it = iter(flat)
                    for k in it:
                        v = next(it)
                        k_str = k.decode() if isinstance(k, bytes) else str(k)
                        dead_fields[k_str.encode()] = (
                            v if isinstance(v, bytes) else str(v).encode()
                        )
                    dead_fields[b'original_message_id'] = (
                        msg_id.encode() if isinstance(msg_id, str) else msg_id
                    )
                    dead_fields[b'dead_at'] = str(time.time()).encode()
                    dead_fields[b'dead_reason'] = (
                        f"{reason} pending, max retries exceeded".encode()
                    )
                    dead_fields[b'retry_count'] = str(int(result[1])).encode()
                    await self._redis.xadd(
                        self._failed_stream,
                        dead_fields,
                        maxlen=self._max_length // 10,
                        approximate=True,
                    )
                return action
            return -1
        except Exception as e:
            self.logger.warning(f"Failed to reenqueue message {msg_id}: {e}")
            return -1

    async def _recover_stream_orphans(self, stream_key: str):
        """回收单个 Stream 的孤儿 pending 消息（启动时一次性全量回收）"""
        try:
            pending_count = await get_pending_count(
                self._redis, stream_key, self._group_name
            )
            if pending_count == 0:
                return

            self.logger.info(
                f"Found {pending_count} pending messages in {stream_key}, "
                f"recovering orphan tasks..."
            )

            # 与 failover / 主动扫描共用同一实现（CLU-05）：启动时无活跃 consumer，全量回收
            total_recovered = await self.recover_pending(
                min_idle_ms=1,
                count=max(int(pending_count), 1),
                reason="orphan",
                streams=[stream_key],
            )

            if total_recovered > 0:
                self.logger.info(
                    f"Recovered {total_recovered} orphan pending messages from {stream_key}, "
                    f"re-enqueued for processing"
                )

        except Exception as e:
            self.logger.warning(f"Orphan pending recovery failed for {stream_key}: {e}")

    # -------------------------------
    # 队列操作
    # -------------------------------

    async def put(self, request, priority: int = 0) -> bool:
        """
        XADD 入队。

        priority <= -high_priority_threshold（用户标度 ≥ 阈值，默认 HIGH）→ 高优 Stream (tasks:high)
        其余 → 普通 Stream (tasks)

        Args:
            request: Request 对象
            priority: 优先级（数值越小越优先，负数为高优）

        Returns:
            入队是否成功
        """
        self._ensure_connected()
        target_stream, fields = self._xadd_entry(request, priority)
        kwargs = self._xadd_kwargs()
        try:
            await self._retry_write(
                lambda: self._redis.xadd(target_stream, fields, **kwargs), "XADD"
            )
            return True
        except Exception as e:
            self.logger.error(f"XADD failed: {e}")
            return False

    def _xadd_entry(self, request, priority: int) -> Tuple[str, Dict[str, Any]]:
        """序列化请求，返回 ``(目标 Stream, 消息字段)``"""
        data = self._serialize_request(request)
        # 选择目标 Stream（优先级关闭时一律走主 Stream）
        target_stream = (
            self._high_stream
            if (self._priority_enabled and priority <= -self.high_priority_threshold)
            else self._stream
        )
        fields = {
            "data": data,
            "priority": str(priority),
            "enqueued_at": str(time.time()),
            "retry_count": "0",
        }
        return target_stream, fields

    def _xadd_kwargs(self) -> Dict[str, Any]:
        if self._main_stream_maxlen:
            return {"maxlen": self._main_stream_maxlen, "approximate": True}
        return {}

    async def _put_many(self, items: Sequence[Tuple[Any, int]]) -> List[bool]:
        """一次 pipeline 入队多个请求（PERF-02，框架内部：种子按批入队），返回逐条是否成功。

        每条 XADD 与 :meth:`put` 相同（目标 Stream、字段、MAXLEN）；整批遇到 Redis 错误时按
        ``_WRITE_RETRY_DELAYS`` 重试整批（极端情况下已执行的部分重复入队，至少一次语义），
        仍失败则全部返回 False，由调度器按单个入队失败处理（STAB-01：后端不可达时等待恢复后重试）。
        序列化失败的请求单独返回 False。
        """
        self._ensure_connected()
        results = [False] * len(items)
        entries: List[Tuple[int, str, Dict[str, Any]]] = []
        for index, (request, priority) in enumerate(items):
            try:
                stream, fields = self._xadd_entry(request, priority)
            except Exception as e:
                self.logger.error(f"XADD failed (serialize): {e}")
                continue
            entries.append((index, stream, fields))
        if not entries:
            return results
        kwargs = self._xadd_kwargs()

        async def op() -> List[Any]:
            pipe = self._redis.pipeline(transaction=False)
            for _, stream, fields in entries:
                pipe.xadd(stream, fields, **kwargs)
            return list(await pipe.execute(raise_on_error=False))

        try:
            replies = await self._retry_write(op, "XADD pipeline")
        except Exception as e:
            self.logger.error(f"XADD failed ({len(entries)} requests): {e}")
            return results
        for (index, _, _), reply in zip(entries, replies):
            if isinstance(reply, Exception):
                self.logger.error(f"XADD failed: {reply}")
            else:
                results[index] = True
        return results

    async def _retry_write(self, op: Callable[[], Awaitable[Any]], what: str) -> Any:
        """执行一次 Redis 写操作，出错时按 ``_WRITE_RETRY_DELAYS`` 重试（SCN-C-07）；最终失败原样上抛。

        XADD 重试的代价是极端情况下重复入队（服务端已执行但客户端未收到回复）——至少一次语义下
        可接受；ACK（XACK + XDEL）是幂等的。
        """
        for delay in _WRITE_RETRY_DELAYS:
            try:
                return await op()
            except Exception as e:
                self.logger.debug("%s failed, retrying in %.1fs: %s", what, delay, e)
                await asyncio.sleep(delay)
        return await op()

    async def get(
        self, consumer_name: Optional[str] = None, timeout: float = 0.01
    ) -> Optional[Any]:
        """
        非阻塞出队（兼容 IQueue.get API）。

        timeout 为 0 或负数时完全非阻塞。读超时返回 None；Redis 连接类错误抛
        :class:`QueueBackendUnavailable`（UTILA-B19，``get_blocking`` / ``get_with_receipt`` 同）。
        """
        self._ensure_connected()
        consumer = consumer_name or self._consumer_name
        block = int(timeout * 1000) if timeout and timeout > 0 else None

        msgs = await self._read_or_raise(consumer, count=1, block=block)
        try:
            if not msgs:
                return None
            if await self._quarantine_if_legacy(msgs[0]):
                return None

            return self._parse_message(msgs[0])
        except Exception as e:
            self.logger.debug(f"Stream get failed: {e}")
            return None

    async def try_get(self) -> Optional[Any]:
        """不阻塞出队（QUE-10）：此前 ``QueueManager.get`` 每次以 BLOCK 10ms 读取，空队列时白等"""
        return await self.get(timeout=0)

    async def get_blocking(self, timeout: float = 30.0) -> Optional[Any]:
        """
        阻塞出队（分布式模式专用）。

        默认超时 30s。
        """
        self._ensure_connected()
        consumer = self._consumer_name
        block = int(timeout * 1000)

        msgs = await self._read_or_raise(consumer, count=1, block=block)
        try:
            if not msgs:
                return None
            if await self._quarantine_if_legacy(msgs[0]):
                return None

            return self._parse_message(msgs[0])
        except Exception as e:
            self.logger.debug(f"Blocking get failed: {e}")
            return None

    #: 支持 ``get_with_receipt(qualified=True)``：回执带流名（QueueManager 使用）
    supports_qualified_receipt = True

    async def get_with_receipt(
        self, timeout: float = 30.0, *, qualified: bool = False
    ) -> Optional[Tuple[Optional[Any], Optional[str]]]:
        """
        带 ACK 语义的出队。

        返回 (request, receipt)，用于后续 ack/nack。receipt 默认为消息 ID（1.7 起的行为）；
        ``qualified=True`` 时为 ``"<流名>|<消息 ID>"``，跨进程 / 重启后也能定位到正确的流（QUE-05）。
        ``ack`` / ``nack`` 两种形式都接受。

        Returns:
            (Request, receipt) 或 None
        """
        self._ensure_connected()
        consumer = self._consumer_name
        block = int(timeout * 1000)

        msgs = await self._read_or_raise(consumer, count=1, block=block)
        try:
            if not msgs:
                return None
            if await self._quarantine_if_legacy(msgs[0]):
                return None

            request, message_id = self._parse_message_with_id(msgs[0])
            if message_id is None or not qualified:
                return (request, message_id)
            stream = msgs[0][0]
            stream_key = stream.decode("utf-8") if isinstance(stream, bytes) else stream
            return (request, self._make_receipt(stream_key, message_id))
        except Exception as e:
            self.logger.debug(f"get_with_receipt failed: {e}")
            return None

    # -------------------------------
    # ACK / NACK
    # -------------------------------

    async def ack(self, message_id: str) -> bool:
        """
        原子性地 XACK + XDEL，消除两条命令之间的崩溃窗口。

        返回是否确认了一条 pending 消息。Redis 出错时重试，仍失败则抛
        :class:`QueueBackendUnavailable`（SCN-C-07：此前返回 False 静默吞掉，消息卡在 PEL、
        ``scheduler/ack_failure_count`` 也不计数）。
        """
        self._ensure_connected()
        stream, message_id = self._resolve_receipt(message_id)
        lua = (
            "local acked = redis.call('XACK', KEYS[1], ARGV[1], ARGV[2]) "
            "if acked > 0 then redis.call('XDEL', KEYS[1], ARGV[2]) end "
            "return tostring(acked)"
        )
        try:
            result = await self._retry_write(
                lambda: self._eval(lua, [stream], [self._group_name, message_id]),
                "ACK",
            )
        except Exception as e:
            self.logger.error(f"Atomic ACK failed for {message_id}: {e}")
            raise QueueBackendUnavailable(f"Stream ACK failed: {e}") from e
        return bool(result) and int(result) > 0

    async def nack(
        self,
        message_id: str,
        error: Optional[str] = None,
        result: TaskResult = TaskResult.RETRY,
    ) -> bool:
        """
        NACK 处理失败的消息。

        根据 result 类型：
        - RETRY: 重新 XADD 入队（增加重试计数）
        - DEAD_LETTER: 转入失败 Stream
        - ACK (for errors): 直接 XACK（终态错误）
        """
        self._ensure_connected()

        if result == TaskResult.ACK:
            # 终态错误 → 直接 XACK
            return await self.ack(message_id)

        if result == TaskResult.DEAD_LETTER:
            return await self._escalate_to_dead_letter(message_id, error)

        # RETRY: 重新入队
        return await self._retry_message(message_id, error)

    # -------------------------------
    # 故障恢复
    # -------------------------------

    async def claim_pending(
        self,
        min_idle_ms: Optional[int] = None,
        count: int = 10,
        stream: Optional[str] = None,
    ) -> List[Tuple[str, Any, int]]:
        """
        回收超时未 ACK 的消息。

        Redis 6.2+：使用 XAUTOCLAIM（一步完成）
        Redis 5.0-6.1：使用 XPENDING + XCLAIM（两步）

        Args:
            min_idle_ms: 最小空闲时间（ms），超过此时间的 pending 消息才回收
            count: 一次最多回收数量
            stream: 目标 Stream key（默认 self._stream）

        Returns:
            [(message_id, request, retry_count), ...]
        """
        self._ensure_connected()
        idle_ms = (
            min_idle_ms if min_idle_ms is not None else self._consumer_idle_timeout
        )
        target_stream = stream or self._stream

        if self._has_xautoclaim:
            return await self._claim_with_xautoclaim(idle_ms, count, target_stream)
        else:
            return await self._claim_manual(idle_ms, count, target_stream)

    async def claim_stale_pending(self, min_idle_sec: int, count: int = 100) -> int:
        """
        主动扫描并回收所有 Stream 的 stale pending 消息（分布式 idle 期间调用）。

        双层回收策略的「主动扫描」层：
        - 被动层：FailoverManager 心跳检测崩溃 Worker → 回收其 consumer 的 PEL
        - 主动层（本方法）：idle Worker 定期扫描 stale 消息 → 重新入队

        只回收**不属于存活 Worker** 的 consumer 的消息（CLU-05，[08 B5]）：注入了
        存活检查器（:meth:`set_live_consumer_checker`，分布式模式由 ClusterNode 按注册表
        心跳提供）时，跳过仍在心跳的 Worker 的 consumer——单任务处理很慢（如浏览器渲染
        >120s）但活着的 Worker，其任务不会被重复执行；检查器查询失败时本轮不回收。
        未注入检查器时与旧行为一致：所有 consumer 的 stale 消息都回收。

        与 claim_pending 的区别：
        - claim_pending: 仅 XCLAIM 转移所有权到当前 consumer，不重新入队
        - claim_stale_pending: XCLAIM + 重新入队（同一个 Lua 原子完成），
          重新入队后任何 Worker 可通过 XREADGROUP 消费

        Args:
            min_idle_sec: 消息 idle 时间阈值（秒），超过此值视为 stale
            count: 每次扫描每个 Stream 最多回收的消息数

        Returns:
            成功重新入队的消息总数（含进死信的）
        """
        self._ensure_connected()
        min_idle_ms = max(min_idle_sec * 1000, 1)
        skip_consumer: Optional[Callable[[str], bool]] = None
        checker = getattr(self, '_live_consumer_checker', None)
        if checker is not None:
            try:
                skip_consumer = await checker()
            except Exception as e:
                # 无法判断谁还活着时宁可本轮不回收（下一轮再扫），也不抢存活 Worker 的任务
                self.logger.warning(
                    f"Live consumer lookup failed, skipping stale pending scan: {e}"
                )
                return 0

        # queue/xclaim/recovered_total 计数由调用方（engine_distributed）记录（QUE-12 删除恒为 None 的 _resolve_stats）
        return await self.recover_pending(
            min_idle_ms=min_idle_ms,
            count=count,
            skip_consumer=skip_consumer,
            reason="stale",
        )

    def set_live_consumer_checker(self, checker: Optional[LiveConsumerChecker]) -> None:
        """注入存活 consumer 检查器（CLU-05）。

        ``checker()`` 返回 ``is_live(consumer_name) -> bool``（返回 None 表示不区分）；
        :meth:`claim_stale_pending` 每轮调用一次，跳过存活 consumer 的消息。传 None 取消。
        """
        self._live_consumer_checker = checker

    async def recover_pending(
        self,
        *,
        min_idle_ms: int,
        count: int = 100,
        consumers: Optional[Iterable[str]] = None,
        skip_consumer: Optional[Callable[[str], bool]] = None,
        reason: str = "stale",
        origin: Optional[str] = None,
        streams: Optional[Iterable[str]] = None,
    ) -> int:
        """回收 pending 消息并原子重新入队——failover、主动扫描、启动孤儿回收共用的唯一实现（CLU-05）。

        1. XPENDING 列出候选（``consumers`` 非 None 时只列这些 consumer 的 PEL，
           否则列全部、再按 ``skip_consumer`` 排除）；idle 不足 ``min_idle_ms`` 的跳过；
        2. 对每条候选在一个 Lua 中 XCLAIM（带 min-idle）+ XACK/XDEL + XADD（retry_count+1），
           超过 ``delivery_count_limit`` 进死信。

        不使用 XAUTOCLAIM：它跨所有 consumer 回收，无法按 consumer 过滤（[08 B5]）。

        Args:
            min_idle_ms: 消息最小 idle（ms）
            count: 每个 Stream 最多回收的消息数
            consumers: 只回收这些 consumer 的消息（failover：死亡 worker 的 consumer）
            skip_consumer: 返回 True 的 consumer 跳过（主动扫描：存活 worker 的 consumer）
            reason: 回收原因（orphan / stale / failover）
            origin: 来源 worker id（写入重新入队消息的 ``failover_from``）
            streams: 目标 Stream（默认高优 + 普通）

        Returns:
            重新入队（含进死信）的消息数
        """
        self._ensure_connected()
        consumer_list: Optional[List[str]] = None
        if consumers is not None:
            consumer_list = [c for c in dict.fromkeys(consumers) if c]
            if not consumer_list:
                return 0
        targets = list(
            dict.fromkeys(
                streams if streams is not None else [self._high_stream, self._stream]
            )
        )
        total = 0
        for stream in targets:
            try:
                candidates = await self._pending_candidates(
                    stream, min_idle_ms, count, consumer_list, skip_consumer
                )
                for msg_id in candidates:
                    action = await self._reenqueue_claimed_message(
                        stream,
                        msg_id,
                        reason=reason,
                        claim_min_idle_ms=min_idle_ms,
                        origin=origin,
                    )
                    if action >= 0:
                        total += 1
            except Exception as e:
                self.logger.warning(
                    f"Failed to recover {reason} pending on {stream}: {e}"
                )
        return total

    #: XPENDING 每页条数与单次扫描上限（存活 consumer 的在途消息很多时防止无界翻页）
    _PENDING_PAGE_SIZE = 100
    _PENDING_SCAN_LIMIT = 5000

    async def _pending_candidates(
        self,
        stream: str,
        min_idle_ms: int,
        count: int,
        consumers: Optional[List[str]],
        skip_consumer: Optional[Callable[[str], bool]],
    ) -> List[str]:
        """XPENDING 扩展形式翻页，返回待回收的消息 ID（idle 在 Python 侧过滤，兼容 Redis 5.0）"""
        out: List[str] = []
        page_size = self._PENDING_PAGE_SIZE
        scanned = 0
        scan_limit = max(self._PENDING_SCAN_LIMIT, count)
        targets: List[Optional[str]] = (
            list(consumers) if consumers is not None else [None]
        )
        for consumer in targets:
            start = '-'
            while len(out) < count and scanned < scan_limit:
                page = await self._redis.xpending_range(
                    stream,
                    self._group_name,
                    start,
                    '+',
                    page_size,
                    consumername=consumer,
                )
                if not page:
                    break
                scanned += len(page)
                for entry in page:
                    if consumer is None and skip_consumer is not None:
                        if skip_consumer(_as_str(entry.get('consumer', ''))):
                            continue
                    if int(entry.get('time_since_delivered') or 0) < min_idle_ms:
                        continue
                    out.append(_as_str(entry['message_id']))
                    if len(out) >= count:
                        break
                if len(page) < page_size:
                    break
                start = _next_stream_id(page[-1]['message_id'])
        return out

    async def pending_info(self) -> Dict[str, Any]:
        """查询 Pending 状态"""
        self._ensure_connected()
        try:
            count = await get_pending_count(self._redis, self._stream, self._group_name)
            return {"pending": count, "total": count}
        except Exception:
            return {"pending": 0, "total": 0}

    # -------------------------------
    # 队列状态
    # -------------------------------

    async def size(self) -> int:
        """获取队列历史消息总数（用于监控，不用于 idle 判断）

        注意：Stream 消费后消息不会自动删除，仅 maxlen 裁剪。
        因此 size() 返回的是历史消息数，不是"待消费数"。
        idle/empty 判断请使用 empty()。
        """
        self._ensure_connected()
        total = 0
        try:
            streams = {self._stream, self._high_stream}
            for stream in streams:
                try:
                    info = await self._redis.xinfo_stream(stream)
                    total += info.get("length", 0)
                except Exception as e:
                    self.logger.debug("Suppressed exception: %s", e)
            return total
        except Exception:
            return 0

    async def backlog(self) -> int:
        """待消费消息数：各 Stream 的 XLEN 减去已投递未 ACK（pending）的数量。

        ACK、重试、死信、回收时都会 XDEL 原消息，因此 XLEN = 未投递 + 在途；
        减去 pending 即"还没被任何 worker 取走的"消息数，与 ZSET 的 size() 语义一致，
        供 QueueManager 的硬上限与背压使用（QUE-B32）。
        """
        self._ensure_connected()
        total = 0
        for stream in {self._stream, self._high_stream}:
            try:
                length = await self._redis.xlen(stream)
            except Exception as e:  # Stream 尚未创建或连接异常：按 0 计
                self.logger.debug("backlog: xlen(%s) failed: %s", stream, e)
                length = 0
            if not length:
                continue
            pending = 0
            try:
                summary = await self._redis.xpending(stream, self._group_name)
                if isinstance(summary, dict):
                    pending = int(summary.get('pending') or 0)
                elif summary:
                    pending = int(summary[0] or 0)
            except Exception as e:
                self.logger.debug("Suppressed exception: %s", e)
            total += max(0, int(length or 0) - pending)
        return total

    async def empty(self) -> bool:
        """检查队列是否真正空闲（无可消费消息 + 无 Pending 未 ACK）

        Stream 语义下，"空" 必须同时满足：
          1. Consumer Group 的 pending == 0（没有拿到但未 ACK 的消息）
          2. last-delivered-id >= last-generated-id（消费进度已经追上最新）
             即 last-delivered-id 之后没有新消息
        """
        self._ensure_connected()
        try:
            streams = {self._stream, self._high_stream}
            for stream in streams:
                try:
                    # 获取 stream 的最新消息 ID
                    stream_info = await self._redis.xinfo_stream(stream)
                    last_gen = stream_info.get('last-generated-id')
                    groups = await self._redis.xinfo_groups(stream)
                    for g in groups:
                        pending = g.get('pending', 0)
                        if pending and pending > 0:
                            return False
                        last_delivered = g.get('last-delivered-id')
                        if last_gen and last_delivered:
                            # 比较 ID：如果 last-delivered < last-generated，还有新消息未消费
                            # 必须按 (ms, seq) 数值比较，字符串比较会把 '5-9' 判为大于 '5-10'（QUE-B6）
                            if _stream_id_tuple(last_delivered) < _stream_id_tuple(
                                last_gen
                            ):
                                return False
                except Exception as e:
                    self.logger.debug("Suppressed exception: %s", e)
            return True
        except Exception:
            # 异常时保守兜底：认为不空，避免误判导致提前退出
            return False

    # ============================
    # 内部方法
    # ============================

    def _ensure_connected(self):
        """确保已连接到 Redis"""
        if not self._connected or not self._redis:
            raise RuntimeError("Stream queue not connected. Call connect() first.")

    def _generate_consumer_name(self) -> str:
        """生成 Consumer 名称"""
        import socket
        import os

        host = socket.gethostname()
        pid = os.getpid()
        uid = uuid.uuid4().hex[:8]
        return f"worker-{host}-{pid}-{uid}"

    # 不再使用 _REQUEST_DEFAULTS 硬编码默认值表
    # 原因：维护默认值表容易与 Request.__init__ 不同步，曾导致 encoding 乱码 bug
    # 现在改为：仅跳过 None/空值字段，反序列化时由 Request.from_dict() 自行补全默认值

    def _serialize_request(self, request) -> bytes:
        """序列化 Request 对象"""
        try:
            from crawlo.utils.request.request_serializer import RequestSerializer

            serializer = RequestSerializer(
                serialization_format=self._serialization_format
            )

            if self._stream_compact:
                data = self._compact_request_dict(request)
            else:
                data = serializer.prepare_for_serialization(request)

            if self._serialization_format == "json":
                return json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
            return msgpack.packb(data, default=str, use_bin_type=True)
        except Exception as e:
            self.logger.error(f"Serialization failed: {e}")
            fallback = (
                self._compact_request_dict(request)
                if self._stream_compact
                else request.to_dict()
            )
            if self._serialization_format == "json":
                return json.dumps(fallback, ensure_ascii=False, default=str).encode(
                    "utf-8"
                )
            return msgpack.packb(fallback, default=str, use_bin_type=True)

    def _compact_request_dict(self, request) -> dict:
        """
        精简序列化：只存储非默认值字段，节省 Redis 内存。

        核心策略：
        - 保留 priority：出队只解析载荷，不读消息字段（此前跳过导致优先级归 0，QUE-B30）
        - 跳过 None/空容器/空字符串
        - 跳过与 Request.from_dict() 默认值相同的字段
        - 注意：encoding 不在默认值表中，因为其默认值是 None（自动检测），
          必须保留为 None 时跳过、非 None 时存储

        反序列化时由 Request.from_dict() 自动补全缺失字段的默认值。
        """
        from crawlo.utils.request.request_serializer import RequestSerializer

        serializer = RequestSerializer(serialization_format=self._serialization_format)
        full = serializer.prepare_for_serialization(request)

        # 与 Request.from_dict() 中的默认值保持一致
        # 注意：encoding 不在此表中！其默认值 None 表示"自动检测"，
        # 而非某个具体编码值，跳过 None 后 from_dict 会正确补全
        _SKIP_DEFAULTS = {
            'method': 'GET',
            'dont_filter': False,
            'allow_redirects': True,
            'verify': True,
            'use_dynamic_loader': False,
        }

        compact = {}
        for key, value in full.items():
            # headers / cookies 必须保留：中间件只补默认请求头，用户显式设置的
            # Authorization、Referer、Cookie 等此前在精简格式中被丢弃（空容器仍由下方规则跳过）
            # 跳过值为 None 的字段（encoding=None、body=None 等）
            if value is None:
                continue
            # 跳过空容器
            if isinstance(value, (dict, list)) and len(value) == 0:
                continue
            # 跳过空字符串
            if isinstance(value, str) and value == '':
                continue
            # 跳过与 from_dict() 默认值相同的字段
            if key in _SKIP_DEFAULTS and value == _SKIP_DEFAULTS[key]:
                continue
            compact[key] = value

        return compact

    @property
    def legacy_stream(self) -> str:
        """旧 pickle 数据隔离 Stream key"""
        return self._legacy_stream

    async def _quarantine_if_legacy(self, stream_msg) -> bool:
        """读到旧版 pickle 消息时移入隔离 Stream 并从原 Stream 摘除。

        不解析（安全）、不丢弃（等待迁移）。返回 True 表示已隔离、调用方应跳过。
        """
        stream, messages = stream_msg
        if not messages:
            return False
        msg_id_raw, fields = messages[0]
        if not is_legacy_pickle(fields.get(b"data")):
            return False

        stream_key = stream.decode("utf-8") if isinstance(stream, bytes) else stream
        message_id = (
            msg_id_raw.decode("utf-8")
            if isinstance(msg_id_raw, bytes)
            else str(msg_id_raw)
        )
        legacy_fields = dict(fields)
        legacy_fields[b"source_stream"] = stream_key.encode("utf-8")
        try:
            await self._redis.xadd(self._legacy_stream, legacy_fields)
            # 原子 XACK + XDEL：先写隔离区再摘除，崩溃时最多重复隔离、不会丢失
            lua = (
                "redis.call('XACK', KEYS[1], ARGV[1], ARGV[2]) "
                "return redis.call('XDEL', KEYS[1], ARGV[2])"
            )
            await self._eval(lua, [stream_key], [self._group_name, message_id])
        except Exception as e:
            self.logger.error(f"Failed to quarantine legacy message {message_id}: {e}")
            return True

        self._legacy_count = getattr(self, '_legacy_count', 0) + 1
        if self._legacy_count == 1:
            self.logger.error(legacy_queue_hint(self.project_name, self.spider_name))
        return True

    def _deserialize_request(self, raw: bytes, message_priority=None):
        """反序列化 Request。

        message_priority：消息字段中的内部优先级。1.7.x 精简格式的载荷不含 priority，
        此时用它回填（QUE-B30，1.7 → 1.8 数据兼容）。
        """
        try:
            data = self._decode_payload(raw)

            if isinstance(data, dict):
                if 'priority' not in data and message_priority is not None:
                    try:
                        # from_dict 接收用户优先级（内部值取反）
                        data['priority'] = -int(float(message_priority))
                    except (TypeError, ValueError):
                        pass
                if self._stream_compact:
                    data = self._expand_compact_dict(data)
                from crawlo import Request

                return Request.from_dict(data)
            return None
        except Exception as e:
            self.logger.error(f"Deserialization failed: {e}")
            return None

    def _decode_payload(self, raw: bytes) -> Any:
        """按配置格式解码；失败时回退另一种格式（QUE-B29：类默认 msgpack 与配置默认 json
        不一致时，混用生产/消费的消息仍可解码）。两种都失败则抛出首个异常。"""

        def _json(b: bytes) -> Any:
            return json.loads(b.decode("utf-8"))

        def _msgpack(b: bytes) -> Any:
            return msgpack.unpackb(b, raw=False, strict_map_key=False)

        primary, fallback = (
            (_json, _msgpack)
            if self._serialization_format == "json"
            else (_msgpack, _json)
        )
        try:
            return primary(raw)
        except Exception as first:
            try:
                return fallback(raw)
            except Exception:
                raise first from None

    def _expand_compact_dict(self, data: dict) -> dict:
        """将精简 dict 还原为完整 dict（由 Request.from_dict() 补全默认值）"""
        # Request.from_dict() 已为所有缺失字段提供正确的默认值：
        # method='GET', dont_filter=False, allow_redirects=True, verify=True,
        # encoding=None（自动检测）, use_dynamic_loader=False 等
        # 无需手动补全，直接返回即可
        data.setdefault('method', 'GET')  # 仅做保底，from_dict 也会处理
        return data

    async def _read_or_raise(
        self, consumer: str, count: int = 1, block: Optional[int] = None
    ) -> Optional[List[Any]]:
        """出队读取并对错误分类（UTILA-B19）。

        - 读超时：返回 None（确实没有读到消息，与"队列空"同义）；
        - NOGROUP（Redis 重启未持久化 / 流被删除导致消费组消失）：重建消费组后返回 None；
        - 其余错误（连接断开、认证失败等）：抛 :class:`QueueBackendUnavailable`，
          调用方据此重试退避，而不是当作"队列空"（此前一律吞掉返回 None，
          分布式 worker 会在 Redis 故障期间累计空闲并提前退出）。
        """
        try:
            return await self._read(consumer, count=count, block=block)
        except Exception as e:
            if is_read_timeout(e):
                self.logger.debug("Stream read timed out: %s", e)
                return None
            if "NOGROUP" in str(e):
                self.logger.warning(
                    "Consumer group missing on stream read, recreating: %s", e
                )
                try:
                    await self._ensure_consumer_groups()
                except Exception as group_error:
                    raise QueueBackendUnavailable(
                        f"Redis Stream consumer group recreate failed: {group_error}"
                    ) from group_error
                return None
            raise QueueBackendUnavailable(f"Redis Stream read failed: {e}") from e

    async def _read(
        self, consumer: str, count: int = 1, block: Optional[int] = None
    ) -> Optional[List[Any]]:
        """
        Stream 读取：高优流优先，普通流兜底。

        非 Cluster 且启用双流时（QUE-05）：先对高优流做一次不阻塞读取，有消息即返回；
        高优流为空时两个流合读并阻塞等待——此前每次出队都先对高优流阻塞 10ms
        （高优流为空时每次白等 10ms，[03 B10]）。合读时两个流可能同时各返回一条，
        多出的放入本地缓冲，下次出队直接返回（已投递给本 consumer，异常退出时由 XCLAIM 回收）。

        Cluster 下两个流不在同一 slot，仍分两次读取。
        单次阻塞不超过 _MAX_BLOCK_MS（须短于 socket_timeout，见模块顶部说明）。
        """
        buffer = getattr(self, "_read_buffer", None)
        if buffer is None:  # 兼容绕过 __init__ 构造的实例
            buffer = self._read_buffer = deque()
        if buffer:
            stream_key, message = buffer.popleft()
            return [(stream_key, [message])]
        if block and block > _MAX_BLOCK_MS:
            block = _MAX_BLOCK_MS
        budget = getattr(self, "_read_budget", None)
        if budget:
            return await self._read_batch(consumer, max(1, int(budget)), block, buffer)
        dual = self._priority_enabled and self._high_stream != self._stream
        if dual and not self._is_cluster:
            try:
                # 1) 高优流不阻塞读一次：有高优消息时它总在普通消息之前出队
                high = await self._redis.xreadgroup(
                    self._group_name, consumer, {self._high_stream: ">"}, count=count
                )
                if high and high[0][1]:
                    return high
                # 2) 高优流为空：两个流合读并阻塞等待（任一流来消息即返回）
                kwargs = {"count": count}
                if block and block > 0:
                    kwargs["block"] = block
                result = await self._redis.xreadgroup(
                    self._group_name,
                    consumer,
                    {self._high_stream: ">", self._stream: ">"},
                    **kwargs,
                )
            except Exception as e:
                if is_read_timeout(e):
                    self.logger.debug("Stream read timed out: %s", e)
                    return None
                raise
            messages = [
                (stream_key, message)
                for stream_key, stream_messages in (result or [])
                for message in (stream_messages or [])
            ]
            if not messages:
                return None
            buffer.extend(messages[1:])
            stream_key, message = messages[0]
            return [(stream_key, [message])]

        if dual:
            try:
                high_msgs = await stream_read(
                    self._redis,
                    self._group_name,
                    consumer,
                    self._high_stream,
                    count=count,
                    block=10,
                    cluster_mode=self._is_cluster,
                )
                if high_msgs:
                    return high_msgs
            except Exception as e:
                # 读超时 stream_read 已返回 None；其余错误（连接断开等）上抛，不当作"高优流为空"
                if not is_read_timeout(e):
                    raise
                self.logger.debug("Stream read timed out: %s", e)

        return await stream_read(
            self._redis,
            self._group_name,
            consumer,
            self._stream,
            count=count,
            block=block,
            cluster_mode=self._is_cluster,
        )

    async def _read_batch(
        self, consumer: str, budget: int, block: Optional[int], buffer: deque
    ) -> Optional[List[Any]]:
        """批量读取（PERF-04）：一次最多读 ``budget`` 条，返回第一条，其余放入本地缓冲。

        ``budget`` 由新运行时的分布式派发循环按就绪窗口空位给出（SCN-C-02 / STAB-08），
        读到的消息全部进入本 consumer 的 PEL，因此任何情况下读到的条数都不超过 ``budget``
        （双流阻塞读取时每个流读 ``budget // 2`` 条；``budget`` 为 1 时沿用原有读法，
        双流同时有消息可能多 1 条）。

        - 非阻塞读取：高优流先读，没有高优消息时只读普通流（不再两个流合读）；
        - 阻塞读取（``budget`` ≥ 2）：两个流合读一次（不再先单独读一次高优流），
          读到的高优消息排在缓冲前面；
        - 没有读满（流已读空）时记下退避时刻：此后短时间内的非阻塞读取直接返回 None，
          调用方（主循环）随即转入阻塞读取等待新消息，省去必然落空的空轮询。

        缓冲中的消息在关闭时不 ACK：留在 PEL 中，由回收机制（存活检查 / 空闲超时）重新投递。
        """
        now = time.monotonic()
        if not block and now < getattr(self, "_empty_until", 0.0):
            return None
        dual = self._priority_enabled and self._high_stream != self._stream
        group = self._group_name
        requested = budget
        # 只读了高优流（读到了高优消息）：普通流是否读空未知，不算读空
        high_only = False
        try:
            if dual and not self._is_cluster:
                if block and block > 0 and budget >= 2:
                    requested = budget // 2
                    result = await self._redis.xreadgroup(
                        group,
                        consumer,
                        {self._high_stream: ">", self._stream: ">"},
                        count=requested,
                        block=block,
                    )
                else:
                    result = await self._redis.xreadgroup(
                        group, consumer, {self._high_stream: ">"}, count=budget
                    )
                    high_only = bool(result and result[0][1])
                    if not high_only:
                        if block and block > 0:
                            # budget == 1 的阻塞读取：两个流合读并阻塞（任一流来消息即返回）
                            streams = {self._high_stream: ">", self._stream: ">"}
                            result = await self._redis.xreadgroup(
                                group, consumer, streams, count=budget, block=block
                            )
                        else:
                            result = await self._redis.xreadgroup(
                                group, consumer, {self._stream: ">"}, count=budget
                            )
            elif dual:
                # Cluster：两个流不在同一 slot，分两次读取（stream_read 已把读超时当作无消息）
                result = await stream_read(
                    self._redis,
                    group,
                    consumer,
                    self._high_stream,
                    count=budget,
                    block=10,
                    cluster_mode=True,
                )
                high_only = bool(result)
                if not high_only:
                    result = await stream_read(
                        self._redis,
                        group,
                        consumer,
                        self._stream,
                        count=budget,
                        block=block,
                        cluster_mode=True,
                    )
            else:
                result = await stream_read(
                    self._redis,
                    group,
                    consumer,
                    self._stream,
                    count=budget,
                    block=block,
                    cluster_mode=self._is_cluster,
                )
        except Exception as e:
            if is_read_timeout(e):
                self.logger.debug("Stream read timed out: %s", e)
                return None
            raise
        messages = [
            (stream_key, message)
            for stream_key, stream_messages in (result or [])
            for message in (stream_messages or [])
        ]
        if not high_only and len(messages) < requested:
            # 流已读空：之后的非阻塞读取暂停一小段时间（连续读空时加倍，有上限）
            streak = 0 if messages else getattr(self, "_empty_streak", 0) + 1
            self._empty_streak = streak
            self._empty_until = time.monotonic() + min(
                _EMPTY_READ_BACKOFF_MAX,
                _EMPTY_READ_BACKOFF_MIN * (2 ** min(max(streak - 1, 0), 5)),
            )
        else:
            self._empty_streak = 0
            self._empty_until = 0.0
        if not messages:
            return None
        if dual and len(messages) > 1:
            high = self._high_stream
            # 稳定排序：高优在前
            messages.sort(key=lambda item: _as_str(item[0]) != high)
        buffer.extend(messages[1:])
        stream_key, message = messages[0]
        return [(stream_key, [message])]

    def _parse_message(self, stream_msg: Tuple[Any, Any]) -> Optional[Any]:
        """解析 XREADGROUP 返回的消息（返回 Request，并在 meta 中注入 message_id 用于 ACK）"""
        stream, messages = stream_msg
        if not messages:
            return None
        msg_id_raw, fields = messages[0]
        message_id = (
            msg_id_raw.decode("utf-8")
            if isinstance(msg_id_raw, bytes)
            else str(msg_id_raw)
        )
        raw_data = fields.get(b"data")
        if raw_data:
            request = self._deserialize_request(raw_data, fields.get(b"priority"))
            stream_key = stream.decode("utf-8") if isinstance(stream, bytes) else stream
            # 注入 message_id 到 meta，使 ACK/NACK 可用
            if request and hasattr(request, "meta"):
                request.meta["__stream_message_id"] = message_id
                retry_count = int(fields.get(b"retry_count", b"0"))
                request.meta["__stream_retry_count"] = retry_count
                request.meta["__stream"] = stream_key
            # 记录 message_id → stream 映射
            if message_id:
                self._message_stream[message_id] = stream_key
            return request
        return None

    def _parse_message_with_id(
        self, stream_msg: Tuple[Any, Any]
    ) -> Tuple[Optional[Any], Optional[str]]:
        """解析消息，同时返回 Request 和 message_id"""
        stream, messages = stream_msg
        if not messages:
            return (None, None)
        msg_id_raw, fields = messages[0]
        message_id = (
            msg_id_raw.decode("utf-8")
            if isinstance(msg_id_raw, bytes)
            else str(msg_id_raw)
        )
        raw_data = fields.get(b"data")
        request = (
            self._deserialize_request(raw_data, fields.get(b"priority"))
            if raw_data
            else None
        )

        # 获取重试次数
        retry_count = int(fields.get(b"retry_count", b"0"))

        stream_key = stream.decode("utf-8") if isinstance(stream, bytes) else stream

        # 标记重试计数到 meta
        if request and hasattr(request, "meta"):
            request.meta["__stream_message_id"] = message_id
            request.meta["__stream_retry_count"] = retry_count
            request.meta["__stream"] = stream_key

        # 记录 message_id → stream 映射（用于 ACK/NACK 定位正确 Stream）
        self._message_stream[message_id] = stream_key

        return (request, message_id)

    async def _retry_message(
        self, message_id: str, error: Optional[str] = None
    ) -> bool:
        """
        原子重试：读取原消息 → XACK+XDEL → XADD 重新入队（Lua 在 Redis 服务端原子执行）。

        Lua 执行失败时**不再退回 ACK**（此前会丢任务，[03 B21]）：消息保持未确认，
        由 XCLAIM / 孤儿回收重新投递。
        """
        stream, message_id = self._resolve_receipt(message_id)
        lua_retry = (
            "local msgs = redis.call('XRANGE', KEYS[1], ARGV[1], ARGV[1], 'COUNT', 1) "
            "if #msgs == 0 then return {-1, 0} end "
            "local flat = msgs[1][2] "
            "local fields = {} "
            "for i = 1, #flat, 2 do fields[flat[i]] = flat[i + 1] end "
            "local retry_count = 1 "
            "if fields['retry_count'] then retry_count = tonumber(fields['retry_count']) + 1 end "
            "if retry_count >= tonumber(ARGV[5]) then "
            "  return {0, retry_count} "
            "end "
            "redis.call('XACK', KEYS[1], ARGV[2], ARGV[1]) "
            "redis.call('XDEL', KEYS[1], ARGV[1]) "
            "fields['retry_count'] = tostring(retry_count) "
            "fields['last_error'] = ARGV[3] "
            "fields['reenqueued_at'] = ARGV[4] "
            "local nf = {} "
            "for k, v in pairs(fields) do nf[#nf + 1] = k; nf[#nf + 1] = v end "
            "if tonumber(ARGV[6]) > 0 then redis.call('XADD', KEYS[1], 'MAXLEN', '~', tonumber(ARGV[6]), '*', unpack(nf)) "
            "else redis.call('XADD', KEYS[1], '*', unpack(nf)) end "
            "return {1, retry_count}"
        )
        try:
            result = await self._eval(
                lua_retry,
                [stream],
                [
                    message_id,
                    self._group_name,
                    (error or "unknown"),
                    str(time.time()),
                    str(self._delivery_count_limit),
                    str(self._main_stream_maxlen),
                ],
            )
        except Exception as e:
            self.logger.warning(
                f"Atomic retry failed for {message_id}, leaving it pending for recovery: {e}"
            )
            return False
        if not result:
            return False
        action = int(result[0])
        if action == -1:
            return False
        if action == 0:
            return await self._escalate_to_dead_letter(
                self._make_receipt(stream, message_id), error
            )
        return True

    # 死信：XACK + XDEL + 写入死信流在同一个 Lua 中完成（QUE-05，修 [03 B21] 的崩溃窗口）。
    # Redis Cluster 下主流与死信流不在同一 slot，退回"Lua 摘除 + Python 写入"。
    _LUA_DEAD_LETTER = (
        "local msgs = redis.call('XRANGE', KEYS[1], ARGV[1], ARGV[1], 'COUNT', 1) "
        "if #msgs == 0 then return nil end "
        "redis.call('XACK', KEYS[1], ARGV[2], ARGV[1]) "
        "redis.call('XDEL', KEYS[1], ARGV[1]) "
        "local flat = msgs[1][2] "
        "local nf = {}; local rc = '0' "
        "for i = 1, #flat, 2 do "
        "  if flat[i] == 'retry_count' then rc = flat[i + 1] "
        "  else nf[#nf + 1] = flat[i]; nf[#nf + 1] = flat[i + 1] end "
        "end "
        "nf[#nf + 1] = 'original_message_id'; nf[#nf + 1] = ARGV[1] "
        "nf[#nf + 1] = 'dead_at'; nf[#nf + 1] = ARGV[3] "
        "nf[#nf + 1] = 'dead_reason'; nf[#nf + 1] = ARGV[4] "
        "if ARGV[6] and ARGV[6] ~= '' then rc = ARGV[6] end "
        "nf[#nf + 1] = 'retry_count'; nf[#nf + 1] = rc "
        "redis.call('XADD', KEYS[2], 'MAXLEN', '~', tonumber(ARGV[5]), '*', unpack(nf)) "
        "return rc"
    )

    async def _escalate_to_dead_letter(
        self,
        message_id: str,
        error: Optional[str] = None,
        retry_count: Optional[int] = None,
    ) -> bool:
        """把消息从主流移入死信流"""
        stream, message_id = self._resolve_receipt(message_id)
        reason = error or "max retries exceeded"
        if not self._is_cluster:
            try:
                dead_retry_count = await self._eval(
                    self._LUA_DEAD_LETTER,
                    [stream, self._failed_stream],
                    [
                        message_id,
                        self._group_name,
                        str(time.time()),
                        reason,
                        str(max(1, self._max_length // 10)),
                        "" if retry_count is None else str(retry_count),
                    ],
                )
            except Exception as e:
                self.logger.warning(
                    f"Dead letter escalation failed for {message_id}: {e}"
                )
                return False
            if dead_retry_count is None:
                return False
            if isinstance(dead_retry_count, bytes):
                dead_retry_count = dead_retry_count.decode()
            self.logger.warning(
                f"Message {message_id} escalated to dead letter (retries: {dead_retry_count})"
            )
            return True

        lua_claim = (
            "local msgs = redis.call('XRANGE', KEYS[1], ARGV[1], ARGV[1], 'COUNT', 1) "
            "if #msgs == 0 then return nil end "
            "redis.call('XACK', KEYS[1], ARGV[2], ARGV[1]) "
            "redis.call('XDEL', KEYS[1], ARGV[1]) "
            "local flat = msgs[1][2] "
            "local out = {} "
            "for i = 1, #flat, 2 do out[#out + 1] = flat[i]; out[#out + 1] = flat[i + 1] end "
            "return out"
        )
        try:
            raw_fields = await self._eval(
                lua_claim, [stream], [message_id, self._group_name]
            )
            if raw_fields:
                dead_fields = {}
                retry_count = 0
                it = iter(raw_fields)
                for k in it:
                    v = next(it)
                    k_str = k.decode() if isinstance(k, bytes) else str(k)
                    v_bytes = v if isinstance(v, bytes) else str(v).encode()
                    dead_fields[k_str.encode()] = v_bytes
                    if k_str == 'retry_count':
                        retry_count = int(v_bytes)

                dead_fields[b'original_message_id'] = message_id.encode()
                dead_fields[b'dead_at'] = str(time.time()).encode()
                dead_fields[b'dead_reason'] = reason.encode()
                dead_fields[b'retry_count'] = str(retry_count).encode()

                await self._redis.xadd(
                    self._failed_stream,
                    dead_fields,
                    maxlen=self._max_length // 10,
                    approximate=True,
                )
                self.logger.warning(
                    f"Message {message_id} escalated to dead letter (retries: {retry_count})"
                )
                return True
        except Exception as e:
            self.logger.debug(f"Dead letter escalation failed: {e}")
        return False

    async def _claim_with_xautoclaim(
        self, min_idle_ms: int, count: int, stream: str
    ) -> List[Tuple[str, Any, int]]:
        """使用 XAUTOCLAIM 回收消息（Redis 6.2+）"""
        claimed = []
        try:
            result = await self._redis.xautoclaim(
                stream,
                self._group_name,
                self._consumer_name,
                min_idle_time=min_idle_ms,
                count=count,
            )
            if result:
                # XAUTOCLAIM returns (cursor, messages, [deleted_ids])
                _, messages, _ = result
                for msg in messages:
                    msg_id, fields = msg
                    raw_data = fields.get(b"data")
                    request = (
                        self._deserialize_request(raw_data, fields.get(b"priority"))
                        if raw_data
                        else None
                    )
                    retry_count = int(fields.get(b"retry_count", b"0"))
                    claimed.append((msg_id, request, retry_count))
        except Exception as e:
            self.logger.warning(f"XAUTOCLAIM failed on {stream}: {e}")
        return claimed

    async def _claim_manual(
        self, min_idle_ms: int, count: int, stream: str
    ) -> List[Tuple[str, Any, int]]:
        """手动 XPENDING + XCLAIM（Redis 5.0-6.1 fallback）"""
        claimed = []
        try:
            msgs = await claim_pending_manual(
                self._redis,
                stream,
                self._group_name,
                self._consumer_name,
                min_idle_ms=min_idle_ms,
                batch_size=count,
            )
            for msg_id, fields in msgs:
                raw_data = fields.get(b"data", fields.get("data"))
                request = (
                    self._deserialize_request(raw_data, fields.get(b"priority"))
                    if raw_data
                    else None
                )
                retry_count = int(
                    fields.get(b"retry_count", fields.get("retry_count", b"0"))
                )
                claimed.append((msg_id, request, retry_count))
        except Exception as e:
            self.logger.warning(f"Manual claim failed on {stream}: {e}")
        return claimed


__all__ = [
    "RedisStreamQueue",
]
