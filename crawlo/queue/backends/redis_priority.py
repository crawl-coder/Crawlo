import asyncio
import json
import os
import time
import traceback
from typing import Optional, List, Sequence, Tuple, Any

# 尝试导入Redis集群支持
try:
    from redis.asyncio.cluster import RedisCluster

    REDIS_CLUSTER_AVAILABLE = True
except ImportError:
    RedisCluster = None
    REDIS_CLUSTER_AVAILABLE = False

import msgpack

from crawlo.queue.legacy_pickle import is_legacy_pickle, legacy_queue_hint

from crawlo.http.request import Request
from crawlo.logging import get_logger
from crawlo.errors import ErrorContext
from crawlo.utils.errors.error_handler import ErrorHandler
from crawlo.utils.request.request_serializer import RequestSerializer
from crawlo.utils.redis import get_redis_pool, RedisConnectionPool, RedisKeyManager


# 创建logger实例
logger = get_logger(__name__)


# 单次 BZPOPMIN 阻塞上限（秒），须短于连接池 socket_timeout=30
_MAX_BZPOP_TIMEOUT = 25

# QUE-07：出队原子化——弹出 member、读出并删除载荷在同一个 Lua 中完成
# （此前 ZPOPMIN / HGET / HDEL 三次往返，进程在中间退出会留下孤儿载荷）
_LUA_POP = """
local r = redis.call('ZPOPMIN', KEYS[1])
if #r == 0 then return false end
local data = redis.call('HGET', KEYS[2], r[1])
redis.call('HDEL', KEYS[2], r[1])
return {r[1], r[2], data or false}
"""

# BZPOPMIN 已弹出 member 后，读出并删除其载荷
_LUA_TAKE_DATA = """
local data = redis.call('HGET', KEYS[1], ARGV[1])
redis.call('HDEL', KEYS[1], ARGV[1])
return data or false
"""


