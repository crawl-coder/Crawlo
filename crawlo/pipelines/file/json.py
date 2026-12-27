# -*- coding: utf-8 -*-
"""
JSON Pipeline — 重构后继承 FileBasedPipeline
=============================================
- JsonLinesPipeline: 合并原 JsonPipeline，支持紧凑格式 + 可选元数据 + 计数
- JsonArrayPipeline: 所有 item 组成 JSON 数组输出，流式写入

写入策略（PIPE-05）：序列化在事件循环中逐条完成（坏 item 按条丢弃），
序列化后的文本先进内存缓冲，批量落盘。

JsonLinesPipeline（STAB-04）：组提交（见 ``_commit.py``），``process_item`` 在这条数据写入文件
（flush 到操作系统）后才返回，并发到达的数据合并为一次写入，小批量在事件循环中直接写、
大批量在工作线程中写；此前攒满 100 条才落盘，
worker 被 kill -9 时已 ACK 的数据丢失。JsonArrayPipeline 的文件在关闭时才完整，仍按批写 ``.part``。

设计文档：docs/internal/non-db-pipelines-design.md §3.1, §3.5
"""

import json
import asyncio
import os
from pathlib import Path
from typing import Optional, List, Any
from datetime import datetime

from crawlo.items import Item
from crawlo.items.exceptions import ItemDiscard
from crawlo.pipelines.base_pipeline import FileBasedPipeline
from crawlo.pipelines.base_pipeline import AIOFILES_AVAILABLE  # noqa: F401  向后兼容导出
from crawlo.pipelines.file._commit import FlushTicket, run_flush, wait_flushed

# 每批落盘的条数（JSON Lines / JSON Array 共用）
WRITE_BATCH_SIZE = 100


def _write_text(file_handle, text: str) -> None:
    """在工作线程中写入一批文本并 flush"""
    file_handle.write(text)
    file_handle.flush()


class JsonLinesPipeline(FileBasedPipeline):
    """
    JSON Lines 格式输出管道（每行一个 JSON 对象）

    合并原 JsonPipeline + JsonLinesPipeline：
    - 默认使用紧凑格式（separators=(',', ':')）
    - 可选元数据（JSON_ADD_METADATA=True）
    - 内置计数 + 定期日志
    """

    _PREFIX = 'JSON'

    def __init__(self, crawler):
        super().__init__(crawler)
        # 落盘在工作线程中进行，需要同步文件对象
        self._use_sync_io = True
        self.items_count = 0
        self.add_metadata = self.settings.get_bool('JSON_ADD_METADATA', False)
        # 向后兼容保留；STAB-04 起不再攒批，写入时机见 process_item
        self.batch_size = WRITE_BATCH_SIZE
        self._buffer: List[str] = []
        self._ticket = FlushTicket()

    # ── 生命周期 ──

    async def _initialize_resources(self):
        self.file_path = self._get_file_path('JSON_FILE', 'json_data', 'jsonl')
        await self._open_file('w', encoding='utf-8')
        self.logger.info(f"JSON Lines file created: {self.file_path}")

    async def _cleanup_resources(self):
        async with self._file_lock:
            await self._flush_buffer()
        if self.file_handle:
            self.logger.info(
                f"JSON Lines file closed: {self.file_path} ({self.items_count} items)"
            )

    # ── 写入逻辑 ──

    async def process_item(self, item: Item, spider, **kwargs) -> Optional[Item]:
        try:
            item_dict = dict(item)

            # 可选元数据
            if self.add_metadata:
                item_dict['_crawl_time'] = datetime.now().isoformat()
                item_dict['_spider_name'] = spider.name

            # 紧凑 JSON 格式
            json_line = json.dumps(item_dict, ensure_ascii=False, separators=(',', ':'))

            # 组提交（STAB-04）：入缓冲与取 ticket 之间没有 await；等包含本条的写入完成再返回
            ticket = self._ticket
            self._buffer.append(json_line + '\n')
            await wait_flushed(self, ticket, self._open_and_flush)

            self.items_count += 1
            self.crawler.stats.inc_value('json_pipeline/items_written')

            if self.items_count % 100 == 0:
                self.logger.info(f"Written {self.items_count} JSON objects")

            return item

        except Exception as e:
            self.crawler.stats.inc_value('json_pipeline/items_failed')
            self.logger.error(f"JSON write failed: {e}")
            raise ItemDiscard(f"JSON Pipeline failed: {e}")

    async def _ensure_open(self):
        if self.file_handle is None:
            await self._initialize_resources()

    async def _open_and_flush(self):
        """组提交的写入（调用方持有 _file_lock）"""
        await self._ensure_open()
        await self._flush_buffer()

    async def _flush_buffer(self):
        """落盘缓冲中的全部行（调用方需持有 _file_lock）"""
        if not self._buffer or self.file_handle is None:
            return
        text = ''.join(self._buffer)
        self._buffer.clear()
        await run_flush(self, len(text), _write_text, self.file_handle, text)


