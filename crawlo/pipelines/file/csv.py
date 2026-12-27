# -*- coding: utf-8 -*-
"""
CSV Pipeline — 重构后继承 FileBasedPipeline
=============================================
- CsvPipeline: 合并 CsvBatchPipeline 的批量缓冲功能
- CsvDictPipeline: 使用 csv.DictWriter，支持字段映射

写入策略：行先进内存缓冲，writerows + flush 一次写出，输出字节与逐行写完全一致。

STAB-04：组提交（见 ``_commit.py``），``process_item`` 在这一行写入文件（flush 到操作系统）后才返回，
并发到达的行合并为一次写入；小批量在事件循环中直接写，大批量在工作线程中写（PIPE-05）。此前开启 CSV_USE_BUFFER 时攒满 CSV_BATCH_SIZE 行才落盘，
worker 被 kill -9 时已 ACK 的数据丢失；现在 CSV_USE_BUFFER / CSV_BATCH_SIZE 不再推迟写入。

设计文档：docs/internal/non-db-pipelines-design.md §3.1
"""

import csv
from typing import Optional, List

from crawlo.items import Item
from crawlo.items.exceptions import ItemDiscard
from crawlo.pipelines.base_pipeline import FileBasedPipeline
from crawlo.pipelines.file._commit import FlushTicket, run_flush, wait_flushed

# csv.writer 依赖同步文件对象，始终使用同步 I/O（见 CsvPipeline._use_sync_io）
# aiofiles 的 write() 是协程，与 csv.writer 不兼容


class CsvPipeline(FileBasedPipeline):
    """CSV 文件输出管道（继承 FileBasedPipeline，支持批量缓冲）"""

    _PREFIX = 'CSV'

    def __init__(self, crawler):
        super().__init__(crawler)
        # csv.writer 依赖同步文件对象，强制使用同步 I/O
        self._use_sync_io = True
        self.csv_writer = None
        self.headers_written = False
        # 列顺序以第一个 item 的键为准，之后每行按此顺序取值（缺失写 ''，多出的键忽略）
        self._columns = None

        # CSV 配置
        self.delimiter = self.settings.get('CSV_DELIMITER', ',')
        self.quotechar = self.settings.get('CSV_QUOTECHAR', '"')
        self.include_headers = self.settings.get_bool('CSV_INCLUDE_HEADERS', True)

        # 批量缓冲（合并 CsvBatchPipeline）；未开启时每行单独落盘（仍在工作线程中）
        self.buffer_enabled = self.settings.get_bool('CSV_USE_BUFFER', False)
        self.batch_size = (
            max(1, self.settings.get_int('CSV_BATCH_SIZE', 100))
            if self.buffer_enabled
            else 1
        )
        self.batch_buffer: list = []
        # 待落盘的表头（随首批数据一起写入，不占用 batch_buffer）
        self._pending_header: Optional[list] = None
        self._ticket = FlushTicket()

    # ── 生命周期 ──

    async def _initialize_resources(self):
        """初始化文件资源"""
        self.file_path = self._get_file_path('CSV_FILE', 'csv_data', 'csv')
        await self._open_file('w', newline='', encoding='utf-8')
        # csv.writer 使用同步文件句柄
        self.csv_writer = csv.writer(
            self.file_handle,
            delimiter=self.delimiter,
            quotechar=self.quotechar,
            quoting=csv.QUOTE_MINIMAL,
        )
        self.logger.info(f"CSV file created: {self.file_path}")

    async def _cleanup_resources(self):
        """刷新缓冲区并清理"""
        async with self._file_lock:
            await self._flush_buffer()
        if self.csv_writer:
            self.csv_writer = None
        # FileBasedPipeline 的 ResourceManager 自动关闭文件句柄

    # ── 写入逻辑 ──

    async def process_item(self, item: Item, spider, **kwargs) -> Optional[Item]:
        try:
            item_dict = dict(item)

            # 先确保文件已打开（_open_file 内部会自行获取 _file_lock），
            # 避免在下面 _file_lock 内再次进入 _ensure_open 造成不可重入锁死锁
            await self._ensure_open()

            if self._columns is None:
                self._columns = list(item_dict.keys())
            # 表头随首批数据一起落盘
            if not self.headers_written and self.include_headers:
                self._pending_header = list(self._columns)
                self.headers_written = True

            # 组提交（STAB-04）：入缓冲与取 ticket 之间没有 await；等包含本行的写入完成再返回
            ticket = self._ticket
            self.batch_buffer.append(self._row_values(item_dict))
            await wait_flushed(self, ticket, self._flush_buffer)

            self.crawler.stats.inc_value('csv_pipeline/items_written')
            return item

        except Exception as e:
            self.crawler.stats.inc_value('csv_pipeline/items_failed')
            self.logger.error(f"CSV write failed: {e}")
            raise ItemDiscard(f"CSV Pipeline failed: {e}")

    def _row_values(self, item_dict: dict) -> list:
        """按表头列顺序取值，避免 item 键顺序/集合变化导致错列"""
        values = []
        for key in self._columns:
            v = item_dict.get(key)
            values.append(str(v) if v is not None else '')
        return values

    async def _ensure_open(self):
        """确保文件句柄可用（FileBasedPipeline 可能在初始化后才打开）"""
        if self.file_handle is None:
            await self._initialize_resources()

    async def _flush_buffer(self):
        """刷新批量缓冲区（调用方需持有 _file_lock；写盘在工作线程中执行）"""
        if self.csv_writer is None or not (self.batch_buffer or self._pending_header):
            return
        batch = self.batch_buffer
        self.batch_buffer = []
        rows = batch
        if self._pending_header is not None:
            rows = [self._pending_header, *batch]
            self._pending_header = None
        await run_flush(
            self, _rows_size(rows), _write_rows, self.csv_writer, self.file_handle, rows
        )
        if self.buffer_enabled:
            self.crawler.stats.inc_value('csv_pipeline/batch_flushed')
        self.logger.debug(f"CSV batch flushed: {len(batch)} rows")


