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
"""

import json
import time
from typing import Any, Dict, List, Optional, Set, TYPE_CHECKING

from crawlo.logging import get_logger
from crawlo.http.request import Request
from crawlo.utils.misc import safe_get_config
from crawlo.checkpoint.storage import BaseStorage, JsonStorage, SqliteStorage

if TYPE_CHECKING:
    from crawlo.stats import StatsCollector


# 注解用的类型别名：实际传入的是引擎的调度器（core.scheduling.Scheduler），
# 名称沿用旧注解以保持公开签名不变；不再从 commands 层导入（CLI-09）
SchedulerDaemon = Any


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

    @property
    def storage(self) -> Optional[BaseStorage]:
        """延迟获取存储后端（仅当检查点启用时才创建目录）"""
        if self._storage is None and self.enabled:
            storage_type = safe_get_config(
                self.settings, 'CHECKPOINT_STORAGE', 'json', str
            )
            checkpoint_dir = safe_get_config(self.settings, 'CHECKPOINT_DIR', None, str)
            project_name = safe_get_config(
                self.settings, 'PROJECT_NAME', 'default', str
            )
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
            project_name = safe_get_config(
                self.settings, 'PROJECT_NAME', 'default', str
            )

            # 5. 写入存储
            data = {
                'project_name': project_name,
                'spider_name': self.spider_name,
                'pending_count': len(requests_data),
                'requests': requests_data,
                'fingerprints': fingerprints,
                'stats': stats_data,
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
        """从调度器中提取所有待处理请求

        注意：此方法会临时从队列中取出请求，序列化后再放回。
        如果调度器同时也在消费队列，可能存在竞态条件。
        建议在保存检查点时暂停调度器。

        Args:
            scheduler: 调度器实例

        Returns:
            list: 序列化后的请求字典列表
        """
        if scheduler is None:
            return []

        requests_data = []

        try:
            queue_manager = getattr(scheduler, 'queue_manager', None)
            if queue_manager is None:
                return []

            # 获取队列大小
            queue_size = await queue_manager.size()
            if queue_size == 0:
                return []

            self.logger.debug(f"Extracting {queue_size} pending requests from queue")

            # 从队列中逐个取出请求并序列化
            extracted = []
            for _ in range(queue_size):
                try:
                    request = await queue_manager.get()
                    if request is None:
                        break
                    extracted.append(request)
                except Exception:
                    break

            # 记录实际取出的数量（可能少于 queue_size，如果有其他消费者）
            actual_count = len(extracted)
            if actual_count < queue_size:
                self.logger.warning(
                    f"Queue size changed during extraction: expected {queue_size}, "
                    f"got {actual_count}. Another consumer may be active."
                )

            # 序列化请求
            serializer = getattr(scheduler, 'request_serializer', None)
            for request in extracted:
                try:
                    # 使用 RequestSerializer 序列化
                    if serializer:
                        req_dict = serializer.prepare_for_serialization(request)
                    else:
                        # 回退到旧版方法
                        req_dict = self._serialize_request(request)

                    if req_dict:
                        requests_data.append(req_dict)
                except Exception as e:
                    self.logger.debug(
                        f"Failed to serialize request {getattr(request, 'url', '?')}: {e}"
                    )
                    # 尝试最简序列化
                    try:
                        requests_data.append({'url': str(getattr(request, 'url', ''))})
                    except Exception as e:
                        self.logger.debug("Suppressed exception: %s", e)

            # 将取出的请求放回队列
            returned_count = 0
            for request in extracted:
                try:
                    await queue_manager.put(
                        request, priority=getattr(request, 'priority', 0)
                    )
                    returned_count += 1
                except Exception as e:
                    self.logger.debug("Suppressed exception: %s", e)

            # 验证是否全部放回
            if returned_count < actual_count:
                self.logger.error(
                    f"Failed to return all requests to queue: {actual_count} extracted, "
                    f"{returned_count} returned. {actual_count - returned_count} requests may be lost!"
                )

        except Exception as e:
            self.logger.error(f"Failed to extract pending requests: {e}")

        return requests_data

    def _serialize_request(self, request: Any) -> Optional[Dict[str, Any]]:
        """将 Request 对象序列化为字典

        Args:
            request: Request 对象

        Returns:
            dict: 序列化后的字典
        """
        try:
            from crawlo.utils.request.request import request_to_dict

            return request_to_dict(request)
        except ImportError:
            pass

        # 手动序列化
        try:
            d = {
                'url': str(getattr(request, 'url', '')),
                'method': getattr(request, 'method', 'GET'),
                'headers': dict(getattr(request, 'headers', {})),
                'meta': dict(getattr(request, 'meta', {})),
                'priority': getattr(request, 'priority', 0),
                'dont_filter': getattr(request, 'dont_filter', False),
                'encoding': getattr(request, 'encoding', 'utf-8'),
            }

            # 可选字段
            for attr in ('body', 'cookies', 'timeout', 'proxy', 'callback', 'errback'):
                val = getattr(request, attr, None)
                if val is not None:
                    if callable(val):
                        # callback/err_back 只保存函数路径
                        if hasattr(val, '__self__') and hasattr(val, '__name__'):
                            d[attr] = (
                                f"{val.__self__.__class__.__name__}.{val.__name__}"
                            )
                        elif hasattr(val, '__name__'):
                            d[attr] = val.__name__
                    else:
                        try:
                            json.dumps(val)  # 测试是否可序列化
                            d[attr] = val
                        except (TypeError, ValueError):
                            d[attr] = str(val)

            return d

        except Exception as e:
            self.logger.debug(f"Manual serialization failed: {e}")
            return None

    def _extract_fingerprints(self, scheduler: Optional['SchedulerDaemon']) -> Set[str]:
        """从去重过滤器中提取指纹集合

        Args:
            scheduler: 调度器实例

        Returns:
            set: 指纹字符串集合
        """
        if scheduler is None:
            return set()

        try:
            dupe_filter = getattr(scheduler, 'dupe_filter', None)
            if dupe_filter is None:
                return set()

            # MemoryFilter：直接获取 fingerprints 属性
            if hasattr(dupe_filter, 'fingerprints'):
                fps = dupe_filter.fingerprints
                if isinstance(fps, set):
                    return fps.copy()

            # Redis 过滤器：无法直接提取（数据在 Redis 中）
            # 检查是否是 Redis 过滤器
            if (
                hasattr(dupe_filter, 'redis_client')
                or 'redis' in type(dupe_filter).__name__.lower()
            ):
                self.logger.warning(
                    "Redis dedup filter detected: fingerprints not saved in checkpoint. "
                    "Ensure Redis persistence is enabled (AOF/RDB) to prevent data loss."
                )

            return set()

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

        Args:
            request_data: 序列化的请求字典
            spider: 爬虫实例（用于恢复 callback）

        Returns:
            Request: 恢复后的请求对象
        """
        # 复制一份，避免下面的解析过程修改调用方传入的 dict
        request_data = dict(request_data)

        # 保存端（scheduler.request_serializer）写的是 Request.to_dict() 格式：
        # params 单独存放、priority 为用户值；回调名在 v2 的 callback / errback 字段
        # （v1 为 meta['_callback_info']）。
        # 必须用对称的 Request.from_dict + RequestSerializer 恢复，
        # 否则会丢 query 参数、callback 回落到 parse、优先级符号反转。
        if request_data.get('_v') or not any(
            k in request_data for k in ('_class', '_callback', 'callback')
        ):
            try:
                from crawlo.utils.request.request_serializer import RequestSerializer

                return RequestSerializer().restore_after_deserialization(
                    dict(request_data), spider
                )
            except Exception as e:
                self.logger.debug(f"Request.from_dict failed: {e}, falling back")

        try:
            # 优先使用框架的 request_from_dict
            from crawlo.utils.request.request import request_from_dict

            request = request_from_dict(dict(request_data), spider)

            # request_from_dict 不处理的部分，手动恢复
            for attr in ('dont_filter', 'timeout', 'proxy', 'priority'):
                if attr in request_data:
                    setattr(request, attr, request_data[attr])

            # 恢复 cookies（request_from_dict 不处理）
            if 'cookies' in request_data and request_data['cookies']:
                request.cookies = request_data['cookies']

            return request
        except ImportError:
            pass
        except Exception as e:
            self.logger.debug(
                f"request_from_dict failed: {e}, falling back to manual restore"
            )

        # 手动恢复
        url = request_data.get('url', '')
        if not url:
            raise ValueError("No URL in request data")

        # 构建参数，过滤掉非 Request 构造参数
        request_kwargs = {
            'url': url,
            'method': request_data.get('method', 'GET'),
            'headers': request_data.get('headers'),
            'meta': request_data.get('meta'),
            'priority': request_data.get('priority', 0),
            'dont_filter': request_data.get('dont_filter', False),
            'encoding': request_data.get('encoding', 'utf-8'),
        }

        # 可选字段
        if 'body' in request_data:
            request_kwargs['body'] = request_data['body']
        if 'cookies' in request_data:
            request_kwargs['cookies'] = request_data['cookies']
        if 'timeout' in request_data:
            request_kwargs['timeout'] = request_data['timeout']
        if 'proxy' in request_data:
            request_kwargs['proxy'] = request_data['proxy']

        # 移除 None 值
        request_kwargs = {k: v for k, v in request_kwargs.items() if v is not None}

        request = Request(**request_kwargs)

        # 恢复 callback 和 errback（回退路径）
        for attr_name in ('callback', 'errback'):
            func_path = request_data.get(attr_name)
            if func_path and isinstance(func_path, str) and spider:
                try:
                    restored_func = self._resolve_function(func_path, spider)
                    if restored_func:
                        setattr(request, attr_name, restored_func)
                        self.logger.debug(
                            f"Restored {attr_name} '{func_path}' for {url}"
                        )
                except Exception as e:
                    self.logger.debug(
                        f"Failed to restore {attr_name} '{func_path}' for {url}: {e}"
                    )

        return request

    @staticmethod
    def _resolve_function(func_path: str, spider: Any):
        """解析函数路径字符串为实际可调用对象

        支持格式：
        - "ClassName.method_name" → spider.method_name 或 SpiderClass.method_name
        - "function_name" → 尝试作为 spider 的方法
        - "package.module.function" → 尝试导入

        Args:
            func_path: 函数路径字符串
            spider: 爬虫实例

        Returns:
            可调用对象或 None
        """
        if not func_path:
            return None

        # 格式 1: "ClassName.method_name"
        if '.' in func_path:
            parts = func_path.rsplit('.', 1)
            if len(parts) == 2:
                prefix, method_name = parts
                # 尝试从 spider 实例获取
                if hasattr(spider, method_name):
                    return getattr(spider, method_name)
                # 尝试从 spider 类获取
                spider_cls = type(spider)
                if hasattr(spider_cls, method_name):
                    return getattr(spider_cls, method_name)
                # 尝试通过模块导入
                try:
                    import importlib

                    module = importlib.import_module(prefix)
                    return getattr(module, method_name, None)
                except (ImportError, AttributeError):
                    pass

        # 格式 2: 简单函数名，尝试 spider 方法
        if hasattr(spider, func_path):
            return getattr(spider, func_path)
        spider_cls = type(spider)
        if hasattr(spider_cls, func_path):
            return getattr(spider_cls, func_path)

        return None

    def restore_fingerprints(
        self, fingerprints: Set[str], scheduler: Optional['SchedulerDaemon']
    ) -> bool:
        """恢复去重指纹到过滤器

        Args:
            fingerprints: 指纹集合
            scheduler: 调度器实例

        Returns:
            bool: 是否恢复成功
        """
        if not fingerprints or scheduler is None:
            return False

        try:
            dupe_filter = getattr(scheduler, 'dupe_filter', None)
            if dupe_filter is None:
                return False

            # MemoryFilter：直接添加指纹
            if hasattr(dupe_filter, 'fingerprints'):
                dupe_filter.fingerprints.update(fingerprints)
                self.logger.debug(f"Restored {len(fingerprints)} fingerprints")
                return True

            # Redis 过滤器不需要恢复（数据在 Redis 中）
            return False

        except Exception as e:
            self.logger.debug(f"Failed to restore fingerprints: {e}")
            return False
