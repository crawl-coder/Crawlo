#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
AdaptiveSelectorService — 每个 crawler 一份的自适应选择器服务（HTTP-06）
========================================================================

此前自适应选择器的存储、匹配器与配置都是 ``ResponseAdaptiveMixin`` 的类属性（进程级全局），
同一进程运行两个 crawler 时后启动的覆盖先启动的（存储路径、阈值互相串）；每次命中都在事件循环里
同步查询并写入 SQLite；默认数据库写在当前工作目录。

现在：

- Crawler 启动时创建本服务，并通过 ContextVar 绑定到该 crawler 的任务树（该 crawler 派生的
  所有任务都看到自己的服务，并发运行的两个 crawler 互不影响）；关闭时释放；
- 命中时的指纹保存放到单线程执行器中，事件循环不再等待 SQLite / Redis 写入；同一
  (url 路径, identifier) 在本次运行中只保存一次，不再每次命中都先查询；
- 未命中需要重定位时的读取仍是同步的（发生很少），并经同一执行器排队，读到之前提交的写入；
- ``ADAPTIVE_SQLITE_PATH`` 未设置时默认 ``~/.crawlo/adaptive/<PROJECT_NAME>.db``（此前为当前
  工作目录下的 ``adaptive_fingerprints.db``；当前目录已有该旧文件时继续使用，保留已学到的指纹）。