class CsvDictPipeline(FileBasedPipeline):
    """CSV 字典写入管道（使用 DictWriter，支持字段映射）"""

    _PREFIX = 'CSV_DICT'

    def __init__(self, crawler):
        super().__init__(crawler)
        # csv.DictWriter 依赖同步文件对象，强制使用同步 I/O
        self._use_sync_io = True
        self.csv_writer = None
        self.fieldnames = None

        # CSV 配置
        self.delimiter = self.settings.get('CSV_DELIMITER', ',')
        self.quotechar = self.settings.get('CSV_QUOTECHAR', '"')
        self.include_headers = self.settings.get_bool('CSV_INCLUDE_HEADERS', True)
        self.extrasaction = self.settings.get('CSV_EXTRASACTION', 'ignore')

        # 批量缓冲（与 CsvPipeline 共用 CSV_USE_BUFFER / CSV_BATCH_SIZE）
        self.buffer_enabled = self.settings.get_bool('CSV_USE_BUFFER', False)
        self.batch_size = (
            max(1, self.settings.get_int('CSV_BATCH_SIZE', 100))
            if self.buffer_enabled
            else 1
        )
        self.batch_buffer: list = []
        self._ticket = FlushTicket()

    # ── 生命周期 ──

    async def _initialize_resources(self):
        self.file_path = self._get_file_path('CSV_DICT_FILE', 'csv_dict', 'csv')
        await self._open_file('w', newline='', encoding='utf-8')

    async def _cleanup_resources(self):
        async with self._file_lock:
            await self._flush_buffer()
        if self.csv_writer:
            self.csv_writer = None

    async def _flush_buffer(self):
        """刷新批量缓冲区（调用方需持有 _file_lock；写盘在工作线程中执行）"""
        if not self.batch_buffer or self.csv_writer is None:
            return
        batch = self.batch_buffer
        self.batch_buffer = []
        await run_flush(
            self,
            _rows_size(batch),
            _write_rows,
            self.csv_writer,
            self.file_handle,
            batch,
        )

    # ── 字段名获取 ──

    def _get_fieldnames(self, item_dict: dict) -> List[str]:
        configured_fields = self.settings.get('CSV_FIELDNAMES')
        if configured_fields:
            if isinstance(configured_fields, list):
                return configured_fields
            elif isinstance(configured_fields, str):
                return [f.strip() for f in configured_fields.split(',') if f.strip()]

        spider_fields = getattr(self.crawler.spider, 'csv_fieldnames', None)
        if spider_fields:
            if isinstance(spider_fields, list):
                return spider_fields
            elif isinstance(spider_fields, str):
                return [f.strip() for f in spider_fields.split(',') if f.strip()]

        return list(item_dict.keys())

    async def _ensure_open_with_fields(self, item_dict: dict):
        """首次打开时根据字段名初始化 DictWriter"""
        if self.file_handle is None:
            await self._initialize_resources()

        if self.csv_writer is None:
            self.fieldnames = self._get_fieldnames(item_dict)
            self.csv_writer = csv.DictWriter(
                self.file_handle,
                fieldnames=self.fieldnames,
                delimiter=self.delimiter,
                quotechar=self.quotechar,
                quoting=csv.QUOTE_MINIMAL,
                extrasaction=self.extrasaction,
            )
            if self.include_headers:
                # 表头随首批一起落盘（与 DictWriter.writeheader 输出相同）
                self.batch_buffer.append(dict(zip(self.fieldnames, self.fieldnames)))
            self.logger.info(
                f"CSV Dict file created: {self.file_path}, fields: {self.fieldnames}"
            )

    # ── 写入逻辑 ──

    async def process_item(self, item: Item, spider, **kwargs) -> Optional[Item]:
        try:
            item_dict = dict(item)

            # 先确保文件已打开（_initialize_resources/_open_file 内部自行获取 _file_lock），
            # 避免在下面 _file_lock 内再次进入 _ensure_open_with_fields 造成不可重入锁死锁
            await self._ensure_open_with_fields(item_dict)

            # 缓冲写时 DictWriter 的多余字段校验会推迟到批量落盘，这里提前做，
            # 保证坏 item 仍按条丢弃，不连累同批其他行
            if self.extrasaction == 'raise':
                wrong_fields = item_dict.keys() - set(self.fieldnames)
                if wrong_fields:
                    raise ValueError(
                        "dict contains fields not in fieldnames: "
                        + ", ".join([repr(x) for x in wrong_fields])
                    )

            # 组提交（STAB-04）
            ticket = self._ticket
            self.batch_buffer.append(item_dict)
            await wait_flushed(self, ticket, self._flush_buffer)

            self.crawler.stats.inc_value('csv_dict_pipeline/items_written')
            return item

        except Exception as e:
            self.crawler.stats.inc_value('csv_dict_pipeline/items_failed')
            self.logger.error(f"CSV Dict write failed: {e}")
            raise ItemDiscard(f"CSV Dict Pipeline failed: {e}")

    async def _close_file(self, file_handle):
        """关闭文件句柄（同步模式）"""
        if file_handle and not file_handle.closed:
            file_handle.close()
            self.logger.info(f"CSV Dict file closed: {self.file_path}")


def _write_rows(writer, file_handle, rows: list) -> None:
    """在工作线程中批量写行并 flush（csv.writer / DictWriter 通用）"""
    writer.writerows(rows)
    file_handle.flush()


def _rows_size(rows: list) -> int:
    """估算一批行的字符数（决定在事件循环中直接写还是放到工作线程，见 ``_commit.py``）"""
    size = 0
    for row in rows:
        values = row.values() if isinstance(row, dict) else row
        size += sum(len(str(v)) + 1 for v in values) + 1
    return size
