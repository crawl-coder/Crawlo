#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
Redis 配置管理器
================
统一管理 Redis 连接配置、URL 生成和解析功能
"""

import threading
import warnings
from typing import Dict, Any, Optional
from urllib.parse import urlparse, parse_qs, quote, unquote


class RedisConfig:
    """统一的 Redis 配置类（支持单例模式）"""

    _instances: Dict[str, 'RedisConfig'] = {}
    _default_instance: Optional['RedisConfig'] = None
    _instances_lock = threading.Lock()

    def __init__(
        self,
        host: str = 'localhost',
        port: int = 6379,
        password: Optional[str] = None,
        username: Optional[str] = None,
        db: int = 0,
        ssl: bool = False,
        **kwargs,
    ):
        self.host = host
        self.port = port
        self.password = password
        self.username = username
        self.db = db
        self.ssl = ssl
        self.extra_params = kwargs
        # 创建唯一标识符用于单例管理
        self._instance_key = self._generate_key()

    def _generate_key(self) -> str:
        """生成配置的唯一标识符"""
        params = [
            self.host,
            str(self.port),
            self.username or '',
            self.password or '',
            str(self.db),
            str(self.ssl),
        ]
        return '|'.join(params)

    @classmethod
    def get_instance(
        cls,
        host: str = 'localhost',
        port: int = 6379,
        password: Optional[str] = None,
        username: Optional[str] = None,
        db: int = 0,
        ssl: bool = False,
        **kwargs,
    ) -> 'RedisConfig':
        """
        获取 RedisConfig 单例实例

        Args:
            同 __init__ 参数

        Returns:
            RedisConfig: 配置实例

        .. deprecated:: 1.8
            进程级缓存实例（含密码）不会释放，计划 2.0 删除；行为不变（仍返回缓存实例）。
        """
        warnings.warn(
            "RedisConfig.get_instance() 已弃用（计划 2.0 删除）：请直接构造 RedisConfig(...)"
            " 或用 RedisConfig.from_url(url)",
            DeprecationWarning,
            stacklevel=2,
        )
        return cls._cached_instance(host, port, password, username, db, ssl, **kwargs)

    @classmethod
    def _cached_instance(
        cls,
        host: str = 'localhost',
        port: int = 6379,
        password: Optional[str] = None,
        username: Optional[str] = None,
        db: int = 0,
        ssl: bool = False,
        **kwargs,
    ) -> 'RedisConfig':
        """``get_instance`` 的实现（不告警，供弃用的便利函数复用）"""
        # 创建临时实例来生成key
        temp_config = cls(host, port, password, username, db, ssl, **kwargs)
        key = temp_config._instance_key

        # 线程安全检查和创建
        with cls._instances_lock:
            if key not in cls._instances:
                cls._instances[key] = temp_config
                # 如果是第一个实例，设为默认实例
                if cls._default_instance is None:
                    cls._default_instance = temp_config

            return cls._instances[key]

    @classmethod
    def get_default(cls) -> Optional['RedisConfig']:
        """获取默认配置实例"""
        return cls._default_instance

    @classmethod
    def clear_instances(cls):
        """清理所有实例（主要用于测试）"""
        cls._instances.clear()
        cls._default_instance = None

    def to_url(self) -> str:
        """生成 Redis URL"""
        return generate_redis_url(
            host=self.host,
            port=self.port,
            password=self.password,
            username=self.username,
            db=self.db,
            ssl=self.ssl,
            **self.extra_params,
        )

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典格式"""
        return {
            'host': self.host,
            'port': self.port,
            'password': self.password,
            'username': self.username,
            'db': self.db,
            'ssl': self.ssl,
            **self.extra_params,
        }

    @classmethod
    def from_url(cls, url: str) -> 'RedisConfig':
        """从 Redis URL 解析配置"""
        parsed = urlparse(url)

        # 协议判断
        ssl = parsed.scheme == 'rediss'

        # 认证信息解析
        username = unquote(parsed.username) if parsed.username else parsed.username
        password = unquote(parsed.password) if parsed.password else parsed.password

        # 主机和端口
        host = parsed.hostname or 'localhost'
        port = parsed.port or 6379

        # 数据库
        db = 0
        if parsed.path and parsed.path.startswith('/'):
            try:
                db = int(parsed.path[1:]) if parsed.path[1:] else 0
            except ValueError:
                db = 0

        # 查询参数
        query_params = parse_qs(parsed.query)
        extra_params = {}
        for key, values in query_params.items():
            if values:
                # 只取第一个值，转换为适当类型
                value = values[0]
                if value.lower() in ('true', 'false'):
                    extra_params[key] = value.lower() == 'true'
                elif value.isdigit():
                    extra_params[key] = int(value)
                else:
                    try:
                        extra_params[key] = float(value)
                    except ValueError:
                        extra_params[key] = value

        return cls(
            host=host,
            port=port,
            password=password,
            username=username,
            db=db,
            ssl=ssl,
            **extra_params,
        )


