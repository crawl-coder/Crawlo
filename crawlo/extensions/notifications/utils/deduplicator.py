# -*- coding: utf-8 -*-
"""
===================================
消息去重管理器
===================================

提供消息去重功能，防止重复发送相同内容的消息。
"""

import hashlib
import time
from collections import OrderedDict
from threading import Lock

from crawlo.logging import get_logger


class MessageDeduplicator:
    """
    消息去重管理器

    使用消息内容的哈希值来判断是否为重复消息，
    并提供时间窗口来控制重复消息的过滤。

    实现（EXT-10）：``_seen_messages`` 是按"最近记录时间"排序的 OrderedDict，
    最旧的记录总在头部。过期清理与容量淘汰都只从头部弹出，
    不再每次调用全表扫描，也不需要排序。
    """

    def __init__(
        self, time_window: int = 300, max_size: int = 10000
    ):  # 默认5分钟时间窗口，最大10000条记录
        """
        初始化去重管理器

        Args:
            time_window: 时间窗口（秒），在此时间内相同的
                        消息将被视为重复
            max_size: 最大记录数，防止内存无限增长
        """
        self.time_window = time_window
        self.max_size = max_size
        # 消息哈希 → 最近记录时间（time.monotonic）；插入顺序即时间顺序
        self._seen_messages: "OrderedDict[str, float]" = OrderedDict()
        # 使用 threading.Lock 而非 asyncio.Lock：通知栈（channel.send / notifier /
        # handler）为同步 API，异步路径通过 run_in_executor 调用；asyncio.Lock
        # 在同步上下文无法使用。
        self._lock = Lock()
        self.logger = get_logger(__name__)

    @staticmethod
    def _now() -> float:
        # 单调时钟：系统时间回拨不会让时间窗口失效或让记录"永不过期"
        return time.monotonic()

    def _generate_message_hash(self, title: str, content: str, channel: str) -> str:
        """
        生成消息的唯一哈希值

        Args:
            title: 消息标题
            content: 消息内容
            channel: 消息渠道

        Returns:
            消息哈希值
        """
        # 将标题、内容和渠道组合起来生成哈希
        message_str = f"{title}||{content}||{channel}"
        return hashlib.sha256(message_str.encode('utf-8')).hexdigest()

    def _record(self, message_hash: str, current_time: float) -> None:
        """记录（或刷新）一条消息并移到尾部；调用方必须已持锁。"""
        self._seen_messages[message_hash] = current_time
        self._seen_messages.move_to_end(message_hash)

    def is_duplicate(self, title: str, content: str, channel: str) -> bool:
        """
        检查消息是否为重复消息

        Args:
            title: 消息标题
            content: 消息内容
            channel: 消息渠道

        Returns:
            是否为重复消息
        """
        message_hash = self._generate_message_hash(title, content, channel)
        current_time = self._now()

        with self._lock:
            # 从头部清理过期的消息记录
            self._cleanup_expired_messages(current_time)

            # 清理后仍存在的记录必然在时间窗口内
            if message_hash in self._seen_messages:
                return True

            # 新消息，检查容量限制
            if len(self._seen_messages) >= self.max_size:
                # 达到容量限制，执行紧急清理（淘汰最旧的 20%）
                self._emergency_cleanup()

            self._record(message_hash, current_time)
            return False

    def _cleanup_expired_messages(self, current_time: float) -> None:
        """
        从头部清理过期的消息记录（遇到第一条未过期的即停止）

        Args:
            current_time: 当前时间戳
        """
        seen = self._seen_messages
        while seen:
            _, timestamp = next(iter(seen.items()))
            if current_time - timestamp <= self.time_window:
                break
            seen.popitem(last=False)

    def _emergency_cleanup(self) -> None:
        """
        紧急清理：当达到容量限制时，从头部淘汰最旧的 20%（至少 1 条）
        """
        if not self._seen_messages:
            return

        remove_count = max(1, int(len(self._seen_messages) * 0.2))
        for _ in range(remove_count):
            self._seen_messages.popitem(last=False)

        self.logger.debug(
            f"[Deduplicator] 紧急清理：删除 {remove_count} 条最旧记录，"
            f"剩余 {len(self._seen_messages)} 条"
        )

    def add_message(self, title: str, content: str, channel: str) -> None:
        """
        手动添加消息到去重记录中

        Args:
            title: 消息标题
            content: 消息内容
            channel: 消息渠道
        """
        message_hash = self._generate_message_hash(title, content, channel)
        current_time = self._now()

        with self._lock:
            if (
                message_hash not in self._seen_messages
                and len(self._seen_messages) >= self.max_size
            ):
                self._emergency_cleanup()
            self._record(message_hash, current_time)

    def clear_history(self) -> None:
        """清空所有历史记录"""
        with self._lock:
            self._seen_messages.clear()


def _resolve_notification_context():
    """优先从容器拿 NotificationContext，否则 fallback ctx.notifications。"""
    try:
        from crawlo.core.application import default_container
        from crawlo.core.application import NotificationContext

        if default_container.is_registered(NotificationContext):
            return default_container.resolve(NotificationContext)
    except Exception as e:
        get_logger(__name__).debug("Suppressed exception: %s", e)
    from crawlo.core.application import get_global_context

    return get_global_context().notifications


def get_deduplicator(time_window: int = 300) -> MessageDeduplicator:
    """
    获取全局去重器实例（DI 容器优先 + DCL NotificationContext fallback）。
    """
    try:
        from crawlo.core.application import default_container

        if default_container.is_registered(MessageDeduplicator):
            return default_container.resolve(MessageDeduplicator)
    except Exception as e:
        get_logger(__name__).debug("Suppressed exception: %s", e)
    nctx = _resolve_notification_context()

    if nctx.deduplicator is None:
        with nctx.deduplicator_lock:
            if nctx.deduplicator is None:
                inst = MessageDeduplicator(time_window)
                nctx.deduplicator = inst
                try:
                    from crawlo.core.application import default_container as _c

                    _c.register_instance(MessageDeduplicator, inst)
                except Exception as e:
                    get_logger(__name__).debug("Suppressed exception: %s", e)

    return nctx.deduplicator


def reset_deduplicator() -> None:
    """重置全局去重器（通过 NotificationContext 属性操作）。"""
    nctx = _resolve_notification_context()
    nctx.deduplicator = None