class JsonArrayPipeline(FileBasedPipeline):
    """
    JSON 数组格式输出管道（所有 item 组成一个 JSON 数组）

    流式写入：先写到 ``<文件名>.part``，以 ``[`` 开头、逐条以逗号加换行追加，
    关闭时补 ``]`` 并原子替换为最终文件。内存中只保留一批已序列化的文本，
    最终文件与 ``json.dumps(items, ensure_ascii=False, indent=2)`` 逐字节一致；
    没有 item 时输出 ``[]``。
    """

    _PREFIX = 'JSON_ARRAY'

    def __init__(self, crawler):
        super().__init__(crawler)
        # JSON_ARRAY_MAX_ITEMS 原为内存限流阈值，现作为单批条数上限
        self.max_items = self.settings.get_int('JSON_ARRAY_MAX_ITEMS', 100000)
        self.batch_size = max(1, min(WRITE_BATCH_SIZE, self.max_items))
        self._buffer: List[str] = []
        # 向后兼容：旧版 self.items 为内存中暂存的 item，现为尚未落盘的已序列化文本
        self.items = self._buffer
        self._part_path: Optional[Path] = None
        self._part_handle: Any = None
        self.items_count = 0
        self._finalized = False

    # ── 生命周期 ──

    async def _initialize_resources(self):
        self.file_path = self._get_file_path('JSON_ARRAY_FILE', 'json_array', 'json')
        self._part_path = self.file_path.with_name(self.file_path.name + '.part')

    async def _cleanup_resources(self):
        """刷出剩余数据，补 ``]`` 并替换为最终文件"""
        async with self._file_lock:
            if not getattr(self, '_initialized', False):
                # 从未收到 item：与旧版一致，不创建文件
                self.logger.warning("No items to save in JSON array")
                return
            if self._finalized:
                return
            self._finalized = True
            await self._flush_buffer()
            tail = '\n]' if self.items_count else '[]'
            await asyncio.to_thread(self._finalize, tail)
            self._part_handle = None

        if self.items_count:
            self.logger.info(
                f"JSON array saved: {self.items_count} items -> {self.file_path}"
            )
        else:
            self.logger.warning("No items to save in JSON array")
        self.crawler.stats.set_value(
            'json_array_pipeline/total_items', self.items_count
        )

    # ── 写入逻辑 ──

    async def process_item(self, item: Item, spider, **kwargs) -> Optional[Item]:
        try:
            await self._ensure_lazy_init(
                '_initialized', '_init_lock', self._initialize_resources
            )
            # 与 json.dumps(list, indent=2) 中数组元素的缩进保持一致
            text = '  ' + json.dumps(dict(item), ensure_ascii=False, indent=2).replace(
                '\n', '\n  '
            )
            async with self._file_lock:
                sep = '[\n' if self.items_count == 0 else ',\n'
                self._buffer.append(sep + text)
                self.items_count += 1
                self.crawler.stats.inc_value('json_array_pipeline/items_collected')
                if len(self._buffer) >= self.batch_size:
                    await self._flush_buffer()

            return item

        except Exception as e:
            self.crawler.stats.inc_value('json_array_pipeline/items_failed')
            self.logger.error(f"JSON Array collect failed: {e}")
            raise ItemDiscard(f"JSON Array Pipeline failed: {e}")

    # ── 落盘（工作线程）──

    async def _flush_buffer(self):
        """批量追加到 .part 文件（调用方需持有 _file_lock）"""
        if not self._buffer:
            return
        text = ''.join(self._buffer)
        self._buffer.clear()
        await asyncio.to_thread(self._append, text)

    def _append(self, text: str) -> None:
        if self._part_handle is None:
            self._part_handle = open(self._part_path, 'w', encoding='utf-8')
        _write_text(self._part_handle, text)

    def _finalize(self, tail: str) -> None:
        self._append(tail)
        self._part_handle.close()
        os.replace(self._part_path, self.file_path)
