#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
Redis Key 管理
================
提供 Redis Key 管理器、Key 验证器和相关便利函数
"""

import warnings
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

from crawlo.logging import get_logger

KEY_PREFIX = "crawlo"

# 组件 → 合法子组件（RedisKeyManager / 校验器 / get_key_info 的唯一来源，CLU-02）
KEY_COMPONENTS: Dict[str, FrozenSet[str]] = {
    "queue": frozenset({"requests", "processing", "failed"}),
    "filter": frozenset({"fingerprint"}),
    "item": frozenset({"fingerprint"}),
    "dedup": frozenset({"request", "item"}),
    "stream": frozenset({"tasks", "failed"}),
    "group": frozenset({"workers"}),
}


class ClusterKeys:
    """Crawlo 在 Redis 中使用的全部键名的唯一来源（CLU-02）

    键名格式 ``crawlo:{project}[:{spider}]:<组件>:<子组件>``，与 1.7 生成的完全一致。
    队列、去重、集群组件与 CLI 运维命令都应从这里取键名，不再各自拼接字符串。
    """

    __slots__ = ("project", "spider", "namespace", "base")

    def __init__(self, project: str = "default", spider: Optional[str] = None):
        self.project = project
        self.spider = spider or None
        self.namespace = f"{project}:{self.spider}" if self.spider else project
        self.base = f"{KEY_PREFIX}:{self.namespace}"

    @classmethod
    def from_namespace(cls, namespace: str) -> 'ClusterKeys':
        """由 ``{project}[:{spider}]`` 命名空间构造（与 RedisKeyManager.namespace 一致）"""
        project, _, spider = namespace.partition(":")
        keys = cls(project, spider or None)
        keys.namespace = namespace
        keys.base = f"{KEY_PREFIX}:{namespace}"
        return keys

    @classmethod
    def from_base(cls, base: str) -> 'ClusterKeys':
        """由完整前缀 ``crawlo:{project}[:{spider}]`` 构造（集群组件的 namespace 参数）"""
        prefix = f"{KEY_PREFIX}:"
        namespace = base[len(prefix) :] if base.startswith(prefix) else base
        keys = cls.from_namespace(namespace)
        keys.base = base
        return keys

    @classmethod
    def of(cls, key_manager: Any) -> 'ClusterKeys':
        """取 RedisKeyManager（或带 ``namespace`` 属性的对象）对应的 ClusterKeys"""
        keys = getattr(key_manager, "keys", None)
        if isinstance(keys, cls):
            return keys
        return cls.from_namespace(key_manager.namespace)

    def key(self, *parts: str) -> str:
        return ":".join((self.base, *parts))

    # ---- 请求队列（Redis 优先级队列） ----
    @property
    def requests_queue(self) -> str:
        return self.key("queue", "requests")

    @property
    def processing_queue(self) -> str:
        return self.key("queue", "processing")

    @property
    def failed_queue(self) -> str:
        return self.key("queue", "failed")

    @property
    def requests_data(self) -> str:
        return self.key("queue", "requests", "data")

    @property
    def processing_data(self) -> str:
        return self.key("queue", "processing", "data")

    def failed_retries(self, request_key: str) -> str:
        return self.key("queue", "failed", "retries", request_key)

    # ---- 去重 ----
    @property
    def dedup_request(self) -> str:
        return self.key("dedup", "request")

    @property
    def dedup_item(self) -> str:
        return self.key("dedup", "item")

    # ---- Redis Stream 队列 ----
    @property
    def stream_tasks(self) -> str:
        return self.key("stream", "tasks")

    @property
    def stream_tasks_high(self) -> str:
        return self.key("stream", "tasks", "high")

    @property
    def stream_failed(self) -> str:
        return self.key("stream", "failed")

    @property
    def stream_legacy(self) -> str:
        return self.key("stream", "legacy")

    @property
    def consumer_group(self) -> str:
        return self.key("group", "workers")

    # ---- 集群：注册表 / 进度 / 控制 / 配置 ----
    @property
    def registry_workers(self) -> str:
        return self.key("registry", "workers")

    @property
    def registry_heartbeats(self) -> str:
        return self.key("registry", "heartbeats")

    @property
    def progress_stats(self) -> str:
        return self.key("progress", "stats")

    @property
    def progress_items(self) -> str:
        return self.key("progress", "items")

    @property
    def progress_first_report(self) -> str:
        return self.key("progress", "first_report")

    @property
    def control_state(self) -> str:
        return self.key("control", "state")

    @property
    def config_rate_limits(self) -> str:
        return self.key("config", "rate_limits")

    @property
    def config_seed_urls(self) -> str:
        return self.key("config", "seed_urls")

    @property
    def config_concurrency(self) -> str:
        return self.key("config", "concurrency")

    @property
    def seed_generator_lock(self) -> str:
        """分布式种子生成锁（只有一个 worker 生成 start_requests）"""
        return self.key("seed", "generator")

    @property
    def seed_generator_done(self) -> str:
        """种子已全部生成的集群级标记（种子 worker 跑完 start_requests 后写入，STAB-15）"""
        return self.key("seed", "done")

    def lock_name(self, name: str) -> str:
        """DistributedLock 的 lock_name（锁实际键为 ``crawlo:{lock_name}``）"""
        return f"{self.namespace}:lock:{name}"

    def lock(self, name: str) -> str:
        """锁的完整键名，如 ``lock("leader")``"""
        return self.key("lock", name)

    def rate(self, domain: str) -> str:
        return self.key("rate", domain)

    def channel(self, name: str) -> str:
        """Pub/Sub 频道（control / config）"""
        return self.key(name)

    def all_static_keys(self) -> Dict[str, str]:
        """所有不带参数的键（用于快照测试与运维命令列举）"""
        names = [
            n
            for n, v in vars(type(self)).items()
            if isinstance(v, property) and n not in ("namespace",)
        ]
        return {n: getattr(self, n) for n in sorted(names)}


def _warn_validator_deprecated(name: str) -> None:
    """Key 校验工具的弃用警告（b1 核对补警告，方案 5.5）"""
    warnings.warn(
        f"{name} 已弃用（计划 2.0 删除）：Key 请经 ClusterKeys / RedisKeyManager 生成"
        "（生成即符合命名规范），无需事后校验",
        DeprecationWarning,
        stacklevel=3,
    )


def validate_redis_key_naming(key: str, project_name: Optional[str] = None) -> bool:
    """
    验证Redis Key是否符合命名规范

    Args:
        key: Redis Key
        project_name: 项目名称（可选）

    Returns:
        bool: 是否符合命名规范

    .. deprecated:: 1.8
        计划 2.0 删除；Key 经 ``ClusterKeys`` / ``RedisKeyManager`` 生成即合规。
    """
    _warn_validator_deprecated('validate_redis_key_naming()')
    return _KeyValidator().validate_key_naming(key, project_name)


class RedisKeyManager:
    """Redis Key 管理器"""

    def __init__(
        self, project_name: str = "default", spider_name: Optional[str] = None
    ):
        """
        初始化 Redis Key 管理器

        Args:
            project_name: 项目名称
            spider_name: 爬虫名称（可选）
        """
        self.project_name = project_name
        self.spider_name = spider_name
        self.logger = get_logger(self.__class__.__name__)
        self._key_cache: Dict[Tuple[str, str], str] = {}
        self.keys = ClusterKeys(project_name, spider_name)
        self.namespace = self.keys.namespace

    def set_spider_name(self, spider_name: str) -> None:
        """设置爬虫名称"""
        self.spider_name = spider_name if spider_name else None
        self.keys = ClusterKeys(self.project_name, self.spider_name)
        self.namespace = self.keys.namespace
        self._key_cache.clear()

    def _generate_key(self, component: str, sub_component: str) -> str:
        """生成 Redis Key（CLU-02：按 (组件, 子组件) 缓存，校验只做一次）"""
        cache_key = (component, sub_component)
        key = self._key_cache.get(cache_key)
        if key is not None:
            return key
        key = self.keys.key(component, sub_component)

        if not _KeyValidator().validate_key_naming(key, self.project_name):
            self.logger.warning(f"生成的 Redis Key 不符合命名规范: {key}")

        self._key_cache[cache_key] = key
        return key

    # ==================== 队列相关 Key ====================

    def get_requests_queue_key(self) -> str:
        """获取请求队列 Key"""
        return self._generate_key("queue", "requests")

    def get_processing_queue_key(self) -> str:
        """获取处理中队列 Key"""
        return self._generate_key("queue", "processing")

    def get_failed_queue_key(self) -> str:
        """获取失败队列 Key"""
        return self._generate_key("queue", "failed")

    def get_requests_data_key(self) -> str:
        """获取请求数据 Hash Key"""
        return f"{self.get_requests_queue_key()}:data"

    def get_processing_data_key(self) -> str:
        """获取处理中数据 Hash Key"""
        return f"{self.get_processing_queue_key()}:data"

    def get_failed_retries_key(self, request_key: str) -> str:
        """获取失败重试计数 Key"""
        return f"{self.get_failed_queue_key()}:retries:{request_key}"

    # ==================== 去重相关 Key ====================

    def get_filter_fingerprint_key(self) -> str:
        """获取请求去重指纹 Key（旧名称，保持向后兼容）"""
        return self.get_dedup_request_key()

    def get_dedup_request_key(self) -> str:
        """获取请求去重 Key: crawlo:{P}:{S}:dedup:request"""
        return self._generate_key("dedup", "request")

    def get_item_fingerprint_key(self) -> str:
        """获取数据项去重指纹 Key（旧名称，保持向后兼容）"""
        return self.get_dedup_item_key()

    def get_dedup_item_key(self) -> str:
        """获取数据项去重 Key: crawlo:{P}:{S}:dedup:item"""
        return self._generate_key("dedup", "item")

    # ==================== 静态方法 ====================

    @staticmethod
    def from_settings(settings: Any) -> 'RedisKeyManager':
        """从配置创建 Redis Key 管理器实例"""
        project_name = RedisKeyManager._get_setting(settings, 'PROJECT_NAME', 'crawlo')
        spider_name = RedisKeyManager._get_setting(settings, 'SPIDER_NAME', None)
        return RedisKeyManager(project_name, spider_name)

    @staticmethod
    def _get_setting(settings: Any, key: str, default: Any) -> Any:
        """统一获取配置值，兼容多种 settings 对象"""
        if hasattr(settings, 'get'):
            return settings.get(key, default)
        return getattr(settings, key, default)

    @staticmethod
    def extract_project_name_from_key(key: str) -> Optional[str]:
        """从 Redis Key 中提取项目名称"""
        if not key or not key.startswith('crawlo:'):
            return None

        parts = key.split(':')
        if len(parts) >= 2:
            return parts[1]
        return None

    @staticmethod
    def extract_spider_name_from_key(key: str) -> Optional[str]:
        """从 Redis Key 中提取爬虫名称"""
        if not key or not key.startswith('crawlo:'):
            return None

        parts = key.split(':')
        # crawlo:{P}:{S}:<组件>:...；无爬虫名时 parts[2] 就是组件（如 dedup / stream）
        if len(parts) >= 5 and parts[2] not in KEY_COMPONENTS:
            return parts[2]
        return None


# 便利函数
def create_redis_key_manager(
    project_name: str = "default", spider_name: Optional[str] = None
) -> RedisKeyManager:
    """创建 Redis Key 管理器实例"""
    return RedisKeyManager(project_name, spider_name)


def get_redis_key_manager_from_settings(settings: Any) -> RedisKeyManager:
    """从配置创建 Redis Key 管理器实例"""
    return RedisKeyManager.from_settings(settings)


class _KeyValidator:
    """Redis Key 校验实现（框架内部使用；公开名 ``RedisKeyValidator`` 已弃用）"""

    def __init__(self):
        self.logger = None

    @property
    def _logger(self):
        if self.logger is None:
            # get_logger 已在顶部导入
            self.logger = get_logger(self.__class__.__name__)
        return self.logger

    def validate_key_naming(self, key: str, project_name: Optional[str] = None) -> bool:
        """验证Redis Key是否符合命名规范"""
        if not isinstance(key, str) or not key:
            return False

        if not key.startswith('crawlo:'):
            return False

        parts = key.split(':')
        if len(parts) < 3:
            return False

        if parts[0] != 'crawlo':
            return False

        # 组件表单一来源（KEY_COMPONENTS）；带爬虫名时组件在 parts[3]，否则在 parts[2]
        if project_name and parts[1] != project_name:
            return False
        if len(parts) >= 4 and parts[3] in KEY_COMPONENTS:
            idx = 3
        elif parts[2] in KEY_COMPONENTS:
            idx = 2
        else:
            return False
        if len(parts) < idx + 2 or parts[idx + 1] not in KEY_COMPONENTS[parts[idx]]:
            return False

        return True

    def validate_multiple_keys(
        self, keys: List[str], project_name: Optional[str] = None
    ) -> Tuple[bool, List[str]]:
        """验证多个Redis Key"""
        invalid_keys = []
        for key in keys:
            if not self.validate_key_naming(key, project_name):
                invalid_keys.append(key)

        return len(invalid_keys) == 0, invalid_keys

    def get_key_info(self, key: str) -> dict:
        """获取Redis Key的信息"""
        if not self.validate_key_naming(key):
            return {'valid': False, 'error': 'Key不符合命名规范'}

        parts = key.split(':')
        info = {'valid': True, 'framework': parts[0]}

        if len(parts) >= 4 and parts[3] in KEY_COMPONENTS:
            info['project'] = parts[1]
            info['spider'] = parts[2]
            info['component'] = parts[3]
            if len(parts) >= 5:
                info['sub_component'] = parts[4]
        else:
            info['project'] = parts[1]
            info['component'] = parts[2]
            if len(parts) >= 4:
                info['sub_component'] = parts[3]

        return info


class RedisKeyValidator(_KeyValidator):
    """Redis Key 验证器

    .. deprecated:: 1.8
        计划 2.0 删除；Key 经 ``ClusterKeys`` / ``RedisKeyManager`` 生成即合规。
    """

    def __init__(self):
        _warn_validator_deprecated('RedisKeyValidator')
        super().__init__()


def validate_multiple_redis_keys(
    keys: List[str], project_name: Optional[str] = None
) -> Tuple[bool, List[str]]:
    """验证多个Redis Key（已弃用，计划 2.0 删除）"""
    _warn_validator_deprecated('validate_multiple_redis_keys()')
    return _KeyValidator().validate_multiple_keys(keys, project_name)


def get_redis_key_info(key: str) -> dict:
    """获取Redis Key的信息"""
    return _KeyValidator().get_key_info(key)


def print_validation_report(keys: List[str], project_name: Optional[str] = None):
    """打印Redis Key验证报告（已弃用，计划 2.0 删除）"""
    _warn_validator_deprecated('print_validation_report()')
    logger = get_logger('RedisKeyValidator')

    validator = _KeyValidator()
    is_valid, invalid_keys = validator.validate_multiple_keys(keys, project_name)

    logger.info("=" * 50)
    logger.info("Redis Key 命名规范验证报告")
    logger.info("=" * 50)

    if is_valid:
        logger.info("所有Redis Key命名规范验证通过")
    else:
        logger.info("发现不符合命名规范的Redis Key:")
        for key in invalid_keys:
            logger.info(f"  - {key}")

    logger.info("\nKey 详细信息:")
    for key in keys:
        info = validator.get_key_info(key)
        if info['valid']:
            logger.info(f"  {key}")
            logger.info(f"     框架: {info['framework']}")
            logger.info(f"     项目: {info['project']}")
            logger.info(f"     组件: {info['component']}")
            if 'sub_component' in info:
                logger.info(f"     子组件: {info['sub_component']}")
        else:
            logger.info(f"  {key} - {info.get('error', '无效')}")

    logger.info("=" * 50)
