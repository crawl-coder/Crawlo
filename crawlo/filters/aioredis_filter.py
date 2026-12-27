import asyncio
import hashlib
import inspect
import time
import uuid
from typing import Optional, Dict, Any, List, Sequence, Tuple, TYPE_CHECKING

if TYPE_CHECKING:
    from crawlo.http.request import Request

    # filters 位于 crawler 之下，不能导入它（QUE-14）；这里只需要一个注解名
    Crawler = Any

from redis.asyncio import Redis as _AsyncRedis
from redis.exceptions import NoScriptError

# Try to import Redis cluster support
try:
    from redis.asyncio.cluster import RedisCluster

    REDIS_CLUSTER_AVAILABLE = True
except ImportError:
    RedisCluster = None
    REDIS_CLUSTER_AVAILABLE = False

from crawlo.utils.redact import redact_url
from crawlo.filters import BaseFilter
from crawlo.logging import get_logger
from crawlo.utils.misc import safe_get_config
from crawlo.utils.redis.config import redis_url_from_settings
from crawlo.utils.redis import (
    get_redis_pool,
    RedisConnectionPool,
    RedisKeyManager,
)


# STAB-16 占位：KEYS[1]=指纹集合，KEYS[2]=占位键；ARGV[1]=指纹，ARGV[2]=租期（毫秒），ARGV[3]=占位令牌。
# 返回 1=占位成功（新请求），0=已登记或正被他人占位（重复）。占位键已是本令牌时返回 1：
# redis-py 超时重发（Redis 卡住超过 socket_timeout，服务端稍后执行了第一次）不会把自己的占位当作重复
_CLAIM_LUA = (
    "if redis.call('SISMEMBER', KEYS[1], ARGV[1]) == 1 then return 0 end "
    "if redis.call('SET', KEYS[2], ARGV[3], 'NX', 'PX', ARGV[2]) then return 1 end "
    "if redis.call('GET', KEYS[2]) == ARGV[3] then return 1 end "
    "return 0"
)
# STAB-16 登记：KEYS 同上；ARGV[1]=指纹，ARGV[2]=REDIS_TTL（秒，0=不过期）。
# SADD（新加入时续期）后删除占位键：指纹已登记，此后的占位都会先被 SISMEMBER 判为重复，
# 即使占位已过期并被他人重新占位，删除也无害。可安全重发
_COMMIT_LUA = (
    "local added = redis.call('SADD', KEYS[1], ARGV[1]) "
    "local ttl = tonumber(ARGV[2]) "
    "if added == 1 and ttl > 0 then redis.call('EXPIRE', KEYS[1], ttl) end "
    "redis.call('DEL', KEYS[2]) "
    "return added"
)
# STAB-16 释放：占位键仍是本令牌时删除（KEYS[1]=占位键，ARGV[1]=占位令牌）
_RELEASE_LUA = (
    "if redis.call('GET', KEYS[1]) == ARGV[1] then "
    "return redis.call('DEL', KEYS[1]) end "
    "return 0"
)
_CLAIM_SHA = hashlib.sha1(_CLAIM_LUA.encode(), usedforsecurity=False).hexdigest()
_COMMIT_SHA = hashlib.sha1(_COMMIT_LUA.encode(), usedforsecurity=False).hexdigest()
_RELEASE_SHA = hashlib.sha1(_RELEASE_LUA.encode(), usedforsecurity=False).hexdigest()


def _claim_lease_from_settings(settings) -> int:
    """占位租期（毫秒）：持有者被 kill -9 后，占位须在父请求被回收 / 种子被接手之前失效。

    最早的重放发生在心跳超时（``CLUSTER_WORKER_TIMEOUT``，持有者最后一次心跳最多早于被杀
    ``CLUSTER_HEARTBEAT_INTERVAL``）或 PEL 空闲回收（``DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE``）之后；
    租期取其中最短者的一半，限制在 1～15 秒（默认配置为 15 秒）。正常入队只需毫秒级。
    """
    worker_timeout = safe_get_config(settings, 'CLUSTER_WORKER_TIMEOUT', 90, float)
    heartbeat = safe_get_config(settings, 'CLUSTER_HEARTBEAT_INTERVAL', 15, float)
    min_idle = safe_get_config(settings, 'DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE', 120, float)
    shortest = min(worker_timeout - heartbeat, min_idle)
    return int(min(max(shortest / 2, 1.0), 15.0) * 1000)


