# -*- coding: UTF-8 -*-
"""
环境变量配置管理器

独立成无内部依赖的模块：``default_settings`` 在导入时就要读取 CRAWLO_* 环境变量，
若从 ``setting_manager`` 导入（后者顶层又导入 ``default_settings``），会形成循环导入，
导致所有真实入口下 CRAWLO_* 环境变量被静默忽略。
``crawlo.settings.setting_manager.EnvConfigManager`` 仍可照常导入（同一个类）。
"""

import os
from typing import Any, Optional


class EnvConfigManager:
    """环境变量配置管理器"""

    # 版本号缓存
    _version_cache: Optional[str] = None

    @staticmethod
    def get_env_var(var_name: str, default: Any = None, var_type: type = str) -> Any:
        """
        获取环境变量值

        Args:
            var_name: 环境变量名称
            default: 默认值
            var_type: 变量类型 (str, int, float, bool)

        Returns:
            环境变量值或默认值
        """
        value = os.getenv(var_name)
        if value is None:
            return default

        try:
            if var_type is bool:
                from crawlo.settings.coerce import parse_bool

                return parse_bool(value) is True
            elif var_type is int:
                return int(value)
            elif var_type is float:
                return float(value)
            else:
                return value
        except (ValueError, TypeError):
            return default

    @staticmethod
    def get_redis_config() -> dict:
        """
        获取 Redis 配置

        Returns:
            Redis 配置字典
        """
        return {
            'REDIS_HOST': EnvConfigManager.get_env_var(
                'CRAWLO_REDIS_HOST', '127.0.0.1', str
            ),
            'REDIS_PORT': EnvConfigManager.get_env_var('CRAWLO_REDIS_PORT', 6379, int),
            'REDIS_PASSWORD': EnvConfigManager.get_env_var(
                'CRAWLO_REDIS_PASSWORD', '', str
            ),
            'REDIS_DB': EnvConfigManager.get_env_var('CRAWLO_REDIS_DB', 0, int),
        }

    @staticmethod
    def get_runtime_config() -> dict:
        """
        获取运行时配置

        Returns:
            运行时配置字典
        """
        return {
            'CRAWLO_MODE': EnvConfigManager.get_env_var(
                'CRAWLO_MODE', 'standalone', str
            ),
            'PROJECT_NAME': EnvConfigManager.get_env_var(
                'CRAWLO_PROJECT_NAME', 'crawlo', str
            ),
            'CONCURRENCY': EnvConfigManager.get_env_var('CRAWLO_CONCURRENCY', 8, int),
        }

    @staticmethod
    def get_version() -> str:
        """
        获取框架版本号

        直接从 crawlo.__version__ 模块导入，避免重复读取文件。

        Returns:
            框架版本号字符串
        """
        # 返回缓存的版本号
        if EnvConfigManager._version_cache is not None:
            return EnvConfigManager._version_cache

        try:
            from crawlo.__version__ import __version__

            EnvConfigManager._version_cache = __version__
            return __version__
        except ImportError:
            # 开发模式下可能未安装，回退到元数据或默认值
            try:
                from importlib.metadata import version

                EnvConfigManager._version_cache = version("crawlo")
                return EnvConfigManager._version_cache
            except Exception:
                EnvConfigManager._version_cache = '1.0.0'
                return EnvConfigManager._version_cache
