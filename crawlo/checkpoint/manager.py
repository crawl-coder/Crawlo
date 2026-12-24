#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
检查点管理器
负责爬取状态的保存与恢复，支持 Ctrl+C 优雅关闭后从断点续爬。

核心流程：
1. Ctrl+C 时：保存内存队列中的待处理请求 + 去重指纹 + 统计信息
2. 重启时：检测检查点文件，加载恢复队列和指纹，跳过已完成的请求

注意：Redis 队列模式下请求天然持久化（已在 Redis 中），
检查点主要解决单机模式（Memory 队列）的持久化问题。

CKPT-02：
- 请求只以 ``Request.to_dict()`` 格式保存（HTTP-04 的唯一格式），恢复用对称的
  ``RequestSerializer.restore_after_deserialization``；仍可读取旧格式的检查点文件；
- 队列 / 去重过滤器通过 ``snapshot()`` / ``restore()`` 能力导出与恢复，不再从队列逐个取出
  再放回（放回失败即丢请求，且会与正在消费的派发循环竞争）；
- ``CHECKPOINT_RESTORE_STATS=True`` 时恢复保存时的计数类统计。
"""

import inspect
import time
from typing import Any, Dict, List, Optional, Protocol, Set, TYPE_CHECKING

from crawlo.logging import get_logger
from crawlo.utils.misc import safe_get_config
from crawlo.checkpoint.storage import BaseStorage, JsonStorage, SqliteStorage

if TYPE_CHECKING:
    from crawlo.stats import StatsCollector


class SchedulerLike(Protocol):
    """检查点使用的调度器能力：队列管理器与去重过滤器（实际传入 core.scheduling.Scheduler）"""

    queue_manager: Any
    dupe_filter: Any


# 旧注解名（公开签名中以字符串出现，保持不变）；此前错误地指向 commands 层的 SchedulerDaemon
SchedulerDaemon = SchedulerLike


class CheckpointManager:
    """检查点管理器 - 负责爬取状态的保存与恢复"""

    def __init__(self, spider_name: str, settings: Any = None):
        """
        初始化检查点管理器

        Args:
            spider_name: 爬虫名称
            settings: 配置对象
        """
        self.spider_name = spider_name
        self.settings = settings
        self.logger = get_logger('CheckpointManager')
        self._storage: Optional[BaseStorage] = (
            None  # 延迟初始化，避免未启用时创建 .checkpoints 目录
        )
        # 由 CheckpointCoordinator 写入的附加字段（SCN-B-06：``seeds_pending``），随检查点一并保存
        self._extra_data: Dict[str, Any] = {}

    @property
    def storage(self) -> Optional[BaseStorage]:
        """延迟获取存储后端（仅当检查点启用时才创建目录）"""
        if self._storage is None and self.enabled:
            storage_type = safe_get_config(
                self.settings, 'CHECKPOINT_STORAGE', 'json', str
            )
            checkpoint_dir = safe_get_config(self.settings, 'CHECKPOINT_DIR', None, str)
            project_name = safe_get_config(self.settings, 'PROJECT_NAME', 'crawlo', str)
            self._storage = self._create_storage(
                storage_type=storage_type,
                spider_name=self.spider_name,
                project_name=project_name,
                checkpoint_dir=checkpoint_dir,
            )
        return self._storage

    @staticmethod
    def _create_storage(
        storage_type: str,
        spider_name: str,
        project_name: str,
        checkpoint_dir: Optional[str],
    ) -> BaseStorage:
        """根据配置创建存储后端"""
        if storage_type == 'sqlite':
            return SqliteStorage(
                spider_name=spider_name,
                project_name=project_name,
                checkpoint_dir=checkpoint_dir,
            )
        else:
            return JsonStorage(
                spider_name=spider_name,
                project_name=project_name,
                checkpoint_dir=checkpoint_dir,
            )

    @property
    def enabled(self) -> bool:
        """检查点是否启用"""
        return safe_get_config(self.settings, 'CHECKPOINT_ENABLED', False, bool)

    async def save(
        self,
        scheduler: Optional['SchedulerDaemon'] = None,
        stats: Optional['StatsCollector'] = None,
    ) -> bool:
        """保存检查点：队列请求 + 去重指纹 + 统计信息

        Args:
            scheduler: 调度器实例
            stats: 统计收集器实例

        Returns:
            bool: 是否保存成功
        """
        if self.storage is None:
            return False
        try:
            # 1. 提取去重指纹（必须在提取请求之前，防止
            #    提取间隙产生的新请求被遗漏）
            fingerprints = self._extract_fingerprints(scheduler)

            # 2. 提取待处理请求
            requests_data = await self._extract_pending_requests(scheduler)

            # 3. 收集统计信息
            stats_data = self._extract_stats(stats)

            # 4. 获取项目名称
            project_name = safe_get_config(self.settings, 'PROJECT_NAME', 'crawlo', str)

            # 5. 写入存储
            data = {
                'project_name': project_name,
                'spider_name': self.spider_name,
                'pending_count': len(requests_data),
                'requests': requests_data,
                'fingerprints': fingerprints,
                'stats': stats_data,
                **self._extra_data,
            }

            success = self.storage.save(data)

            if success:
                self.logger.info(
                    f"Checkpoint saved: {len(requests_data)} pending requests, "
                    f"{len(fingerprints)} fingerprints -> {self.storage.filepath}"
                )
            return success

        except Exception as e:
            self.logger.error(f"Failed to save checkpoint: {e}")
            return False

    async def load(self) -> Optional[Dict[str, Any]]:
        """加载检查点

        Returns:
            dict: 包含 requests, fingerprints, stats 的字典，无检查点时返回 None
        """
        if self.storage is None:
            return None
        try:
            data = self.storage.load()
            if data:
                self.logger.info(
                    f"Checkpoint loaded: {len(data.get('requests', []))} pending requests, "
                    f"{len(data.get('fingerprints', set()))} fingerprints, "
                    f"saved at {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(data.get('saved_at', 0)))}"
                )
            else:
                self.logger.debug("No checkpoint found")
            return data
        except Exception as e:
            self.logger.error(f"Failed to load checkpoint: {e}")
            return None

    async def has_checkpoint(self) -> bool:
        """是否存在有效检查点"""
        return bool(self.storage and self.storage.exists())

    async def clear(self) -> bool:
        """清除检查点（爬取正常完成后调用）

        Returns:
            bool: 是否清除成功
        """
        if self.storage is None:
            return False
        try:
            success = self.storage.clear()
            if success:
                self.logger.info(
                    f"Checkpoint cleared -> {self.storage.filepath} (normal finish)"
                )
            return success
        except Exception as e:
            self.logger.error(f"Failed to clear checkpoint: {e}")
            return False

    # ==================== 内部方法 ====================

    async def _extract_pending_requests(
        self, scheduler: Optional['SchedulerDaemon']
    ) -> List[Dict[str, Any]]:
        """导出调度器队列中的全部待处理请求（``Request.to_dict()`` 格式）

        队列支持 ``snapshot()``（内存队列）时不出队地读取；不支持时退回旧的"逐个取出、
        序列化、放回"方式（第三方后端）。
        """
        if scheduler is None:
            return []
        queue_manager = getattr(scheduler, 'queue_manager', None)
        if queue_manager is None:
            return []
        try:
            pending = None
            exporter = getattr(queue_manager, 'pending_requests', None)
            if inspect.ismethod(exporter):
                pending = exporter()
            if pending is None:
                pending = await self._drain_and_return(queue_manager)
        except Exception as e:
            self.logger.error(f"Failed to extract pending requests: {e}")
            return []

        requests_data = []
        for request in pending:
            try:
                if isinstance(request, dict):  # 已是序列化形式（第三方队列）
                    requests_data.append(dict(request))
                    continue
                requests_data.append(request.to_dict())
            except Exception as e:
                self.logger.warning(
                    f"Failed to serialize request {getattr(request, 'url', '?')}: {e}"
                )
        return requests_data

    async def _drain_and_return(self, queue_manager) -> List[Any]:
        """旧方式：逐个取出再放回（仅用于不支持 snapshot 的队列后端）"""
        queue_size = await queue_manager.size()
        extracted: List[Any] = []
        for _ in range(queue_size):
            request = await queue_manager.get()
            if request is None:
                break
            extracted.append(request)
        if len(extracted) < queue_size:
            self.logger.warning(
                f"Queue size changed during extraction: expected {queue_size}, "
                f"got {len(extracted)}. Another consumer may be active."
            )
        returned = 0
        for request in extracted:
            try:
                await queue_manager.put(
                    request, priority=getattr(request, 'priority', 0)
                )
                returned += 1
            except Exception as e:
                self.logger.debug("Suppressed exception: %s", e)
        if returned < len(extracted):
            self.logger.error(
                f"Failed to return all requests to queue: {len(extracted)} extracted, "
                f"{returned} returned. {len(extracted) - returned} requests may be lost!"
            )
        return extracted

    def _extract_fingerprints(self, scheduler: Optional['SchedulerDaemon']) -> Set[str]:
        """经去重过滤器的 ``snapshot()`` 导出指纹集合"""
        dupe_filter = getattr(scheduler, 'dupe_filter', None) if scheduler else None
        if dupe_filter is None:
            return set()
        try:
            snapshot = getattr(dupe_filter, 'snapshot', None)
            fingerprints = snapshot() if inspect.ismethod(snapshot) else None
            if fingerprints is None:
                fps = getattr(
                    dupe_filter, 'fingerprints', None
                )  # 未继承 BaseFilter 的过滤器
                fingerprints = set(fps) if isinstance(fps, set) else None
            if fingerprints is None:
                if 'redis' in type(dupe_filter).__name__.lower():
                    self.logger.warning(
                        "Redis dedup filter detected: fingerprints not saved in checkpoint. "
                        "Ensure Redis persistence is enabled (AOF/RDB) to prevent data loss."
                    )
                return set()
            return set(fingerprints)
        except Exception as e:
            self.logger.debug(f"Failed to extract fingerprints: {e}")
            return set()

    def _extract_stats(self, stats: Optional['StatsCollector']) -> Dict[str, Any]:
        """提取统计信息

        Args:
            stats: 统计收集器实例

        Returns:
            dict: 统计信息字典
        """
        if stats is None:
            return {}

        try:
            if hasattr(stats, 'get_stats'):
                return stats.get_stats()
            elif hasattr(stats, '_stats'):
                return dict(stats._stats)
            else:
                return {}
        except Exception as e:
            self.logger.debug(f"Failed to extract stats: {e}")
            return {}

    def restore_request(self, request_data: Dict[str, Any], spider: Any = None) -> Any:
        """从序列化数据恢复 Request 对象

        当前格式为 ``Request.to_dict()``（HTTP-04），用对称的 ``RequestSerializer`` 恢复
        （params、用户优先级、callback / errback 方法名）。仍可读取旧版检查点：带 ``_class`` /
        ``_callback`` 的旧字典格式经 ``request_from_dict`` 恢复。

        Args:
            request_data: 序列化的请求字典
            spider: 爬虫实例（用于恢复 callback）

        Returns:
            Request: 恢复后的请求对象
        """
        # 复制一份，避免解析过程修改调用方传入的 dict
        request_data = dict(request_data)
        if not request_data.get('url'):
            raise ValueError("No URL in request data")

        if request_data.get('_v') or not any(
            k in request_data for k in ('_class', '_callback')
        ):
            from crawlo.utils.request.request_serializer import RequestSerializer

            return RequestSerializer().restore_after_deserialization(
                dict(request_data), spider
            )

        # 旧格式（request_to_dict 写出的 _class / _callback 字典）
        from crawlo.utils.request.request import request_from_dict

        request = request_from_dict(dict(request_data), spider)
        for attr in ('dont_filter', 'timeout', 'proxy', 'priority'):
            if attr in request_data:
                setattr(request, attr, request_data[attr])
        if request_data.get('cookies'):
            request.cookies = request_data['cookies']
        return request

    def restore_fingerprints(
        self, fingerprints: Set[str], scheduler: Optional['SchedulerDaemon']
    ) -> bool:
        """经去重过滤器的 ``restore()`` 恢复指纹；过滤器不支持（如 Redis 过滤器）时返回 False"""
        if not fingerprints or scheduler is None:
            return False
        dupe_filter = getattr(scheduler, 'dupe_filter', None)
        if dupe_filter is None:
            return False
        try:
            restore = getattr(dupe_filter, 'restore', None)
            if inspect.ismethod(restore):
                restored = bool(restore(fingerprints))
            else:
                target = getattr(dupe_filter, 'fingerprints', None)
                restored = isinstance(target, set)
                if isinstance(target, set):
                    target.update(fingerprints)
            if restored:
                self.logger.debug(f"Restored {len(fingerprints)} fingerprints")
            return restored
        except Exception as e:
            self.logger.debug(f"Failed to restore fingerprints: {e}")
            return False

    def restore_stats(self, saved: Dict[str, Any], stats: Any) -> int:
        """把保存时的计数类统计累加回当前统计（``CHECKPOINT_RESTORE_STATS=True`` 时调用）。

        只恢复数值（不含布尔值）且非时间类的键（``*time*`` / ``*_at`` / ``elapsed*``），返回恢复的键数。
        """
        if not saved or stats is None or not hasattr(stats, 'inc_value'):
            return 0
        count = 0
        for key, value in saved.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            lowered = str(key).lower()
            if 'time' in lowered or lowered.endswith('_at') or 'elapsed' in lowered:
                continue
            try:
                stats.inc_value(key, value)
                count += 1
            except Exception as e:
                self.logger.debug("Failed to restore stat %s: %s", key, e)
        return count
