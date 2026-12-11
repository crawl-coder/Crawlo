#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""
统计后端实现
============
提供多种统计存储后端：内存、Redis、文件。

核心组件：
- StatsBackend: 统计后端抽象基类
- MemoryStatsBackend: 内存存储后端（默认）
- RedisStatsBackend: Redis 存储后端
- FileStatsBackend: 文件存储后端
- StatsBackendFactory: 后端工厂
"""

import json
import threading
import time
from abc import ABC, abstractmethod
from collections import Counter, defaultdict
from typing import Any, Dict, Optional

from crawlo.logging import get_logger
from crawlo.utils.misc import safe_get_path


# ==================== 统计后端抽象基类 ====================


class StatsBackend(ABC):
    """统计后端抽象基类"""

    @abstractmethod
    def inc_value(self, key: str, count: int = 1) -> None:
        pass

    @abstractmethod
    def get_value(self, key: str, default: Any = None) -> Any:
        pass

    @abstractmethod
    def set_value(self, key: str, value: Any) -> None:
        pass

    @abstractmethod
    def get_stats(self) -> Dict[str, Any]:
        pass

    @abstractmethod
    def clear(self) -> None:
        pass

    def max_value(self, key: str, value: Any) -> None:
        """设置最大值"""
        current = self.get_value(key)
        if current is None or value > current:
            self.set_value(key, value)

    def min_value(self, key: str, value: Any) -> None:
        """设置最小值"""
        current = self.get_value(key)
        if current is None or value < current:
            self.set_value(key, value)

    def append_value(self, key: str, value: Any) -> None:
        """追加值到列表"""
        current = self.get_value(key, [])
        if not isinstance(current, list):
            current = [current]
        current.append(value)
        self.set_value(key, current)

    def has_key(self, key: str) -> bool:
        """检查键是否存在"""
        return self.get_value(key) is not None

    def close(self) -> None:
        """关闭后端（可选实现）"""


# ==================== 内存后端 ====================


class MemoryStatsBackend(StatsBackend):
    """内存存储后端（默认）"""

    def __init__(self, prefix: str = "", prefixed_output: bool = False):
        self._prefix = prefix
        # LEGACY_STATS_PREFIXED_KEYS=True 时 get_stats() 沿用 1.7.4 及更早的带前缀键名
        self._prefixed_output = prefixed_output
        self._stats: Dict[str, Any] = defaultdict(int)
        self._logger = get_logger(self.__class__.__name__)

    def _make_key(self, key: str) -> str:
        """生成完整键名"""
        return f"{self._prefix}:{key}" if self._prefix else key

    def inc_value(self, key: str, count: int = 1) -> None:
        full_key = self._make_key(key)
        self._stats[full_key] += count  # defaultdict(int) 自动初始化为 0

    def get_value(self, key: str, default: Any = None) -> Any:
        full_key = self._make_key(key)
        return self._stats.get(full_key, default)

    def set_value(self, key: str, value: Any) -> None:
        full_key = self._make_key(key)
        self._stats[full_key] = value

    def get_stats(self) -> Dict[str, Any]:
        # 对外返回不带前缀的键：collector 收尾、统计记录、检查点都按原始键名读取
        if not self._prefix or self._prefixed_output:
            return dict(self._stats)
        head = f"{self._prefix}:"
        return {
            (k[len(head) :] if isinstance(k, str) and k.startswith(head) else k): v
            for k, v in self._stats.items()
        }

    def clear(self) -> None:
        self._stats.clear()


# ==================== Redis 后端 ====================


class RedisStatsBackend(StatsBackend):
    """Redis 存储后端

    STAT-02：``inc_value`` 只在本地 ``Counter`` 中累计，由 ``flush()`` 以一个 pipeline 批量
    ``HINCRBY`` 写入 Redis（``close()`` 时、或距上次写入超过 ``flush_interval`` 秒时自动执行）。
    此前每次计数都是一次同步网络往返，阻塞事件循环（每个请求有多次计数）。
    读取（``get_value`` / ``get_stats``）返回 Redis 中的值加上尚未写入的本地增量。
    """

    def __init__(
        self,
        redis_client,
        key: str = "crawlo:stats",
        expire: Optional[int] = None,
        flush_interval: Optional[float] = None,
    ):
        self._redis = redis_client
        self._key = key
        self._expire = expire
        self._logger = get_logger(self.__class__.__name__)
        self._pending: Counter = Counter()
        self._lock = threading.Lock()
        self._flush_interval = flush_interval or 0
        self._last_flush = time.monotonic()

    @staticmethod
    def _parse_value(value: Any) -> Any:
        """统一值解析逻辑"""
        if isinstance(value, bytes):
            value = value.decode()

        # 先尝试 JSON 解析（处理列表、字典、布尔值、null）
        try:
            return json.loads(value)
        except (json.JSONDecodeError, TypeError):
            pass

        # 再尝试数字解析
        try:
            return float(value) if '.' in value else int(value)
        except (ValueError, TypeError):
            return value

    def inc_value(self, key: str, count: int = 1) -> None:
        with self._lock:
            self._pending[key] += count
        if (
            self._flush_interval
            and time.monotonic() - self._last_flush >= self._flush_interval
        ):
            self.flush()

    def flush(self) -> None:
        """把本地累计的增量批量写入 Redis（一个 pipeline）；失败时增量保留，下次重试"""
        with self._lock:
            pending, self._pending = self._pending, Counter()
            self._last_flush = time.monotonic()
        if not pending:
            return
        try:
            pipe = self._redis.pipeline(transaction=False)
            for key, count in pending.items():
                pipe.hincrby(self._key, key, count)
            if self._expire:
                pipe.expire(self._key, self._expire)
            pipe.execute()
        except Exception as e:
            with self._lock:
                self._pending.update(pending)
            self._logger.error(f"Redis stats flush error: {e}")

    def _with_pending(self, key: str, value: Any) -> Any:
        delta = self._pending.get(key)
        if not delta:
            return value
        if value is None:
            return delta
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return value + delta
        return value

    def get_value(self, key: str, default: Any = None) -> Any:
        try:
            value = self._redis.hget(self._key, key)
            value = None if value is None else self._parse_value(value)
        except Exception as e:
            self._logger.error(f"Redis hget error: {e}")
            value = None
        value = self._with_pending(key, value)
        return default if value is None else value

    def set_value(self, key: str, value: Any) -> None:
        with self._lock:
            self._pending.pop(key, None)  # 覆盖写：此前的本地增量作废
        try:
            if isinstance(value, (dict, list)):
                value = json.dumps(value)
            self._redis.hset(self._key, key, value)
            if self._expire:
                self._redis.expire(self._key, self._expire)
        except Exception as e:
            self._logger.error(f"Redis hset error: {e}")

    def get_stats(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {}
        try:
            data = self._redis.hgetall(self._key)
            for k, v in data.items():
                key = k.decode() if isinstance(k, bytes) else k
                result[key] = self._parse_value(v)
        except Exception as e:
            self._logger.error(f"Redis hgetall error: {e}")
        for key in list(self._pending):
            result[key] = self._with_pending(key, result.get(key))
        return result

    def clear(self) -> None:
        with self._lock:
            self._pending.clear()
        try:
            self._redis.delete(self._key)
        except Exception as e:
            self._logger.error(f"Redis delete error: {e}")

    def close(self) -> None:
        self.flush()


# ==================== 文件后端 ====================


class FileStatsBackend(StatsBackend):
    """文件存储后端"""

    def __init__(self, file_path: str = "stats.json", auto_save: bool = False):
        self._file_path = file_path
        self._auto_save = auto_save  # 默认关闭自动保存，减少 I/O
        self._stats: Dict[str, Any] = {}
        self._logger = get_logger(self.__class__.__name__)
        self._load()

    def _load(self) -> None:
        """从文件加载统计信息"""
        import os

        if os.path.exists(self._file_path):
            try:
                with open(self._file_path, 'r', encoding='utf-8') as f:
                    self._stats = json.load(f)
            except Exception as e:
                self._logger.warning(f"Failed to load stats from file: {e}")

    def _save(self) -> None:
        """保存统计信息到文件"""
        try:
            with open(self._file_path, 'w', encoding='utf-8') as f:
                json.dump(self._stats, f, indent=2, ensure_ascii=False)
        except Exception as e:
            self._logger.error(f"Failed to save stats to file: {e}")

    def inc_value(self, key: str, count: int = 1) -> None:
        self._stats[key] = self._stats.get(key, 0) + count
        if self._auto_save:
            self._save()

    def get_value(self, key: str, default: Any = None) -> Any:
        return self._stats.get(key, default)

    def set_value(self, key: str, value: Any) -> None:
        self._stats[key] = value
        if self._auto_save:
            self._save()

    def get_stats(self) -> Dict[str, Any]:
        return dict(self._stats)

    def clear(self) -> None:
        self._stats.clear()
        if self._auto_save:
            self._save()

    def flush(self) -> None:
        """强制保存统计信息到文件"""
        self._save()

    def close(self) -> None:
        """关闭后端时确保保存"""
        self._save()


# ==================== 后端工厂 ====================


class StatsBackendFactory:
    """统计后端工厂"""

    _backends = {
        'memory': MemoryStatsBackend,
        'redis': RedisStatsBackend,
        'file': FileStatsBackend,
    }

    @classmethod
    def create(cls, backend_type: str = 'memory', **kwargs) -> StatsBackend:
        """创建指定类型的后端"""
        if backend_type not in cls._backends:
            raise ValueError(f"Unknown stats backend type: {backend_type}")
        return cls._backends[backend_type](**kwargs)

    @classmethod
    def from_settings(cls, settings) -> StatsBackend:
        """从配置创建后端"""
        backend_type = settings.get('STATS_BACKEND', 'memory')

        if backend_type == 'memory':
            return MemoryStatsBackend(
                prefix=settings.get('STATS_PREFIX', 'crawlo'),
                prefixed_output=bool(settings.get('LEGACY_STATS_PREFIXED_KEYS', False)),
            )

        elif backend_type == 'redis':
            redis_url = settings.get('REDIS_URL')
            try:
                # RedisStatsBackend 的方法是同步的，必须使用同步客户端；
                # 传入 redis.asyncio 客户端会让写入变成从不 await 的协程而静默丢失
                import redis

                client = (
                    redis.from_url(redis_url)
                    if redis_url
                    else redis.Redis(
                        host=settings.get('REDIS_HOST', '127.0.0.1'),
                        port=settings.get_int('REDIS_PORT', 6379),
                        db=settings.get_int('REDIS_DB', 0),
                        password=settings.get('REDIS_PASSWORD'),
                    )
                )

                return RedisStatsBackend(
                    client,
                    key=settings.get('STATS_REDIS_KEY', 'crawlo:stats'),
                    expire=settings.get_int('STATS_REDIS_EXPIRE', 0) or None,
                    flush_interval=settings.get_float(
                        'STATS_REDIS_FLUSH_INTERVAL', 5.0
                    ),
                )
            except ImportError:
                get_logger(cls.__name__).warning(
                    "redis not installed, fallback to memory backend"
                )
                return MemoryStatsBackend()

        elif backend_type == 'file':
            return FileStatsBackend(
                file_path=safe_get_path(settings, 'STATS_FILE', 'stats.json')
            )

        elif backend_type == 'prometheus':
            try:
                from crawlo.stats.prometheus_backend import PrometheusStatsBackend

                import os
                import socket

                worker_id = (
                    settings.get('WORKER_ID') or f"{socket.gethostname()}-{os.getpid()}"
                )
                return PrometheusStatsBackend(
                    prefix=settings.get('STATS_PREFIX', 'crawlo'),
                    port=settings.get_int('PROMETHEUS_METRICS_PORT', 9100),
                    labels={
                        'spider': settings.get('PROJECT_NAME', 'crawlo'),
                        'worker_id': worker_id,
                        **settings.get_dict('PROMETHEUS_LABELS', {}),
                    },
                )
            except ImportError as e:
                get_logger(cls.__name__).warning(
                    f"prometheus-client not installed, fallback to memory backend: {e}"
                )
                return MemoryStatsBackend()

        return MemoryStatsBackend()
