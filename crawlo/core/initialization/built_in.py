#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
内置初始化器
============
5 个内置初始化器 + register_built_in_initializers:
- LoggingInitializer: 日志系统
- SettingsInitializer: 配置系统
- CoreComponentsInitializer: 核心组件
- ExtensionsInitializer: 扩展组件
- FrameworkStartupLogger: 框架启动日志
"""

import importlib as _importlib
import os as _os
import sys as _sys
import time as _time
from typing import Optional

from crawlo.core.initialization.context import InitializationContext
from crawlo.core.initialization.phases import InitializationPhase
from crawlo.core.initialization.registry import BaseInitializer, register_initializer
from crawlo.logging import configure_logging, get_logger, LogConfig, LoggerFactory
from crawlo.logging.manager import get_config as get_log_config
from crawlo.utils.misc import _ConfigUtils as ConfigUtils, load_object


class LoggingInitializer(BaseInitializer):
    """日志系统初始化器"""

    def __init__(self):
        super().__init__(InitializationPhase.LOGGING)

    def initialize(self, context: InitializationContext):
        start_time = _time.time()

        try:
            log_config = self._get_log_config(context)

            if log_config and log_config.file_path and log_config.file_enabled:
                log_dir = _os.path.dirname(log_config.file_path)
                if log_dir and not _os.path.exists(log_dir):
                    _os.makedirs(log_dir, exist_ok=True)

            configure_logging(log_config)

            context.add_shared_data('log_config', log_config)

            framework_logger = get_logger('crawlo.framework')
            context.add_shared_data('framework_logger', framework_logger)

            return self._create_result(
                success=True,
                duration=_time.time() - start_time,
                artifacts={'log_config': log_config},
            )

        except Exception as e:
            return self._create_result(
                success=False, duration=_time.time() - start_time, error=e
            )

    def _get_log_config(self, context: InitializationContext) -> 'LogConfig':
        config_sources = [
            context.custom_settings,
            context.settings,
            self._load_project_config(),
        ]

        for config_source in config_sources:
            if config_source and ConfigUtils.has_config_prefix(config_source, 'LOG_'):
                log_config = self._create_log_config_from_source(config_source)
                if log_config:
                    return log_config

        return LogConfig()

    def _create_log_config_from_source(self, config_source) -> Optional['LogConfig']:
        """以框架默认配置为底、叠加来源中的 LOG_* 键，再按 LogConfig.from_settings 推导。

        BOOT-02：与 FRAMEWORK_STARTUP_LOG 阶段用最终 settings 推导的结果一致，
        这样常见情况下日志只配置一次（不再先配一份缺默认值的、再整体重配）。
        """
        if not config_source:
            return None

        if not ConfigUtils.has_config_prefix(config_source, 'LOG_'):
            return None

        from crawlo.settings.setting_manager import SettingManager  # noqa: WPS433

        if isinstance(config_source, dict):
            items = config_source
        elif hasattr(config_source, 'attributes'):
            items = config_source.attributes
        else:
            items = {k: getattr(config_source, k) for k in dir(config_source)}
        merged = SettingManager()
        merged.update_attributes(
            {
                k: v
                for k, v in items.items()
                if isinstance(k, str) and k.startswith('LOG_')
            }
        )
        return LogConfig.from_settings(merged)

    def _load_project_config(self):
        try:
            from crawlo.settings import loader  # noqa: WPS433

            settings_module_path = loader.settings_module_from_env()
            path = _os.getcwd()
            if not settings_module_path:
                root = loader.search_upward(path)
                if root:
                    path = root
                    settings_module_path = loader.read_crawlo_cfg(
                        _os.path.join(root, loader.CFG_FILENAME)
                    )
            if settings_module_path:
                if path not in _sys.path:
                    _sys.path.insert(0, path)
                settings_module = _importlib.import_module(settings_module_path)
                return ConfigUtils.merge_config_sources([settings_module])

            return {}

        except Exception:
            return {}


class SettingsInitializer(BaseInitializer):
    """配置系统初始化器"""

    def __init__(self):
        super().__init__(InitializationPhase.SETTINGS)

    def initialize(self, context: InitializationContext):
        start_time = _time.time()

        try:
            from crawlo.project import _load_project_settings  # noqa: WPS433

            if context.settings:
                settings = context.settings
                project_settings = _load_project_settings(context.custom_settings)
                settings.update_attributes(project_settings.attributes)
            else:
                settings = _load_project_settings(context.custom_settings)

            context.settings = settings
            context.add_shared_data('settings', settings)

            return self._create_result(
                success=True,
                duration=_time.time() - start_time,
                artifacts={'settings': settings},
            )

        except Exception as e:
            return self._create_result(
                success=False, duration=_time.time() - start_time, error=e
            )


class CoreComponentsInitializer(BaseInitializer):
    """Core components initializer"""

    def __init__(self):
        super().__init__(InitializationPhase.CORE_COMPONENTS)

    def initialize(self, context: InitializationContext):
        start_time = _time.time()

        try:
            logger = context.get_shared_data('framework_logger')
            if logger:
                logger.debug(
                    "Core components initialization deferred to crawler creation"
                )

            return self._create_result(
                success=True,
                duration=_time.time() - start_time,
                artifacts={
                    'note': 'Core components initialized during crawler creation'
                },
            )

        except Exception as e:
            return self._create_result(
                success=False, duration=_time.time() - start_time, error=e
            )


class ExtensionsInitializer(BaseInitializer):
    """扩展组件初始化器"""

    def __init__(self):
        super().__init__(InitializationPhase.EXTENSIONS)

    def initialize(self, context: InitializationContext):
        start_time = _time.time()

        try:
            self._initialize_extensions(context)

            return self._create_result(
                success=True, duration=_time.time() - start_time, artifacts={}
            )

        except Exception as e:
            return self._create_result(
                success=False, duration=_time.time() - start_time, error=e
            )

    def _initialize_extensions(self, context: InitializationContext):
        try:
            extensions: list = []
            if context.settings:
                extensions = context.settings.get('EXTENSIONS') or []
            elif context.custom_settings:
                extensions = context.custom_settings.get('EXTENSIONS') or []

            # BOOT-02：只校验扩展路径可解析，不在这里实例化——
            # 扩展由 ExtensionManager 在创建 crawler 时按 create_instance(crawler) 构造；
            # 此前无参实例化会让需要 crawler 的扩展失败、或产生一份没人用的实例
            resolved_extensions = []
            for extension_path in extensions:
                try:
                    resolved_extensions.append(load_object(extension_path))
                except Exception as e:
                    if context.settings and context.settings.get(
                        'EXTENSIONS_STRICT', False
                    ):
                        raise
                    context.add_warning(
                        f"Failed to resolve extension {extension_path}: {e}"
                    )

            context.add_shared_data('extensions', resolved_extensions)
        except Exception as e:
            context.add_error(f"Failed to initialize extensions: {e}")
            raise


class FrameworkStartupLogger(BaseInitializer):
    """框架启动日志记录器"""

    def __init__(self):
        super().__init__(InitializationPhase.FRAMEWORK_STARTUP_LOG)

    def initialize(self, context: InitializationContext):
        start_time = _time.time()

        try:
            # BOOT-02：日志只配置一次——仅当最终 settings 推导出的日志配置与
            # LOGGING 阶段已生效的配置不同（例如 settings 里才出现 LOG_*）时才重新配置
            if context.settings:
                final_config = LogConfig.from_settings(context.settings)
                if final_config != get_log_config():
                    configure_logging(final_config)
                    LoggerFactory.clear_cache()

            logger = get_logger('crawlo.framework')
            version = self._get_framework_version()
            logger.info(f"Crawlo Framework Started {version}")

            run_mode = "unknown"
            queue_type = "unknown"
            if context.settings:
                run_mode = context.settings.get('RUN_MODE', 'standalone')
                queue_type = context.settings.get('QUEUE_TYPE', 'auto')
                if queue_type == 'auto':
                    queue_type = 'auto-detect'
            logger.info(f"Run mode: {run_mode}, Queue type: {queue_type}")

            return self._create_result(
                success=True, duration=_time.time() - start_time, artifacts={}
            )

        except Exception as e:
            return self._create_result(
                success=True, duration=_time.time() - start_time, error=e
            )

    def _get_framework_version(self):
        try:
            from crawlo import __version__  # noqa: WPS433

            return __version__
        except Exception:
            return "unknown"


def register_built_in_initializers():
    """注册所有内置初始化器"""
    register_initializer(LoggingInitializer())
    register_initializer(SettingsInitializer())
    register_initializer(CoreComponentsInitializer())
    register_initializer(ExtensionsInitializer())
    register_initializer(FrameworkStartupLogger())


__all__ = [
    "LoggingInitializer",
    "SettingsInitializer",
    "CoreComponentsInitializer",
    "ExtensionsInitializer",
    "FrameworkStartupLogger",
    "register_built_in_initializers",
]