class RedisPriorityQueue:
    """
    基于 Redis 的分布式异步优先级队列
    """

    _stats: dict

    #: QUE-07：True 时新写入的 ZSET member 仍为 ``hash(url) & 0x7FFFFFFF``（旧行为：同 URL
    #: 不同 method/body 合并、31 位碰撞覆盖、各进程 PYTHONHASHSEED 不同导致重试计数错乱，[03 B3]）；
    #: 默认 False：member = 请求指纹 + 唯一后缀。读取对两种 member 都兼容
    legacy_member_hash: bool = False

    def __init__(
        self,
        redis_url: Optional[str] = None,
        queue_name: Optional[str] = None,
        failed_queue: Optional[str] = None,
        max_retries: int = 3,
        timeout: int = 300,
        max_connections: int = 10,
        project_name: str = "default",
        spider_name: Optional[str] = None,
        is_cluster: bool = False,
        cluster_nodes: Optional[List[str]] = None,
        serialization_format: str = 'msgpack',  # 安全序列化格式
        redis_shared_mode: bool = True,  # 新增：Redis连接池共享模式
    ) -> None:
        """
        初始化 Redis 优先级队列

        Args:
            redis_url: Redis连接URL
            queue_name: 队列名称（可选，自动生成）
            failed_queue: 失败队列名称（可选，自动生成）
            max_retries: 最大重试次数
            timeout: 超时时间（秒）
            max_connections: 最大连接数
            project_name: 项目名称
            spider_name: 爬虫名称（可选）
            is_cluster: 是否为集群模式
            cluster_nodes: 集群节点列表
            serialization_format: 序列化格式
            redis_shared_mode: Redis连接池共享模式，True为共享模式，False为独立模式
        """
        # 移除直接使用 os.getenv()，要求通过参数传递 redis_url
        if redis_url is None:
            # 如果没有提供 redis_url，则抛出异常，要求在 settings 中配置
            raise ValueError(
                "redis_url must be provided. Configure it in settings instead of using os.getenv()"
            )

        self.redis_url: str = redis_url
        self.is_cluster: bool = is_cluster
        self.cluster_nodes: Optional[List[str]] = cluster_nodes

        # 存储Redis连接池共享模式
        self._redis_shared_mode = redis_shared_mode  # 存储Redis连接池共享模式

        # 创建 Redis Key 管理器
        self.key_manager = RedisKeyManager(project_name, spider_name)

        # 添加调试信息
        logger.debug(
            f"RedisPriorityQueue initialized with project_name: {project_name}, spider_name: {spider_name}"
        )

        # 如果未提供 queue_name，则根据 key_manager 自动生成
        self.queue_name = queue_name or self.key_manager.get_requests_queue_key()

        # 如果未提供 failed_queue，则根据 key_manager 自动生成
        self.failed_queue = failed_queue or self.key_manager.get_failed_queue_key()

        self.max_retries: int = max_retries
        self.timeout: int = timeout
        self.max_connections: int = max_connections
        self._redis_pool: Optional[RedisConnectionPool] = None
        self._redis: Optional[Any] = None
        self._lock: asyncio.Lock = asyncio.Lock()
        # pickle 不再作为 Redis 线的序列化格式：外部可写的 Redis 数据直接反序列化
        # 等于远程代码执行。旧配置静默迁移到 msgpack。
        if serialization_format not in ('json', 'msgpack'):
            serialization_format = 'msgpack'
        self.serialization_format: str = serialization_format
        self.request_serializer: RequestSerializer = RequestSerializer(
            serialization_format=serialization_format
        )
        self._serialization_validated: bool = False
        self._scripts: dict = {}

    def _serialize(self, data: Any) -> bytes:
        """将请求字典编码为 Redis 可存储的字节串。"""
        if self.serialization_format == 'json':
            return json.dumps(data, ensure_ascii=False, default=str).encode('utf-8')
        return msgpack.packb(data, default=str, use_bin_type=True)

    def _deserialize(self, raw: bytes) -> Any:
        """从 Redis 字节串还原请求字典（不执行任意对象构造）。"""
        if self.serialization_format == 'json':
            return json.loads(raw.decode('utf-8'))
        return msgpack.unpackb(raw, raw=False, strict_map_key=False)

    async def connect(self, max_retries: int = 3, delay: int = 1) -> None:
        """
        异步连接 Redis，支持重试

        Args:
            max_retries: 最大重试次数
            delay: 重试延迟时间（秒）

        Returns:
            Optional[Any]: Redis 客户端实例
        """
        async with self._lock:
            if self._redis is not None:
                # 如果已经连接，测试连接是否仍然有效
                try:
                    await self._redis.ping()
                    return self._redis
                except Exception:
                    # 连接失效，重新连接
                    self._redis = None

            for attempt in range(max_retries):
                try:
                    # 使用优化的连接池，确保 decode_responses=False 以避免编码问题
                    self._redis_pool = get_redis_pool(
                        self.redis_url,
                        is_cluster=self.is_cluster,
                        cluster_nodes=self.cluster_nodes,
                        max_connections=self.max_connections,
                        socket_connect_timeout=5,
                        socket_timeout=30,
                        health_check_interval=30,
                        retry_on_timeout=True,
                        decode_responses=False,  # 确保不自动解码响应
                        encoding='utf-8',
                        shared=self._redis_shared_mode,  # 使用配置的连接池管理模式
                    )

                    self._redis = await self._redis_pool.get_connection()

                    # 测试连接
                    if self._redis:
                        await self._redis.ping()

                        # 验证序列化格式（仅一次）
                        if not self._serialization_validated:
                            self._validate_serialization_format()
                            self._serialization_validated = True
                    return self._redis
                except Exception as e:
                    error_msg = f"Redis 连接失败 (尝试 {attempt + 1}/{max_retries}, Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name}): {e}"
                    logger.warning(error_msg)
                    logger.debug(f"详细错误信息:\n{traceback.format_exc()}")
                    if attempt < max_retries - 1:
                        await asyncio.sleep(delay)
                    else:
                        raise ConnectionError(
                            f"无法连接 Redis (Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name}): {e}"
                        )

    async def _ensure_connection(self) -> None:
        """未连接时建立连接。

        QUE-07：不再每次操作前 PING（每个请求多一次往返）；连接池会丢弃断开的连接、
        下一条命令自动重连，命令本身的失败由各方法的异常处理兜底。
        """
        if self._redis is None:
            await self.connect()

    async def _eval(self, lua: str, keys: list, args: list):
        """以 EVALSHA 执行 Lua（脚本对象按客户端缓存；NOSCRIPT 时 redis-py 自动回退 EVAL）"""
        client = self._redis
        if client is None:
            raise ConnectionError("Redis 未连接")
        cached = self._scripts.get(lua)
        if cached is None or cached[0] is not client:
            cached = (client, client.register_script(lua))
            self._scripts[lua] = cached
        return await cached[1](keys=keys, args=args)

    def _queue_key(self) -> str:
        return (
            f"{self.queue_name}{{queue}}"
            if self._is_cluster_mode()
            else self.queue_name
        )

    def _data_key(self) -> str:
        key = self.key_manager.get_requests_data_key()
        return f"{key}{{queue}}" if self._is_cluster_mode() else key

    def _validate_serialization_format(self) -> None:
        """
        验证序列化格式是否正常工作（仅在连接时调用一次）

        Raises:
            RuntimeError: 如果序列化验证失败
        """
        try:
            # 创建测试请求
            test_request = Request('http://test.example.com/validate')

            # 测试序列化
            request_data = self.request_serializer.prepare_for_serialization(
                test_request
            )

            # 测试序列化格式
            serialized = self._serialize(request_data)
            deserialized = self._deserialize(serialized)
            assert isinstance(deserialized, dict), "反序列化结果不是 dict"  # nosec B101

            logger.debug(
                f"Serialization format '{self.serialization_format}' validated successfully"
            )
        except Exception as e:
            raise RuntimeError(f"Serialization validation failed: {e}")

    def _is_cluster_mode(self) -> bool:
        """
        检查是否为集群模式

        Returns:
            bool: 是否为集群模式
        """
        if REDIS_CLUSTER_AVAILABLE and RedisCluster is not None:
            # 检查 _redis 是否为 RedisCluster 实例
            if self._redis is not None and isinstance(self._redis, RedisCluster):
                return True
        return False

    async def put(self, request: 'Request', priority: int = 0) -> bool:
        """
        放入请求到队列

        Args:
            request: 请求对象
            priority: 优先级

        Returns:
            bool: 是否成功放入队列
        """
        try:
            await self._ensure_connection()
            if not self._redis:
                return False

            # 修复优先级行为一致性问题
            # 原来: score = -priority （导致priority大的先出队）
            # 现在: score = priority （确保priority小的先出队，与内存队列一致）
            score = priority
            key = self._get_request_key(request)

            # 🔥 使用 Request.to_dict() 序列化
            request_data = self.request_serializer.prepare_for_serialization(request)

            # 根据配置的序列化格式进行序列化（移除冗余验证，已在连接时验证）
            serialized = self._serialize(request_data)

            # 处理集群模式下的操作
            try:
                if self._is_cluster_mode():
                    # 在集群模式下，确保所有键都在同一个slot中
                    # 可以通过在键名中添加相同的哈希标签来实现
                    hash_tag = "{queue}"  # 使用哈希标签确保键在同一个slot
                    queue_name_with_tag = f"{self.queue_name}{hash_tag}"
                    data_key_with_tag = (
                        self.key_manager.get_requests_data_key() + hash_tag
                    )

                    pipe = self._redis.pipeline()
                    pipe.zadd(queue_name_with_tag, {key: score})
                    pipe.hset(data_key_with_tag, key, serialized)
                    result = await pipe.execute()

                    # 记录序列化格式信息
                    logger.debug(
                        f"Request enqueued with {self.serialization_format} serialization (Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name}): {request.url}"
                    )
                else:
                    pipe = self._redis.pipeline()
                    pipe.zadd(self.queue_name, {key: score})
                    pipe.hset(self.key_manager.get_requests_data_key(), key, serialized)
                    result = await pipe.execute()

                    # 记录序列化格式信息
                    logger.debug(
                        f"Request enqueued with {self.serialization_format} serialization (Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name}): {request.url}"
                    )
            except Exception as e:
                logger.error(
                    f"Redis队列操作失败 (Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name}): {e}"
                )
                logger.debug(f"详细错误信息:\n{traceback.format_exc()}")
                return False

            if result is not None:
                # zadd 返回: 1=新增, 0=已存在(不重复入队), None=管道错误
                # hset 返回: 1=新增, 0=已更新
                is_new = result[0] > 0 if result[0] is not None else False
                if is_new:
                    logger.debug(
                        f"成功入队 (Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name}): {request.url}"
                    )
                    if hasattr(self, '_stats'):
                        self._stats['successful_puts'] = (
                            self._stats.get('successful_puts', 0) + 1
                        )
                    else:
                        self._stats = {'successful_puts': 1}
                else:
                    logger.debug(
                        f"请求已在队列中，跳过 (Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name}): {request.url}"
                    )
                # 管道操作成功（即使 member 已存在也算操作成功，只是不入队）
                return True
            else:
                logger.error(
                    f"Redis管道执行失败 (Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name}): {request.url}"
                )
                if hasattr(self, '_stats'):
                    self._stats['failed_puts'] = self._stats.get('failed_puts', 0) + 1
                else:
                    self._stats = {'failed_puts': 1}
                return False
        except Exception as e:
            error_context = ErrorContext(
                context=f"放入队列失败 (Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name})"
            )
            ErrorHandler(__name__).handle_error(
                e, context=error_context, raise_error=False
            )
            return False

    async def _put_many(self, items: Sequence[Tuple['Request', int]]) -> List[bool]:
        """一次 pipeline 入队多个请求（PERF-02，框架内部：种子按批入队），返回逐条是否成功。

        每条 ZADD + HSET 与 :meth:`put` 相同；整批出错时全部返回 False（与 :meth:`put` 一样不重试），
        由调度器按单个入队失败处理（STAB-01：后端不可达时等待恢复后重试）。
        """
        results = [False] * len(items)
        try:
            await self._ensure_connection()
            if not self._redis:
                return results
            if self._is_cluster_mode():
                hash_tag = "{queue}"
                queue_name = f"{self.queue_name}{hash_tag}"
                data_key = self.key_manager.get_requests_data_key() + hash_tag
            else:
                queue_name = self.queue_name
                data_key = self.key_manager.get_requests_data_key()
            # (位置, 成员键, 序列化数据, score)；与 put 相同：score = priority（数值小的先出队）
            entries: List[Tuple[int, str, Any, int]] = []
            for index, (request, priority) in enumerate(items):
                try:
                    serialized = self._serialize(
                        self.request_serializer.prepare_for_serialization(request)
                    )
                except Exception as e:
                    logger.error(f"请求序列化失败，未入队: {e}")
                    continue
                entries.append(
                    (index, self._get_request_key(request), serialized, priority)
                )
            if not entries:
                return results
            pipe = self._redis.pipeline()
            for _, key, serialized, score in entries:
                pipe.zadd(queue_name, {key: score})
                pipe.hset(data_key, key, serialized)
            replies = await pipe.execute(raise_on_error=False)
        except Exception as e:
            logger.error(
                f"Redis队列批量入队失败 (Project: {self.key_manager.project_name}, "
                f"Spider: {self.key_manager.spider_name}): {e}"
            )
            return results
        succeeded = 0
        for pos, (index, _, _, _) in enumerate(entries):
            zadd_reply = replies[2 * pos]
            hset_reply = replies[2 * pos + 1]
            if zadd_reply is None or isinstance(zadd_reply, Exception):
                continue
            if isinstance(hset_reply, Exception):
                continue
            results[index] = True
            succeeded += 1
        stats = getattr(self, '_stats', None)
        if stats is None:
            stats = self._stats = {}
        stats['successful_puts'] = stats.get('successful_puts', 0) + succeeded
        if succeeded < len(items):
            stats['failed_puts'] = stats.get('failed_puts', 0) + len(items) - succeeded
        return results

    async def put_batch(
        self, requests: List[Tuple['Request', int]], batch_size: int = 50
    ) -> int:
        """
        批量入队请求（减少网络 RTT）

        使用 pipeline 将多个入队操作合并为一次网络往返，
        批量入队大量请求时显著提升性能。

        Args:
            requests: (request, priority) 元组列表
            batch_size: 每批次最大请求数（默认 50），避免单次 pipeline 过大

        Returns:
            int: 成功入队的请求数量
        """
        if not requests:
            return 0

        try:
            await self._ensure_connection()
            if not self._redis:
                return 0

            total_success = 0

            # 分批处理，避免单次 pipeline 过大
            for i in range(0, len(requests), batch_size):
                batch = requests[i : i + batch_size]

                try:
                    # 构建 pipeline 操作
                    if self._is_cluster_mode():
                        hash_tag = "{queue}"
                        queue_name_with_tag = f"{self.queue_name}{hash_tag}"
                        data_key_with_tag = (
                            self.key_manager.get_requests_data_key() + hash_tag
                        )

                        pipe = self._redis.pipeline()
                        for request, priority in batch:
                            key = self._get_request_key(request)
                            request_data = (
                                self.request_serializer.prepare_for_serialization(
                                    request
                                )
                            )

                            serialized = self._serialize(request_data)

                            pipe.zadd(queue_name_with_tag, {key: priority})
                            pipe.hset(data_key_with_tag, key, serialized)

                        results = await pipe.execute()
                    else:
                        pipe = self._redis.pipeline()
                        for request, priority in batch:
                            key = self._get_request_key(request)
                            request_data = (
                                self.request_serializer.prepare_for_serialization(
                                    request
                                )
                            )

                            serialized = self._serialize(request_data)

                            pipe.zadd(self.queue_name, {key: priority})
                            pipe.hset(
                                self.key_manager.get_requests_data_key(),
                                key,
                                serialized,
                            )

                        results = await pipe.execute()

                    # 统计成功数（每两个操作一组: zadd + hset）
                    # zadd 返回 1=新增, 0=已存在(skip), None=错误
                    # 管道无错误即算成功（已存在的请求不重复入队）
                    batch_success = 0
                    for j in range(0, len(results), 2):
                        if results[j] is not None:
                            batch_success += 1

                    total_success += batch_success

                    if batch_success < len(batch):
                        logger.debug(
                            f"批次部分成功: {batch_success}/{len(batch)} "
                            f"(Project: {self.key_manager.project_name}, "
                            f"Spider: {self.key_manager.spider_name})"
                        )

                except Exception as batch_error:
                    logger.error(
                        f"批次入队失败 (Project: {self.key_manager.project_name}, "
                        f"Spider: {self.key_manager.spider_name}): {batch_error}"
                    )
                    logger.debug(f"详细错误信息:\n{traceback.format_exc()}")

            # 更新统计
            if hasattr(self, '_stats'):
                self._stats['successful_puts'] = (
                    self._stats.get('successful_puts', 0) + total_success
                )
            else:
                self._stats = {'successful_puts': total_success}

            logger.info(
                f"批量入队完成: {total_success}/{len(requests)} "
                f"(Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name})"
            )

            return total_success

        except Exception as e:
            error_context = ErrorContext(
                context=f"批量入队失败 (Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name})"
            )
            ErrorHandler(__name__).handle_error(
                e, context=error_context, raise_error=False
            )
            return 0

    async def try_get(self) -> Optional['Request']:
        """不等待的出队（QUE-10）：队列为空时立即返回 None。

        跳过脏数据 / 旧 pickle 数据 / 无法解析的数据，直到取到一个有效请求或队列为空。
        """
        try:
            await self._ensure_connection()
            if not self._redis:
                return None
            return await self._pop_valid()
        except Exception as e:
            ErrorHandler(__name__).handle_error(
                e,
                context=ErrorContext(
                    context=f"获取队列任务失败 (Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name})"
                ),
                raise_error=False,
            )
            return None

    async def _pop_valid(self) -> Optional['Request']:
        queue_key = self._queue_key()
        data_key = self._data_key()
        while True:
            # 弹出 member + 读出并删除载荷：一次 Lua 往返（QUE-07）
            popped = await self._eval(_LUA_POP, [queue_key, data_key], [])
            if not popped:
                return None
            key, score, serialized = popped
            if not serialized:
                # 脏数据：ZSET 中有 member 但 hash 中无载荷（已一并清除）
                continue
            request = await self._deserialize_request(
                serialized, key, data_key, score=float(score), consumed=True
            )
            if request:
                return request

    async def get(self, timeout: float = 5.0) -> Optional['Request']:
        """
        获取请求（带超时）

        队列为空时按 5ms 起、翻倍至 50ms 的间隔重试，直到 ``timeout``（QUE-10：此前每 1ms
        一次 ZPOPMIN，空队列等待 5 秒约 5000 次往返）。需要长时间等待时用 ``get_blocking()``
        （BZPOPMIN，服务端阻塞）。

        Args:
            timeout: 最大等待时间（秒）；0 或负数时只尝试一次

        Returns:
            Optional[Request]: 请求对象或 None
        """
        try:
            await self._ensure_connection()
            if not self._redis:
                return None
            deadline = time.monotonic() + max(0.0, timeout or 0.0)
            backoff = 0.005
            while True:
                request = await self._pop_valid()
                if request is not None:
                    return request
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                await asyncio.sleep(min(backoff, remaining))
                backoff = min(backoff * 2, 0.05)
        except Exception as e:
            error_context = ErrorContext(
                context=f"获取队列任务失败 (Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name})"
            )
            ErrorHandler(__name__).handle_error(
                e, context=error_context, raise_error=False
            )
            return None

    def _legacy_queue_key(self) -> str:
        """旧 pickle 数据的隔离 ZSET（与主队列同 hash tag，Cluster 下同槽）"""
        key = f"{self.queue_name}:legacy"
        return f"{key}{{queue}}" if self._is_cluster_mode() else key

    async def _quarantine_legacy(
        self, key, score, data_key=None, serialized=None
    ) -> None:
        """隔离旧 pickle 数据：数据留在 data hash，key 移入 legacy ZSET，等待迁移。"""
        if self._redis is None:
            return
        if data_key is not None and serialized is not None:
            # 原子出队已删除载荷：放回 data hash 供 migrate-queue 迁移
            await self._redis.hset(data_key, key, serialized)
        await self._redis.zadd(
            self._legacy_queue_key(), {key: score if score is not None else 0}
        )
        self._legacy_count = getattr(self, '_legacy_count', 0) + 1
        if self._legacy_count == 1:
            logger.error(
                legacy_queue_hint(
                    self.key_manager.project_name, self.key_manager.spider_name
                )
            )
        else:
            logger.debug(f"Quarantined legacy pickle request: {key}")

    async def _deserialize_request(
        self, serialized, key, data_key, queue_name=None, score=None, consumed=False
    ):
        """反序列化请求，含脏数据清理

        统一处理 get() 和 get_blocking() 的反序列化逻辑。

        Args:
            serialized: 序列化数据，None 表示 hget 失败（脏数据清理）
            key: 请求 key
            data_key: Redis data key
            queue_name: 队列名（脏数据清理时用于 zrem）
            consumed: 载荷已由出队 Lua 从 data hash 删除（无需再 HDEL）

        Returns:
            Optional[Request]: 请求对象或 None
        """
        if not serialized:
            # 脏数据清理：ZSET 中有 key 但 hash 中无对应数据
            await self._redis.hdel(data_key, key)
            if queue_name:
                await self._redis.zrem(queue_name, key)
            return None

        if is_legacy_pickle(serialized):
            # 旧版本写入的 pickle 数据：不解析（安全）、不删除（避免丢任务），隔离待迁移
            try:
                await self._quarantine_legacy(
                    key, score, data_key, serialized if consumed else None
                )
            except Exception as quarantine_error:
                logger.error(
                    f"Failed to quarantine legacy request {key}: {quarantine_error}"
                )
            return None

        try:
            data = self._deserialize(serialized)

            if isinstance(data, Request):
                request = data
            elif isinstance(data, dict):
                request = Request.from_dict(data)
            else:
                raise TypeError(
                    f"Unexpected data type after deserialization: {type(data).__name__}"
                )
        except Exception as deserialize_error:
            error_details = {
                'error': str(deserialize_error),
                'error_type': type(deserialize_error).__name__,
                'key': key,
                'data_type': type(data).__name__ if 'data' in locals() else 'N/A',
                'serialized_type': type(serialized).__name__,
                'serialized_preview': repr(serialized[:100]) if serialized else 'None',
            }
            logger.error(
                f"Failed to deserialize request (Project: {self.key_manager.project_name}, "
                f"Spider: {self.key_manager.spider_name}): {error_details}"
            )

            # 清理脏数据
            try:
                if not consumed:
                    await self._redis.hdel(data_key, key)
                if queue_name:
                    await self._redis.zrem(queue_name, key)
                logger.warning(
                    f"Cleaned up corrupted request data (Project: {self.key_manager.project_name}, "
                    f"Spider: {self.key_manager.spider_name}): {key}"
                )
            except Exception as cleanup_error:
                logger.error(
                    f"Failed to cleanup corrupted data (Project: {self.key_manager.project_name}, "
                    f"Spider: {self.key_manager.spider_name}): {cleanup_error}"
                )
            return None

        # 成功出队：删除 data hash 中的载荷，避免 requests_data 无限增长（QUE-B3b）。
        # 删除失败不影响本次出队（请求已在内存中），仅留下可被下次同 key 覆盖的残留。
        if consumed:
            return request
        try:
            await self._redis.hdel(data_key, key)
        except Exception as hdel_error:
            logger.debug(f"Failed to delete consumed request data {key}: {hdel_error}")
        return request

    async def get_blocking(self, timeout: float = 30.0) -> Optional['Request']:
        """
        阻塞式获取请求（使用 BZPOPMIN）

        与 get() 的区别：
        - get(): 非阻塞，空则立即返回 None（向后兼容）
        - get_blocking(): BZPOPMIN 阻塞等待，timeout 秒内无数据返回 None

        Args:
            timeout: 阻塞等待超时（秒），0 = 非阻塞，None = 永久阻塞

        Returns:
            Optional[Request]: 请求对象或 None（超时）
        """
        try:
            await self._ensure_connection()
            if not self._redis:
                return None

            # BZPOPMIN 要求 timeout 为整数（秒）。单次阻塞必须短于连接的 socket_timeout（30s）：
            # 否则客户端先超时放弃，服务端随后弹出的元素无人接收、请求直接丢失（QUE-B28 同类）。
            # timeout=None（永久阻塞）也按上限分段，由调用方循环等待。
            limit = _MAX_BZPOP_TIMEOUT
            bzpop_timeout = (
                limit if timeout is None else min(limit, max(1, int(timeout)))
            )

            # 集群模式：与 get() 一致的 hash tag 处理
            if self._is_cluster_mode():
                hash_tag = "{queue}"
                queue_name_with_tag = f"{self.queue_name}{hash_tag}"
                result = await self._redis.bzpopmin(
                    queue_name_with_tag, timeout=bzpop_timeout
                )
            else:
                queue_name_with_tag = self.queue_name
                result = await self._redis.bzpopmin(
                    self.queue_name, timeout=bzpop_timeout
                )

            if not result:
                return None

            _, key, score = result
            data_key = self._data_key()
            # 读出并删除载荷：一次 Lua 往返（QUE-07）
            serialized = await self._eval(_LUA_TAKE_DATA, [data_key], [key])
            if not serialized:
                return None  # 脏数据：ZSET 有 member 但 hash 无载荷

            # 复用现有的反序列化逻辑
            return await self._deserialize_request(
                serialized, key, data_key, score=score, consumed=True
            )

        except Exception as e:
            # Redis < 5.0 不支持 BZPOPMIN → fallback 到轮询
            if "unknown command" in str(e).lower():
                if not getattr(self, '_bzpopmin_unsupported', False):
                    self._bzpopmin_unsupported = True
                    logger.warning(
                        f"BZPOPMIN not supported (Redis < 5.0), "
                        f"falling back to polling for project {self.key_manager.project_name}"
                    )
                # 不额外 sleep，由 engine 层 remaining 控制节奏
                return None
            # 其他 Redis 错误同等处理
            ErrorHandler(__name__).handle_error(
                e,
                context=ErrorContext(
                    context=f"阻塞获取队列任务失败 (Project: {self.key_manager.project_name})"
                ),
                raise_error=False,
            )
            return None

    async def ack(self, request: 'Request') -> None:
        """
        确认任务完成

        Args:
            request: 请求对象
        """
        # 由于我们不再使用处理队列，ack方法现在是一个空操作
        # 任务在从主队列取出时就已经被认为是完成的

    async def fail(self, request: 'Request', reason: str = "") -> None:
        """
        标记任务失败（重新入队至多 ``max_retries`` 次，之后写入失败队列）。

        框架的请求处理路径不调用本方法：下载重试由 RetryMiddleware（``MAX_RETRY_TIMES``）负责，
        因此本方法的重新入队次数与失败队列在正常运行中不起作用（对应配置项已标为无效）。

        Args:
            request: 请求对象
            reason: 失败原因
        """
        try:
            await self._ensure_connection()
            if not self._redis:
                return

            key = self._retry_id(request)
            await self.ack(request)

            retry_key = f"{self.failed_queue}:retries:{key}"
            failed_queue = self.failed_queue

            if self._is_cluster_mode():
                hash_tag = "{queue}"
                retry_key = f"{self.failed_queue}:retries:{key}{hash_tag}"
                failed_queue = f"{self.failed_queue}{hash_tag}"

            retries = await self._redis.incr(retry_key)
            await self._redis.expire(retry_key, 86400)

            if retries <= self.max_retries:
                await self.put(request, priority=request.priority + 1)
                logger.info(
                    f"任务重试 [{retries}/{self.max_retries}] (Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name}): {request.url}"
                )
            else:
                failed_data = {
                    "url": request.url,
                    "reason": reason,
                    "retries": retries,
                    "failed_at": time.time(),
                    "request": self.request_serializer.prepare_for_serialization(
                        request
                    ),
                }
                await self._redis.lpush(failed_queue, self._serialize(failed_data))
                logger.error(
                    f"任务彻底失败 [{retries}次] (Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name}): {request.url}"
                )
        except Exception as e:
            error_context = ErrorContext(
                context=f"标记任务失败失败 (Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name})"
            )
            ErrorHandler(__name__).handle_error(
                e, context=error_context, raise_error=False
            )

    def _get_request_key(self, request: 'Request') -> str:
        """
        生成请求唯一键

        Args:
            request: 请求对象

        Returns:
            str: 请求唯一键
        """
        if self.legacy_member_hash:
            # 旧格式（LEGACY_REDIS_PRIORITY_MEMBER_HASH=True）
            return f"{self.key_manager.namespace}:url:{hash(request.url) & 0x7FFFFFFF}"
        # QUE-07：请求指纹 + 唯一后缀——同 URL 不同 method/body 不再合并，无 31 位碰撞，
        # 与 PYTHONHASHSEED 无关；去重由去重过滤器负责，队列不再按 URL 合并
        return f"{self.key_manager.namespace}:req:{request.fingerprint()}:{os.urandom(6).hex()}"

    def _retry_id(self, request: 'Request') -> str:
        """fail() 重试计数的键：同一请求在各进程一致（不含唯一后缀）"""
        if self.legacy_member_hash:
            return self._get_request_key(request)
        return f"{self.key_manager.namespace}:req:{request.fingerprint()}"

    async def size(self) -> int:
        """
        异步获取队列大小（只检查主队列）

        Returns:
            int: 队列中的元素数量
        """
        try:
            await self._ensure_connection()
            if not self._redis:
                return 0

            # 只检查主队列大小
            if self._is_cluster_mode():
                hash_tag = "{queue}"
                queue_name_with_tag = f"{self.queue_name}{hash_tag}"
                return await self._redis.zcard(queue_name_with_tag)
            else:
                return await self._redis.zcard(self.queue_name)
        except Exception as e:
            error_context = ErrorContext(
                context=f"Failed to get queue size (Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name})"
            )
            ErrorHandler(__name__).handle_error(
                e, context=error_context, raise_error=False
            )
            return 0

    async def close(self) -> None:
        """关闭连接"""
        try:
            # 显式关闭Redis连接
            if self._redis is not None:
                try:
                    # 不再自动清理Redis数据，保留数据以支持断点续爬
                    logger.debug(
                        f"保留Redis数据以支持断点续爬 (Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name})"
                    )

                    # 尝试关闭连接（redis-py 5.x 起 async client 使用 aclose）
                    if hasattr(self._redis, 'aclose'):
                        await self._redis.aclose()

                    # 等待连接关闭完成
                    if hasattr(self._redis, 'wait_closed'):
                        wait_result = self._redis.wait_closed()
                        if asyncio.iscoroutine(wait_result):
                            await wait_result
                except Exception as close_error:
                    logger.warning(
                        f"Error closing Redis connection (Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name}): {close_error}"
                    )
                finally:
                    self._redis = None

            # 释放连接池引用（连接池由全局管理器管理）
            self._redis_pool = None

            logger.debug(
                f"Redis 连接已释放 (Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name})"
            )
        except Exception as e:
            error_context = ErrorContext(
                context=f"释放 Redis 连接失败 (Project: {self.key_manager.project_name}, Spider: {self.key_manager.spider_name})"
            )
            ErrorHandler(__name__).handle_error(
                e, context=error_context, raise_error=False
            )

    def get_stats(self) -> dict:
        """
        获取队列统计信息

        Returns:
            dict: 队列统计信息
        """
        stats = getattr(self, '_stats', {})
        stats['project_name'] = self.key_manager.project_name
        stats['spider_name'] = self.key_manager.spider_name
        stats['queue_name'] = self.queue_name
        return stats