def generate_redis_url(
    host: str,
    port: int,
    password: Optional[str] = None,
    username: Optional[str] = None,
    db: int = 0,
    ssl: bool = False,
    **kwargs,
) -> str:
    """
    生成完整的 Redis URL，支持用户名、SSL 等高级特性

    Args:
        host: Redis 主机地址
        port: Redis 端口
        password: Redis 密码（可选）
        username: Redis 用户名（可选）
        db: Redis 数据库编号
        ssl: 是否使用 SSL 连接
        **kwargs: 其他连接参数（如 socket_timeout 等）

    Returns:
        str: 完整的 Redis URL
    """
    # 构建认证部分（用户名/密码做百分号编码，避免 @ / : # 等字符破坏 URL 结构）
    if username:
        username = quote(str(username), safe='')
    if password:
        password = quote(str(password), safe='')
    auth_part = ""
    if username and password:
        auth_part = f"{username}:{password}@"
    elif password:
        auth_part = f":{password}@"
    elif username:
        auth_part = f"{username}@"

    # 协议部分
    protocol = "rediss" if ssl else "redis"

    # 基础 URL
    url = f"{protocol}://{auth_part}{host}:{port}/{db}"

    # 添加查询参数
    query_params = []
    for key, value in kwargs.items():
        if value is not None:
            query_params.append(f"{key}={value}")

    if query_params:
        url += "?" + "&".join(query_params)

    return url


def parse_redis_url(url: str) -> Dict[str, Any]:
    """
    解析 Redis URL 为配置字典

    Args:
        url: Redis URL

    Returns:
        Dict[str, Any]: 配置字典
    """
    return RedisConfig.from_url(url).to_dict()


# 便利函数
def create_redis_config(**kwargs) -> RedisConfig:
    """创建 Redis 配置对象的便利函数（支持单例；已弃用，计划 2.0 删除）"""
    warnings.warn(
        "create_redis_config() 已弃用（计划 2.0 删除）：请直接构造 RedisConfig(...)",
        DeprecationWarning,
        stacklevel=2,
    )
    return RedisConfig._cached_instance(**kwargs)


def redis_url_to_config(url: str) -> RedisConfig:
    """从 URL 创建 Redis 配置对象（支持单例；已弃用，计划 2.0 删除）"""
    warnings.warn(
        "redis_url_to_config() 已弃用（计划 2.0 删除）：请改用 RedisConfig.from_url(url)",
        DeprecationWarning,
        stacklevel=2,
    )
    return RedisConfig._cached_instance(**parse_redis_url(url))


def config_to_redis_url(config: RedisConfig) -> str:
    """从配置对象生成 Redis URL"""
    return config.to_url()


def redis_url_from_settings(settings: Any) -> str:
    """Redis 连接 URL：``REDIS_URL`` 优先，未设置时由分项拼出（SET-09：优先级只在此一处定义）

    分项为 ``REDIS_HOST`` / ``REDIS_PORT`` / ``REDIS_USER`` / ``REDIS_PASSWORD`` / ``REDIS_DB``；
    ``settings`` 可以是 SettingManager 或普通 dict（缺失的分项取 schema 中的默认值）。
    """
    from crawlo.utils.misc import safe_get_config

    url = safe_get_config(settings, 'REDIS_URL')
    if url:
        return str(url)
    return generate_redis_url(
        host=safe_get_config(settings, 'REDIS_HOST', '127.0.0.1') or '127.0.0.1',
        port=safe_get_config(settings, 'REDIS_PORT', 6379, int) or 6379,
        password=safe_get_config(settings, 'REDIS_PASSWORD', '') or None,
        username=safe_get_config(settings, 'REDIS_USER', '') or None,
        db=safe_get_config(settings, 'REDIS_DB', 0, int) or 0,
    )
