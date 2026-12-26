"""
Batch processing utilities

.. deprecated:: 1.8
    ``crawlo.utils.batch`` 子包（及 ``crawlo.utils`` 顶层懒导出的
    ``BatchProcessor`` / ``RedisBatchProcessor`` / ``batch_process`` /
    ``process_in_batches``）已弃用，将在 2.0 删除。框架内部不再使用。
    替代：``asyncio.gather`` + ``asyncio.Semaphore``；Redis 批量操作直接用
    redis-py 的 ``pipeline()``。

1.8 起删除了弃用转发副本 ``crawlo.utils.batch.batch_processor``（不在公开 API 中，
0 调用方），请改用本包或 ``crawlo.utils.batch.batch_manager``。
"""

import warnings

BATCH_DEPRECATION_MESSAGE = (
    "crawlo.utils.batch（BatchProcessor / RedisBatchProcessor / batch_process / "
    "process_in_batches）已弃用，将在 Crawlo 2.0 删除；请改用 asyncio.gather + "
    "asyncio.Semaphore，Redis 批量操作直接使用 redis-py 的 pipeline()"
)

warnings.warn(BATCH_DEPRECATION_MESSAGE, DeprecationWarning, stacklevel=2)

from .batch_manager import (  # noqa: E402
    BatchProcessor,
    RedisBatchProcessor,
    batch_process,
    process_in_batches,
)

__all__ = [
    'BatchProcessor',
    'RedisBatchProcessor',
    'batch_process',
    'process_in_batches',
]
