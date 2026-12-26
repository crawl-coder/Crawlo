#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""
ClusterNode — 分布式模式下本 Worker 的集群协调（CLU-03，方案 3.8）
==================================================================

合并了 1.x 的 ``ClusterMixin`` 4 个子 Mixin（seed / lifecycle / leader / messaging）、
``core/engine_distributed.py::DistributedCoordinator`` 与 Engine 内联的种子锁代码。
Engine 以组合方式持有（``engine._cluster_node``），双方只经 :class:`EngineHooks` 交互：

- 生命周期：:meth:`ClusterNode.start` / :meth:`start_background_tasks` / :meth:`stop` / :meth:`drain`；
- 种子角色：:meth:`acquire_seed_role` / :meth:`release_seed_role` / :meth:`renew_seed_role`；
- 维护循环（failover 检测 + leader 协调退出，共用一把锁，CLU-05）、control / config 消息；
- 主循环钩子：:meth:`check_control_state`、:meth:`on_idle`（idle 超时 + 主动 XCLAIM）；
- 分布式 ACK/NACK：:meth:`ack`。

"本 Worker 是否空闲"与关闭前的 drain 都以 :meth:`EngineHooks.inflight_count`（真实在途请求数）
为准，不再看 ``engine._background_tasks``（修 [01 B4]）。

位置在 core 而不在 cluster：它同时用到 queue 层（RedisStreamQueue / TaskTracker）与 cluster 原语，
二者是互相独立的同层兄弟。
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Protocol

from crawlo.cluster.coordinator import ClusterState, ack_stream_message
from crawlo.cluster.coordinator_seed import SEED_LOCK_LUA, SEED_UNLOCK_LUA
from crawlo.logging import get_logger
from crawlo.logging.manager import worker_log_path
from crawlo.queue.exceptions import QueueBackendUnavailable
from crawlo.utils.misc import safe_get_config
from crawlo.utils.redis.keys import ClusterKeys

if TYPE_CHECKING:  # pragma: no cover
    from crawlo.core.engine import Engine

try:
    from crawlo.cluster import (
        WorkerRegistry,
        HeartbeatDaemon,
        DistributedLock,
        FailoverManager,
    )
    from crawlo.cluster import DistributedRateLimiter
    from crawlo.cluster import DynamicConfig, ClusterMessenger
    from crawlo.cluster.registry import worker_consumer_matcher
    from crawlo.queue.task_tracker import TaskTracker

    CLUSTER_AVAILABLE = True
except ImportError:  # pragma: no cover
    CLUSTER_AVAILABLE = False
    WorkerRegistry: Any = None  # type: ignore[no-redef]
    HeartbeatDaemon: Any = None  # type: ignore[no-redef]
    DistributedLock: Any = None  # type: ignore[no-redef]
    FailoverManager: Any = None  # type: ignore[no-redef]
    DistributedRateLimiter: Any = None  # type: ignore[no-redef]
    DynamicConfig: Any = None  # type: ignore[no-redef]
    ClusterMessenger: Any = None  # type: ignore[no-redef]
    TaskTracker: Any = None  # type: ignore[no-redef]
    worker_consumer_matcher: Any = None  # type: ignore[no-redef]

from crawlo.utils.alerting import send_alert

# STAB-15：种子锁 Lua 的两个变体（KEYS[1]=种子锁，KEYS[2]=种子已全部生成标记，ARGV 同 SEED_LOCK_LUA）
# 启动时抢到锁 = 本轮开始生成种子：同一脚本内清除上一轮留下的完成标记（没抢到的 worker 读标记时
# 看不到上一轮的残留）
SEED_LOCK_START_LUA = (
    "local function acquire() " + SEED_LOCK_LUA + " end "
    "local r = acquire() "
    "if r > 0 then redis.call('DEL', KEYS[2]) end "
    "return r"
)
# 接手：种子已全部生成时不抢锁（返回 -1）；否则与 SEED_LOCK_LUA 相同（持有者仍在活跃列表中则返回 0）
SEED_TAKEOVER_LUA = (
    "if redis.call('EXISTS', KEYS[2]) == 1 then return -1 end "
    "local function acquire() " + SEED_LOCK_LUA + " end "
    "return acquire()"
)


# 日志文件名追加 worker_id 的进程级状态（日志配置是进程级单例）：
# - base：追加前的原始路径，后缀总是基于它计算（多个节点 / 重复调用不叠加）；
# - applied：最近一次由节点写入的路径，不一致说明日志被重新配置过，以新路径为原始路径；
# - nodes：已追加后缀、尚未停止的节点（停止时还原为剩余节点的后缀或原始路径）。
_worker_log_lock = threading.Lock()
_worker_log_state: Dict[str, Any] = {'base': None, 'applied': None, 'nodes': []}


def _reset_worker_log_state() -> None:
    _worker_log_state.update(base=None, applied=None, nodes=[])


class EngineHooks(Protocol):
    """ClusterNode 对引擎的全部依赖（引擎侧实现见 :class:`EngineClusterHooks`）"""

    def is_running(self) -> bool:
        """主循环是否仍在运行（后台循环据此退出）"""
        ...

    def seeds_exhausted(self) -> bool:
        """本 Worker 的种子是否已生成完毕（或不负责生成种子）"""
        ...

    def inflight_count(self) -> int:
        """真实在途请求数（已出队、尚未结束），不含事件通知等后台任务"""
        ...

    def inflight_tasks(self) -> List[asyncio.Task]:
        """在途请求任务（drain 时等待它们结束）"""
        ...

    def is_locally_idle(self) -> bool:
        """种子已耗尽且在途为 0"""
        ...

    def dispatch(self, request) -> None:
        """把一个已出队的请求交给引擎执行（不等待其完成）"""
        ...

    async def enqueue(self, request) -> None:
        """把新请求放入调度队列"""
        ...

    def request_stop(self, reason: Optional[str] = None) -> None:
        """结束主循环；``reason`` 为 None 时不改变关闭原因"""
        ...

    def wake(self) -> None:
        """唤醒等待新请求的主循环"""
        ...

    def get_scheduler(self) -> Any:
        """当前调度器（启动前为 None）"""
        ...

    def get_stats(self) -> Any:
        """StatsCollector（可能为 None）"""
        ...

    def concurrency(self) -> int:
        """本 Worker 的并发上限（注册信息用）"""
        ...

    def set_concurrency(self, concurrency: int) -> bool:
        """运行中调整本 Worker 的并发上限（集群 ``set_concurrency`` 下发）；不支持时返回 False"""
        ...

    async def start_seed_generation(self) -> Optional[asyncio.Task]:
        """接手种子生成（STAB-15）：重新解析 ``start_requests`` 并启动生成任务；不支持时返回 None"""
        ...


class EngineClusterHooks:
    """:class:`EngineHooks` 的引擎实现（Engine / RuntimeEngine 共用）"""

    __slots__ = ('_engine',)

    def __init__(self, engine: 'Engine'):
        self._engine = engine

    def is_running(self) -> bool:
        return bool(self._engine.running)

    def seeds_exhausted(self) -> bool:
        return self._engine._start_requests_source is None

    def inflight_tasks(self) -> List[asyncio.Task]:
        task_manager = getattr(self._engine, 'task_manager', None)
        if task_manager is None:
            return []
        return [t for t in list(task_manager.current_task) if not t.done()]

    def inflight_count(self) -> int:
        # 请求任务登记在 task_manager.current_task；已派发、尚未登记的请求（等待并发槽 /
        # 派发窗口）由 Engine._crawl 计入 _crawl_pending。不看 _background_tasks：
        # 那里只有派发包装任务与事件通知任务（[01 B4]）
        return len(self.inflight_tasks()) + int(
            getattr(self._engine, '_crawl_pending', 0) or 0
        )

    def is_locally_idle(self) -> bool:
        return self.seeds_exhausted() and self.inflight_count() == 0

    def dispatch(self, request) -> None:
        engine = self._engine
        engine._create_background_task(engine._crawl(request))

    async def enqueue(self, request) -> None:
        scheduler = self._engine.scheduler
        if scheduler is not None:
            await scheduler.enqueue_request(request)

    def request_stop(self, reason: Optional[str] = None) -> None:
        if reason is None:
            self._engine.running = False
        else:
            self._engine.request_stop(reason)

    def wake(self) -> None:
        self._engine._request_available.set()

    def get_scheduler(self) -> Any:
        return self._engine.scheduler

    def get_stats(self) -> Any:
        crawler = getattr(self._engine, 'crawler', None)
        return getattr(crawler, 'stats', None) if crawler is not None else None

    def concurrency(self) -> int:
        task_manager = getattr(self._engine, 'task_manager', None)
        return task_manager._concurrency_limit if task_manager else 0

    def set_concurrency(self, concurrency: int) -> bool:
        # 新运行时：并发只由 Limiter 决定，直接调整其全局并发与就绪窗口。
        # 现有引擎（LEGACY_ENGINE=True）的并发分散在 TaskManager 动态信号量（按响应时间自调）、
        # 派发在途上限与下载器等多处，无法在运行中一致地调整：返回 False 由调用方告警
        engine: Any = self._engine
        limiter = getattr(engine, 'limiter', None)
        resize = getattr(limiter, '_resize', None)
        if not callable(resize):
            return False
        concurrency = max(1, int(concurrency))
        settings = getattr(engine, 'settings', None)
        per_domain = safe_get_config(settings, 'CONCURRENCY_PER_DOMAIN', 0, int) or 0
        resize(concurrency, per_domain or concurrency)
        engine._ready_window = 2 * concurrency
        engine._max_waiting = max(
            engine._ready_window,
            safe_get_config(settings, 'LIMITER_MAX_WAITING', 1000, int),
        )
        task_manager = getattr(engine, 'task_manager', None)
        if task_manager is not None:
            task_manager._concurrency_limit = concurrency
        return True

    async def start_seed_generation(self) -> Optional[asyncio.Task]:
        # 与启动时相同：解析 start_requests、登记检查点种子状态，再按各引擎的生成方式启动
        # （现有引擎 _setup_generation 的传统 / 受控生成，新运行时 SeedFeeder）
        from crawlo.core.engine_helpers import resolve_start_requests

        engine: Any = self._engine
        if not engine.running or engine._start_requests_source is not None:
            return None
        source, is_async = await resolve_start_requests(engine.spider, engine.logger)
        if source is None:
            return None
        engine._start_requests_source = engine._checkpoint.track_seeds(source, is_async)
        engine._start_requests_is_async = is_async
        task = engine._setup_generation()
        engine._request_available.set()
        return task


