import asyncio
import inspect
import time
from typing import Optional, Dict, Any, TYPE_CHECKING

if TYPE_CHECKING:
    from crawlo.http.request import Request

    # filters 位于 crawler 之下，不能导入它（QUE-14）；这里只需要一个注解名
    Crawler = Any

from redis.asyncio import Redis as _AsyncRedis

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
