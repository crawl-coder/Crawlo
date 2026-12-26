#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
日志器工厂 - 创建和缓存Logger实例
"""

import logging
import os
import threading
from weakref import WeakValueDictionary

from .manager import get_config, is_configured, configure
from .config import LogConfig
from .rotation import SafeTimedRotatingFileHandler


class LoggerFactory:
    """
    Logger Factory - Create and cache Logger instances

    Features:
    1. WeakValueDictionary to prevent memory leaks
    2. Thread-safe logger creation
    3. Automatic configuration management
    4. Simple caching strategy
    """

    # Logger cache - weak references to prevent memory leaks
    _logger_cache: WeakValueDictionary = WeakValueDictionary()
    _cache_lock = threading.RLock()

    @classmethod
    def get_logger(cls, name: str = 'crawlo') -> logging.Logger:
        """
        获取Logger实例

        Args:
            name: Logger名称

        Returns:
            logging.Logger: 配置好的Logger实例
        """
        # 确保日志系统已配置
        if not is_configured():
            configure()  # 使用默认配置

        # 检查缓存
        with cls._cache_lock:
            if name in cls._logger_cache:
                return cls._logger_cache[name]

            # 创建新的Logger
            logger = cls._create_logger(name)
            cls._logger_cache[name] = logger
            return logger

    @classmethod
    def _create_logger(cls, name: str) -> logging.Logger:
        """Create a new Logger instance

        Args:
            name: Logger name

        Returns:
            logging.Logger: Configured logger instance
        """
        config = get_config()
        if not config:
            raise RuntimeError("日志系统未配置，请先调用 configure_logging() 进行配置")

        # 创建Logger
        logger = logging.getLogger(name)
        logger.setLevel(_resolve_logger_level(config, name))

        # Clear existing handlers (avoid duplicate addition)
        logger.handlers.clear()

        # Create formatter
        formatter = logging.Formatter(config.get_format())

        # Add console handler
        if config.console_enabled:
            console_handler = logging.StreamHandler()
            console_handler.setFormatter(formatter)
            # Use dedicated console level or module level
            console_level = config.get_console_level()
            level = getattr(logging, console_level.upper(), logging.INFO)
            console_handler.setLevel(level)
            logger.addHandler(console_handler)

        # Add file handler
        if config.file_enabled and config.file_path:
            try:
                # Ensure log directory exists
                log_dir = os.path.dirname(config.file_path)
                if log_dir and not os.path.exists(log_dir):
                    os.makedirs(log_dir, exist_ok=True)

                # 全部 logger 共用一个文件 handler（LOG-02，修 [06 B11]）
                logger.addHandler(shared_file_handler(config))
            except (OSError, PermissionError) as e:
                # When file handler creation fails, ensure console output at least
                console_handler = logging.StreamHandler()
                console_handler.setFormatter(formatter)
                console_handler.setLevel(logging.WARNING)
                logger.addHandler(console_handler)
                logger.warning(
                    f"Failed to create file log handler: {e}, using console output only."
                )

        # Prevent upward propagation (avoid duplicate output)
        logger.propagate = False

        return logger

    @classmethod
    def clear_cache(cls):
        """Clear logger cache"""
        with cls._cache_lock:
            cls._logger_cache.clear()

    @classmethod
    def refresh_loggers(cls, new_config: LogConfig):
        """Refresh all cached loggers (used when configuration updates)"""
        with cls._cache_lock:
            # 清空缓存，强制重新创建
            cls._logger_cache.clear()


# Convenience function
def get_logger(name: str = 'crawlo') -> logging.Logger:
    """Convenience function to get Logger instance"""
    return LoggerFactory.get_logger(name)


def _level_no(level_name, default: int = logging.INFO) -> int:
    return getattr(logging, str(level_name).upper(), default) if level_name else default


def _resolve_logger_level(config: 'LogConfig', name: str) -> int:
    """计算 logger 自身的级别。

    - LOG_LEVELS 中显式配置了该模块（或其父模块）时，以它为准；
    - 否则取 LOG_LEVEL 与各启用 handler 级别中的最低者：既不会过滤掉
      LOG_CONSOLE_LEVEL / LOG_FILE_LEVEL 单独放低的输出，又能让
      不需要的 DEBUG 调用在 logger 层直接短路。
    """
    module_levels = config.module_levels or {}
    parts = name.split('.')
    for i in range(len(parts), 0, -1):
        prefix = '.'.join(parts[:i])
        if prefix in module_levels:
            return _level_no(module_levels[prefix])

    levels = [_level_no(config.level)]
    if config.console_enabled:
        levels.append(_level_no(config.get_console_level()))
    if config.file_enabled and config.file_path:
        levels.append(_level_no(config.get_file_level()))
    return min(levels)


# ---- 共享文件 handler（LOG-02）----
# 此前每个 logger 各建一个 TimedRotatingFileHandler 指向同一文件：轮转时只有第一个
# handler 真正切换，其余继续写进已被重命名的备份、每次都误报"重命名失败"，
# 并可能删掉别的 handler 的备份（[06 B11]）。现在按配置缓存唯一一个 handler。
_shared_lock = threading.Lock()
_shared_file: dict = {'key': None, 'handler': None}


def _file_handler_key(config: 'LogConfig') -> tuple:
    return (
        os.path.abspath(config.file_path),
        config.file_when,
        config.file_backup_count,
        config.file_utf8_backup,
        config.encoding,
        config.get_file_level(),
        config.get_format(),
    )


def shared_file_handler(config: 'LogConfig') -> 'SafeTimedRotatingFileHandler':
    """返回与当前配置对应的共享文件 handler（配置变化时新建，旧的由调用方替换后关闭）"""
    key = _file_handler_key(config)
    with _shared_lock:
        if _shared_file['key'] != key or _shared_file['handler'] is None:
            handler = _create_file_handler(config)
            handler.setFormatter(logging.Formatter(config.get_format()))
            handler.setLevel(_level_no(config.get_file_level()))
            _shared_file['key'] = key
            _shared_file['handler'] = handler
        return _shared_file['handler']


def is_shared_file_handler(handler: logging.Handler) -> bool:
    return handler is not None and handler is _shared_file['handler']


def _create_file_handler(config: 'LogConfig') -> 'SafeTimedRotatingFileHandler':
    """创建（轮转安全的）文件日志 handler，供初次配置与动态换路径复用。

    - 按时间轮转（默认 midnight 每天一个文件，保留 file_backup_count 份）；
    - 使用 SafeTimedRotatingFileHandler：Windows 等平台轮转重命名失败时
      告警而非静默失效（见 crawlo/logging/rotation.py）。
    - 编码：轮转备份由重命名产生、编码与当前文件一致，因此
      file_utf8_backup=True（默认）时整个文件族强制 UTF-8，中文日志不乱码；
      显式设为 False 时才跟随 LOG_ENCODING。
    """
    log_dir = os.path.dirname(config.file_path)
    if log_dir and not os.path.exists(log_dir):
        os.makedirs(log_dir, exist_ok=True)

    encoding = 'utf-8' if config.file_utf8_backup else (config.encoding or 'utf-8')
    return SafeTimedRotatingFileHandler(
        filename=config.file_path,
        when=config.file_when,
        backupCount=config.file_backup_count,
        encoding=encoding,
        utc=False,
    )