没有绑定服务时（在 crawler 之外直接构造 Response，或用 ``configure_adaptive()`` 手动配置），
``ResponseAdaptiveMixin`` 沿用类级配置，行为不变。
"""

from __future__ import annotations

import os
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Optional

from crawlo.logging import get_logger

LEGACY_SQLITE_FILE = 'adaptive_fingerprints.db'

#: 当前 crawler 的自适应选择器服务（Crawler 启动时绑定）
current_adaptive_service: ContextVar[Optional['AdaptiveSelectorService']] = ContextVar(
    'crawlo_adaptive_service', default=None
)


def _get(settings, key: str, default: Any) -> Any:
    if settings is None:
        return default
    try:
        value = settings.get(key, default)
    except Exception:
        return default
    return default if value is None else value


def _redis_url(settings) -> str:
    """REDIS_URL 优先、未设置时由分项拼出（与队列 / 去重同一来源，SET-09）"""
    if settings is None:
        return ''
    try:
        from crawlo.utils.redis.config import redis_url_from_settings

        return redis_url_from_settings(settings)
    except Exception:
        return ''


def resolve_sqlite_path(settings) -> str:
    """``ADAPTIVE_SQLITE_PATH``；未设置时为 ``~/.crawlo/adaptive/<PROJECT_NAME>.db``。

    当前工作目录下已有 1.8 之前默认写入的 ``adaptive_fingerprints.db`` 时继续使用它。
    """
    path = _get(settings, 'ADAPTIVE_SQLITE_PATH', '') or ''
    if path:
        return str(path)
    if os.path.exists(LEGACY_SQLITE_FILE):
        return LEGACY_SQLITE_FILE
    project = str(_get(settings, 'PROJECT_NAME', 'crawlo') or 'crawlo')
    safe = ''.join(ch if ch.isalnum() or ch in '-_.' else '_' for ch in project)
    directory = Path.home() / '.crawlo' / 'adaptive'
    directory.mkdir(parents=True, exist_ok=True)
    return str(directory / f'{safe or "crawlo"}.db')


class AdaptiveSelectorService:
    """一个 crawler 的自适应选择器：存储 + 匹配器 + 后台写入"""

    #: 本次运行已保存过的 (domain, 完整标识符) 记录上限
    SAVED_KEYS_LIMIT = 20000

    def __init__(self, settings):
        self._settings = settings
        self.max_elements = int(_get(settings, 'ADAPTIVE_MAX_FINGERPRINT_ELEMENTS', 10))
        self.threshold = float(_get(settings, 'ADAPTIVE_SIMILARITY_THRESHOLD', 30.0))
        self.storage: Any = None
        self.matcher: Any = None
        self._state: Optional[bool] = None  # None = 未初始化；False = 初始化失败
        self._init_lock = threading.Lock()
        self._executor: Optional[ThreadPoolExecutor] = None
        self._saved: 'OrderedDict[tuple, None]' = OrderedDict()
        self._closed = False
        self._logger = get_logger('AdaptiveSelectorService')

    # ---- 初始化 ----

    @property
    def enabled(self) -> bool:
        """存储可用时为 True（首次访问时初始化；失败只告警一次）"""
        if self._state is None:
            with self._init_lock:
                if self._state is None:
                    self._state = self._initialize()
        return bool(self._state) and not self._closed

    def _initialize(self) -> bool:
        from crawlo.utils.adaptive_selector import FingerprintStorage, SimilarityMatcher

        backend = _get(self._settings, 'ADAPTIVE_STORAGE_BACKEND', 'sqlite')
        try:
            self.storage = FingerprintStorage(
                backend=backend,
                storage_file=resolve_sqlite_path(self._settings)
                if backend == 'sqlite'
                else LEGACY_SQLITE_FILE,
                redis_url=_redis_url(self._settings),
                redis_host=_get(self._settings, 'REDIS_HOST', '127.0.0.1'),
                redis_port=int(_get(self._settings, 'REDIS_PORT', 6379)),
                redis_password=_get(self._settings, 'REDIS_PASSWORD', ''),
                redis_db=int(_get(self._settings, 'REDIS_DB', 0)),
            )
            self.matcher = SimilarityMatcher(threshold=self.threshold)
            self._executor = ThreadPoolExecutor(
                max_workers=1, thread_name_prefix='crawlo-adaptive'
            )
            return True
        except Exception as e:
            self._logger.warning(
                f"Adaptive selector storage init failed (backend={backend}): {e}"
            )
            return False

    # ---- 读写 ----

    def _key(self, url: str, identifier: str) -> tuple:
        from crawlo.utils.adaptive_selector.element_fingerprint import (
            extract_domain_from_url,
        )
        from crawlo.utils.adaptive_selector.storage import FingerprintStorage

        return (
            extract_domain_from_url(url),
            FingerprintStorage._make_identifier(url, identifier),
        )

    def save_fingerprint(self, url: str, identifier: str, element) -> None:
        """在后台保存元素指纹（只保留首次的指纹；本次运行中同一键只提交一次）"""
        if not self.enabled or self._executor is None:
            return
        key = self._key(url, identifier)
        if key in self._saved:
            self._saved.move_to_end(key)
            return
        self._saved[key] = None
        if len(self._saved) > self.SAVED_KEYS_LIMIT:
            self._saved.popitem(last=False)

        from crawlo.utils.adaptive_selector import ElementFingerprint

        fingerprint = ElementFingerprint.from_element(element)
        try:
            self._executor.submit(self._save_if_absent, url, identifier, fingerprint)
        except RuntimeError:  # 执行器已关闭
            pass

    def _save_if_absent(self, url: str, identifier: str, fingerprint) -> None:
        try:
            if self.storage.retrieve(url, identifier) is None:
                self.storage.save(url, identifier, fingerprint)
        except Exception as e:
            self._logger.debug(f"Failed to save fingerprint: {e}")

    def retrieve(self, url: str, identifier: str):
        """读取指纹（经执行器排队，能读到之前提交的写入）"""
        if not self.enabled:
            return None
        try:
            if self._executor is not None:
                return self._executor.submit(
                    self.storage.retrieve, url, identifier
                ).result(timeout=30)
            return self.storage.retrieve(url, identifier)
        except Exception:
            return None

    # ---- 关闭 ----

    def close(self) -> None:
        """等待已提交的写入完成并关闭存储（幂等）"""
        if self._closed:
            return
        self._closed = True
        executor, self._executor = self._executor, None
        if executor is not None:
            executor.shutdown(wait=True)
        storage, self.storage = self.storage, None
        if storage is not None and hasattr(storage, 'close'):
            try:
                storage.close()
            except Exception as e:
                self._logger.debug(f"Failed to close adaptive storage: {e}")


__all__ = [
    'AdaptiveSelectorService',
    'current_adaptive_service',
    'resolve_sqlite_path',
]
