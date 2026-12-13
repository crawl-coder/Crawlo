#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
MySQL 连接池管理器
====================

提供单例模式的 MySQL 连接池管理，基于 asyncmy 异步驱动，
确保多个爬虫共享同一个连接池，避免重复创建连接池导致的资源浪费。

特点：
1. 单例模式 - 全局唯一的连接池实例
2. 线程安全 - 使用异步锁保护初始化过程
3. 高性能 - 基于 Cython 加速的 asyncmy 驱动
4. 自动清理 - 支持资源清理和重置
"""

from typing import Dict, Any
from crawlo.logging import get_logger
from crawlo.utils.concurrency.async_lock import PerLoopLock


def is_pool_active(pool) -> bool:
    """统一检查连接池是否活跃

    Args:
        pool: 数据库连接池对象

    Returns:
        bool: 连接池是否活跃
    """
    if not pool:
        return False
    # 检查 asyncmy 的 _closed 属性
    if hasattr(pool, '_closed'):
        return not pool._closed
    return True


# MySQL 相关导入
try:
    from asyncmy import create_pool as asyncmy_create_pool

    MYSQL_AVAILABLE = True
except ImportError:
    asyncmy_create_pool = None
    MYSQL_AVAILABLE = False


class MySQLConnectionPoolManager:
    """MySQL 连接池管理器（支持单例模式和独立模式）

    共享模式（shared=True）下采用引用计数：
      - get_pool() 每成功返回一个共享 pool，_ref_counts[pool_key] +1
      - release_pool() 每被调用，_ref_counts[pool_key] -1；
        归零后才真正执行 pool.close() 并从 _instances 移除
      - 这样多爬虫 / 多 Pipeline 共用同配置 MySQL 时，先结束的爬虫不会把
        兄弟爬虫还在用的共享 pool 提前关掉，避免 "Cannot acquire connection
        after closing pool"。
    """

    _instances: Dict[str, 'MySQLConnectionPoolManager'] = {}
    _ref_counts: Dict[str, int] = {}
    _lock = PerLoopLock()  # 按事件循环惰性创建，避免跨 asyncio.run 复用报错

    def __init__(self, pool_key: str, shared: bool = True):
        """
        初始化连接池管理器

        Args:
            pool_key: 连接池唯一标识
            shared: 是否使用共享模式（单例），True 为单例模式，False 为独立模式
        """
        self.pool_key = pool_key
        self.shared = shared  # 是否为共享模式
        self.pool = None
        self._pool_lock = PerLoopLock()
        self._pool_initialized = False
        self._config: Dict[str, Any] = {}
        self.logger = get_logger(f'MySQLPool.{pool_key}')

    @staticmethod
    def _shared_pool_key(host, port, user, password, db) -> str:
        """共享池 key：包含用户名与密码摘要，不同账号不共用连接池（密码不以明文出现在 key/日志中）"""
        import hashlib

        pw_digest = hashlib.sha256(str(password or '').encode('utf-8')).hexdigest()[:12]
        return f"asyncmy:{user}@{host}:{port}:{db}:{pw_digest}"

    @classmethod
    async def get_pool(
        cls,
        host: str = 'localhost',
        port: int = 3306,
        user: str = 'root',
        password: str = '',
        db: str = 'crawlo',
        minsize: int = 3,
        maxsize: int = 10,
        echo: bool = False,
        shared: bool = True,
        **kwargs,
    ):
        """
        获取 MySQL 连接池实例

        Args:
            host: 数据库主机
            port: 数据库端口
            user: 数据库用户名
            password: 数据库密码
            db: 数据库名
            minsize: 最小连接数
            maxsize: 最大连接数
            echo: 是否打印 SQL 日志
            shared: 是否使用共享模式（True=单例模式，False=独立模式）
            **kwargs: 其他连接参数

        Returns:
            连接池实例
        """
        # 生成连接池唯一标识
        if shared:
            pool_key = cls._shared_pool_key(host, port, user, password, db)
        else:
            import uuid

            pool_key = f"asyncmy:{user}@{host}:{port}:{db}:{uuid.uuid4().hex[:8]}"

        if shared:
            async with cls._lock:
                if pool_key not in cls._instances:
                    instance = cls(pool_key, shared=True)
                    instance._config = {
                        'host': host,
                        'port': port,
                        'user': user,
                        'password': password,
                        'db': db,
                        'minsize': minsize,
                        'maxsize': maxsize,
                        'echo': echo,
                        **kwargs,
                    }
                    cls._instances[pool_key] = instance
                    instance.logger.debug(
                        f"创建新的 MySQL 连接池管理器：{pool_key} "
                        f"(minsize={minsize}, maxsize={maxsize}, echo={echo})"
                    )

                instance = cls._instances[pool_key]
                cls._ref_counts[pool_key] = cls._ref_counts.get(pool_key, 0) + 1
                instance.logger.debug(
                    f"Acquire shared pool [{pool_key}] ref_count={cls._ref_counts[pool_key]}"
                )

            await instance._ensure_pool()
            return instance.pool
        else:
            instance = cls(pool_key, shared=False)
            instance._config = {
                'host': host,
                'port': port,
                'user': user,
                'password': password,
                'db': db,
                'minsize': minsize,
                'maxsize': maxsize,
                'echo': echo,
                **kwargs,
            }
            instance.logger.debug(
                f"创建独立的 MySQL 连接池：{pool_key} "
                f"(minsize={minsize}, maxsize={maxsize})"
            )
            await instance._ensure_pool()
            return instance.pool, instance

    async def _ensure_pool(self):
        """确保连接池已初始化（线程安全）

        修复 Bug：当 pool 被外部关闭后（_closed=True），外层快路径检测到
        _pool_initialized=True 但 is_pool_active=False，进入内层 DCL 时因为
        _pool_initialized 未被重置导致直接返回，从而无法重建 pool。
        """
        if self._pool_initialized:
            if is_pool_active(self.pool):
                return
            else:
                self.logger.warning("MySQL 连接池已初始化但无效，重新初始化")

        async with self._pool_lock:
            # 内层二次检查（DCL）：同时考虑「未初始化」和「已初始化但 pool 失效」两种情况
            need_recreate = (not self._pool_initialized) or (
                not is_pool_active(self.pool)
            )
            if need_recreate:
                try:
                    # 先清理旧 pool 残留（如果有），避免端口/连接泄漏
                    if self.pool is not None:
                        try:
                            self.pool.close()
                            await self.pool.wait_closed()
                        except Exception as e:
                            self.logger.debug("Suppressed exception: %s", e)
                        finally:
                            self.pool = None
                    self.pool = await self._create_pool()
                    self._pool_initialized = True
                    self.logger.debug(
                        f"MySQL 连接池初始化成功：{self.pool_key} "
                        f"(minsize={self._config['minsize']}, maxsize={self._config['maxsize']})"
                    )
                except Exception as e:
                    self.logger.error(f"MySQL 连接池初始化失败：{e}")
                    self._pool_initialized = False
                    self.pool = None
                    raise

    async def _create_pool(self):
        """创建 MySQL 连接池"""
        if asyncmy_create_pool is None:
            raise RuntimeError("asyncmy 不可用，请安装 asyncmy")
        return await asyncmy_create_pool(
            host=self._config['host'],
            port=self._config['port'],
            user=self._config['user'],
            password=self._config['password'],
            db=self._config['db'],
            minsize=self._config['minsize'],
            maxsize=self._config['maxsize'],
            echo=self._config.get('echo', False),
        )

    async def close_pool(self):
        """关闭当前实例的连接池"""
        if self.pool:
            try:
                self.logger.debug(f"关闭 MySQL 连接池：{self.pool_key}")
                self.pool.close()
                await self.pool.wait_closed()
                self.logger.debug(f"MySQL 连接池已关闭：{self.pool_key}")
            except Exception as e:
                self.logger.error(f"关闭 MySQL 连接池 {self.pool_key} 时发生错误：{e}")
            finally:
                self.pool = None
                self._pool_initialized = False

    @classmethod
    async def release_pool(
        cls,
        host: str = 'localhost',
        port: int = 3306,
        user: str = 'root',
        password: str = '',
        db: str = 'crawlo',
        minsize: int = 3,
        maxsize: int = 10,
        echo: bool = False,
        shared: bool = True,
        **kwargs,
    ) -> None:
        """释放共享 pool 引用，引用计数归零时真正关闭 pool"""
        if not shared:
            return
        pool_key = cls._shared_pool_key(host, port, user, password, db)
        logger = get_logger('MySQLPool')

        async with cls._lock:
            if pool_key not in cls._instances:
                return

            cls._ref_counts[pool_key] = cls._ref_counts.get(pool_key, 1) - 1
            logger.debug(
                f"Release pool [{pool_key}] ref_count={cls._ref_counts[pool_key]}"
            )

            if cls._ref_counts[pool_key] <= 0:
                instance = cls._instances.pop(pool_key, None)
                cls._ref_counts.pop(pool_key, None)
                if instance and instance.pool:
                    try:
                        instance.pool.close()
                        await instance.pool.wait_closed()
                        logger.info(f"Closed pool [{pool_key}] (ref_count reached 0)")
                    except Exception as e:
                        logger.error(f"Close pool [{pool_key}] failed (ref=0): {e}")
                instance.pool = None
                instance._pool_initialized = False

    @classmethod
    async def close_all_pools(cls):
        """关闭所有共享 MySQL 连接池"""
        logger = get_logger('MySQLPool')
        logger.debug(f"开始关闭所有 MySQL 连接池，共 {len(cls._instances)} 个")

        for pool_key, instance in list(cls._instances.items()):
            try:
                if instance.pool:
                    logger.debug(f"关闭 MySQL 连接池：{pool_key}")
                    instance.pool.close()
                    await instance.pool.wait_closed()
                    logger.debug(f"MySQL 连接池已关闭：{pool_key}")
            except Exception as e:
                logger.error(f"关闭 MySQL 连接池 {pool_key} 时发生错误：{e}")
            instance.pool = None
            instance._pool_initialized = False

        cls._instances.clear()
        cls._ref_counts.clear()
        logger.debug("所有 MySQL 连接池已关闭")

    @classmethod
    def get_pool_stats(cls) -> Dict[str, Any]:
        """获取所有 MySQL 连接池的统计信息（含 ref_count）"""
        stats = {'total_pools': len(cls._instances), 'pools': {}}

        for pool_key, instance in cls._instances.items():
            info: Dict[str, Any] = {
                'ref_count': cls._ref_counts.get(pool_key, 0),
            }
            if instance.pool:
                pool = instance.pool
                size = getattr(pool, 'size', 0)
                freesize = getattr(pool, 'freesize', 0)
                maxsize = getattr(pool, 'maxsize', 0)
                minsize = getattr(pool, 'minsize', 0)

                info.update(
                    {
                        'driver': 'asyncmy',
                        'size': size,
                        'freesize': freesize,
                        'used': size - freesize,
                        'minsize': minsize,
                        'maxsize': maxsize,
                        'usage_percent': (size - freesize) / maxsize * 100
                        if maxsize > 0
                        else 0,
                        'host': instance._config.get('host', 'unknown'),
                        'db': instance._config.get('db', 'unknown'),
                    }
                )
            stats['pools'][pool_key] = info

        return stats


# 便捷函数
async def get_mysql_pool(
    host: str = 'localhost',
    port: int = 3306,
    user: str = 'root',
    password: str = '',
    db: str = 'crawlo',
    minsize: int = 3,
    maxsize: int = 10,
    echo: bool = False,
    shared: bool = True,
    **kwargs,
):
    """
    获取 MySQL 连接池实例（便捷函数）

    Args:
        host: 数据库主机
        port: 数据库端口
        user: 数据库用户名
        password: 数据库密码
        db: 数据库名
        minsize: 最小连接数
        maxsize: 最大连接数
        echo: 是否打印 SQL 日志
        shared: 是否使用共享模式
        **kwargs: 其他连接参数

    Returns:
        连接池实例
    """
    if asyncmy_create_pool is None:
        raise RuntimeError("asyncmy 不可用，请安装 asyncmy")

    result = await MySQLConnectionPoolManager.get_pool(
        host=host,
        port=port,
        user=user,
        password=password,
        db=db,
        minsize=minsize,
        maxsize=maxsize,
        echo=echo,
        shared=shared,
        **kwargs,
    )

    if shared:
        return result
    else:
        return result[0]


async def close_all_mysql_pools():
    """关闭所有共享 MySQL 连接池"""
    logger = get_logger('MySQLPools')
    logger.debug("开始关闭所有 MySQL 连接池")

    await MySQLConnectionPoolManager.close_all_pools()

    logger.debug("所有 MySQL 连接池已关闭")


def get_mysql_pool_stats() -> Dict[str, Any]:
    """获取所有 MySQL 连接池的统计信息"""
    return MySQLConnectionPoolManager.get_pool_stats()
