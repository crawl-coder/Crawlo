#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
命令行入口：crawlo migrate-queue，把旧版 pickle 队列数据迁移为新格式

用法：
    crawlo migrate-queue <project> <spider> [--dry-run] [--format msgpack|json]
                         [--redis-url URL]

背景：1.7.3 及更早版本的 Redis 队列用 pickle 序列化请求，新版本出于安全考虑
不再反序列化 pickle。Worker 读到旧数据时只隔离、不处理（见
crawlo.queue.legacy_pickle）。本命令由运维在可信环境显式执行，用受限 Unpickler
解析旧数据（只允许纯数据与 crawlo 自身的类），改写为新格式后放回原队列。

处理范围（两种队列后端都会检查，不存在的 key 自动跳过）：
- 优先级队列：data hash 中仍在排队的旧数据（原地改写）、``<queue>:legacy``
  隔离区（改写后按原优先级放回主队列）、失败列表 ``queue:failed``
- Stream 队列：主 Stream / 高优 Stream / 死信 Stream 中的旧消息（改写后重新
  XADD 到同一 Stream 并删除旧消息）、``stream:legacy`` 隔离区（改写后放回来源
  Stream）

--format 需与运行时的 QUEUE_SERIALIZATION_FORMAT 一致（默认 msgpack）。
Redis Cluster 部署暂不支持本命令。
"""

import asyncio
from dataclasses import dataclass, field
from typing import List

from crawlo.logging import get_logger
from crawlo.queue.legacy_pickle import (
    LegacyPickleError,
    convert_legacy_payload,
    is_legacy_pickle,
)
from crawlo.utils.redis.keys import RedisKeyManager
from crawlo.commands._redis_url import resolve_redis_url

logger = get_logger(__name__)

_SCAN_BATCH = 500


@dataclass
class MigrationReport:
    converted: int = 0  # 原地改写 / 重新写入的条数
    restored: int = 0  # 从隔离区放回主队列的条数
    failed: List[str] = field(default_factory=list)  # 无法安全还原的条目（保留原样）

    def merge(self, other: 'MigrationReport') -> None:
        self.converted += other.converted
        self.restored += other.restored
        self.failed.extend(other.failed)


def _decode(value) -> str:
    return value.decode('utf-8') if isinstance(value, bytes) else str(value)


# ---------------------------------------------------------------------------
# 优先级队列（ZSET + data hash）
# ---------------------------------------------------------------------------


async def migrate_priority_queue(
    r, project: str, spider: str, fmt: str = 'msgpack', dry_run: bool = False
) -> MigrationReport:
    km = RedisKeyManager(project, spider)
    queue_key = km.get_requests_queue_key()
    data_key = km.get_requests_data_key()
    legacy_key = f"{queue_key}:legacy"
    failed_key = km.get_failed_queue_key()
    report = MigrationReport()
    unconvertible = set()

    # 1. data hash：仍在主队列排队的旧数据，原地改写（隔离区的 key 也在这里，一并改写）
    async for key, raw in r.hscan_iter(data_key, count=_SCAN_BATCH):
        if not is_legacy_pickle(raw):
            continue
        try:
            new_raw = convert_legacy_payload(raw, fmt)
        except LegacyPickleError as e:
            report.failed.append(f"{data_key}[{_decode(key)}]: {e}")
            unconvertible.add(key)
            continue
        report.converted += 1
        if not dry_run:
            await r.hset(data_key, key, new_raw)

    # 2. 隔离区：数据已是新格式（或刚改写）后按原优先级放回主队列
    for key, score in await r.zrange(legacy_key, 0, -1, withscores=True):
        raw = await r.hget(data_key, key)
        if raw is None:
            if not dry_run:
                await r.zrem(legacy_key, key)  # 数据已不存在，清理悬空索引
            continue
        if key in unconvertible:
            continue  # 无法安全还原，留在隔离区
        report.restored += 1
        if not dry_run:
            pipe = r.pipeline(transaction=True)
            pipe.zadd(queue_key, {key: score})
            pipe.zrem(legacy_key, key)
            await pipe.execute()

    # 3. 失败列表：LSET 原地改写
    length = await r.llen(failed_key)
    for index in range(length):
        raw = await r.lindex(failed_key, index)
        if not is_legacy_pickle(raw):
            continue
        try:
            new_raw = convert_legacy_payload(raw, fmt)
        except LegacyPickleError as e:
            report.failed.append(f"{failed_key}[{index}]: {e}")
            continue
        report.converted += 1
        if not dry_run:
            await r.lset(failed_key, index, new_raw)

    return report


# ---------------------------------------------------------------------------
# Stream 队列
# ---------------------------------------------------------------------------


def _stream_keys(project: str, spider: str):
    base = f"crawlo:{project}:{spider}"
    return (
        f"{base}:stream:tasks",
        f"{base}:stream:tasks:high",
        f"{base}:stream:failed",
        f"{base}:stream:legacy",
        f"{base}:group:workers",
    )


async def _rewrite_stream(
    r, stream: str, group: str, fmt: str, dry_run: bool, report: MigrationReport
) -> None:
    """把 stream 中的旧消息改写后重新 XADD 到同一 stream，再 ACK + 删除旧消息。"""
    if not await r.exists(stream):
        return
    # 只处理开始时已存在的消息：新追加的消息已是新格式
    last = await r.xrevrange(stream, count=1)
    if not last:
        return
    end_id = last[0][0]
    start = '-'
    while True:
        entries = await r.xrange(stream, min=start, max=end_id, count=_SCAN_BATCH)
        if not entries:
            break
        for msg_id, fields in entries:
            raw = fields.get(b'data')
            if not is_legacy_pickle(raw):
                continue
            try:
                new_fields = dict(fields)
                new_fields[b'data'] = convert_legacy_payload(raw, fmt)
            except LegacyPickleError as e:
                report.failed.append(f"{stream}[{_decode(msg_id)}]: {e}")
                continue
            report.converted += 1
            if not dry_run:
                await r.xadd(stream, new_fields)
                try:
                    await r.xack(stream, group, msg_id)
                except Exception as e:
                    # 死信 Stream 等没有消费组时 XACK 不适用，直接删除即可
                    logger.debug(f"XACK skipped for {stream} {_decode(msg_id)}: {e}")
                await r.xdel(stream, msg_id)
        if entries[-1][0] == end_id or len(entries) < _SCAN_BATCH:
            break
        start = '(' + _decode(entries[-1][0])


async def migrate_stream_queue(
    r, project: str, spider: str, fmt: str = 'msgpack', dry_run: bool = False
) -> MigrationReport:
    main, high, failed, legacy, group = _stream_keys(project, spider)
    report = MigrationReport()

    for stream in (main, high, failed):
        await _rewrite_stream(r, stream, group, fmt, dry_run, report)

    # 隔离区：改写后放回来源 Stream
    if await r.exists(legacy):
        for msg_id, fields in await r.xrange(legacy):
            new_fields = dict(fields)
            source = _decode(new_fields.pop(b'source_stream', main.encode()))
            raw = new_fields.get(b'data')
            if is_legacy_pickle(raw):
                try:
                    new_fields[b'data'] = convert_legacy_payload(raw, fmt)
                except LegacyPickleError as e:
                    report.failed.append(f"{legacy}[{_decode(msg_id)}]: {e}")
                    continue
            report.restored += 1
            if not dry_run:
                await r.xadd(source, new_fields)
                await r.xdel(legacy, msg_id)

    return report


async def migrate(
    r, project: str, spider: str, fmt: str = 'msgpack', dry_run: bool = False
) -> MigrationReport:
    report = MigrationReport()
    report.merge(await migrate_priority_queue(r, project, spider, fmt, dry_run))
    report.merge(await migrate_stream_queue(r, project, spider, fmt, dry_run))
    return report


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _print_usage() -> None:
    print(__doc__)


def _arg_value(args, flag, default):
    if flag in args:
        idx = args.index(flag)
        if idx + 1 < len(args):
            return args[idx + 1]
    return default


async def _run(
    project: str, spider: str, fmt: str, dry_run: bool, redis_url: str
) -> int:
    import redis.asyncio as aioredis

    r = aioredis.from_url(redis_url)
    try:
        report = await migrate(r, project, spider, fmt, dry_run)
    finally:
        await r.aclose()

    mode = "（预览，未写入）" if dry_run else ""
    print(
        f"迁移完成{mode}：改写 {report.converted} 条，放回主队列 {report.restored} 条，"
        f"无法安全还原 {len(report.failed)} 条"
    )
    for item in report.failed:
        print(f"  - 保留原样：{item}")
    return 1 if report.failed else 0


def build_parser():
    """``crawlo migrate-queue`` 的 parser（CLI-03）"""
    from crawlo.commands._cli_parser import build_command_parser

    parser = build_command_parser(
        'migrate-queue',
        '把旧版 pickle 队列数据迁移为新格式（--format 需与 QUEUE_SERIALIZATION_FORMAT 一致）',
        '示例:\n  crawlo migrate-queue my_project my_spider --dry-run\n'
        '  crawlo migrate-queue my_project my_spider --format json --redis-url redis://host:6379/0',
    )
    parser.add_argument('project', nargs='?', help='项目名（PROJECT_NAME）')
    parser.add_argument('spider', nargs='?', help='爬虫名')
    parser.add_argument('--dry-run', action='store_true', help='只预览，不写入')
    # 不用 choices：非法格式沿用"不支持的格式"提示与退出码 2
    parser.add_argument(
        '--format',
        default='msgpack',
        metavar='{msgpack,json}',
        help='新格式（默认 msgpack）',
    )
    parser.add_argument(
        '--redis-url',
        metavar='URL',
        help='目标 Redis（--redis-url > CRAWLO_REDIS_URL > REDIS_URL > 默认值）',
    )
    return parser


def main(args):
    # cli.py 传入的参数不含命令名本身：['<project>', '<spider>', ...]
    from crawlo.commands._cli_parser import parse_command_args

    ns = parse_command_args(build_parser(), args)
    if not ns.project or not ns.spider:
        _print_usage()
        return 0

    fmt = ns.format
    if fmt not in ('msgpack', 'json'):
        print(f"不支持的格式: {fmt}（可选 msgpack / json）")
        return 2
    return asyncio.run(
        _run(
            ns.project,
            ns.spider,
            fmt,
            ns.dry_run,
            resolve_redis_url(['--redis-url', ns.redis_url] if ns.redis_url else []),
        )
    )
