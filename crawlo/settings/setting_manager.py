#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
配置管理器
==========
提供统一的配置管理，支持多种配置格式并保持向后兼容。

配置格式优先级：
1. 字典格式（推荐）: {'path.to.Middleware': 500}
2. 元组列表格式: [('path.to.Middleware', 500)]
3. 简单列表格式: ['path.to.Middleware'] (默认优先级 0)

使用示例：
    # 推荐格式
    MIDDLEWARES = {
        'myproject.middlewares.CustomMiddleware': 500
    }

    # 使用优先级常量
    from crawlo.utils import MiddlewarePriority
    MIDDLEWARES = {
        'myproject.middlewares.CustomMiddleware': MiddlewarePriority.CUSTOM
    }
"""

import json
import warnings
from copy import deepcopy
from importlib import import_module
from collections.abc import MutableMapping
from typing import Any, Dict, List, Optional, Union, Type
from enum import Enum

from crawlo.settings import default_settings
from crawlo.settings.schema import ALIASES, DEPRECATED, default_of

# EnvConfigManager 定义在无依赖的 _env_config 中（default_settings 导入时需要它，
# 放在本模块会与 default_settings 形成循环导入），此处重新导出以保持兼容。
from crawlo.settings._env_config import EnvConfigManager  # noqa: F401


class ConfigFormat:
    """配置格式类型"""

    DICT: str = 'dict'  # 字典格式 {'path': priority}
    LIST: str = 'list'  # 列表格式 ['path']
    TUPLE_LIST: str = 'tuple_list'  # 元组列表 [('path', priority)]


def normalize_component_config(
    config: Union[Dict, List, tuple, None], default_priority: int = 500
) -> Dict[str, int]:
    """
    将组件配置标准化为字典格式

    Args:
        config: 组件配置（字典/列表/元组列表）
        default_priority: 默认优先级（500 表示中等优先级，适合管道）

    Returns:
        Dict[str, int]: 标准化后的字典 {path: priority}
    """
    if not config:
        return {}

    if isinstance(config, dict):
        result = {}
        for k, v in config.items():
            key_str = str(k).strip()
            # 跳过空键和注释键
            if not key_str or key_str.startswith('#'):
                continue
            # 清理值中的注释（如果是字符串）
            if isinstance(v, str) and '#' in v:
                v = v.split('#')[0].strip()
            result[key_str] = v
        return result

    if isinstance(config, tuple):
        config = [config]

    if isinstance(config, (list, tuple)):
        result = {}
        for item in config:
            if not item:
                continue
            if isinstance(item, str):
                item_str = item.strip()
                # 跳过空字符串和注释
                if item_str and not item_str.startswith('#'):
                    result[item_str] = default_priority
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                path = str(item[0]).strip()
                if path and not path.startswith('#'):
                    try:
                        priority = int(item[1])
                    except (ValueError, TypeError):
                        priority = default_priority
                    result[path] = priority
        return result

    return {}


def merge_component_configs(
    default: Dict[str, int], user: Dict[str, int]
) -> Dict[str, int]:
    """
    合并组件配置

    用户配置覆盖默认配置。支持禁用机制：
    - 设置为 None 或 0 表示禁用该组件

    Args:
        default: 默认配置
        user: 用户配置

    Returns:
        Dict[str, int]: 合并后的配置
    """
    result = default.copy()

    for key, value in user.items():
        # 如果用户设置为 None 或 0，表示禁用该组件
        if value is None or value == 0:
            result.pop(key, None)
        else:
            result[key] = value

    return result


_logged_deprecations: set = set()


def _warn_deprecated(key: str) -> None:
    """用户设置了弃用配置（SET-09）：发 DeprecationWarning，并在日志中提示一次"""
    replacement = DEPRECATED.get(key)
    if key in ALIASES:
        message = f"配置项 {key} 已更名为 {replacement}（SET-09）：旧名仍生效，请改用新名，计划 2.0 删除"
    elif replacement:
        message = f"配置项 {key} 已弃用，请改用 {replacement}（SET-09）：设置仍生效，计划 2.0 删除"
    else:
        message = f"配置项 {key} 已弃用（SET-09），计划 2.0 删除"
    warnings.warn(message, DeprecationWarning, stacklevel=4)
    if key not in _logged_deprecations:
        _logged_deprecations.add(key)
        from crawlo.logging import get_logger

        get_logger(__name__).warning(message)


# 监控扩展的旧开关（SET-09 弃用）：是否启用扩展只由 EXTENSIONS 决定；旧开关只在显式设置时
# 生效——True 把扩展加入列表，False 从列表移除。键为旧开关，值为扩展类名
_LEGACY_EXTENSION_SWITCHES = (
    ('MEMORY_MONITOR_ENABLED', 'MemoryMonitorExtension'),
    ('MYSQL_MONITOR_ENABLED', 'MySQLMonitorExtension'),
    ('REDIS_MONITOR_ENABLED', 'RedisMonitorExtension'),
    ('HEALTH_CHECK_ENABLED', 'HealthCheckExtension'),
    ('EVENTLOOP_LAG_PROBE_ENABLED', 'EventloopLagProbe'),
)


def is_set(settings: Any, key: str) -> bool:
    """配置中是否显式设置了 ``key``（弃用配置不再有生成的默认值，出现即为用户设置）

    ``settings`` 不支持 ``in``（测试替身等）时视为未设置。
    """
    if settings is None:
        return False
    try:
        return key in settings
    except TypeError:
        return False


def enabled_extensions(settings: Any) -> List[str]:
    """实际启用的扩展路径列表：``EXTENSIONS``，再应用显式设置的旧 ``*_ENABLED`` 开关

    ``settings`` 可以是 SettingManager 或普通 dict；顺序与 ``get_list('EXTENSIONS')`` 一致。
    """
    from crawlo.settings.coerce import parse_bool

    get_list = getattr(settings, 'get_list', None)
    if callable(get_list):
        paths = list(get_list('EXTENSIONS') or [])
    else:
        raw = settings.get('EXTENSIONS') or []
        if isinstance(raw, str):
            paths = [p.strip() for p in raw.split(',') if p.strip()]
        else:
            paths = list(raw)
    for key, class_name in _LEGACY_EXTENSION_SWITCHES:
        if not is_set(settings, key):
            continue
        enabled = parse_bool(settings.get(key))
        listed = [
            p
            for p in paths
            if isinstance(p, str) and p.rsplit('.', 1)[-1] == class_name
        ]
        if enabled and not listed:
            paths.append(f'crawlo.extensions.{class_name}')
        elif enabled is False and listed:
            paths = [p for p in paths if p not in listed]
    return paths


class SettingManager(MutableMapping):
    """
    配置管理器

    提供统一的配置访问和修改接口，支持多种配置格式。

    特性：
    - 支持多种配置格式自动转换
    - 支持配置优先级合并
    - 支持动态配置处理
    - 向后兼容旧格式
    """

    # 特殊配置键，需要特殊合并逻辑
    _COMPONENT_KEYS = frozenset(['MIDDLEWARES', 'PIPELINES', 'EXTENSIONS'])

    # 去重管道列表
    _DEDUP_PIPELINES = frozenset(
        [
            'crawlo.pipelines.MemoryDedupPipeline',
            'crawlo.pipelines.RedisDedupPipeline',
        ]
    )

    def __init__(self, values: Optional[Dict[str, Any]] = None):
        """
        初始化配置管理器

        Args:
            values: 初始配置字典
        """
        self.attributes: Dict[str, Any] = {}
        self.set_settings(default_settings)
        self._merge_config(values)
        self._process_dynamic_config()

    def _merge_config(self, user_config: Optional[Dict[str, Any]]) -> None:
        """
        合并用户配置

        Args:
            user_config: 用户配置字典
        """
        if not user_config:
            return

        # 处理组件配置（中间件、管道、扩展）
        for key in self._COMPONENT_KEYS:
            if key in user_config:
                self._merge_component_config(key, user_config[key])

        # 处理其他配置
        for key, value in user_config.items():
            if key in self._COMPONENT_KEYS:
                continue
            if key in DEPRECATED:
                _warn_deprecated(key)
                target = ALIASES.get(key)
                if target is not None:
                    # 旧名别名：值转交给新名（同一份配置里同时写了新名时以新名为准），旧名不保存
                    if target not in user_config:
                        self.attributes[target] = value
                    continue
            self.attributes[key] = value

        # 特殊处理：确保去重管道在最前面
        self._ensure_dedup_pipeline()

    def _merge_component_config(
        self, key: str, user_config: Union[Dict, List, tuple]
    ) -> None:
        """
        合并组件配置

        Args:
            key: 配置键名
            user_config: 用户配置
        """
        # 标准化用户配置
        user_normalized = normalize_component_config(user_config)

        # 获取默认配置并标准化
        default_config = self.attributes.get(key, {})
        default_normalized = normalize_component_config(default_config)

        # 合并配置
        merged = merge_component_configs(default_normalized, user_normalized)

        # 存储为字典格式（保留优先级）
        self.attributes[key] = merged

    def _ensure_dedup_pipeline(self) -> None:
        """确保去重管道在管道列表最前面（优先级最高，数字最小）"""
        dedup_pipeline = self.attributes.get('DEFAULT_DEDUP_PIPELINE')
        if not dedup_pipeline:
            if 'DEFAULT_DEDUP_PIPELINE' in self.attributes:
                # 显式关闭数据项去重（STAB-09）：移除默认值阶段已放入 PIPELINES 的内置去重管道，
                # 此前它以优先级 400 留在管道链中，DEFAULT_DEDUP_PIPELINE = None 关不掉去重
                self._remove_builtin_dedup_pipelines()
            return

        pipelines = self.attributes.get('PIPELINES') or {}

        # 确保是字典格式
        if isinstance(pipelines, (list, tuple)):
            # 从列表转换为字典，默认优先级 500
            pipelines = {
                p: 500 + i for i, p in enumerate(pipelines) if isinstance(p, str)
            }

        # 移除已有的去重管道
        pipelines = {
            k: v for k, v in pipelines.items() if k not in self._DEDUP_PIPELINES
        }

        # 在开头插入指定的去重管道（优先级最高：数字最小）
        if dedup_pipeline not in pipelines:
            # 找到当前最小的优先级
            min_priority = min(pipelines.values()) if pipelines else 500
            # 去重管道优先级必须比所有其他管道都小，确保最先执行
            # 使用固定差值 100，保证足够的优先级差距
            # 例如：如果最小优先级是 300，去重管道优先级为 200
            pipelines[dedup_pipeline] = max(1, min_priority - 100)

        self.attributes['PIPELINES'] = pipelines

    def _remove_builtin_dedup_pipelines(self) -> None:
        pipelines = self.attributes.get('PIPELINES')
        if not pipelines:
            return
        if isinstance(pipelines, dict):
            if any(k in self._DEDUP_PIPELINES for k in pipelines):
                self.attributes['PIPELINES'] = {
                    k: v for k, v in pipelines.items() if k not in self._DEDUP_PIPELINES
                }
        elif isinstance(pipelines, (list, tuple)):
            if any(p in self._DEDUP_PIPELINES for p in pipelines):
                self.attributes['PIPELINES'] = type(pipelines)(
                    p for p in pipelines if p not in self._DEDUP_PIPELINES
                )

    def set_settings(self, module: Union[str, object]) -> None:
        """
        从模块加载配置

        Args:
            module: 模块对象或模块路径字符串
        """
        if isinstance(module, str):
            module = import_module(module)

        # 收集模块中的所有配置项
        module_settings = {}
        for key in dir(module):
            if key.isupper():
                module_settings[key] = getattr(module, key)

        self._merge_config(module_settings)
        self._process_dynamic_config()

    def _process_dynamic_config(self) -> None:
        """处理动态配置项"""
        if self.attributes.get('LOG_FILE') is None:
            project_name = self.attributes.get('PROJECT_NAME', 'crawlo')
            log_dir = self.attributes.get('LOG_DIR', 'logs')
            self.attributes['LOG_FILE'] = f'{log_dir}/{project_name}.log'

    # ==================== 配置获取方法 ====================

    # 哨兵值：用于区分“未设置”和“显式设置为 None”
    _SENTINEL = object()

    def get(self, key: str, default: Any = _SENTINEL) -> Any:
        """
        获取配置值

        Args:
            key: 配置键名
            default: 默认值
                - 未提供：键不存在时返回 schema 中的默认值（未登记或无默认值时为 None）
                - 提供：键不存在时返回该值
                - 注意：如果键存在但值为 None，返回 None（不返回 default）

        Returns:
            配置值。如果键存在则返回对应值（包括 None），不存在时根据 default 参数决定。

        Examples:
            >>> settings.get('REDIS_USER')  # 返回 ''（默认值）
            >>> settings.get('REDIS_USER', 'admin')  # 键不存在时返回 'admin'
            >>> settings.get('KEY', None)  # 返回 None
        """
        if key in self.attributes:
            return self.attributes[key]

        # 旧名别名（SET-09）：读取旧名时返回新名的值
        target = ALIASES.get(key)
        if target is not None:
            return self.get(target, default)

        # 提供了 default 参数，返回默认值
        if default is not self._SENTINEL:
            return default

        # 未提供 default 参数：回退到 schema 默认值（SET-05：默认值只有 schema 一处，
        # 不再维护第二张默认值表）
        return default_of(key)

    def get_int(self, key: str, default: int = 0) -> int:
        """获取整数配置值（值为 None 时回退 default，SET-03）"""
        from crawlo.settings.coerce import to_int

        return to_int(self.get(key, default=default), default)

    def get_float(self, key: str, default: float = 0.0) -> float:
        """获取浮点数配置值（值为 None 时回退 default，SET-03）"""
        from crawlo.settings.coerce import to_float

        return to_float(self.get(key, default=default), default)

    def get_bool(self, key: str, default: bool = False) -> bool:
        """获取布尔配置值：接受 1/0、true/false、yes/no、on/off（大小写不敏感，SET-03）"""
        from crawlo.settings.coerce import parse_bool

        got = self.get(key, default=default)
        parsed = parse_bool(got)
        if parsed is not None:
            return parsed
        raise ValueError(
            f"Unsupported value for boolean setting: {got}. "
            "Supported values are: 1/0, true/false, yes/no, on/off (case-insensitive)."
        )

    def get_list(self, key: str, default: Optional[List] = None) -> List:
        """获取列表配置值"""
        values = self.get(key, default=default or [])
        if isinstance(values, str):
            return [v.strip() for v in values.split(',') if v.strip()]
        try:
            return list(values)
        except TypeError:
            return [values]

    def get_dict(self, key: str, default: Optional[Dict] = None) -> Dict:
        """获取字典配置值"""
        value = self.get(key, default=default or {})
        if isinstance(value, str):
            value = json.loads(value)
        try:
            return dict(value)
        except TypeError:
            return value

    def get_enum(
        self, key: str, enum_class: Type[Enum], default: Optional[Enum] = None
    ) -> Optional[Enum]:
        """
        获取枚举配置值

        Args:
            key: 配置键名
            enum_class: 枚举类
            default: 默认值

        Returns:
            Enum: 枚举值

        Raises:
            ValueError: 如果值无法转换为枚举
        """
        value = self.get(key)
        if value is None:
            if default is not None:
                return default
            raise ValueError(f"配置项 '{key}' 不存在，且未提供默认值")

        # 如果已经是枚举类型，直接返回
        if isinstance(value, enum_class):
            return value

        # 尝试从字符串或整数转换
        try:
            # 优先尝试按名称查找
            if isinstance(value, str):
                try:
                    return enum_class[value.upper()]
                except KeyError:
                    pass
            # 然后尝试按值查找
            return enum_class(value)
        except (ValueError, KeyError) as e:
            raise ValueError(
                f"无法将配置值 '{value}' 转换为枚举 {enum_class.__name__}"
            ) from e

    # ==================== 配置设置方法 ====================

    def set(self, key: str, value: Any) -> None:
        """
        设置配置值

        Args:
            key: 配置键名
            value: 配置值
        """
        if key in DEPRECATED:
            _warn_deprecated(key)
            key = ALIASES.get(key, key)
        self.attributes[key] = value

    def setdefault(self, key: str, default: Any = None) -> Any:
        """
        如果键不存在则设置默认值

        Args:
            key: 配置键名
            default: 默认值

        Returns:
            配置值
        """
        if key not in self.attributes:
            self.attributes[key] = default
        return self.attributes[key]

    # 有意收窄为单个 dict 参数（走 _merge_config 合并语义），不支持 MutableMapping.update
    # 的 kwargs / 键值对可迭代对象重载
    def update(self, other: Dict[str, Any]) -> None:  # type: ignore[override]
        """
        批量更新配置

        Args:
            other: 配置字典
        """
        self._merge_config(other)

    def update_attributes(self, attributes: Optional[Dict[str, Any]]) -> None:
        """
        批量更新配置（兼容旧接口）

        Args:
            attributes: 配置字典
        """
        if attributes:
            self.update(attributes)

    # ==================== 实现 MutableMapping 接口 ====================

    def __getitem__(self, key: str) -> Any:
        return self.attributes[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.set(key, value)

    def __delitem__(self, key: str) -> None:
        del self.attributes[key]

    def __contains__(self, key: object) -> bool:
        return key in self.attributes

    def __iter__(self):
        return iter(self.attributes)

    def __len__(self) -> int:
        return len(self.attributes)

    def __str__(self) -> str:
        return f'<Settings: {len(self.attributes)} items>'

    __repr__ = __str__

    # ==================== 复制和序列化 ====================

    def copy(self) -> 'SettingManager':
        """创建配置的深拷贝"""
        return deepcopy(self)

    def __deepcopy__(self, memo: dict) -> 'SettingManager':
        """自定义深拷贝，跳过不可序列化的对象"""
        cls = self.__class__
        new_instance = cls.__new__(cls)

        new_attributes = {}
        for key, value in self.attributes.items():
            try:
                new_attributes[key] = deepcopy(value, memo)
            except Exception:
                new_attributes[key] = value

        new_instance.attributes = new_attributes
        return new_instance

    def to_dict(self) -> Dict[str, Any]:
        """
        转换为字典

        Returns:
            Dict[str, Any]: 配置字典的副本
        """
        return dict(self.attributes)

    # ==================== 工具方法 ====================

    def get_component_priority(self, component_key: str, component_path: str) -> int:
        """
        获取组件优先级

        Args:
            component_key: 组件配置键（MIDDLEWARES/PIPELINES/EXTENSIONS）
            component_path: 组件路径

        Returns:
            int: 优先级，不存在时返回 0
        """
        config = self.attributes.get(component_key, {})
        normalized = normalize_component_config(config)
        return normalized.get(component_path, 0)

    def set_component_priority(
        self, component_key: str, component_path: str, priority: int
    ) -> None:
        """
        设置组件优先级

        Args:
            component_key: 组件配置键
            component_path: 组件路径
            priority: 优先级
        """
        config = self.attributes.get(component_key, {})
        normalized = normalize_component_config(config)
        normalized[component_path] = priority
        self.attributes[component_key] = normalized