class AioRedisFilter(BaseFilter):
    """
    Async request deduplication filter based on Redis sets

    Features:
    - Distributed deduplication across multiple nodes
    - TTL auto-expiration and cleanup
    - Pipeline batch operations for performance
    - Fault tolerance and connection pool management
    - Redis cluster support
    """

    # 连接失败后的重试间隔（秒）；期间请求放行不去重
    _CONNECTION_RETRY_INTERVAL: float = 30.0

    # STAB-16：调度器先占位、入队成功后再登记（SADD），见 BaseFilter._reserve_fingerprint
    _register_after_enqueue: bool = True
    # 占位租期（毫秒）；create_instance 按集群回收的最短时延设置（见 _claim_lease_from_settings）
    _claim_lease_ms: int = 10_000

    def __init__(
        self,
        redis_key: str,
        client: Optional[Any] = None,
        stats: Optional[Dict[str, Any]] = None,
        debug: bool = False,
        log_level: int = 20,  # logging.INFO
        ttl: Optional[int] = None,
    ) -> None:
        """
        Initialize Redis filter

        Args:
            redis_key: Redis key for storing fingerprints
            client: Redis client instance (can be None for lazy init)
            stats: Statistics storage
            debug: Enable debug mode
            log_level: Log level
            ttl: Fingerprint expiration time (seconds)
        """
        self.logger = get_logger(self.__class__.__name__)
        super().__init__(self.logger, stats, debug)

        self.redis_key: str = redis_key
        self.redis = client
        self.ttl: Optional[int] = ttl

        # Save connection pool reference (for lazy initialization)
        self._redis_pool: Optional[RedisConnectionPool] = None

        # Performance counters
        self._redis_operations: int = 0
        self._pipeline_operations: int = 0

        # STAB-16 占位令牌：进程内唯一前缀 + 序号（区分本次占位与他人的占位）
        self._claim_token_prefix: str = f"{uuid.uuid4().hex[:12]}:"
        self._claim_seq: int = 0

        # Connection status flag to avoid repeated connection attempts to failed Redis
        self._connection_failed: bool = False
        # 失败时刻（monotonic），超过 _CONNECTION_RETRY_INTERVAL 后重试连接
        self._connection_failed_at: float = 0.0

    @classmethod
    def create_instance(cls, crawler: 'Crawler') -> 'BaseFilter':
        """
        Create filter instance from crawler configuration

        Args:
            crawler: Crawler instance

        Returns:
            BaseFilter: Filter instance
        """
        settings = crawler.settings

        # REDIS_URL 优先、未设置时由分项拼出（SET-09：优先级只在 redis_url_from_settings 定义）
        redis_url = redis_url_from_settings(settings)

        # Get project name
        project_name = safe_get_config(settings, 'PROJECT_NAME', 'crawlo')

        # 爬虫名优先取本 crawler 的 spider（settings 中的 SPIDER_NAME 仅作回退）
        spider = getattr(crawler, 'spider', None)
        spider_name = getattr(spider, 'name', None) if spider else None
        if not spider_name:
            spider_name = safe_get_config(settings, 'SPIDER_NAME')

        # Create Redis Key manager
        key_manager = RedisKeyManager(project_name, spider_name)

        # Generate dedup request key
        redis_key = key_manager.get_dedup_request_key()

        # Get TTL configuration
        ttl = safe_get_config(settings, 'REDIS_TTL', 0, int)

        # Get debug configuration
        debug = safe_get_config(settings, 'FILTER_DEBUG', False, bool)
        log_level = safe_get_config(settings, 'LOG_LEVEL_NUM', 20, int)  # 默认INFO级别

        # Create filter instance
        instance = cls(
            redis_key=redis_key,
            client=None,
            stats=crawler.stats,
            ttl=ttl,
            debug=debug,
            log_level=log_level,
        )

        # 去重指纹可配置纳入的 header / meta（默认空 = 不参与，见 BaseFilter._get_fingerprint）
        instance._dupe_include_headers = safe_get_config(
            settings, 'DUPEFILTER_INCLUDE_HEADERS', [], list
        )
        instance._dupe_include_meta = safe_get_config(
            settings, 'DUPEFILTER_INCLUDE_META', [], list
        )
        instance._claim_lease_ms = _claim_lease_from_settings(settings)

        # Get Redis connection pool
        try:
            redis_pool = get_redis_pool(redis_url)
            # 保存连接池引用，以便在需要时获取连接
            instance._redis_pool = redis_pool
        except Exception as e:
            # If connection pool creation fails, check if it's a password error
            if (
                'AUTH' in str(e).upper()
                or 'PASSWORD' in str(e).upper()
                or 'INVALID PASSWORD' in str(e).upper()
            ):
                instance.logger.error(f"Redis authentication failed: {e}")
                instance.logger.error(
                    f"Please check Redis password configuration: {redact_url(redis_url)}"
                )
                # Still try to continue, but mark connection as failed
                instance._connection_failed = True
            else:
                instance.logger.error(f"无法创建Redis连接池: {e}")

        return instance

    async def _get_redis_client(self):
        """
        Get Redis client instance (lazy initialization)

        Returns:
            Redis client instance
        """
        # If connection recently failed, skip until the retry interval elapses
        # (QUE-B16: 此前一次失败后永久不再去重)
        if self._connection_failed:
            if (
                time.monotonic() - self._connection_failed_at
                < self._CONNECTION_RETRY_INTERVAL
            ):
                return None
            self._connection_failed = False

        if self.redis is None and self._redis_pool is not None:
            try:
                connection = await self._redis_pool.get_connection()
                # Ensure it returns a Redis client rather than connection pool itself
                if hasattr(connection, 'ping'):
                    self.redis = connection
                else:
                    self.redis = connection
            except Exception as e:
                self._connection_failed = True
                self._connection_failed_at = time.monotonic()
                self.logger.error(
                    f"Redis connection failed, requests pass without dedup; "
                    f"retrying in {self._CONNECTION_RETRY_INTERVAL:.0f}s: {e}"
                )
                return None
        return self.redis

    def _is_cluster_mode(self) -> bool:
        """
        Check if in cluster mode

        Returns:
            bool: Whether in cluster mode
        """
        if REDIS_CLUSTER_AVAILABLE and RedisCluster is not None:
            # Check if redis is a RedisCluster instance
            if self.redis is not None and isinstance(self.redis, RedisCluster):
                return True
        return False

    def requested(self, request: 'Request') -> bool:
        """
        Check if request already exists (synchronous method)

        WARNING: This method is NOT supported for Redis filter.
        Use requested_async() instead for proper deduplication.

        Args:
            request: Request object

        Raises:
            RuntimeError: Always raised to indicate sync method is not supported
        """
        raise RuntimeError(
            "AioRedisFilter.requested() is not supported. "
            "Use requested_async() for proper Redis deduplication."
        )

    def _dedup_key(self) -> str:
        """指纹集合 key（集群模式加 hash tag）"""
        return (
            f"{self.redis_key}{{filter}}" if self._is_cluster_mode() else self.redis_key
        )

    async def _sadd_once(self, redis_client, fp: str) -> bool:
        """
        单次 SADD 原子地"检查并添加"，由其返回值决定是否新加入（QUE-B14）；
        仅在新加入后再 EXPIRE，保证首次创建的集合也带 TTL（QUE-B15：旧版先 EXPIRE 再 SADD）。
        """
        redis_key = self._dedup_key()
        added = await self._sadd_without_retry(redis_client, redis_key, fp)
        self._pipeline_operations += 1
        added = bool(added)
        if added and self.ttl and self.ttl > 0:
            expire_result = redis_client.expire(redis_key, self.ttl)
            if inspect.isawaitable(expire_result):
                await expire_result
        return added

    @staticmethod
    async def _sadd_without_retry(redis_client, redis_key: str, fp: str) -> Any:
        """发送一次 SADD，命令发出后出错不自动重发（STAB-01）。

        redis-py 对超时 / 连接断开会重发命令：服务端已执行、只是回复没回来（Redis 卡住 ≥
        ``socket_timeout``、SIGSTOP 冻结后恢复）时，重发的 SADD 返回 0，请求被当作重复而丢失。
        这里直接在池中的连接上收发，出错原样上抛，由 ``_add`` 按"Redis 不可用、放行"处理
        （可能重复，不会丢失）。建立连接本身的重试不受影响（命令尚未发出，重试安全）。
        集群客户端等没有单实例连接池的客户端仍走普通 ``sadd``。
        """
        # 先判断类型再读属性：非 redis-py 单实例客户端（集群客户端、测试替身等）直接走普通 sadd
        pool = (
            getattr(redis_client, 'connection_pool', None)
            if isinstance(redis_client, _AsyncRedis)
            else None
        )
        if pool is None or getattr(redis_client, 'connection', None) is not None:
            added = redis_client.sadd(redis_key, fp)
            if inspect.isawaitable(added):
                added = await added
            return added
        conn = await pool.get_connection()
        try:
            await conn.send_command('SADD', redis_key, fp)
            return await conn.read_response()
        except BaseException:
            # 回复状态未知的连接不能放回复用
            await conn.disconnect(nowait=True)
            raise
        finally:
            await pool.release(conn)

    async def _discard_fingerprint(self, fp: str) -> Optional[bool]:
        """撤销指纹（SREM，STAB-01）：请求通过去重后入队失败时由调度器调用；失败时抛出异常"""
        redis_client = await self._get_redis_client()
        if redis_client is None:
            raise ConnectionError("Redis client unavailable")
        removed = redis_client.srem(self._dedup_key(), str(fp))
        if inspect.isawaitable(removed):
            await removed
        return True

    def _record_bypass(self, reason: str) -> None:
        """Redis 不可用、请求不去重直接放行：计数写 stats（QUE-B16）"""
        if self.stats is not None:
            try:
                self.stats.inc_value(f'{self}/dedup_bypassed_count')
            except Exception as e:  # 统计失败不影响放行
                self.logger.debug("Failed to record dedup bypass stat: %s", e)
        if self.debug:
            self.logger.debug("Dedup bypassed: %s", reason)

    async def _add(self, fp: str) -> bool:
        """
        BaseFilter.requested_async 的原子写入点：一次 SADD。

        Redis 不可用 / 出错时返回 True（视为新请求放行）：宁可重复，不可丢失。
        """
        try:
            redis_client = await self._get_redis_client()
            if redis_client is None:
                self._record_bypass("redis client unavailable")
                return True

            fp = str(fp)
            self._redis_operations += 1
            added = await self._sadd_once(redis_client, fp)
            if self.debug:
                if added:
                    self.logger.debug("Added new fingerprint: %s...", fp[:20])
                else:
                    self.logger.debug("Found duplicate request: %s", fp)
            return added
        except Exception as e:
            self.logger.warning(
                f"Redis unavailable, allowing request without dedup "
                f"(fingerprint {str(fp)[:20]}...). "
                f"Duplicates possible but no data will be lost: {e}"
            )
            self._record_bypass(str(e))
            return True

    # ---- STAB-16：先占位、入队成功后再登记（见 BaseFilter._reserve_fingerprint）----

    def _claim_key(self, fp: str) -> str:
        """占位键（每个正在入队的指纹一个，PX 自动过期）；集群模式与指纹集合同槽"""
        if self._is_cluster_mode():
            return f"{self.redis_key}:claim:{fp}{{filter}}"
        return f"{self.redis_key}:claim:{fp}"

    async def _eval(self, redis_client, script: str, sha: str, keys, args) -> Any:
        """EVALSHA，脚本未缓存时回退 EVAL"""
        try:
            result = redis_client.evalsha(sha, len(keys), *keys, *args)
            if inspect.isawaitable(result):
                result = await result
            return result
        except NoScriptError:
            result = redis_client.eval(script, len(keys), *keys, *args)
            if inspect.isawaitable(result):
                result = await result
            return result

    def _new_claim_token(self) -> str:
        # getattr：兼容未调用本类 __init__ 的子类
        prefix = getattr(self, '_claim_token_prefix', None)
        if prefix is None:
            prefix = self._claim_token_prefix = f"{uuid.uuid4().hex[:12]}:"
        self._claim_seq = getattr(self, '_claim_seq', 0) + 1
        return f"{prefix}{self._claim_seq}"

    async def _claim_fingerprint(self, fp: str) -> Optional[Any]:
        """一次 EVALSHA：指纹未登记且没有被占位时占位（占位键 = 本次令牌，PX 租期）。

        占位在 worker 之间互斥，并发产出的同一请求只有一个入队；持有者在入队前被 kill -9 时
        占位在租期后自动失效，父请求被回收重抓 / 种子被接手重跑时（晚于租期）该请求可以重新入队。
        Redis 不可用 / 出错时按新请求放行（计入 ``dedup_bypassed_count``）：宁可重复，不可丢失。

        :return: 占位句柄 ``(指纹, 令牌)``；重复时返回 None
        """
        fp = str(fp)
        claim = (fp, self._new_claim_token())
        try:
            redis_client = await self._get_redis_client()
            if redis_client is None:
                self._record_bypass("redis client unavailable")
                return claim
            self._redis_operations += 1
            claimed = await self._eval(
                redis_client,
                _CLAIM_LUA,
                _CLAIM_SHA,
                (self._dedup_key(), self._claim_key(fp)),
                (fp, self._claim_lease_ms, claim[1]),
            )
            return claim if int(claimed or 0) else None
        except Exception as e:
            self.logger.warning(
                f"Redis unavailable, allowing request without dedup "
                f"(fingerprint {fp[:20]}...). "
                f"Duplicates possible but no data will be lost: {e}"
            )
            self._record_bypass(str(e))
            return claim

    async def _commit_fingerprint(self, claim: Any) -> None:
        """请求已入队：一次 EVALSHA 登记指纹（SADD，新加入时按 ``REDIS_TTL`` 续期）并删除占位。

        失败只记 WARNING：请求已在队列中，占位到期后同一请求可能再入队一次。
        """
        fp = claim[0]
        try:
            redis_client = await self._get_redis_client()
            if redis_client is None:
                raise ConnectionError("Redis client unavailable")
            self._redis_operations += 1
            await self._eval(
                redis_client,
                _COMMIT_LUA,
                _COMMIT_SHA,
                (self._dedup_key(), self._claim_key(fp)),
                (fp, int(self.ttl or 0)),
            )
        except Exception as e:
            self.logger.warning(
                f"Failed to register dedup fingerprint after enqueue "
                f"(fingerprint {fp[:20]}...); the request is queued, "
                f"but may be fetched again if produced again: {e}"
            )

    async def _release_fingerprint(self, claim: Any) -> None:
        """入队失败 / 被取消：删除自己的占位（指纹本就未登记）；失败时占位到期自动失效"""
        fp, token = claim
        try:
            redis_client = await self._get_redis_client()
            if redis_client is None:
                return
            await self._eval(
                redis_client,
                _RELEASE_LUA,
                _RELEASE_SHA,
                (self._claim_key(fp),),
                (token,),
            )
        except Exception as e:
            self.logger.debug(
                "Failed to release dedup claim (expires by itself): %s", e
            )

    # ---- PERF-02：批量占位 / 登记 / 释放（种子按批入队），每批各一次 pipeline ----
    # 每条命令与单个版本相同（同一 Lua 脚本），只是合并为一次往返：语义与逐个调用一致。
    # 集群模式逐个执行（不依赖集群 pipeline 对 EVALSHA 的支持）。

    async def _eval_many(
        self, redis_client, script: str, sha: str, calls: Sequence[Tuple[Any, Any]]
    ) -> List[Any]:
        """一次 pipeline 执行多条 EVALSHA；单条出错时对应位置为异常对象（不抛出）。

        脚本未缓存（NOSCRIPT，如 Redis 重启后）时 SCRIPT LOAD 后只重发这些位置——三个脚本都可安全重发。
        连接错误等整体失败原样上抛。
        """

        async def run(indexes: Sequence[int]) -> List[Any]:
            pipe = redis_client.pipeline(transaction=False)
            for i in indexes:
                keys, args = calls[i]
                pipe.evalsha(sha, len(keys), *keys, *args)
            return list(await pipe.execute(raise_on_error=False))

        results = await run(range(len(calls)))
        missing = [i for i, r in enumerate(results) if isinstance(r, NoScriptError)]
        if missing:
            loaded = redis_client.script_load(script)
            if inspect.isawaitable(loaded):
                await loaded
            for i, r in zip(missing, await run(missing)):
                results[i] = r
        return results

    async def _claim_fingerprints(self, fps: Sequence[str]) -> List[Optional[Any]]:
        """``_claim_fingerprint`` 的批量版本（一次 pipeline）；Redis 不可用 / 单条出错时该条按新请求放行"""
        fps = [str(fp) for fp in fps]
        claims = [(fp, self._new_claim_token()) for fp in fps]
        if not claims:
            return []
        try:
            redis_client = await self._get_redis_client()
            if redis_client is None:
                for _ in claims:
                    self._record_bypass("redis client unavailable")
                return list(claims)
            if self._is_cluster_mode():
                return [await self._claim_fingerprint(fp) for fp in fps]
            self._redis_operations += len(claims)
            dedup_key = self._dedup_key()
            results = await self._eval_many(
                redis_client,
                _CLAIM_LUA,
                _CLAIM_SHA,
                [
                    (
                        (dedup_key, self._claim_key(fp)),
                        (fp, self._claim_lease_ms, token),
                    )
                    for fp, token in claims
                ],
            )
        except Exception as e:
            self.logger.warning(
                f"Redis unavailable, allowing {len(claims)} requests without dedup. "
                f"Duplicates possible but no data will be lost: {e}"
            )
            for _ in claims:
                self._record_bypass(str(e))
            return list(claims)
        out: List[Optional[Any]] = []
        for claim, result in zip(claims, results):
            if isinstance(result, Exception):
                self.logger.warning(
                    f"Dedup claim failed, allowing request without dedup "
                    f"(fingerprint {claim[0][:20]}...): {result}"
                )
                self._record_bypass(str(result))
                out.append(claim)
            else:
                out.append(claim if int(result or 0) else None)
        return out

    async def _commit_fingerprints(self, claims: Sequence[Any]) -> None:
        """``_commit_fingerprint`` 的批量版本（一次 pipeline）；失败只记 WARNING（请求已在队列中）"""
        if not claims:
            return
        try:
            redis_client = await self._get_redis_client()
            if redis_client is None:
                raise ConnectionError("Redis client unavailable")
            if self._is_cluster_mode():
                for claim in claims:
                    await self._commit_fingerprint(claim)
                return
            self._redis_operations += len(claims)
            dedup_key = self._dedup_key()
            ttl = int(self.ttl or 0)
            results = await self._eval_many(
                redis_client,
                _COMMIT_LUA,
                _COMMIT_SHA,
                [((dedup_key, self._claim_key(fp)), (fp, ttl)) for fp, _ in claims],
            )
            failed = [r for r in results if isinstance(r, Exception)]
            if failed:
                raise failed[0]
        except Exception as e:
            self.logger.warning(
                f"Failed to register dedup fingerprints of {len(claims)} requests after "
                f"enqueue; they are queued, but may be fetched again if produced again: {e}"
            )

    async def _release_fingerprints(self, claims: Sequence[Any]) -> None:
        """``_release_fingerprint`` 的批量版本（一次 pipeline）；失败时占位到期自动失效"""
        if not claims:
            return
        try:
            redis_client = await self._get_redis_client()
            if redis_client is None:
                return
            if self._is_cluster_mode():
                for claim in claims:
                    await self._release_fingerprint(claim)
                return
            await self._eval_many(
                redis_client,
                _RELEASE_LUA,
                _RELEASE_SHA,
                [((self._claim_key(fp),), (token,)) for fp, token in claims],
            )
        except Exception as e:
            self.logger.debug(
                "Failed to release dedup claims (expire by themselves): %s", e
            )

    # requested_async：使用 BaseFilter 默认实现（fp → await _add → 统计单点）

    def add_fingerprint(self, fp: str) -> None:
        """
        Add new fingerprint to Redis set (synchronous method)

        Note: This method is deprecated. Use _add_fingerprint_async instead.

        Args:
            fp: Request fingerprint string
        """
        # This method requires sync implementation, but Redis operations are async
        # In practice, should call _add_fingerprint_async via async method

    async def _add_fingerprint_async(self, fp: str) -> bool:
        """
        Async add new fingerprint to Redis set

        Args:
            fp: Request fingerprint string

        Returns:
            bool: Whether successfully added (True = new, False = exists / Redis unavailable)
        """
        try:
            redis_client = await self._get_redis_client()
            if redis_client is None:
                return False
            fp = str(fp)
            added = await self._sadd_once(redis_client, fp)
            if self.debug and added:
                self.logger.debug("Added new fingerprint: %s...", fp[:20])
            return added
        except Exception as e:
            self.logger.error(f"Failed to add fingerprint: {str(fp)[:20]}... - {e}")
            return False

    def __contains__(self, fp: str) -> bool:
        """
        Check if fingerprint exists in Redis set (synchronous method)

        WARNING: Python magic method __contains__ cannot be async.
        This method provides sync interface only.
        Use contains_async() for actual Redis queries.

        Args:
            fp: Request fingerprint string

        Returns:
            bool: Whether exists
        """
        # Since __contains__ cannot be async, provide basic sync check
        # If Redis client not initialized, return False
        if self.redis is None:
            return False

        # For sync scenario, cannot perform actual Redis query
        # Return False to avoid blocking calls
        # Real async check should use contains_async()
        return False

    async def contains_async(self, fp: str) -> bool:
        """
        Async check if fingerprint exists in Redis set

        This is the real async check method, should be preferred over __contains__

        Args:
            fp: Request fingerprint string

        Returns:
            bool: Whether exists
        """
        try:
            # Ensure Redis client is initialized
            redis_client = await self._get_redis_client()

            # If Redis unavailable, return False
            if redis_client is None:
                return False

            # 集群模式使用 hash tag（QUE-12：内联原 _execute_with_cluster_support 间接层）
            if self._is_cluster_mode():
                redis_key = f"{self.redis_key}{{filter}}"
            else:
                redis_key = self.redis_key
            exists = await redis_client.sismember(redis_key, str(fp))

            return bool(exists)
        except Exception:
            self.logger.warning(
                f"Redis unavailable, skipping dedup check for fingerprint: {fp[:20]}... "
                f"Duplicates possible but no data will be lost."
            )
            return False  # 宁可重复，不可丢失

    def close(self) -> None:
        """
        Close filter and release resources
        """
        try:
            # Close Redis connection
            if self.redis is not None:
                try:
                    # redis-py 5.x async client 的 close() 已废弃（会发 DeprecationWarning），
                    # 且 close() 是同步契约（BaseFilter），不能 await → 用运行中 loop 调度 aclose。
                    if hasattr(self.redis, 'aclose'):
                        try:
                            loop = asyncio.get_running_loop()
                        except RuntimeError:
                            loop = None
                        if loop is not None:
                            loop.create_task(self.redis.aclose())
                        else:
                            asyncio.ensure_future(self.redis.aclose())
                except Exception as e:
                    self.logger.warning(f"Error closing Redis connection: {e}")
                finally:
                    self.redis = None

            # Clear connection pool reference
            self._redis_pool = None

            self.logger.debug("Redis filter closed")
        except Exception as e:
            self.logger.error(f"Error closing Redis filter: {e}")


# For compatibility, ensure class export
__all__ = ['AioRedisFilter']
