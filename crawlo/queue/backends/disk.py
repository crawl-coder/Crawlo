#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
磁盘持久化队列实现

基于 SQLite 的磁盘持久化队列，
支持大规模数据存储、断电恢复和批量操作。

QUE-11（1.8）加固：

- 默认序列化改为 msgpack（Request 以 ``Request.to_dict()`` 存储，出队时还原）；
  ``serialization='pickle'`` 仍可显式使用，但会发出 UserWarning：反序列化
  pickle 等同执行数据里的代码，队列文件被他人改写即可导致任意代码执行；
- 默认目录由共享的 ``/tmp/crawlo_disk_queue`` 改为 ``~/.crawlo/disk_queue``，
  目录权限 0700；
- 出队即删除行（此前仅标记 ``processed=1``，``ttl=0`` 时永不清理）；
- 单个长连接 + ``asyncio.to_thread``：SQLite 调用不再阻塞事件循环；
- ``get(timeout=None)`` 无限等待（与 IQueue 约定一致），``timeout=0`` 立即返回。

旧库兼容：表结构不变。打开时删除旧版本遗留的已处理行（``processed=1``）；
非 pickle 模式读到旧版 pickle 行时不反序列化，而是隔离（``processed=2``）并告警，
需要时在可信环境以 ``serialization='pickle'`` 打开同一队列即可恢复并读出这些行。
"""

import asyncio
import json
import logging
import os
import pickle  # nosec B403
import sqlite3
import threading
import time
import warnings
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple, TypeVar

import msgpack

from crawlo.queue.interfaces import _BackpressureableQueueMixin, _IQueue
from crawlo.queue.legacy_pickle import is_legacy_pickle
from crawlo.queue.queue_types import QueueType

logger = logging.getLogger(__name__)

_T = TypeVar('_T')

# 支持的序列化格式
_SERIALIZATIONS = ('msgpack', 'json', 'pickle')

# processed 列取值：0=待处理；1=旧版本已处理行（1.8 起出队即删除，打开时清理）；
# 2=旧版 pickle 数据（非 pickle 模式下隔离）；3=无法解码的数据（隔离）
_ROW_PENDING = 0
_ROW_LEGACY_DONE = 1
_ROW_LEGACY_PICKLE = 2
_ROW_UNDECODABLE = 3

# msgpack 扩展类型：Request 对象
_EXT_REQUEST = 1

# 空队列轮询间隔（秒）
_POLL_INTERVAL = 0.1


def _default_disk_queue_dir() -> str:
    """默认队列目录：``~/.crawlo/disk_queue``（目录权限 0700）"""
    return os.path.join(os.path.expanduser('~'), '.crawlo', 'disk_queue')


def _ensure_private_dir(path: str) -> None:
    """创建目录并把权限收紧到 0700（仅处理当前用户拥有的目录）。"""
    os.makedirs(path, mode=0o700, exist_ok=True)
    getuid = getattr(os, 'getuid', None)
    try:
        st = os.stat(path)
        if getuid is not None and st.st_uid != getuid():
            return
        if st.st_mode & 0o077:
            os.chmod(path, 0o700)
    except OSError as e:
        logger.debug("Suppressed exception: %s", e)


@dataclass
class QueueItem:
    """队列项数据类"""

    id: int
    priority: int
    data: bytes  # 序列化的数据
    created_at: float
    metadata: Optional[str] = None


class DiskQueueConfig:
    """磁盘队列配置"""

    def __init__(
        self,
        path: Optional[str] = None,
        name: str = "disk_queue",
        max_size: int = 0,
        db_name: str = "queue.db",
        table_name: str = "queue_items",
        max_connections: int = 5,
        WAL_mode: bool = True,
        cache_size: int = 10000,
        synchronous: str = "NORMAL",
        batch_size: int = 100,
        cleanup_interval: float = 300.0,
        ttl: float = 0,  # 0 表示永不过期
        serialization: str = "msgpack",
        compress: bool = False,
    ):
        """
        初始化磁盘队列配置

        Args:
            path: 数据库文件目录，默认 ``~/.crawlo/disk_queue``（权限 0700）
            name: 队列名称（用于生成数据库文件路径）
            max_size: 最大队列大小，0 表示无限制
            db_name: 数据库文件名
            table_name: 表名
            max_connections: 已不再使用（1.8 起单个长连接），保留仅为兼容
            WAL_mode: 是否启用 WAL 模式
            cache_size: 缓存大小
            synchronous: 同步模式 (OFF, NORMAL, FULL)
            batch_size: 批量操作大小
            cleanup_interval: 清理间隔（秒）
            ttl: 旧版本遗留已处理行的保留时间（秒）；1.8 起出队即删除，仅对旧库生效
            serialization: 序列化方式 ("msgpack" 默认, "json", "pickle")；
                pickle 有任意代码执行风险，仅在队列文件完全可信时显式使用
            compress: 是否压缩数据
        """
        self.uses_default_path = path is None
        if path is None:
            path = _default_disk_queue_dir()

        self.path = path
        self.name = name
        self.max_size = max_size
        self.db_name = db_name
        self.table_name = table_name
        self.max_connections = max_connections
        self.WAL_mode = WAL_mode
        self.cache_size = cache_size
        self.synchronous = synchronous
        self.batch_size = batch_size
        self.cleanup_interval = cleanup_interval
        self.ttl = ttl
        self.serialization = serialization
        self.compress = compress

    def get_db_path(self) -> str:
        """获取数据库文件路径"""
        return os.path.join(self.path, self.name, self.db_name)


def _msgpack_default(obj: Any) -> Any:
    from crawlo.http.request import Request

    if isinstance(obj, Request):
        return msgpack.ExtType(
            _EXT_REQUEST,
            msgpack.packb(obj.to_dict(), default=str, use_bin_type=True),
        )
    raise TypeError(
        f"DiskQueue(serialization='msgpack') 不支持类型 {type(obj).__name__}；"
        "仅支持 Request 与 msgpack 原生类型（dict/list/str/bytes/数字/None）"
    )


def _msgpack_ext_hook(code: int, data: bytes) -> Any:
    if code == _EXT_REQUEST:
        from crawlo.http.request import Request

        return Request.from_dict(msgpack.unpackb(data, raw=False, strict_map_key=False))
    return msgpack.ExtType(code, data)


class _UndecodableRow(Exception):
    """行数据无法按当前序列化方式还原"""

    def __init__(self, status: int, reason: str):
        super().__init__(reason)
        self.status = status


class DiskQueue(_BackpressureableQueueMixin, _IQueue):
    """
    磁盘持久化优先队列

    特点：
    - 基于 SQLite 数据库存储（单个长连接，所有调用经 ``asyncio.to_thread`` 执行）
    - 支持优先级队列（数值越小越优先）
    - 支持数据持久化与断电恢复（出队即删除行）
    - 支持批量操作
    - 默认 msgpack 序列化，默认目录 ``~/.crawlo/disk_queue``（0700）

    使用示例：
        config = DiskQueueConfig(path="/path/to/private/dir", max_size=10000)
        queue = DiskQueue(config)
        await queue.open()
        await queue.put(request, priority=5)
        request = await queue.get(timeout=1.0)
        await queue.close()
    """

    def __init__(self, config: DiskQueueConfig):
        """
        初始化磁盘队列

        Args:
            config: 磁盘队列配置
        """
        super().__init__(max_size=config.max_size, name=config.name)

        serialization = (config.serialization or 'msgpack').lower()
        if serialization not in _SERIALIZATIONS:
            raise ValueError(
                f"DiskQueue serialization 只支持 {_SERIALIZATIONS}，收到 {config.serialization!r}"
            )
        config.serialization = serialization
        if serialization == 'pickle':
            # UserWarning 而非 DeprecationWarning：这是安全风险提示（默认可见），
            # pickle 仍是受支持的显式选项，并非计划删除
            warnings.warn(
                "DiskQueue(serialization='pickle')：反序列化 pickle 等同执行数据中的代码，"
                "队列文件或其目录可被他人写入时会导致任意代码执行；"
                "建议改用默认的 'msgpack'",
                UserWarning,
                stacklevel=2,
            )

        self._config = config
        self._db_path = config.get_db_path()
        self._conn: Optional[sqlite3.Connection] = None
        self._db_lock = threading.Lock()
        self._lock = asyncio.Lock()
        self._cleanup_task: Optional[asyncio.Task] = None
        self._closed = False
        self._legacy_pickle_warned = False

        # 统计信息
        self._total_puts = 0
        self._total_gets = 0
        self._total_errors = 0

    # ------------------------------------------------------------------ 连接与表结构

    def _prepare_dirs(self) -> None:
        """创建目录；默认目录（~/.crawlo 及其子目录）权限收紧到 0700。"""
        queue_dir = os.path.dirname(self._db_path)
        if self._config.uses_default_path:
            _ensure_private_dir(os.path.dirname(self._config.path))  # ~/.crawlo
            _ensure_private_dir(self._config.path)
            _ensure_private_dir(queue_dir)
        elif not os.path.isdir(queue_dir):
            # 用户指定目录：只收紧本队列新建的子目录，不改动已有目录的权限
            os.makedirs(os.path.dirname(queue_dir) or '.', exist_ok=True)
            _ensure_private_dir(queue_dir)

    def _connection(self) -> sqlite3.Connection:
        """返回长连接（懒创建，调用方须持有 _db_lock）"""
        if self._conn is None:
            self._prepare_dirs()
            conn = sqlite3.connect(
                self._db_path,
                timeout=30.0,
                isolation_level=None,  # 显式管理事务
                check_same_thread=False,  # 经 to_thread 在线程池中使用，由 _db_lock 串行化
            )
            conn.row_factory = sqlite3.Row
            if self._config.WAL_mode:
                conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(f"PRAGMA cache_size=-{int(self._config.cache_size)}")
            conn.execute(f"PRAGMA synchronous={self._config.synchronous}")
            self._create_table(conn)
            self._conn = conn
        return self._conn

    def _create_table(self, conn: sqlite3.Connection) -> None:
        """创建队列表（结构与旧版本一致，兼容旧库）"""
        table = self._config.table_name
        conn.execute(f"""
            CREATE TABLE IF NOT EXISTS {table} (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                priority INTEGER DEFAULT 0,
                data BLOB NOT NULL,
                created_at REAL NOT NULL,
                metadata TEXT,
                processed INTEGER DEFAULT 0
            )
        """)
        conn.execute(f"""
            CREATE INDEX IF NOT EXISTS idx_priority_created
            ON {table} (priority DESC, created_at ASC)
        """)
        conn.execute(f"""
            CREATE INDEX IF NOT EXISTS idx_created_at
            ON {table} (created_at)
        """)

    def _run_locked(self, fn: Callable[[sqlite3.Connection], _T]) -> _T:
        with self._db_lock:
            return fn(self._connection())

    async def _db(self, fn: Callable[[sqlite3.Connection], _T]) -> _T:
        """在线程池中串行执行数据库操作，不阻塞事件循环"""
        return await asyncio.to_thread(self._run_locked, fn)

    async def open(self) -> None:
        """
        打开队列

        初始化数据库连接和表结构，并清理旧版本遗留的已处理行。
        """
        if self._closed:
            return

        table = self._config.table_name
        restore_legacy = self._config.serialization == 'pickle'

        def _open(conn: sqlite3.Connection) -> Tuple[int, int]:
            purged = conn.execute(
                f"DELETE FROM {table} WHERE processed = ?",  # nosec B608
                (_ROW_LEGACY_DONE,),
            ).rowcount
            restored = 0
            if restore_legacy:
                # 显式 pickle 模式：恢复此前被隔离的旧 pickle 行
                restored = conn.execute(
                    f"UPDATE {table} SET processed = ? WHERE processed = ?",  # nosec B608
                    (_ROW_PENDING, _ROW_LEGACY_PICKLE),
                ).rowcount
            return purged, restored

        purged, restored = await self._db(_open)
        if purged:
            logger.info(
                f"DiskQueue '{self._name}': 已清理 {purged} 条旧版本遗留的已处理行"
            )
        if restored:
            logger.warning(
                f"DiskQueue '{self._name}': 已恢复 {restored} 条此前隔离的旧版 pickle 数据"
            )

        # 启动清理任务（仅对旧库遗留数据有意义）
        if self._config.ttl > 0 and self._cleanup_task is None:
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())

        self._stats.mark_start()
        logger.info(f"DiskQueue '{self._name}' opened at {self._db_path}")

    # ------------------------------------------------------------------ 序列化

    def _serialize(self, item: Any) -> bytes:
        """序列化数据"""
        try:
            fmt = self._config.serialization
            if fmt == "json":
                return json.dumps(item).encode('utf-8')
            if fmt == "pickle":
                return pickle.dumps(item)
            return msgpack.packb(item, default=_msgpack_default, use_bin_type=True)
        except Exception as e:
            logger.error(f"Serialization error: {e}")
            raise

    def _deserialize(self, data: bytes) -> Any:
        """反序列化数据；无法还原时抛出 _UndecodableRow"""
        fmt = self._config.serialization
        if fmt == "pickle":
            try:
                # 用户显式选择 pickle 且已在构造时告警
                return pickle.loads(data)  # nosec B301
            except Exception as e:
                raise _UndecodableRow(_ROW_UNDECODABLE, f"{type(e).__name__}: {e}")
        if is_legacy_pickle(data):
            # 非 pickle 模式绝不反序列化 pickle 数据，只隔离
            raise _UndecodableRow(_ROW_LEGACY_PICKLE, "旧版 pickle 数据")
        try:
            if fmt == "json":
                return json.loads(bytes(data).decode('utf-8'))
            return msgpack.unpackb(
                data, raw=False, strict_map_key=False, ext_hook=_msgpack_ext_hook
            )
        except Exception as e:
            raise _UndecodableRow(_ROW_UNDECODABLE, f"{type(e).__name__}: {e}")

    def _report_quarantine(self, row_id: int, err: _UndecodableRow) -> None:
        self._total_errors += 1
        if err.status == _ROW_LEGACY_PICKLE:
            if not self._legacy_pickle_warned:
                self._legacy_pickle_warned = True
                logger.warning(
                    f"DiskQueue '{self._name}': 检测到旧版本写入的 pickle 数据，已隔离（未反序列化）。"
                    f"如确认队列文件可信，可用 serialization='pickle' 打开同一队列读出这些数据。"
                )
        else:
            logger.error(
                f"DiskQueue '{self._name}': 第 {row_id} 行无法解码（{err}），已隔离"
            )

    # ------------------------------------------------------------------ 入队

    async def put(self, item: Any, priority: int = 0) -> bool:
        """
        入队操作

        Args:
            item: 要入队的元素
            priority: 优先级，数值越小优先级越高（与框架统一）

        Returns:
            bool: 入队是否成功
        """
        if self._closed:
            logger.warning(f"Attempt to put item to closed queue '{self._name}'")
            self._stats.record_reject()
            return False

        # 检查队列大小限制
        if self._max_size > 0:
            current_size = await self.size()
            if current_size >= self._max_size:
                logger.warning(
                    f"Queue '{self._name}' is full ({current_size}/{self._max_size})"
                )
                self._stats.record_reject()
                return False

        # 应用背压控制
        if self._backpressure_enabled:
            should_backpressure = await self.should_apply_backpressure()
            if should_backpressure:
                delay = await self.calculate_backpressure_delay()
                if delay > 0:
                    await asyncio.sleep(delay)

        table = self._config.table_name
        try:
            serialized = self._serialize(item)
            created_at = time.time()

            def _insert(conn: sqlite3.Connection) -> int:
                conn.execute(
                    f"INSERT INTO {table} (priority, data, created_at, processed) "  # nosec B608
                    "VALUES (?, ?, ?, 0)",
                    (priority, serialized, created_at),
                )
                return self._count_pending(conn)

            new_size = await self._db(_insert)

            self._total_puts += 1
            self._stats.record_enqueue()
            self._stats.update_max_size(new_size)

            return True

        except Exception as e:
            logger.error(f"Error putting item to queue '{self._name}': {e}")
            self._total_errors += 1
            self._stats.record_reject()
            return False

    async def put_batch(self, items: List[Any], default_priority: int = 0) -> int:
        """
        批量入队

        Args:
            items: 要入队的元素列表
            default_priority: 默认优先级

        Returns:
            int: 成功入队的数量
        """
        if not items:
            return 0

        created_at = time.time()
        table = self._config.table_name

        try:
            data_batch = [
                (default_priority, self._serialize(item), created_at) for item in items
            ]

            def _insert_many(conn: sqlite3.Connection) -> None:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.executemany(
                        f"INSERT INTO {table} (priority, data, created_at, processed) "  # nosec B608
                        "VALUES (?, ?, ?, 0)",
                        data_batch,
                    )
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise

            await self._db(_insert_many)

            success_count = len(items)
            self._total_puts += success_count

            for _ in range(success_count):
                self._stats.record_enqueue()

            return success_count

        except Exception as e:
            logger.error(f"Error in batch put to queue '{self._name}': {e}")
            self._total_errors += 1
            return 0

    # ------------------------------------------------------------------ 出队

    def _pop_one(self, conn: sqlite3.Connection) -> Tuple[bool, Any]:
        """取出并删除最高优先级的一行；返回 (是否取到, 元素)。

        无法解码的行会被隔离（不删除），继续取下一行。
        """
        table = self._config.table_name
        while True:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    f"SELECT id, data FROM {table} WHERE processed = 0 "  # nosec B608
                    "ORDER BY priority ASC, created_at ASC, id ASC LIMIT 1"
                ).fetchone()
                if row is None:
                    conn.execute("COMMIT")
                    return False, None
                try:
                    item = self._deserialize(row['data'])
                except _UndecodableRow as err:
                    conn.execute(
                        f"UPDATE {table} SET processed = ? WHERE id = ?",  # nosec B608
                        (err.status, row['id']),
                    )
                    conn.execute("COMMIT")
                    self._report_quarantine(row['id'], err)
                    continue
                conn.execute(
                    f"DELETE FROM {table} WHERE id = ?",  # nosec B608
                    (row['id'],),
                )
                conn.execute("COMMIT")
                return True, item
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    async def get(self, timeout: Optional[float] = None) -> Optional[Any]:
        """
        出队操作

        Args:
            timeout: 超时时间（秒）；None 表示无限等待，0 表示不等待

        Returns:
            出队的元素；超时、队列已关闭或出错时返回 None
        """
        if self._closed and await self.empty():
            return None

        deadline = (
            time.monotonic() + timeout if timeout is not None and timeout > 0 else None
        )

        while True:
            try:
                found, item = await self._db(self._pop_one)
            except Exception as e:
                logger.error(f"Error getting item from queue '{self._name}': {e}")
                self._total_errors += 1
                return None

            if found:
                self._total_gets += 1
                self._stats.record_dequeue()
                return item

            if timeout is not None and timeout <= 0:
                return None
            if self._closed:
                return None
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                await asyncio.sleep(min(_POLL_INTERVAL, remaining))
            else:
                await asyncio.sleep(_POLL_INTERVAL)

    async def get_batch(
        self, batch_size: int, timeout: Optional[float] = 1.0
    ) -> List[Any]:
        """
        批量出队

        Args:
            batch_size: 最大批量大小
            timeout: 获取超时时间

        Returns:
            List: 出队的元素列表
        """
        items = []
        deadline = time.monotonic() + timeout if timeout else None

        for _ in range(batch_size):
            if deadline and time.monotonic() >= deadline:
                break

            item = await self.get(timeout=0.1)
            if item is None:
                break
            items.append(item)

        return items

    # ------------------------------------------------------------------ 查询

    def _count_pending(self, conn: sqlite3.Connection) -> int:
        row = conn.execute(
            f"SELECT COUNT(*) AS count FROM {self._config.table_name} "  # nosec B608
            "WHERE processed = 0"
        ).fetchone()
        return row['count'] if row else 0

    def _count_all(self, conn: sqlite3.Connection) -> int:
        row = conn.execute(
            f"SELECT COUNT(*) AS count FROM {self._config.table_name}"  # nosec B608
        ).fetchone()
        return row['count'] if row else 0

    async def size(self) -> int:
        """
        获取队列大小

        Returns:
            int: 当前队列中的未处理元素数量
        """
        try:
            return await self._db(self._count_pending)
        except Exception as e:
            logger.error(f"Error getting queue size: {e}")
            return 0

    async def total_size(self) -> int:
        """
        获取表中总行数（含隔离的旧数据/无法解码的数据）

        Returns:
            int: 总元素数量
        """
        try:
            return await self._db(self._count_all)
        except Exception:
            return 0

    async def empty(self) -> bool:
        """
        检查队列是否为空

        Returns:
            bool: 队列是否为空
        """
        return await self.size() == 0

    # ------------------------------------------------------------------ 关闭与清理

    def _close_connection(self) -> None:
        with self._db_lock:
            conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception as e:
                logger.debug("Suppressed exception: %s", e)

    async def close(self) -> None:
        """
        关闭队列
        """
        self._closed = True

        # 停止清理任务
        if self._cleanup_task:
            self._cleanup_task.cancel()
            try:
                await self._cleanup_task
            except asyncio.CancelledError:
                pass
            self._cleanup_task = None

        # 关闭连接
        await asyncio.to_thread(self._close_connection)

        self._stats.mark_end()

        logger.info(
            f"DiskQueue '{self._name}' closed. "
            f"Total puts: {self._total_puts}, gets: {self._total_gets}, "
            f"errors: {self._total_errors}"
        )

    async def clear(self) -> None:
        """清空队列"""
        table = self._config.table_name
        try:
            await self._db(
                lambda conn: conn.execute(f"DELETE FROM {table}")  # nosec B608
            )
            logger.debug(f"DiskQueue '{self._name}' cleared")
        except Exception as e:
            logger.error(f"Error clearing queue: {e}")

    async def _cleanup_loop(self) -> None:
        """定期清理过期数据"""
        while not self._closed:
            try:
                await asyncio.sleep(self._config.cleanup_interval)
                if self._closed:
                    break
                await self._cleanup_expired()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in cleanup loop: {e}")

    async def _cleanup_expired(self) -> int:
        """
        清理旧版本遗留的过期已处理行（1.8 起出队即删除，正常情况下无数据可清理）

        Returns:
            int: 清理的项数量
        """
        if self._config.ttl <= 0:
            return 0

        table = self._config.table_name
        deadline = time.time() - self._config.ttl

        def _cleanup(conn: sqlite3.Connection) -> int:
            deleted = conn.execute(
                f"DELETE FROM {table} WHERE created_at < ? AND processed = ?",  # nosec B608
                (deadline, _ROW_LEGACY_DONE),
            ).rowcount
            if deleted > 1000:
                conn.execute("VACUUM")
            return deleted

        try:
            deleted = await self._db(_cleanup)
            if deleted > 0:
                logger.debug(
                    f"Cleaned up {deleted} expired items from queue '{self._name}'"
                )
            return deleted
        except Exception as e:
            logger.error(f"Error cleaning up expired items: {e}")
            return 0

    def get_extended_stats(self) -> Dict[str, Any]:
        """
        获取扩展统计信息

        Returns:
            Dict: 扩展统计信息
        """
        try:
            total_items = self._run_locked(self._count_all)
        except Exception:
            total_items = -1

        return {
            'queue_type': QueueType.DISK.value,
            'name': self._name,
            'db_path': self._db_path,
            'max_size': self._max_size,
            'total_puts': self._total_puts,
            'total_gets': self._total_gets,
            'total_errors': self._total_errors,
            'total_items': total_items,
            'config': {
                'ttl': self._config.ttl,
                'serialization': self._config.serialization,
                'compress': self._config.compress,
            },
            'base_stats': self._stats.to_dict(),
        }

    def __del__(self):
        """析构函数，确保关闭连接"""
        conn = getattr(self, '_conn', None)
        if conn is not None:
            try:
                conn.close()
            except Exception as e:
                logger.debug("Suppressed exception: %s", e)


__all__ = [
    'DiskQueue',
    'DiskQueueConfig',
]