class ClusterNode:
    """本 Worker 在集群中的角色：注册 / 心跳 / failover / leader 协调退出 / 种子锁 / 控制消息。

    非分布式模式（``RUN_MODE != 'distributed'``）下 :meth:`start` 什么都不做，``worker_id``
    保持 None，其余方法均为空操作。
    """

    SEED_LOCK_LUA = SEED_LOCK_LUA
    SEED_UNLOCK_LUA = SEED_UNLOCK_LUA
    #: 种子锁 TTL（秒）与续期间隔（秒）
    SEED_LOCK_TTL = 120
    SEED_RENEW_INTERVAL = 60

    def __init__(self, settings, hooks: EngineHooks, *, logger=None):
        self.settings = settings
        self.hooks = hooks
        self.logger = logger if logger is not None else get_logger('ClusterNode')
        self.state = ClusterState()
        # 协调退出 / 控制停止时打断空闲阻塞出队（此前最多再等一轮约 30 秒）
        self._stop_signal = asyncio.Event()
        self.state.coordinated_shutdown_enabled = safe_get_config(
            settings, 'DISTRIBUTED_COORDINATED_SHUTDOWN_ENABLED', True, bool
        )
        # idle 超时与主动 XCLAIM 配置
        self.idle_timeout = safe_get_config(
            settings, 'DISTRIBUTED_WORKER_IDLE_TIMEOUT', 120, int
        )
        self.xclaim_scan_interval = safe_get_config(
            settings, 'DISTRIBUTED_IDLE_XCLAIM_SCAN_INTERVAL', 15, int
        )
        self.xclaim_min_idle = safe_get_config(
            settings, 'DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE', 120, int
        )
        self.xclaim_batch = safe_get_config(
            settings, 'DISTRIBUTED_IDLE_XCLAIM_BATCH', 200, int
        )
        # idle 状态机
        self.idle_since: Optional[float] = None
        self.idle_scan_counter: float = 0.0
        # 队列后端连续故障次数（UTILA-B19）：出队报连接类错误时退避重试、不计入空闲
        self._queue_failures = 0
        # 种子角色
        self.seed_lock_key: Optional[str] = None
        self.seed_renewal_task: Optional[asyncio.Task] = None
        # STAB-15：没抢到种子锁的 worker 在集群种子生成完成前持续关注种子锁，持有者失效后接手
        self._seed_keys: Optional[ClusterKeys] = None
        self._awaiting_cluster_seeds = False
        self._seed_watch_task: Optional[asyncio.Task] = None
        self._seed_takeover_task: Optional[asyncio.Task] = None
        # 首次成功读取 control:state 之前为 False："清除上次残留的 shutdown"只允许在
        # 启动时的这一次检查里发生；运行中收到的 shutdown 必须生效（CLU-B20）
        self._startup_state_checked = False
        # CLU-04：control:state 的兜底轮询间隔（暂停 / 恢复 / 停止由 pubsub 推送即时生效）；
        # 0 = 每轮主循环都查询（旧行为）
        try:
            self._control_poll_interval = max(
                0.0,
                float(
                    safe_get_config(settings, 'CLUSTER_CONTROL_POLL_INTERVAL', 5.0)
                    or 0.0
                ),
            )
        except (TypeError, ValueError):
            self._control_poll_interval = 5.0
        self._last_control_poll = 0.0
        # 经 Engine(distributed=...) / ENGINE_DISTRIBUTED_CLASS 注入的 1.x 协调器（弃用）：
        # 它若实现了 check_control_state / handle_distributed_idle / try_claim_stale_pending，
        # 优先调用它
        self.legacy_coordinator: Any = None
        # 本 Worker 的 Stream consumer 名与队列（CLU-05：注册到 registry、注入存活检查器）
        self._consumer_name: Optional[str] = None
        self._stream_queue: Any = None

    # ------------------------------------------------------------------
    # 基本属性
    # ------------------------------------------------------------------
    @property
    def worker_id(self) -> Optional[str]:
        return self.state.worker_id

    @property
    def paused(self) -> bool:
        return self.state.paused

    @property
    def control_enabled(self) -> bool:
        """是否需要在主循环中检查 control:state（messenger 与 dynamic_config 均已初始化）"""
        return bool(self.state.messenger and self.state.dynamic_config)

    def _legacy(self, name: str):
        coordinator = self.legacy_coordinator
        if coordinator is None:
            return None
        method = getattr(coordinator, name, None)
        return method if callable(method) else None

    # ------------------------------------------------------------------
    # 生命周期：初始化集群组件
    # ------------------------------------------------------------------
    async def start(self) -> Optional[str]:
        """初始化集群组件（distributed 模式），返回 worker_id（未启用分布式时为 None）。

        - WorkerRegistry: 注册到 Redis
        - HeartbeatDaemon: 周期性心跳
        - FailoverManager: 故障检测与任务回收
        - DistributedLock: 故障检测互斥锁 / leader 锁
        - TaskTracker: 任务生命周期追踪
        """
        settings = self.settings
        state = self.state
        run_mode = safe_get_config(settings, 'RUN_MODE', 'standalone')
        queue_type = safe_get_config(settings, 'QUEUE_TYPE', 'auto')

        # distributed 模式下，_determine_queue_type 会将 QUEUE_TYPE=redis 升级为 redis_stream
        # 此处需同步判断：只要 run_mode=distributed 且配置的 queue_type 属于 Redis 系列，就应初始化集群组件
        if run_mode != 'distributed':
            if str(queue_type).lower() == 'redis_stream':
                # Stream 消息的 ACK / 故障回收 / 协调退出都由集群组件负责：非 distributed 模式下
                # 读入 PEL 的消息永不确认，下次启动会被当作孤儿重新投递（重复处理）
                self.logger.warning(
                    f"QUEUE_TYPE='redis_stream' with RUN_MODE={run_mode!r}: cluster "
                    "components are disabled (no ACK, no seed lock, no coordinated "
                    "shutdown). Set RUN_MODE='distributed' (or use "
                    "CrawloConfig.distributed()) for multi-worker crawling"
                )
            return None
        if queue_type not in ('redis_stream', 'redis'):
            return None
        if not CLUSTER_AVAILABLE:
            self.logger.warning(
                "Cluster module not available, distributed features disabled"
            )
            return None

        try:
            redis_client = None
            from crawlo.queue.backends.redis_stream import RedisStreamQueue

            # 优先复用 scheduler.queue_manager 中的队列
            scheduler = self.hooks.get_scheduler()
            if scheduler and scheduler.queue_manager:
                q = scheduler.queue_manager.backend
                if isinstance(q, RedisStreamQueue):
                    queue = q
                    redis_client = queue._redis
                else:
                    self.logger.debug(
                        f"scheduler.queue_manager.backend is {type(q).__name__} (not RedisStreamQueue), "
                        f"creating a fresh stream queue for cluster components"
                    )

            if not redis_client:
                from crawlo.utils.redis.config import redis_url_from_settings

                # REDIS_URL 优先、未设置时由 REDIS_HOST 等分项拼出（SET-09）
                redis_url = redis_url_from_settings(settings)

                project = safe_get_config(settings, 'PROJECT_NAME', 'crawlo')
                spider_name = safe_get_config(settings, 'SPIDER_NAME', 'default')
                queue = RedisStreamQueue(
                    redis_url=redis_url,
                    project_name=project,
                    spider_name=spider_name,
                    serialization_format=safe_get_config(
                        settings, 'STREAM_SERIALIZATION_FORMAT', 'json'
                    ),
                    stream_compact=safe_get_config(
                        settings, 'STREAM_COMPACT', True, bool
                    ),
                    priority_enabled=safe_get_config(
                        settings, 'STREAM_PRIORITY_ENABLED', True, bool
                    ),
                    sentinel_urls=safe_get_config(settings, 'REDIS_SENTINEL_URLS', []),
                    sentinel_service=safe_get_config(
                        settings, 'REDIS_SENTINEL_SERVICE', 'mymaster'
                    ),
                    cluster_enabled=safe_get_config(
                        settings, 'REDIS_CLUSTER_ENABLED', False, bool
                    ),
                    cluster_nodes=safe_get_config(settings, 'REDIS_CLUSTER_NODES', []),
                )
                await queue.connect()
                redis_client = queue._redis
                self.logger.info("Created dedicated RedisStreamQueue for cluster init")

            from crawlo.utils.redis.keys import RedisKeyManager

            project = safe_get_config(settings, 'PROJECT_NAME', 'crawlo')
            spider_name = safe_get_config(settings, 'SPIDER_NAME', 'default')
            key_manager = RedisKeyManager(project, spider_name)
            cluster_keys = key_manager.keys

            state.redis = redis_client
            leader_lock_ttl = (
                safe_get_config(settings, 'CLUSTER_HEARTBEAT_INTERVAL', 15, int) * 2
            )
            state.leader_lock = DistributedLock(
                redis_client,
                cluster_keys.lock_name("leader"),
                default_timeout=leader_lock_ttl,
                retry_count=1,
                retry_delay=0.5,
            )

            worker_timeout = safe_get_config(settings, 'CLUSTER_WORKER_TIMEOUT', 90)
            heartbeat_interval = safe_get_config(
                settings, 'CLUSTER_HEARTBEAT_INTERVAL', 15
            )
            failover_interval = safe_get_config(
                settings, 'CLUSTER_FAILOVER_CHECK_INTERVAL', 15
            )

            # 1. WorkerRegistry
            state.registry = WorkerRegistry(
                redis_client,
                key_manager,
                worker_timeout=worker_timeout,
            )
            worker_info = {
                'host': safe_get_config(settings, 'HOST', 'localhost'),
                'pid': __import__('os').getpid(),
                'concurrency': self.hooks.concurrency(),
                # Stream consumer 名：failover 只回收死亡 worker 自己的 PEL（CLU-05）
                'consumer': queue.consumer_name,
            }
            state.worker_id = await state.registry.register(worker_info)
            self._consumer_name = queue.consumer_name
            # 主动 stale 扫描跳过仍在心跳的 worker 的 consumer（不抢慢 worker 的任务）
            queue.set_live_consumer_checker(self.live_consumer_checker)
            self._stream_queue = queue

            self.apply_worker_id_to_log_file()

            # 2. HeartbeatDaemon
            state.heartbeat = HeartbeatDaemon(
                state.registry,
                state.worker_id,
                interval=heartbeat_interval,
            )
            state.task_tracker = TaskTracker(state.worker_id)
            # 心跳上报真实在途数与暂停状态（CLU-06，修 [08 B8]：此前以 TaskTracker 为统计源，
            # 其属性名与心跳读取的 tasks_processing 不一致且计数从未更新，恒为 0，
            # leader 协调退出时"其他 worker 均空闲"的检查形同虚设）
            state.heartbeat.set_stats_provider(self.heartbeat_stats)

            # 3. DistributedLock (failover)
            state.lock = DistributedLock(
                redis_client,
                cluster_keys.lock_name("failover"),
                default_timeout=safe_get_config(
                    settings, 'CLUSTER_FAILOVER_LOCK_TIMEOUT', 30
                ),
                retry_count=safe_get_config(
                    settings, 'DISTRIBUTED_LOCK_RETRY_COUNT', 3
                ),
                retry_delay=safe_get_config(
                    settings, 'DISTRIBUTED_LOCK_RETRY_DELAY', 0.5
                ),
            )

            # 4. FailoverManager
            state.failover = FailoverManager(
                state.registry,
                queue,
                state.lock,
                redis_client,
                suspect_timeout=30,
                failover_interval=failover_interval,
            )

            # 5-7. ProgressAggregator / ClusterMonitor 默认不创建（CLU-06，[08 C9]：框架不读取
            # 它们的结果，由命令行或用户代码按需创建）；DistributedRateLimiter 只在
            # DISTRIBUTED_RATE_LIMIT_ENABLED=True 时创建
            rate_limit_enabled = bool(
                safe_get_config(settings, 'DISTRIBUTED_RATE_LIMIT_ENABLED', False, bool)
            )
            if rate_limit_enabled:
                state.rate_limiter = DistributedRateLimiter(
                    redis_client,
                    cluster_keys.base,
                    enabled=True,
                    default_rate=safe_get_config(
                        settings, 'DISTRIBUTED_RATE_LIMIT_DEFAULT_RATE', 0
                    ),
                    default_capacity=safe_get_config(
                        settings, 'DISTRIBUTED_RATE_LIMIT_CAPACITY', 10
                    ),
                )

            # 8. ClusterMessenger
            state.messenger = ClusterMessenger(redis_client, cluster_keys.base)

            # 9. DynamicConfig
            dynamic_config_enabled = safe_get_config(
                settings, 'DYNAMIC_CONFIG_ENABLED', False
            )
            state.dynamic_config = DynamicConfig(
                redis_client,
                messenger=state.messenger,
                namespace=cluster_keys.base,
                rate_limiter=state.rate_limiter,
                enabled=dynamic_config_enabled,
            )
            # 加载已持久化的域名级速率（set_rate_limit 写入 config:rate_limits；
            # 此前只有收到 Pub/Sub 时在线的 worker 才生效，后加入的 worker 不限速）
            if state.rate_limiter is not None:
                await self._load_rate_limits()

            self.logger.info(
                f"Cluster initialized: worker={state.worker_id}, "
                f"heartbeat={heartbeat_interval}s, failover={failover_interval}s, "
                f"rate_limit={'on' if rate_limit_enabled else 'off'}, "
                f"dynamic_config={'on' if dynamic_config_enabled else 'off'}"
            )
            return state.worker_id

        except Exception as e:
            self.logger.error(f"Cluster initialization failed: {e}")
            import traceback

            self.logger.debug(traceback.format_exc())
            # 清理已初始化的部分资源
            if state.redis:
                try:
                    await state.redis.aclose()
                except Exception as e:
                    self.logger.debug("Suppressed exception: %s", e)
                state.redis = None
            return None

    def apply_worker_id_to_log_file(self) -> None:
        """分布式进集群后，把 worker_id 追加进日志文件名。

        使多机/多进程分布式场景下各 Worker 日志可区分
        （settings 阶段拿不到运行期 worker_id，故在注册后动态更新）。
        默认跟随模式开启；显式设 LOG_FILE_WORKER_ID=False 可关闭。
        """
        try:
            if not safe_get_config(self.settings, 'LOG_FILE_WORKER_ID', True):
                return
            from crawlo.logging.manager import LogManager

            log_config = LogManager().config
            if not (log_config and log_config.file_path and log_config.file_enabled):
                return
            worker_id = self.state.worker_id
            if not worker_id:
                return
            with _worker_log_lock:
                st = _worker_log_state
                current = log_config.file_path
                if st['base'] is None or current != st['applied']:
                    # 首次追加，或日志已被重新配置：当前路径即原始路径
                    _reset_worker_log_state()
                    st['base'] = current
                new_path = worker_log_path(st['base'], str(worker_id))
                if new_path != current:
                    LogManager().set_file_path(new_path)
                st['nodes'] = [n for n in st['nodes'] if n is not self] + [self]
                st['applied'] = LogManager().config.file_path
        except Exception as exc:
            self.logger.debug("LOG_FILE_WORKER_ID 动态更新跳过（不影响运行）: %s", exc)

    def _restore_log_file(self) -> None:
        """节点停止时撤销本节点追加的 worker_id 后缀（见 :meth:`apply_worker_id_to_log_file`）。"""
        try:
            from crawlo.logging.manager import LogManager

            with _worker_log_lock:
                st = _worker_log_state
                if self not in st['nodes']:
                    return
                st['nodes'] = [n for n in st['nodes'] if n is not self]
                log_config = LogManager().config
                if not log_config or log_config.file_path != st['applied']:
                    # 日志已被重新配置：不覆盖新配置
                    if not st['nodes']:
                        _reset_worker_log_state()
                    return
                if st['nodes']:
                    last = st['nodes'][-1]
                    target = worker_log_path(st['base'], str(last.state.worker_id))
                else:
                    target = st['base']
                if target != log_config.file_path:
                    LogManager().set_file_path(target)
                if st['nodes']:
                    st['applied'] = LogManager().config.file_path
                else:
                    _reset_worker_log_state()
        except Exception as exc:
            self.logger.debug("日志文件路径还原跳过（不影响运行）: %s", exc)

    # ------------------------------------------------------------------
    # 生命周期：后台任务 / 关闭
    # ------------------------------------------------------------------
    async def start_background_tasks(self) -> None:
        """启动集群后台任务（心跳 + 故障检测 + 消息监听 + leader 协调退出）"""
        state = self.state
        if not state.worker_id:
            return

        if state.heartbeat:
            state.heartbeat_task = await state.heartbeat.start()

        if state.messenger:
            await state.messenger.start()
            await state.messenger.subscribe("control", self.on_control_message)
            await state.messenger.subscribe("config", self.on_config_message)

        # failover 与 leader 协调退出共用一个维护循环、一把锁（CLU-05）
        if state.failover or self._leader_shutdown_enabled():
            state.maintenance_task = asyncio.create_task(self.maintenance_loop())

        if self._awaiting_cluster_seeds and self._seed_watch_task is None:
            self._seed_watch_task = asyncio.create_task(self.seed_watch_loop())
        elif self.seed_lock_key and self.hooks.is_running():
            # 种子 worker 的 start_requests 没有产出任何种子（返回 None）时生成任务不会写完成标记
            if self.hooks.seeds_exhausted():
                await self.mark_seeds_done()

        self.logger.debug("Cluster background tasks started")

    async def stop(self) -> None:
        """
        优雅关闭集群组件。

        1. 标记 Worker 为 stopping（防止 failover 误回收）
        2. 停止 Pub/Sub 消息监听
        3. 停止心跳、故障检测、leader 协调退出
        4. 释放 leader 锁与种子锁
        5. 等待在途请求 drain（超时保护）
        6. 注销 Worker
        """
        state = self.state
        if not state.worker_id:
            return

        try:
            if state.registry:
                await state.registry.update_status(
                    state.worker_id, state.registry.STATUS_STOPPING
                )
                self.logger.debug(f"Worker {state.worker_id} marked as stopping")

            if state.messenger:
                await state.messenger.stop()

            if state.heartbeat:
                await state.heartbeat.stop()
            cancelled_tasks = []
            if self._stream_queue is not None:
                self._stream_queue.set_live_consumer_checker(None)
            for task in (
                state.heartbeat_task,
                state.maintenance_task,
                state.failover_task,
                state.leader_shutdown_task,
                self._seed_watch_task,
                self._seed_takeover_task,
            ):
                if task and not task.done():
                    task.cancel()
                    cancelled_tasks.append(task)

            if cancelled_tasks:
                await asyncio.gather(*cancelled_tasks, return_exceptions=True)
            await self.release_leader_lock()
            await self.release_seed_role()

            await self.drain()

            if state.registry:
                await state.registry.deregister(state.worker_id)

            self.logger.info(f"Cluster shutdown complete: {state.worker_id}")

        except Exception as e:
            self.logger.debug(f"Cluster shutdown error: {e}")
        finally:
            self._restore_log_file()

    async def drain(self) -> None:
        """等待在途请求结束后再注销 Worker；超时后取消残留请求（由 failover 回收）。

        在途以 ``hooks.inflight_tasks()`` 为准（真正的请求任务），不看引擎的
        ``_background_tasks``——那里只有派发包装任务与事件任务（[01 B4]）。
        """
        drain_timeout = safe_get_config(
            self.settings, 'CLUSTER_GRACEFUL_SHUTDOWN_TIMEOUT', 30, int
        )
        inflight = self.hooks.inflight_tasks()
        if not inflight:
            return

        self.logger.info(
            f"Draining {len(inflight)} inflight tasks (timeout={drain_timeout}s)..."
        )

        try:
            done, pending = await asyncio.wait(inflight, timeout=drain_timeout)
            if pending:
                self.logger.warning(
                    f"Drain timeout: {len(pending)}/{len(inflight)} tasks still pending, "
                    f"forcing shutdown (tasks will be recovered by failover)"
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
            else:
                self.logger.info(f"All {len(done)} inflight tasks drained successfully")
        except Exception as e:
            self.logger.warning(f"Drain error: {e}")

    # ------------------------------------------------------------------
    # leader：协调退出 + failover（共用维护循环与维护锁，CLU-05）
    # ------------------------------------------------------------------
    #: 非 leader / 未到期时 leader 协调退出条件的检查周期（秒）
    LEADER_CHECK_INTERVAL = 10

    def _leader_lock_ttl(self) -> int:
        return safe_get_config(self.settings, 'CLUSTER_HEARTBEAT_INTERVAL', 15, int) * 2

    def _leader_shutdown_enabled(self) -> bool:
        state = self.state
        return bool(state.coordinated_shutdown_enabled and state.dynamic_config)

    async def maintenance_loop(self) -> None:
        """维护循环：failover 检测与 leader 协调退出共用一个循环、一把锁（[08 C3][08 跨文件 6]）。

        维护锁即 leader 锁（``lock:leader``，SET NX PX + fencing，TTL=心跳间隔×2）：
        持锁者按 ``CLUSTER_FAILOVER_CHECK_INTERVAL`` 执行 failover 检测（``run_check``，
        不再另取 ``lock:failover``），并在协调退出开启时每 ``LEADER_CHECK_INTERVAL`` 秒
        检查一次退出条件；非持锁者按两个周期与锁 TTL/3 中的最小值定期尝试抢锁。
        持锁者睡到下一项到期（最长锁 TTL/3），保证锁过期前续期。
        """
        state = self.state
        failover = state.failover
        leader_enabled = self._leader_shutdown_enabled()
        if failover is None and not leader_enabled:
            return
        if state.leader_lock is None:
            # 无维护锁（未完整初始化）：退化为 failover 自带锁的旧循环
            if failover is not None:
                await self.failover_loop()
            return

        lock_ttl = self._leader_lock_ttl()
        renew_interval = max(1.0, lock_ttl / 3)
        intervals = [renew_interval]
        failover_interval = 0.0
        if failover is not None:
            failover_interval = float(failover.failover_interval or 0) or 15.0
            intervals.append(failover_interval)
        if leader_enabled:
            intervals.append(float(self.LEADER_CHECK_INTERVAL))
        tick = max(0.01, min(intervals))
        next_failover = next_leader = 0.0

        while self.hooks.is_running():
            try:
                if not await self.try_acquire_leader_lock(lock_ttl):
                    await asyncio.sleep(tick)
                    continue

                now = time.monotonic()
                if failover is not None and now >= next_failover:
                    next_failover = now + failover_interval
                    await self._on_failover_stats(await failover.run_check())

                if leader_enabled and now >= next_leader:
                    next_leader = now + self.LEADER_CHECK_INTERVAL
                    if await self._leader_shutdown_step():
                        break

                now = time.monotonic()
                deadlines = [now + renew_interval]
                if failover is not None:
                    deadlines.append(next_failover)
                if leader_enabled:
                    deadlines.append(next_leader)
                await asyncio.sleep(max(0.01, min(deadlines) - now))
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.debug(f"Maintenance loop error: {e}")
                await asyncio.sleep(5)

    async def _leader_shutdown_step(self) -> bool:
        """leader（已持锁）检查一次协调退出；返回 True 表示本 Worker 已请求停止、循环应结束。"""
        dynamic_config = self.state.dynamic_config
        leader_lock = self.state.leader_lock
        if dynamic_config is None or leader_lock is None:
            return False
        # 已由其他 Leader 触发退出，直接停止
        control_state = await dynamic_config.get_control_state()
        if control_state == "shutdown":
            self._stop_worker()
            return True

        if not await self.check_leader_shutdown_conditions():
            return False

        # Fencing 校验：确认我们仍是 Leader（防陈旧 Leader 写入）
        if not await leader_lock.is_holder():
            self.logger.debug(
                "Coordinated shutdown: leader lock lost (fenced), aborting shutdown"
            )
            self._stop_worker()
            return True

        self.logger.warning(
            "Coordinated shutdown: all tasks complete, all workers idle, "
            "broadcasting shutdown signal"
        )
        # 带 reason=finished 广播：其他 Worker 按正常完成关闭，而非人工 shutdown
        await dynamic_config._announce_finished()
        self._stop_worker()
        return True

    async def leader_shutdown_loop(self) -> None:
        """Leader Worker 协调退出后台循环（仅 leader 部分；默认由 :meth:`maintenance_loop` 承担）"""
        state = self.state
        if not state.dynamic_config or not state.leader_lock:
            return

        leader_lock_ttl = self._leader_lock_ttl()
        check_interval = self.LEADER_CHECK_INTERVAL

        while self.hooks.is_running():
            try:
                if not await self.try_acquire_leader_lock(leader_lock_ttl):
                    await asyncio.sleep(check_interval)
                    continue

                if await self._leader_shutdown_step():
                    break
                await asyncio.sleep(check_interval)

            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.debug(f"Leader shutdown loop error: {e}")
                await asyncio.sleep(5)

    async def try_acquire_leader_lock(self, ttl: int) -> bool:
        """
        尝试获取或续期 Leader 锁。

        - acquire() → SET NX PX（原子获取 + 自动过期）
        - extend()  → Lua 脚本检查持有者身份后 PEXPIRE（原子续期，防误续他人锁）
        """
        leader_lock = self.state.leader_lock
        if not leader_lock:
            return False
        try:
            if leader_lock.acquired and leader_lock.holder_id:
                if await leader_lock.extend(ttl):
                    return True
            result = await leader_lock.acquire(timeout=ttl, retry=1)
            return result is not None
        except Exception:
            return False

    async def release_leader_lock(self) -> None:
        """释放 Leader 锁（Lua 脚本原子释放，防误删他人持有的锁）"""
        if not self.state.leader_lock:
            return
        try:
            await self.state.leader_lock.release()
        except Exception as e:
            self.logger.debug("Suppressed exception: %s", e)

    async def check_leader_shutdown_conditions(self) -> bool:
        """
        检查协调退出的前置条件：

        1. 本 Worker 的种子已生成完毕
        2. 队列为空（无待处理请求）
        3. 本 Worker 无在途请求（``hooks.inflight_count()``，[01 B4]）
        4. 短暂等待后重检队列（防止瞬态误判）
        5. 所有已注册 Worker 均空闲（tasks_processing == 0）
        """
        if not self.hooks.seeds_exhausted():
            return False
        # STAB-15：其他 worker 负责的种子尚未全部生成（含持有者失效、等待接手）时不退出
        if self._awaiting_cluster_seeds and not await self._cluster_seeds_done():
            return False

        scheduler = self.hooks.get_scheduler()
        if scheduler and scheduler.queue_manager:
            if not await scheduler.async_idle():
                return False

        if self.hooks.inflight_count() > 0:
            return False

        await asyncio.sleep(2)

        scheduler = self.hooks.get_scheduler()
        if scheduler and scheduler.queue_manager:
            if not await scheduler.async_idle():
                self.logger.debug(
                    "Coordinated shutdown re-check: queue not empty, postponing"
                )
                return False

        registry = self.state.registry
        if registry:
            try:
                active_workers = await registry.get_active_workers()
                for worker in active_workers:
                    wid = worker.get("id", "")
                    if wid == self.state.worker_id:
                        continue
                    processing = worker.get("tasks_processing", 1)
                    if processing > 0:
                        self.logger.debug(
                            f"Coordinated shutdown: worker {wid} still processing "
                            f"{processing} tasks"
                        )
                        return False
            except Exception as e:
                self.logger.debug(f"Coordinated shutdown worker check error: {e}")
                return False

        return True

    # ------------------------------------------------------------------
    # 控制 / 配置消息与故障检测
    # ------------------------------------------------------------------
    def heartbeat_stats(self) -> dict:
        """心跳附带的统计：真实在途请求数（leader 协调退出据此判断各 worker 是否空闲）与暂停状态"""
        try:
            processing = int(self.hooks.inflight_count())
        except Exception:
            processing = 0
        return {'tasks_processing': processing, 'paused': bool(self.state.paused)}

    def _set_paused(self, paused: bool) -> None:
        """切换暂停状态；恢复时暂停期间不计入空闲时间（否则恢复后可能立即按空闲超时退出）。

        暂停不打断正在进行的空闲阻塞出队：取消阻塞中的 XREADGROUP 可能让消息留在本 Worker
        （存活 consumer）的 PEL 中、不被 stale 回收；空闲等待本身不超过
        ``CLUSTER_CONTROL_POLL_INTERVAL``，这一轮读到的请求照常派发，之后主循环即停止出队。
        """
        was_paused = self.state.paused
        self.state.paused = paused
        if was_paused and not paused:
            self.idle_since = None
            self.idle_scan_counter = 0.0

    async def on_control_message(self, message: dict) -> None:
        """处理控制消息（暂停/恢复/停止）"""
        action = message.get("action", "")
        if action == "pause":
            self._set_paused(True)
            self.logger.info("Cluster control: PAUSED")
        elif action == "resume":
            self._set_paused(False)
            self.logger.info("Cluster control: RESUMED")
        elif action == "shutdown":
            if message.get("reason") == "finished":
                # leader 协调退出：全部任务已完成，按正常完成关闭
                self.logger.info("Cluster control: FINISHED received")
                self._stop_worker()
            else:
                # 人工 shutdown（crawlo cluster shutdown / shutdown_cluster()）：
                # 关闭原因记为 shutdown，与轮询读到 control:state=shutdown 的路径一致
                self.logger.warning("Cluster control: SHUTDOWN received")
                self._stop_worker('shutdown')

    async def _apply_rate_limit(self, domain: str, rate: Any, capacity: Any) -> None:
        """把一条域名速率配置应用到本 Worker 的限流器（与 config:rate_limits 中的值一致）"""
        limiter = self.state.rate_limiter
        if limiter is None or not domain:
            return
        try:
            rate = float(rate or 0)
            capacity = int(capacity) if capacity else None
        except (TypeError, ValueError):
            self.logger.warning(
                "Ignored invalid rate limit for %s: rate=%r capacity=%r",
                domain,
                rate,
                capacity,
            )
            return
        # 先清掉旧覆盖：未带 capacity 时回到默认桶容量（与 HASH 中不含 capacity 的语义一致）
        await limiter.remove_rate(domain)
        await limiter.set_rate(domain, rate, capacity)

    async def _load_rate_limits(self) -> None:
        """启动时加载 config:rate_limits 中已有的域名级速率"""
        dynamic_config = self.state.dynamic_config
        if dynamic_config is None or self.state.rate_limiter is None:
            return
        try:
            limits = await dynamic_config.get_rate_limits()
        except Exception as e:
            self.logger.warning("Failed to load persisted rate limits: %s", e)
            return
        for domain, data in limits.items():
            if not isinstance(data, dict):
                data = {"rate": data}
            await self._apply_rate_limit(domain, data.get("rate"), data.get("capacity"))
        if limits:
            self.logger.info("Loaded %d persisted rate limit(s)", len(limits))

    async def on_config_message(self, message: dict) -> None:
        """处理配置变更消息（rate_limit / rate_limit_remove / concurrency / seed_urls）"""
        action = message.get("action", "")
        if action == "rate_limit" and self.state.rate_limiter:
            await self._apply_rate_limit(
                message.get("domain", ""),
                message.get("rate", 0),
                message.get("capacity"),
            )
        elif action == "rate_limit_remove" and self.state.rate_limiter:
            domain = message.get("domain", "")
            if domain:
                await self.state.rate_limiter.remove_rate(domain)
                self.logger.info(f"Rate limit removed: {domain}")
        elif action == "concurrency":
            self._apply_concurrency(message)
        elif action == "seed_urls" and self.state.dynamic_config:
            urls = await self.state.dynamic_config.pop_seed_urls(count=100)
            for url in urls:
                from crawlo.http.request import Request

                await self.hooks.enqueue(Request(url=url))

    def _apply_concurrency(self, message: dict) -> None:
        """``set_concurrency(worker_id, n)``：只作用于 worker_id 匹配的本 Worker"""
        worker_id = self.state.worker_id
        if not worker_id or str(message.get("worker_id", "")) != str(worker_id):
            return
        try:
            concurrency = int(message.get("concurrency") or 0)
        except (TypeError, ValueError):
            concurrency = 0
        if concurrency <= 0:
            self.logger.warning(
                "Ignored invalid concurrency: %r", message.get("concurrency")
            )
            return
        set_concurrency = getattr(self.hooks, 'set_concurrency', None)
        if callable(set_concurrency) and set_concurrency(concurrency):
            self.logger.info(f"Concurrency updated: {concurrency}")
        else:
            self.logger.warning(
                "Dynamic concurrency change (%d) is not supported by the legacy engine "
                "(LEGACY_ENGINE=True); restart the worker with a new CONCURRENCY",
                concurrency,
            )

    async def failover_loop(self) -> None:
        """故障检测后台循环（自取 ``lock:failover``；默认由 :meth:`maintenance_loop` 承担）"""
        failover = self.state.failover
        if failover is None:
            return
        while self.hooks.is_running():
            try:
                await self._on_failover_stats(await failover.check_and_recover())
                await asyncio.sleep(failover.failover_interval)
            except asyncio.CancelledError:
                break
            except Exception:
                await asyncio.sleep(5)

    async def _on_failover_stats(self, stats: Any) -> None:
        """记录一轮 failover 的结果：回收了死亡 worker 时计数并告警"""
        dead_n = int(stats.get("dead_workers", 0)) if isinstance(stats, dict) else 0
        if dead_n <= 0:
            return
        self.inc_stats_counter("cluster/worker/heartbeat_lost", dead_n)
        # 告警规则 #3：HeartbeatLost — Worker 心跳丢失触发故障转移
        try:
            await send_alert(
                title="Worker 心跳丢失告警",
                content=(
                    f"检测到 {dead_n} 个 Worker 心跳丢失，已触发故障转移。"
                    f"请检查 Worker 是否崩溃或网络分区。"
                ),
                settings=self.settings,
            )
        except Exception as e:
            self.logger.debug(f"Failed to send heartbeat lost alert: {e}")

    async def live_consumer_checker(self) -> Optional[Any]:
        """返回 ``is_live(consumer) -> bool``：consumer 属于心跳未超时的 worker（含本 Worker）。

        注入 ``RedisStreamQueue.set_live_consumer_checker``，主动 stale 扫描据此跳过存活 worker
        的消息（CLU-05）。注册表查询异常向上抛出，由队列跳过本轮扫描。
        """
        registry = self.state.registry
        if registry is None:
            return None
        workers = await registry.get_active_workers()
        matchers = [worker_consumer_matcher(w) for w in workers]
        own = self._consumer_name

        def is_live(consumer: str) -> bool:
            if own is not None and consumer == own:
                return True
            return any(m(consumer) for m in matchers)

        return is_live

    def inc_stats_counter(self, key: str, count: int = 1) -> None:
        """向 StatsCollector 写入 Counter（fail-safe：stats 缺失或异常直接忽略）"""
        try:
            if count <= 0:
                return
            stats = self.hooks.get_stats()
            if stats is None:
                return
            stats.inc_value(key, count=count)
        except Exception as e:
            self.logger.debug("inc_stats_counter('%s') failed: %s", key, e)

    # ------------------------------------------------------------------
    # 种子角色（种子 URL 生成互斥）
    # ------------------------------------------------------------------
    async def acquire_seed_role(self) -> bool:
        """决定本 Worker 是否负责生成种子。

        非分布式或集群未就绪时恒为 True；分布式下抢种子锁，抢到后启动续期任务。
        """
        run_mode = safe_get_config(self.settings, 'RUN_MODE', 'standalone')
        if run_mode != 'distributed' or not self.state.redis:
            return True
        project = safe_get_config(self.settings, 'PROJECT_NAME', 'crawlo')
        spider_name = safe_get_config(self.settings, 'SPIDER_NAME', 'default')
        keys = ClusterKeys(project, spider_name)
        seed_lock_key = keys.seed_generator_lock
        self._seed_keys = keys
        if not await self.try_acquire_seed_lock_atomic(
            seed_lock_key, project, spider_name
        ):
            self.logger.info(
                f"Worker {self.state.worker_id}: another Worker is generating "
                f"seed URLs, skipping start_requests"
            )
            # 持有者在生成完成前退出时由本 Worker 接手（seed_watch_loop）
            self._awaiting_cluster_seeds = True
            return False
        self.seed_lock_key = seed_lock_key
        self.seed_renewal_task = asyncio.create_task(self.renew_seed_role())
        return True

    async def cancel_seed_renewal(self) -> None:
        """停止种子锁续期任务（不释放锁；释放在 :meth:`stop` 中）。

        引擎结束爬取时调用：同时停止种子接手的关注任务与接手后启动的种子生成任务（STAB-15）。
        """
        for task in (
            self.seed_renewal_task,
            self._seed_watch_task,
            self._seed_takeover_task,
        ):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception as e:
                    self.logger.debug("Seed task completed with error: %s", e)
        self.seed_renewal_task = None
        self._seed_watch_task = None
        self._seed_takeover_task = None

    # ---- STAB-15：种子已全部生成标记与接手 ----
    async def mark_seeds_done(self) -> None:
        """本 Worker（种子锁持有者）跑完 ``start_requests`` 后调用：写入集群级完成标记。

        正常耗尽与 ``start_requests`` 抛错都算完成（生成器已结束，接手重跑也只会再次失败）；
        被停止 / 取消而中断的生成不调用。非分布式或未持有种子锁时为空操作。
        """
        keys = self._seed_keys
        redis = self.state.redis
        if keys is None or redis is None or not self.seed_lock_key:
            return
        try:
            await redis.set(keys.seed_generator_done, self.state.worker_id or "1")
        except Exception as e:
            self.logger.warning("Failed to write seed completion marker: %s", e)

    async def _cluster_seeds_done(self) -> bool:
        """集群种子是否已全部生成（读完成标记；读到后不再关注种子锁）"""
        if not self._awaiting_cluster_seeds:
            return True
        keys = self._seed_keys
        redis = self.state.redis
        if keys is None or redis is None:
            return True
        if await redis.exists(keys.seed_generator_done):
            self._awaiting_cluster_seeds = False
        return not self._awaiting_cluster_seeds

    def _seed_watch_interval(self) -> float:
        # 复用心跳间隔：持有者失效以心跳超时（CLUSTER_WORKER_TIMEOUT）或锁过期为准，检查不必更频繁
        return max(
            1.0,
            float(safe_get_config(self.settings, 'CLUSTER_HEARTBEAT_INTERVAL', 15)),
        )

    async def seed_watch_loop(self) -> None:
        """没抢到种子锁的 Worker：种子全部生成前定期检查，持有者失效后抢锁接手（STAB-15）。

        持有者健在时（心跳在活跃列表中，锁每 ``SEED_RENEW_INTERVAL`` 秒续期、TTL 为其 2 倍）
        Lua 返回 0，不会误接手；持有者心跳超时（kill -9 / 崩溃）或锁已释放 / 过期才抢到锁。
        """
        interval = self._seed_watch_interval()
        while self.hooks.is_running() and self._awaiting_cluster_seeds:
            try:
                if await self._cluster_seeds_done():
                    break
                if not self.paused and await self._try_take_over_seeds():
                    break
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.logger.debug("Seed watch check failed: %s", e)
            try:
                await asyncio.wait_for(self._stop_signal.wait(), timeout=interval)
                break
            except asyncio.TimeoutError:
                pass

    async def _try_take_over_seeds(self) -> bool:
        """种子锁失效且种子未全部生成时抢锁并重新运行 start_requests；返回是否已接手"""
        keys = self._seed_keys
        redis = self.state.redis
        registry = self.state.registry
        if keys is None or redis is None or registry is None:
            return False
        my_id = self.state.worker_id
        active = [w for w in await self.list_active_worker_ids(registry, redis) if w]
        if my_id not in active:
            # 自己的心跳都还不可见时无法判断持有者是否存活
            return False
        args = [my_id, self.SEED_LOCK_TTL, len(active)] + active
        result = await redis.eval(
            SEED_TAKEOVER_LUA,
            2,
            keys.seed_generator_lock,
            keys.seed_generator_done,
            *args,
        )
        result_int = int(result) if result is not None else 0
        if result_int < 0:
            self._awaiting_cluster_seeds = False
            return False
        if result_int == 0:
            return False
        self.logger.warning(
            f"Worker {my_id}: seed lock holder left before seed generation completed, "
            f"taking over start_requests (seeds already enqueued or crawled are "
            f"filtered by request dedup)"
        )
        self.inc_stats_counter('cluster/seed_takeover', 1)
        self.seed_lock_key = keys.seed_generator_lock
        self._awaiting_cluster_seeds = False
        self.seed_renewal_task = asyncio.create_task(self.renew_seed_role())
        start = getattr(self.hooks, 'start_seed_generation', None)
        task = None
        try:
            task = await start() if start is not None else None
        except Exception as e:
            # 与启动时解析失败不同，这里不中断本 Worker：记为种子生成结束，已入队的请求照常处理
            self.logger.error(f"解析 start_requests 失败（接手种子生成）: {e}")
            task = None
        if task is None and self.hooks.is_running():
            # 没有生成任务（start_requests 返回 None 等）：记为种子生成结束，避免其他 worker 一直等待
            await self.mark_seeds_done()
        self._seed_takeover_task = task
        return True

    async def list_active_worker_ids(self, registry: Any, redis: Any) -> list:
        """
        读取心跳未超时的 worker id 列表（只读，不清理心跳）。

        只需要 id，直接读心跳 ZSET，省去注册表读取（1.8 起 ``registry.get_active_workers()``
        也已无副作用，[08 B4]）。
        """
        deadline = time.time() - registry.worker_timeout
        entries = await redis.zrangebyscore(registry.heartbeats_key, deadline, "+inf")
        ids = []
        for entry in entries or []:
            s = entry.decode("utf-8") if isinstance(entry, bytes) else str(entry)
            ids.append(s[len("worker:") :] if s.startswith("worker:") else s)
        return ids

    async def release_seed_role(self) -> None:
        """释放本 Worker 持有的种子锁（关闭时调用，避免重启后在 TTL 内无人生成种子）"""
        key = self.seed_lock_key
        redis = self.state.redis
        if not key or redis is None:
            return
        self.seed_lock_key = None
        try:
            await redis.eval(self.SEED_UNLOCK_LUA, 1, key, self.state.worker_id)
        except Exception as e:
            self.logger.debug("Failed to release seed lock: %s", e)

    async def renew_seed_role(self) -> None:
        """种子锁续期任务：每 60 秒延长锁 TTL，防止长时种子生成期间锁过期"""
        try:
            while self.hooks.is_running() and self.seed_lock_key:
                await asyncio.sleep(self.SEED_RENEW_INTERVAL)
                if self.state.redis and self.seed_lock_key:
                    await self.state.redis.expire(
                        self.seed_lock_key, self.SEED_LOCK_TTL
                    )
        except asyncio.CancelledError:
            pass

    async def try_acquire_seed_lock_atomic(
        self, seed_lock_key: str, project: str, spider_name: str
    ) -> bool:
        """
        原子地获取种子锁（含死锁清理 + 启动期协调）。

        - 抢锁前确认自己已写入 registry（避免 registry 读取空列表导致误判死锁）
        - 抢锁前短 sleep，让其他 worker 完成注册写入
        - Lua 已保证 active_count=0 时不清死锁；此处对 "暂无法判定" 的结果做重试
        """
        my_id = self.state.worker_id
        registry = self.state.registry
        redis = self.state.redis
        if redis is None:
            return False
        done_key = ClusterKeys(project, spider_name).seed_generator_done

        # 1. 等待自身注册可见（保证活跃列表至少能看到自己，避免 active=[]）
        if registry is not None:
            for _ in range(20):  # 最多 2.0s
                try:
                    ids = await self.list_active_worker_ids(registry, redis)
                except Exception:
                    ids = []
                if my_id in ids:
                    break
                await asyncio.sleep(0.1)
            # 额外等待 0.3s，给其他刚启动的 worker 一个写入窗口
            await asyncio.sleep(0.3)

        # 2. 带重试的抢锁：最多 5 次，每次间隔递增，覆盖活跃列表还没同步的情况
        max_attempts = 5
        for attempt in range(1, max_attempts + 1):
            try:
                active_workers = []
                if registry is not None:
                    try:
                        active_workers = await self.list_active_worker_ids(
                            registry, redis
                        )
                        active_workers = [w for w in active_workers if w]
                    except Exception as e:
                        self.logger.debug(
                            f"Failed to list active workers for seed lock: {e}"
                        )

                args = [my_id, self.SEED_LOCK_TTL, len(active_workers)] + active_workers
                # 抢到锁时同一脚本内清除上一轮的种子完成标记（STAB-15）
                result = await redis.eval(
                    SEED_LOCK_START_LUA, 2, seed_lock_key, done_key, *args
                )
                result_int = int(result) if result is not None else 0

                if result_int == 1:
                    self.logger.debug(
                        f"Acquired seed lock (fresh, attempt={attempt}): {seed_lock_key}"
                    )
                    return True
                if result_int == 2:
                    self.logger.info(
                        f"Cleared stale seed lock and acquired (attempt={attempt}): {seed_lock_key}"
                    )
                    return True
                # result_int == 0：锁被活跃 worker 持有（正常情况），或 active_count=0 时
                # Lua 拒绝清死锁（注册信息还没完整同步）。锁 holder 在活跃列表里 → 放弃；否则重试
                if registry is not None and active_workers:
                    try:
                        holder = await redis.get(seed_lock_key)
                        if isinstance(holder, bytes):
                            holder = holder.decode('utf-8', 'replace')
                        if holder and holder in active_workers and holder != my_id:
                            self.logger.debug(
                                f"Seed lock held by active worker {holder}, skipping"
                            )
                            return False
                    except Exception as e:
                        self.logger.debug("Suppressed exception: %s", e)
                if attempt < max_attempts:
                    await asyncio.sleep(0.25 * attempt)
                    continue
                return False
            except Exception as e:
                self.logger.warning(
                    f"Atomic seed lock acquisition (attempt={attempt}/{max_attempts}) "
                    f"failed: {e}"
                )
                if attempt < max_attempts:
                    await asyncio.sleep(0.25 * attempt)
                    continue
                # 最后一轮失败时使用 SETNX 保底
                try:
                    acquired = await redis.set(
                        seed_lock_key, my_id, nx=True, ex=self.SEED_LOCK_TTL
                    )
                    if acquired:
                        await redis.delete(done_key)
                    return bool(acquired)
                except Exception as fallback_err:
                    self.logger.error(
                        f"Seed lock fallback SETNX failed: {fallback_err}"
                    )
                    return False
        return False

    # ------------------------------------------------------------------
    # 主循环钩子：control state
    # ------------------------------------------------------------------
    async def check_control_state(self) -> bool:
        """检查集群控制状态，返回 True 继续运行。"""
        legacy = self._legacy('check_control_state')
        if legacy is not None:
            return await legacy()
        return await self._check_control_state()

    async def _check_control_state(self) -> bool:
        """
        包含 P3-B-02 的自动修复：
        - 若 settings.CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START=True（默认）
        - 且 control:state == shutdown 持久化残留
        - 且 registry 中没有其他活跃 Worker（即上次运行异常退出）
        → 自动把 control:state 重置为 running，避免本次启动即退出。
        """
        state = self.state
        try:
            if state.dynamic_config is None:
                return True
            now = time.monotonic()
            if (
                self._startup_state_checked
                and self._control_poll_interval > 0
                and now - self._last_control_poll < self._control_poll_interval
            ):
                # 未到兜底轮询时间：沿用 pubsub 维护的 paused（CLU-04，主循环不再每轮 GET）
                return True
            self._last_control_poll = now
            control_state = await state.dynamic_config.get_control_state()
            at_startup = not self._startup_state_checked
            self._startup_state_checked = True
            if control_state == "paused":
                self._set_paused(True)
            elif control_state == "running":
                self._set_paused(False)
            elif control_state == "shutdown":
                auto_clear = safe_get_config(
                    self.settings, 'CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START', True, bool
                )
                registry = state.registry
                if at_startup and auto_clear and registry is not None:
                    active_workers = await registry.get_active_workers()
                    others_alive = [
                        w for w in active_workers if w.get('id') != state.worker_id
                    ]
                    if not others_alive:
                        self.logger.warning(
                            "[AutoFix P3-B-02] 检测到 control:state = shutdown 残留，"
                            f"但 registry 中只有 {len(active_workers)} 个活跃 Worker（本 Worker 自己）。"
                            " 已自动重置 control:state → running，"
                            "避免上次异常退出导致本次启动即退出。"
                        )
                        await state.dynamic_config.resume_spider()
                        state.paused = False
                        return True

                self.logger.warning("Persistent shutdown state detected, exiting")
                # 关闭原因记为 shutdown（CLU-B21）
                self.hooks.request_stop('shutdown')
                return False
        except Exception as e:
            # 检查代码出异常不应影响主流程
            self.logger.debug("check_control_state error (harmless): %s", e)
        return True

    # ------------------------------------------------------------------
    # 主循环钩子：空闲处理（idle 超时 + 主动 XCLAIM）
    # ------------------------------------------------------------------
    async def on_idle(self, idle_count: int) -> bool:
        """主循环取不到请求时调用，返回 True 表示本 Worker 应退出。"""
        legacy = self._legacy('handle_distributed_idle')
        if legacy is not None:
            return await legacy(idle_count)
        return await self._on_idle(idle_count)

    def _stop_worker(self, reason: Optional[str] = None) -> None:
        """集群要求本 Worker 停止（协调退出 / 控制消息）：结束主循环并打断空闲阻塞出队。

        ``reason`` 为 None 时不改变关闭原因（协调退出按 finished 关闭）。
        """
        self.hooks.request_stop(reason)
        self._stop_signal.set()

    async def _blocking_get(self, scheduler, timeout: float):
        """阻塞出队，收到停止信号时立即返回 None。

        被打断时取消出队：Stream 消息若已被读入 PEL 但未派发，由 pending 回收再投递（至少一次）。
        """
        if self._stop_signal.is_set():
            return None
        get_task = asyncio.ensure_future(
            scheduler.next_request_blocking(timeout=timeout)
        )
        stop_task = asyncio.ensure_future(self._stop_signal.wait())
        try:
            await asyncio.wait(
                {get_task, stop_task}, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            stop_task.cancel()
            if not get_task.done():
                get_task.cancel()
            results = await asyncio.gather(get_task, stop_task, return_exceptions=True)
        request = results[0]
        if isinstance(request, BaseException):
            if isinstance(request, asyncio.CancelledError):
                return None
            raise request
        if self._stop_signal.is_set():
            if request is not None:
                self.logger.debug(
                    "Stop requested while dequeuing; leaving %s to pending recovery",
                    getattr(request, 'url', request),
                )
            return None
        return request

    def mark_active(self) -> None:
        """主循环取到请求：结束当前空闲期（下次取不到请求时重新计时，STAB-02）。

        此前只有 :meth:`_on_idle` 自己读到请求时才重置空闲起点；主循环经非阻塞出队取到请求时
        不重置，之前某次短暂空闲留下的起点一直保留，之后一次取不到请求（如 Redis 卡住导致读失败）
        就按"已空闲超时"立即退出。
        """
        self.idle_since = None
        self.idle_scan_counter = 0.0

    def _locally_busy(self) -> bool:
        """本 Worker 是否仍有在途请求（有在途时不算空闲：其子请求还会入队）"""
        try:
            count = self.hooks.inflight_count()
        except Exception:
            return False
        return isinstance(count, int) and count > 0

    def _idle_blocked(self) -> bool:
        """不开始 / 不累计空闲：本 Worker 有在途请求，或集群种子尚未全部生成（STAB-15）"""
        return self._awaiting_cluster_seeds or self._locally_busy()

    #: 空闲阻塞出队比请求的等待时间多出这么多秒才返回、且没有读到消息时，视为队列后端卡住
    #: （读超时 / 等待连接），这段时间不计入空闲（STAB-02）
    _QUEUE_STALL_GRACE = 5.0

    async def _on_idle(self, idle_count: int) -> bool:
        """集成主动 XCLAIM 扫描（双层回收的主动层）：

        - 累计 idle 时间达到阈值后，扫描 stale pending 消息并重新入队
        - 回收到消息时重置 idle 计时器，避免在新任务消费前超时退出
        - 本 Worker 仍有在途请求、或读队列失败 / 卡住期间不累计空闲（STAB-02）
        """
        if self._idle_blocked():
            # 在途请求结束前不算空闲：它们的子请求会入队，且可能仍在等待卡住的 Redis；
            # 集群种子尚未全部生成时同样不算空闲（STAB-15）
            self.idle_since = None
        idle_timeout = self.idle_timeout
        if idle_timeout > 0:
            if self.idle_since is not None:
                remaining = idle_timeout - (time.monotonic() - self.idle_since)
            else:
                remaining = idle_timeout
            if remaining <= 0:
                self.logger.info(f"Worker idle for {idle_timeout}s, exiting")
                return True
        else:
            remaining = 30.0

        wait_timeout = min(30.0, max(1.0, remaining))
        # 未收到 Pub/Sub 推送时，退出 / 暂停信号靠主循环轮询 control:state 读到：
        # 空闲等待不超过轮询间隔，避免其他 worker 在协调退出后还要多等一整轮（约 30 秒）
        if self._control_poll_interval > 0:
            wait_timeout = min(wait_timeout, max(1.0, self._control_poll_interval))
        scan_start = time.monotonic()
        scheduler = self.hooks.get_scheduler()
        try:
            request = (
                await self._blocking_get(scheduler, wait_timeout) if scheduler else None
            )
        except QueueBackendUnavailable as e:
            await self._on_queue_unavailable(e, scan_start)
            return bool(self._stop_signal.is_set())
        if self._queue_failures:
            self.logger.info(
                "Queue backend recovered after %d failed reads", self._queue_failures
            )
            self._queue_failures = 0
        actual_wait = time.monotonic() - scan_start
        if self._stop_signal.is_set():
            return True

        if request:
            self.idle_since = None
            self.idle_scan_counter = 0.0
            self.hooks.dispatch(request)
        elif actual_wait > wait_timeout + self._QUEUE_STALL_GRACE:
            # 读超时 / 等待连接远超请求的阻塞时间：队列后端卡住（如 CLIENT PAUSE），不是队列空
            self.logger.warning(
                "Queue read stalled for %.0fs (requested %.0fs); not counted as idle",
                actual_wait,
                wait_timeout,
            )
            if self.idle_since is not None:
                self.idle_since += actual_wait
        else:
            if self._awaiting_cluster_seeds:
                # 队列空时顺带读一次种子完成标记（不必等关注循环的下一轮），读到后开始空闲计时
                try:
                    await self._cluster_seeds_done()
                except Exception as e:
                    self.logger.debug("Seed completion marker check failed: %s", e)
            if self._idle_blocked():
                # 本 Worker 仍有在途请求 / 集群种子未生成完：不开始空闲计时（stale 扫描照常）
                self.idle_since = None
            elif self.idle_since is None:
                self.idle_since = time.monotonic()

            self.idle_scan_counter += actual_wait
            if self.idle_scan_counter >= self.xclaim_scan_interval:
                self.idle_scan_counter = 0.0
                self.inc_stats_counter('queue/xclaim/scan_runs', 1)
                claimed = await self.claim_stale_pending()
                if claimed > 0:
                    self.inc_stats_counter('queue/xclaim/recovered_total', claimed)
                    self.idle_since = None

            if idle_timeout > 0 and self.idle_since is not None:
                if time.monotonic() - self.idle_since >= idle_timeout:
                    self.logger.info(
                        f"Distributed worker idle for {idle_timeout}s, exiting"
                    )
                    return True
        return False

    #: 队列后端故障时的首次退避（秒），之后翻倍，上限 30 秒（UTILA-B19）
    _QUEUE_RETRY_BASE_DELAY = 1.0

    async def _on_queue_unavailable(
        self, error: QueueBackendUnavailable, started: float
    ) -> None:
        """出队时队列后端故障（UTILA-B19）：告警、退避后重试，故障时间不计入空闲。

        此前 Redis 故障被当作"队列空"：worker 累计空闲直至 DISTRIBUTED_WORKER_IDLE_TIMEOUT
        后退出，Redis 恢复时集群里已没有 worker。这里不崩溃、不退出，退避 1→2→4…≤30 秒
        （收到停止信号立即返回），并把这段时间从空闲计时中扣除。
        """
        self._queue_failures += 1
        self.inc_stats_counter('queue/backend_unavailable', 1)
        delay = min(
            30.0, self._QUEUE_RETRY_BASE_DELAY * 2 ** min(self._queue_failures - 1, 5)
        )
        # 前 3 次与之后每 20 次告警一次，其余降为 debug，避免长时间故障刷屏
        noisy = self._queue_failures <= 3 or self._queue_failures % 20 == 0
        log = self.logger.warning if noisy else self.logger.debug
        log(
            "Queue backend unavailable (attempt %d), retrying in %.0fs: %s",
            self._queue_failures,
            delay,
            error,
        )
        try:
            await asyncio.wait_for(self._stop_signal.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass
        if self.idle_since is not None:
            # 故障期间不计入空闲：把空闲起点后移这段时间
            self.idle_since += time.monotonic() - started

    async def claim_stale_pending(self) -> int:
        """主动扫描并回收 stale pending 消息，返回重新入队的消息数。"""
        legacy = self._legacy('try_claim_stale_pending')
        if legacy is not None:
            return await legacy()
        return await self._claim_stale_pending()

    async def _claim_stale_pending(self) -> int:
        """经 ``QueueManager.recover_stale``（QUE-02）回收；后端不支持回收（非 Stream 队列）时返回 0。"""
        try:
            scheduler = self.hooks.get_scheduler()
            queue_manager = getattr(scheduler, 'queue_manager', None)
            if queue_manager is None:
                return 0
            claimed = await queue_manager.recover_stale(
                min_idle_sec=self.xclaim_min_idle,
                count=self.xclaim_batch,
            )
            if claimed > 0:
                self.logger.info(
                    f"Actively claimed {claimed} stale pending tasks during idle, "
                    f"re-enqueued for processing"
                )
                self.hooks.wake()
            return claimed
        except Exception as e:
            self.logger.debug("Stale pending scan failed: %s", e)
            return 0

    # ------------------------------------------------------------------
    # 分布式 ACK / 错误分类
    # ------------------------------------------------------------------
    async def ack(
        self,
        request,
        success: bool,
        error: Optional[Exception] = None,
        *,
        result: Any = None,
    ) -> None:
        """请求结束时确认 Stream 消息：成功 XACK，失败按错误分类 NACK（非分布式为空操作）"""
        state = self.state
        if not state.worker_id:
            return
        await ack_stream_message(
            request,
            worker_id=state.worker_id,
            scheduler=self.hooks.get_scheduler(),
            success=success,
            error=error,
            task_tracker=state.task_tracker,
            logger=self.logger,
            stats=self.hooks.get_stats(),
            result=result,
        )

    def classify_error(self, exc: Exception):
        """按 TaskTracker 规则对异常分类（未启用分布式时为 RETRY）"""
        tracker = self.state.task_tracker
        if tracker is not None:
            return tracker.classify_error(exc)
        from crawlo.queue.task_tracker import TaskResult

        return TaskResult.RETRY


__all__ = ['ClusterNode', 'EngineHooks', 'EngineClusterHooks', 'CLUSTER_AVAILABLE']
