#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
队列配置

封装队列类型、Redis 连接、背压策略等配置，
支持从 settings 自动构建。
"""

from typing import Optional, Union

from crawlo.queue.queue_types import QueueType
from crawlo.settings.schema import default_of
from crawlo.settings.setting_manager import is_set
from crawlo.utils.misc import safe_get_config
from crawlo.utils.redis.config import redis_url_from_settings
from crawlo.utils.redis.keys import ClusterKeys


class QueueConfig:
    """Queue configuration class"""

    def __init__(
        self,
        queue_type: Union[QueueType, str] = QueueType.AUTO,
        redis_url: Optional[str] = None,
        redis_host: str = "127.0.0.1",
        redis_port: int = 6379,
        redis_password: Optional[str] = None,
        redis_user: Optional[str] = None,
        redis_db: int = 0,
        queue_name: str = "crawlo:requests",
        max_queue_size: int = 1000,
        max_retries: int = 3,
        timeout: int = 300,
        run_mode: Optional[str] = None,
        settings=None,
        serialization_format: str = 'msgpack',
        backpressure_ratio: float = 0.8,
        backpressure_delay_base: float = 0.5,
        backpressure_delay_max: float = 5.0,
        enqueue_full_policy: str = 'drop_with_counter',
        enqueue_block_timeout: Optional[float] = None,
        enqueue_drop_timeout: float = 50.0,
        enqueue_block_stall_alert_seconds: float = 120.0,
        **kwargs,
    ):
        self.queue_type = (
            QueueType(queue_type) if isinstance(queue_type, str) else queue_type
        )
        self.run_mode = run_mode
        self.settings = settings
        self.serialization_format = serialization_format

        # Redis 配置
        if redis_url:
            self.redis_url = redis_url
        else:
            if redis_user and redis_password:
                self.redis_url = f"redis://{redis_user}:{redis_password}@{redis_host}:{redis_port}/{redis_db}"
            elif redis_password:
                self.redis_url = (
                    f"redis://:{redis_password}@{redis_host}:{redis_port}/{redis_db}"
                )
            else:
                self.redis_url = f"redis://{redis_host}:{redis_port}/{redis_db}"

        self.queue_name = queue_name
        self.max_queue_size = max_queue_size
        self.max_retries = max_retries
        self.timeout = timeout
        self.backpressure_ratio = backpressure_ratio
        self.backpressure_delay_base = backpressure_delay_base
        self.backpressure_delay_max = backpressure_delay_max
        # 入队阻塞策略配置
        self.enqueue_full_policy = enqueue_full_policy
        self.enqueue_block_timeout = enqueue_block_timeout
        self.enqueue_drop_timeout = enqueue_drop_timeout
        self.enqueue_block_stall_alert_seconds = enqueue_block_stall_alert_seconds
        self.extra_config = kwargs

    @classmethod
    def from_settings(cls, settings) -> 'QueueConfig':
        """Create configuration from settings"""
        project_name = safe_get_config(settings, 'PROJECT_NAME', 'crawlo')
        default_queue_name = ClusterKeys(project_name).requests_queue

        queue_name = safe_get_config(
            settings, 'SCHEDULER_QUEUE_NAME', default_queue_name
        )
        queue_type = safe_get_config(settings, 'QUEUE_TYPE', QueueType.AUTO)
        # REDIS_URL 优先、未设置时由分项拼出：只在 redis_url_from_settings 一处定义（SET-09）
        redis_url = redis_url_from_settings(settings)
        run_mode = safe_get_config(settings, 'RUN_MODE')

        max_retries = safe_get_config(settings, 'QUEUE_MAX_RETRIES', 3, int)
        timeout = safe_get_config(settings, 'QUEUE_TIMEOUT', 300, int)
        serialization_format = safe_get_config(
            settings, 'QUEUE_SERIALIZATION_FORMAT', 'msgpack'
        )

        queue_type_str = (
            queue_type.value
            if isinstance(queue_type, QueueType)
            else str(queue_type).lower()
        )

        # 背压参数只在 backpressure_config() 一处读取（SET-09）
        if queue_type_str in ('redis', 'redis_stream'):
            backpressure_config = cls._get_backpressure_config(settings, 'REDIS')
        elif queue_type_str == 'memory':
            backpressure_config = cls._get_backpressure_config(settings, 'MEMORY')
        else:  # auto
            backpressure_config = cls._get_backpressure_config(settings, '')

        backpressure_check_interval = backpressure_config['backpressure_check_interval']

        # 入队阻塞策略配置
        enqueue_full_policy = safe_get_config(
            settings, 'ENQUEUE_FULL_POLICY', 'drop_with_counter', str
        )
        enqueue_block_timeout = safe_get_config(settings, 'ENQUEUE_BLOCK_TIMEOUT', None)
        enqueue_drop_timeout = safe_get_config(
            settings, 'ENQUEUE_DROP_TIMEOUT', 50.0, float
        )
        enqueue_block_stall_alert_seconds = safe_get_config(
            settings, 'ENQUEUE_BLOCK_STALL_ALERT_SECONDS', 120.0, float
        )

        return cls(
            queue_type=queue_type,
            redis_url=redis_url,
            queue_name=queue_name,
            max_queue_size=backpressure_config['max_queue_size'],
            max_retries=max_retries,
            timeout=timeout,
            run_mode=run_mode,
            settings=settings,
            serialization_format=serialization_format,
            backpressure_ratio=backpressure_config['backpressure_ratio'],
            backpressure_delay_base=backpressure_config['backpressure_delay_base'],
            backpressure_delay_max=backpressure_config['backpressure_delay_max'],
            enqueue_full_policy=enqueue_full_policy,
            enqueue_block_timeout=enqueue_block_timeout,
            enqueue_drop_timeout=enqueue_drop_timeout,
            enqueue_block_stall_alert_seconds=enqueue_block_stall_alert_seconds,
            extra_config={
                'backpressure_check_interval': backpressure_check_interval,
                'backpressure_warning_threshold': backpressure_config[
                    'backpressure_warning_threshold'
                ],
                'backpressure_critical_threshold': backpressure_config[
                    'backpressure_critical_threshold'
                ],
            },
        )

    @staticmethod
    def _get_backpressure_config(settings, prefix: str) -> dict:
        """背压配置（见 :func:`backpressure_config`）"""
        return backpressure_config(settings, prefix)


_MISSING = object()


def _explicit(settings, key: str):
    """用户显式设置的值；未设置时返回 _MISSING（弃用的背压键不再有生成的默认值）"""
    if not is_set(settings, key):
        return _MISSING
    return safe_get_config(settings, key)


def backpressure_config(settings, prefix: str) -> dict:
    """队列容量与背压参数的唯一读取处（SET-09）

    - 队列上限只读 ``SCHEDULER_MAX_QUEUE_SIZE``（旧名 ``MEMORY_/REDIS_SCHEDULER_MAX_QUEUE_SIZE``
      由 SettingManager 作为别名转交；普通 dict 配置中仍按旧名读取）；
    - 比例 / 延迟 / 阈值 / 检查间隔已弃用，只在旧引擎或 ``LEGACY_QUEUE_BACKPRESSURE=True`` 时起作用：
      ``{PREFIX}_X`` 显式设置 → ``X`` 显式设置 → schema 中 ``{PREFIX}_X``（无前缀时 ``X``）的默认值。

    Args:
        prefix: ``'REDIS'`` / ``'MEMORY'`` / ``''``（auto）
    """
    max_size = _explicit(settings, 'SCHEDULER_MAX_QUEUE_SIZE')
    if max_size is _MISSING and prefix:
        max_size = _explicit(settings, f'{prefix}_SCHEDULER_MAX_QUEUE_SIZE')
    if max_size is _MISSING:
        max_size = default_of('SCHEDULER_MAX_QUEUE_SIZE')

    def legacy(base_key: str):
        keys = ([f'{prefix}_{base_key}'] if prefix else []) + [base_key]
        for key in keys:
            value = _explicit(settings, key)
            if value is not _MISSING and value is not None:
                return value
        fallback = default_of(keys[0])
        return default_of(base_key) if fallback is None else fallback

    return {
        'max_queue_size': int(max_size),
        'backpressure_ratio': float(legacy('BACKPRESSURE_RATIO')),
        'backpressure_delay_base': float(legacy('BACKPRESSURE_DELAY_BASE')),
        'backpressure_delay_max': float(legacy('BACKPRESSURE_DELAY_MAX')),
        'backpressure_warning_threshold': float(
            legacy('BACKPRESSURE_WARNING_THRESHOLD')
        ),
        'backpressure_critical_threshold': float(
            legacy('BACKPRESSURE_CRITICAL_THRESHOLD')
        ),
        'backpressure_check_interval': float(legacy('BACKPRESSURE_CHECK_INTERVAL')),
    }
