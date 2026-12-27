#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
Redis 连接池管理
================
提供 Redis 连接池、连接池管理器和全局连接池管理功能
"""

import asyncio
import warnings
import weakref
from contextlib import asynccontextmanager
from typing import Dict, Any, Optional, List, TYPE_CHECKING

import redis.asyncio as aioredis

# 尝试导入Redis集群支持
try:
    from redis.asyncio.cluster import RedisCluster
    from redis.asyncio.cluster import ClusterNode

    REDIS_CLUSTER_AVAILABLE = True
except ImportError:
    RedisCluster = None
    ClusterNode = None
    REDIS_CLUSTER_AVAILABLE = False

if TYPE_CHECKING:
    pass

from crawlo.utils.redact import redact_url
from crawlo.utils.app_state import runtime_state
from crawlo.errors import ErrorContext
from crawlo.utils.errors.error_handler import ErrorHandler


def _warn_pool_api_deprecated(name: str) -> None:
    """CrawloRedisManager 等旧连接池入口的弃用警告（b1 核对补警告，方案 5.5）"""
    warnings.warn(
        f"{name} 已弃用（计划 2.0 删除）：请改用 crawlo.utils.redis.get_redis_pool(url)"
        "（独立连接池传 shared=False，用完 await pool.close()）",
        DeprecationWarning,
        stacklevel=3,
    )


class RedisConnectionPool:
    """Redis连接池管理器"""

    # 类级别：是否已输出过初始化日志（避免重复）
    _init_logged: bool = False

    # 默认连接池配置
    DEFAULT_CONFIG = {
        'max_connections': 50,
        'socket_connect_timeout': 5,
        'socket_timeout': 30,
        'socket_keepalive': True,
        'health_check_interval': 30,
        'retry_on_timeout': True,
        'encoding': 'utf-8',
        'decode_responses': False,
    }

    #: 连接用尽时等待空闲连接的最长秒数（SCN-C-07）：单实例模式使用阻塞连接池
    #: （``redis.asyncio.BlockingConnectionPool``），连接不够时排队等待而不是立即报
    #: "Too many connections"；可经 ``pool_timeout=`` 覆盖（None = 无限等待）
    DEFAULT_POOL_TIMEOUT: Optional[float] = 20.0

    # Redis集群不支持的配置参数
    CLUSTER_UNSUPPORTED_CONFIG = {
        'retry_on_timeout',
        'health_check_interval',
        'socket_keepalive',
    }

    def __init__(
        self,
        redis_url: str,
        is_cluster: bool = False,
        cluster_nodes: Optional[List[str]] = None,
        **kwargs,
    ):
        self.redis_url = redis_url
        self.is_cluster = is_cluster
        self.cluster_nodes = cluster_nodes
        self.pool_timeout = kwargs.pop('pool_timeout', self.DEFAULT_POOL_TIMEOUT)
        self.config = {**self.DEFAULT_CONFIG, **kwargs}

        # 延迟初始化logger和error_handler
        self._logger = None
        self._error_handler: Optional["ErrorHandler"] = None

        # 连接池实例
        self._connection_pool: Optional[aioredis.ConnectionPool] = None
        self._redis_client = None
        self._connection_tested = False
        # 共享池所属的事件循环（get_redis_pool 登记；None = 未绑定，STAB-06）
        self._owner_loop: Optional[asyncio.AbstractEventLoop] = None

        # 初始化连接池
        self._initialize_pool()

    @property
    def logger(self):
        """延迟初始化logger"""
        if self._logger is None:
            from crawlo.logging import get_logger

            self._logger = get_logger(self.__class__.__name__)
        return self._logger

    @property
    def error_handler(self):
        """延迟初始化error_handler"""
        if self._error_handler is None:
            # ErrorHandler 已在顶部导入
            self._error_handler = ErrorHandler(self.__class__.__name__)
        return self._error_handler

    def _is_cluster_url(self) -> bool:
        """判断是否为集群URL格式"""
        if self.cluster_nodes:
            return True
        if ',' in self.redis_url:
            return True
        if (
            'redis-cluster://' in self.redis_url
            or 'rediss-cluster://' in self.redis_url
        ):
            return True
        return False

    _CLUSTER_SCHEMES = (
        'rediss-cluster://',
        'redis-cluster://',
        'rediss://',
        'redis://',
    )

    @classmethod
    def _split_cluster_entry(cls, entry: str):
        """拆分单个集群地址：去掉协议、认证信息（user:pw@）、/db 路径和查询参数

        Returns:
            (hostport_part, scheme, username, password)
        """
        from urllib.parse import unquote

        entry = entry.strip()
        scheme = ''
        for prefix in cls._CLUSTER_SCHEMES:
            if entry.lower().startswith(prefix):
                scheme = prefix
                entry = entry[len(prefix) :]
                break
        username = password = None
        if '@' in entry:
            userinfo, entry = entry.rsplit('@', 1)
            if ':' in userinfo:
                user, pw = userinfo.split(':', 1)
            else:
                user, pw = userinfo, ''
            username = unquote(user) or None
            password = unquote(pw) or None
        for sep in ('/', '?', '#'):
            if sep in entry:
                entry = entry.split(sep, 1)[0]
        return entry, scheme, username, password

    def _parse_cluster_auth(self) -> Dict[str, Any]:
        """从集群 URL 中提取认证与 SSL 配置（用户名、密码、rediss）"""
        auth: Dict[str, Any] = {}
        sources = list(self.cluster_nodes or []) or [self.redis_url or '']
        # URL 形如 redis://:pw@h1:7000,h2:7001/0 时认证信息只出现在第一段
        first = sources[0].split(',')[0] if sources else ''
        _, scheme, username, password = self._split_cluster_entry(first)
        if not (username or password) and self.redis_url and self.cluster_nodes:
            _, scheme2, username, password = self._split_cluster_entry(
                self.redis_url.split(',')[0]
            )
            scheme = scheme or scheme2
        if username:
            auth['username'] = username
        if password:
            auth['password'] = password
        if scheme.startswith('rediss'):
            auth['ssl'] = True
        return auth

    def _parse_cluster_nodes(self) -> List[Dict[str, Any]]:
        """解析集群节点"""
        nodes = []
        if self.cluster_nodes:
            node_list = self.cluster_nodes
        else:
            node_list = self.redis_url.split(',')

        for raw_node in node_list:
            node, _, _, _ = self._split_cluster_entry(raw_node)
            if not node:
                continue
            if ':' in node:
                host, port = node.rsplit(':', 1)
                try:
                    nodes.append({'host': str(host.strip()), 'port': int(port.strip())})
                except ValueError:
                    self.logger.warning(f"无效的节点格式: {redact_url(raw_node)}")
            else:
                nodes.append({'host': str(node.strip()), 'port': 6379})
        return nodes

    def _get_cluster_config(self) -> Dict[str, Any]:
        """获取适用于Redis集群的配置"""
        cluster_config = self.config.copy()
        for unsupported_key in self.CLUSTER_UNSUPPORTED_CONFIG:
            cluster_config.pop(unsupported_key, None)
        # URL 中的认证/SSL 信息（显式传入的 kwargs 优先）
        for key, value in self._parse_cluster_auth().items():
            cluster_config.setdefault(key, value)
        return cluster_config

    def _create_single_pool(self) -> aioredis.ConnectionPool:
        """单实例连接池：阻塞池，连接用尽时最多等待 ``pool_timeout`` 秒（SCN-C-07）"""
        return aioredis.BlockingConnectionPool.from_url(
            self.redis_url, timeout=self.pool_timeout, **self.config
        )

    def _initialize_pool(self):
        """初始化连接池"""
        try:
            should_use_cluster = self.is_cluster or self._is_cluster_url()

            if (
                should_use_cluster
                and REDIS_CLUSTER_AVAILABLE
                and RedisCluster is not None
                and ClusterNode is not None
            ):
                nodes = self._parse_cluster_nodes()
                cluster_config = self._get_cluster_config()

                if nodes:
                    if len(nodes) == 1:
                        self._redis_client = RedisCluster(
                            host=str(nodes[0]['host']),
                            port=int(nodes[0]['port']),
                            **cluster_config,
                        )
                    else:
                        cluster_node_objects = [
                            ClusterNode(str(node['host']), int(node['port']))
                            for node in nodes
                        ]
                        self._redis_client = RedisCluster(
                            startup_nodes=cluster_node_objects, **cluster_config
                        )
                    self.logger.info(f"Redis集群连接池初始化成功: {len(nodes)} 个节点")
                else:
                    self._connection_pool = self._create_single_pool()
                    self._redis_client = aioredis.Redis(
                        connection_pool=self._connection_pool
                    )
                    self.logger.warning("无法解析集群节点，回退到单实例模式")
            else:
                try:
                    self._connection_pool = self._create_single_pool()
                except Exception as e:
                    if (
                        'AUTH' in str(e).upper()
                        or 'PASSWORD' in str(e).upper()
                        or 'INVALID PASSWORD' in str(e).upper()
                    ):
                        self.logger.warning(f"Redis认证失败，可能密码不正确: {e}")
                        self.logger.warning(
                            f"请检查Redis密码配置: {redact_url(self.redis_url)}"
                        )
                        raise
                    else:
                        raise

                self._redis_client = aioredis.Redis(
                    connection_pool=self._connection_pool
                )

            if should_use_cluster and REDIS_CLUSTER_AVAILABLE:
                self.logger.debug(
                    f"Redis集群连接池初始化成功: {redact_url(self.redis_url)}"
                )
            else:
                msg = f"Redis connection pool initialized successfully: {redact_url(self.redis_url)}"
                if not RedisConnectionPool._init_logged:
                    RedisConnectionPool._init_logged = True
                    self.logger.info(msg)
                else:
                    self.logger.debug(msg)
                self.logger.debug(f"Connection pool configuration: {self.config}")

        except Exception as e:
            # ErrorContext 已在顶部导入
            error_context = ErrorContext(context="Redis连接池初始化失败")
            self.error_handler.handle_error(e, context=error_context, raise_error=True)

    async def _test_connection(self):
        """测试Redis连接"""
        if self._redis_client and not self._connection_tested:
            try:
                await self._redis_client.ping()
                self._connection_tested = True
                if (
                    REDIS_CLUSTER_AVAILABLE
                    and RedisCluster is not None
                    and isinstance(self._redis_client, RedisCluster)
                ):
                    self.logger.debug(
                        f"Redis集群连接测试成功: {redact_url(self.redis_url)}"
                    )
                else:
                    self.logger.debug(
                        f"Redis连接测试成功: {redact_url(self.redis_url)}"
                    )
            except Exception as e:
                self.logger.error(
                    f"Redis连接测试失败: {redact_url(self.redis_url)} - {e}"
                )
                raise

    async def get_connection(self):
        """获取Redis连接实例"""
        if not self._redis_client:
            self._initialize_pool()

        await self._test_connection()

        return self._redis_client

    async def ping(self) -> bool:
        """检查Redis连接是否正常"""
        try:
            if self._redis_client:
                await self._redis_client.ping()
                return True
            return False
        except Exception as e:
            self.logger.warning(f"Redis连接检查失败: {e}")
            return False

    async def close(self):
        """关闭连接池"""
        try:
            if self._redis_client:
                await self._redis_client.aclose()
                self._redis_client = None

            if self._connection_pool:
                await self._connection_pool.disconnect()
                self._connection_pool = None

            self.logger.debug("Redis连接池已关闭")
        except Exception as e:
            # ErrorContext 已在顶部导入
            error_context = ErrorContext(context="关闭Redis连接池失败")
            self.error_handler.handle_error(e, context=error_context, raise_error=False)

    def get_stats(self) -> Dict[str, Any]:
        """获取连接池统计信息"""
        if self._connection_pool and hasattr(self._connection_pool, 'max_connections'):
            return {
                'max_connections': self._connection_pool.max_connections,
                'available_connections': len(
                    self._connection_pool._available_connections
                )
                if hasattr(self._connection_pool, '_available_connections')
                else 0,
                'in_use_connections': len(self._connection_pool._in_use_connections)
                if hasattr(self._connection_pool, '_in_use_connections')
                else 0,
            }
        return {}

    @asynccontextmanager
    async def connection_context(self):
        """连接上下文管理器（已弃用：直接 ``await pool.get_connection()``，计划 2.0 删除）"""
        warnings.warn(
            "RedisConnectionPool.connection_context() 已弃用（计划 2.0 删除）：它只是返回"
            " get_connection() 的结果，请直接 await pool.get_connection()",
            DeprecationWarning,
            # asynccontextmanager 在 __aenter__ 中驱动生成器：跳过 contextlib 帧指向 async with 所在行
            stacklevel=3,
        )
        connection = await self.get_connection()
        yield connection


def _running_loop() -> Optional[asyncio.AbstractEventLoop]:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def _pool_usable_in(pool: Any, loop: Optional[asyncio.AbstractEventLoop]) -> bool:
    """共享池能否在 ``loop`` 中继续使用（STAB-06 / SCN-B-01）

    池内连接与阻塞池的等待条件绑定在首次使用时的事件循环上；所属循环已关闭、或与当前循环
    不同的池不能再用（否则报 "attached to a different loop" / "Event loop is closed"）。
    """
    owner = getattr(pool, '_owner_loop', None)
    if owner is None:
        return True
    if owner.is_closed():
        return False
    return loop is None or owner is loop


def get_redis_pool(
    redis_url: str,
    is_cluster: bool = False,
    cluster_nodes: Optional[List[str]] = None,
    shared: bool = True,
    **kwargs,
) -> RedisConnectionPool:
    """获取Redis连接池实例（通过 RuntimeContext.connection_pools 管理）

    ``shared=True`` 的共享池按事件循环区分（STAB-06）：同一进程中先后多次 ``asyncio.run``
    爬取时，后一次拿到的是绑定当前循环的新池，而不是绑定已关闭循环的旧池。
    """
    if shared:
        runtime_ctx = runtime_state()
        pools = runtime_ctx.connection_pools
        loop = _running_loop()
        _drop_stale_pools(pools)
        base_key = (
            f"{redis_url}:{is_cluster}:{cluster_nodes}"
            if cluster_nodes
            else f"{redis_url}:{is_cluster}"
        )
        pool_key = base_key if loop is None else f"{base_key}@loop{id(loop)}"
        pool = pools.get(pool_key)
        if pool is not None and not _pool_usable_in(pool, loop):
            pools.pop(pool_key, None)
            pool = None
        if pool is None:
            pool = RedisConnectionPool(
                redis_url, is_cluster=is_cluster, cluster_nodes=cluster_nodes, **kwargs
            )
            pool._owner_loop = loop
            pools[pool_key] = pool
        return pool
    else:
        return RedisConnectionPool(
            redis_url, is_cluster=is_cluster, cluster_nodes=cluster_nodes, **kwargs
        )


def _drop_stale_pools(pools: Dict[str, Any]) -> None:
    """丢弃所属事件循环已关闭的共享池（循环已关闭，无法再 await close，只能移出登记表）"""
    for key, pool in list(pools.items()):
        owner = getattr(pool, '_owner_loop', None)
        if owner is not None and owner.is_closed():
            pools.pop(key, None)


async def close_all_pools():
    """关闭所有共享连接池（通过 RuntimeContext.connection_pools 清理）

    属于其他（或已关闭）事件循环的池无法在当前循环中关闭，只移出登记表。
    """
    runtime_ctx = runtime_state()
    pools = runtime_ctx.connection_pools
    loop = _running_loop()
    for pool in list(pools.values()):
        owner = getattr(pool, '_owner_loop', None)
        if owner is not None and (owner.is_closed() or owner is not loop):
            continue
        await pool.close()
    pools.clear()


# 每个事件循环中正在进行的爬取数（STAB-06）：最后一个爬取结束时关闭该循环的共享池
_active_crawls: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, int]" = (
    weakref.WeakKeyDictionary()
)


def _crawl_started() -> None:
    """登记当前事件循环中开始了一次爬取（由 ``Crawler.crawl`` 调用）"""
    loop = _running_loop()
    if loop is not None:
        _active_crawls[loop] = _active_crawls.get(loop, 0) + 1


async def _crawl_finished() -> None:
    """登记一次爬取结束；当前事件循环中已无进行中的爬取时关闭属于该循环的共享池

    同一进程中先后多次 ``asyncio.run`` 爬取时，连接不会残留在已关闭的循环上（STAB-06）。
    之后仍可再调用 ``get_redis_pool`` 取得新池；已持有旧池对象的代码再次
    ``get_connection()`` 时会重建连接。
    """
    loop = _running_loop()
    if loop is None:
        return
    remaining = _active_crawls.get(loop, 0) - 1
    if remaining > 0:
        _active_crawls[loop] = remaining
        return
    _active_crawls.pop(loop, None)
    pools = runtime_state().connection_pools
    for key, pool in list(pools.items()):
        if getattr(pool, '_owner_loop', None) is not loop:
            continue
        pools.pop(key, None)
        try:
            await pool.close()
        except Exception as e:  # 尽力释放，不影响爬取结果
            pool.logger.debug(f"关闭共享 Redis 连接池失败: {e}")


class CrawloRedisManager:
    """
    Crawlo 专用 Redis 管理器
    提供连接生命周期隔离，确保多爬虫场景下的连接安全
    """

    def __init__(self, crawler_id: str):
        """
        初始化 Redis 管理器

        Args:
            crawler_id: 爬虫实例ID，用于连接隔离
        """
        _warn_pool_api_deprecated('CrawloRedisManager')
        self.crawler_id = crawler_id
        self._connection_pools: Dict[str, RedisConnectionPool] = {}
        self._is_closed = False

    def get_pool(self, redis_url: str, **kwargs) -> RedisConnectionPool:
        """获取专属连接池（独立模式）"""
        if self._is_closed:
            raise RuntimeError("Redis管理器已关闭")

        pool = get_redis_pool(redis_url, shared=False, **kwargs)
        self._connection_pools[redis_url] = pool
        return pool

    async def close_all(self):
        """关闭所有连接池"""
        if self._is_closed:
            return

        for pool in self._connection_pools.values():
            try:
                await pool.close()
            except Exception as e:
                print(f"关闭连接池时出错: {e}")

        self._connection_pools.clear()
        self._is_closed = True

    async def __aenter__(self):
        """异步上下文管理器入口"""
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """异步上下文管理器出口，确保资源清理"""
        await self.close_all()


def get_isolated_redis_pool(
    crawler_id: str, redis_url: str, **kwargs
) -> RedisConnectionPool:
    """
    获取隔离的 Redis 连接池（推荐用于多爬虫场景）

    Args:
        crawler_id: 爬虫实例ID
        redis_url: Redis URL
        **kwargs: 连接池配置参数

    Returns:
        Redis连接池实例
    """
    _warn_pool_api_deprecated('get_isolated_redis_pool()')
    return get_redis_pool(redis_url, shared=False, **kwargs)


class GlobalRedisManager:
    """全局 Redis 管理器（单例）"""

    def __init__(self):
        self._default_pool: Optional[RedisConnectionPool] = None
        self._is_initialized = False

    async def initialize(self, redis_url: str, **kwargs):
        """初始化默认连接池"""
        if self._is_initialized:
            return

        self._default_pool = get_redis_pool(redis_url, shared=True, **kwargs)
        self._is_initialized = True

    async def get_pool(self) -> Optional[RedisConnectionPool]:
        """获取默认连接池"""
        if not self._is_initialized:
            raise RuntimeError("Redis管理器未初始化，请先调用 initialize()")
        return self._default_pool

    async def ping(self) -> bool:
        """检查 Redis 连接是否正常"""
        if self._default_pool:
            return await self._default_pool.ping()
        return False

    async def close(self):
        """关闭默认连接池"""
        if self._default_pool:
            await self._default_pool.close()
            self._default_pool = None
            self._is_initialized = False


def get_redis_manager() -> GlobalRedisManager:
    """获取全局 Redis 管理器单例（实例存于 RuntimeContext）。"""
    _warn_pool_api_deprecated('get_redis_manager()')
    rctx = runtime_state()
    if rctx.redis_manager is None:
        inst = GlobalRedisManager()
        rctx.redis_manager = inst
    return rctx.redis_manager
