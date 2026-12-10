#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""TEST-12：用 crawlo 1.7.5 生成 1.7 → 1.8 数据兼容夹具。

本脚本必须在 **1.7.5** 代码上运行（不是当前分支），用 1.7.5 自身的队列后端、
过滤器、去重管道与检查点代码把数据写入真实 Redis / 磁盘，再把原始数据导出为
可移植文件，写到 ``tests/compat/fixtures/1.7.5/``：

- Redis 数据按类型导出为 JSON（所有字节串用 base64）：ZSET 的 member+score、
  HASH 的 field/value、Stream 的条目 ID 与 field/value 及消费组、SET 的成员；
- 磁盘文件（JSON / SQLite 检查点、MemoryFileFilter 指纹文件）原样复制；
- ``MANIFEST.json`` 记录每个夹具的来源命名空间与期望的逻辑内容
  （url、method、body、headers、cookies、meta、cb_kwargs、priority、回调名等）。

重新生成（在仓库外运行，使 1.7.5 优先于仓库内 crawlo 被导入；需要 127.0.0.1:6379）::

    REPO=$(git rev-parse --show-toplevel)   # 在仓库内执行；或改为仓库根目录的路径
    # 首次：导出 v1.7.5 源码（只读，不改动工作区）
    mkdir -p /tmp/crawlo-v1.7.5 && git -C $REPO archive v1.7.5 | tar -x -C /tmp/crawlo-v1.7.5
    cd /tmp && PYTHONHASHSEED=0 PYTHONPATH=/tmp/crawlo-v1.7.5 \\
        $REPO/.venv/bin/python $REPO/tests/compat/generate_fixtures_1_7_5.py

可选环境变量 ``COMPAT_REDIS_URL``（默认 ``redis://127.0.0.1:6379/0``）。
脚本使用 uuid 唯一的 PROJECT_NAME 写入，导出后删除这些 key。

夹具生成方式说明：

- ZSET / Stream 队列：直接构造 1.7.5 的 ``RedisPriorityQueue`` /
  ``RedisStreamQueue`` 并调用 ``put(request, priority=request.priority)``
  （与 1.7.5 调度器传入的内部优先级一致；不经 QueueManager，避免
  PriorityCalculator 的时间相关修正让 score 不可复现）；
- legacy pickle：按 1.7.3 的写法（``pickle.dumps(request.to_dict())``）写入
  旧数据，再用 1.7.5 的 ``get()`` 读取，由 1.7.5 自己把它移入隔离区，导出
  隔离后的状态；
- 检查点：1.7.5 ``CheckpointManager.save()``，调度器是只提供
  ``queue_manager`` / ``dupe_filter`` / ``request_serializer`` 的替身，
  去重器是真实的 1.7.5 ``MemoryFilter``。
"""

import asyncio
import base64
import json
import os
import pickle  # nosec B403  # 仅用于按 1.7.3 写法构造旧数据
import shutil
import sys
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace

import crawlo
from crawlo import Request, Spider

if crawlo.__version__ != '1.7.5':
    sys.exit(
        f"必须在 crawlo 1.7.5 上运行，当前导入的是 {crawlo.__version__} ({crawlo.__file__})"
    )

REDIS_URL = os.environ.get('COMPAT_REDIS_URL', 'redis://127.0.0.1:6379/0')
OUT_DIR = Path(__file__).resolve().parent / 'fixtures' / '1.7.5'
PROJECT = f'compat175_{uuid.uuid4().hex[:8]}'


class CompatSpider(Spider):
    """夹具请求的回调所属爬虫；1.8 测试中定义了同名同方法的爬虫。"""

    name = 'compat_spider'

    def parse(self, response):
        pass

    def parse_detail(self, response, **kwargs):
        pass

    def parse_list(self, response, **kwargs):
        pass

    def handle_error(self, failure):
        pass


def b64(data) -> str:
    if isinstance(data, str):
        data = data.encode('utf-8')
    return base64.b64encode(bytes(data)).decode('ascii')


# ---------------------------------------------------------------------------
# 请求集合
# ---------------------------------------------------------------------------


def build_requests(spider):
    """覆盖回调/errback、cb_kwargs、嵌套 meta、原始 body、json_body、form_data、
    自定义 headers/cookies、多种优先级（含负数）与 dont_filter。URL 两两不同。"""
    return [
        Request(
            'https://compat.example.com/detail',
            callback=spider.parse_detail,
            errback=spider.handle_error,
            params={'id': 42, 'q': '中文'},
            headers={'Authorization': 'Bearer t0k', 'X-Trace': 'a/b'},
            cookies={'sid': 'abc123', 'lang': 'zh'},
            cb_kwargs={'page': 1, 'tags': ['a', 'b']},
            meta={
                'depth': 1,
                'ctx': {'k': [1, 2, {'x': 'y'}], 'zh': '中文', 'none': None},
                'flag': True,
            },
            priority=10,
        ),
        Request(
            'https://compat.example.com/raw',
            callback=spider.parse_list,
            method='POST',
            body='raw=1&text=中文&sym=%26',
            headers={'Content-Type': 'text/plain; charset=utf-8'},
            meta={'kind': 'raw'},
            priority=0,
        ),
        Request(
            'https://compat.example.com/api/search',
            callback=spider.parse_detail,
            errback=spider.handle_error,
            method='POST',
            json_body={'q': 'crawlo', 'n': [1, 2], 'nested': {'a': True, 'b': None}},
            cb_kwargs={'source': 'api'},
            priority=-5,
        ),
        Request(
            'https://compat.example.com/login',
            callback=spider.parse_list,
            method='POST',
            form_data={'user': 'u', 'pw': 'p 1&2'},
            cookies={'csrftoken': 'xyz'},
            dont_filter=True,
            priority=3,
        ),
        Request(
            'https://compat.example.com/plain?page=2',
            headers={'Referer': 'https://compat.example.com/'},
            meta={'list': [1, 'two', 3.5]},
            priority=-20,
        ),
    ]


def expected_request(request) -> dict:
    """1.7.5 内存中的 Request 对象 → 1.8 读取后应还原出的逻辑内容。"""
    meta = {k: v for k, v in request.meta.items() if k != '_callback_info'}
    callback = getattr(request.callback, '__name__', None)
    errback = getattr(request.errback, '__name__', None)
    body = request.body or b''
    return {
        'url': request.url,
        'method': request.method,
        'body_b64': b64(body),
        'body_text': body.decode('utf-8'),
        'headers': dict(request.headers),
        'cookies': dict(request.cookies),
        'meta': meta,
        'cb_kwargs': request.cb_kwargs,
        'priority_user': -request.priority,
        'priority_internal': request.priority,
        'dont_filter': request.dont_filter,
        'callback': callback,
        'errback': errback,
    }


# ---------------------------------------------------------------------------
# Redis 导出
# ---------------------------------------------------------------------------


async def dump_keys(r, keys, ns_prefix: str) -> list:
    """按类型导出 key。key 名记录为相对命名空间的后缀，便于 1.8 测试换命名空间装载。"""
    out = []
    for key in sorted(keys):
        ktype = (await r.type(key)).decode()
        k = key.decode() if isinstance(key, bytes) else key
        assert k.startswith(ns_prefix), (k, ns_prefix)
        item = {'key_suffix': k[len(ns_prefix) :], 'type': ktype}
        if ktype == 'zset':
            item['members'] = [
                [b64(m), s] for m, s in await r.zrange(key, 0, -1, withscores=True)
            ]
        elif ktype == 'hash':
            item['fields'] = [
                [b64(f), b64(v)] for f, v in sorted((await r.hgetall(key)).items())
            ]
        elif ktype == 'set':
            item['members'] = sorted(b64(m) for m in await r.smembers(key))
        elif ktype == 'stream':
            item['entries'] = [
                [mid.decode(), [[b64(f), b64(v)] for f, v in fields.items()]]
                for mid, fields in await r.xrange(key)
            ]
            groups = []
            try:
                for g in await r.xinfo_groups(key):
                    groups.append(
                        {
                            'name': g['name'].decode(),
                            'last_delivered_id': g['last-delivered-id'].decode(),
                            'pending': g['pending'],
                        }
                    )
            except Exception:  # 无消费组
                pass
            item['groups'] = groups
        elif ktype == 'list':
            item['items'] = [b64(v) for v in await r.lrange(key, 0, -1)]
        else:
            raise RuntimeError(f'未处理的 key 类型 {ktype}: {k}')
        out.append(item)
    return out


async def export_namespace(r, spider_name: str) -> dict:
    ns_prefix = f'crawlo:{PROJECT}:{spider_name}:'
    keys = [k async for k in r.scan_iter(match=f'{ns_prefix}*')]
    data = await dump_keys(r, keys, ns_prefix)
    if keys:
        await r.delete(*keys)
    return data


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + '\n', 'utf-8')


# ---------------------------------------------------------------------------
# 各夹具
# ---------------------------------------------------------------------------


async def gen_zset(r, spider, fmt: str) -> dict:
    from crawlo.queue.backends.redis_priority import RedisPriorityQueue

    spider_name = f'zset_{fmt}'
    q = RedisPriorityQueue(
        redis_url=REDIS_URL,
        project_name=PROJECT,
        spider_name=spider_name,
        serialization_format=fmt,
        redis_shared_mode=False,
    )
    requests = build_requests(spider)
    for req in requests:
        assert await q.put(req, priority=req.priority)
    await q.close()
    redis_data = await export_namespace(r, spider_name)
    name = f'zset_{fmt}'
    write_json(OUT_DIR / f'{name}.json', {'redis': redis_data})
    ordered = sorted(requests, key=lambda x: x.priority)  # score 升序出队
    return {
        'kind': 'zset',
        'file': f'{name}.json',
        'source_project': PROJECT,
        'source_spider': spider_name,
        'serialization_format': fmt,
        'description': f'RedisPriorityQueue 队列，{fmt} 载荷；ZSET member=namespace:url:hash(url)，'
        'score=内部优先级（用户优先级取负），HASH 存载荷',
        'expected_order': [x.url for x in ordered],
        'request_urls': [x.url for x in requests],
    }


async def gen_stream(r, spider, fmt: str, compact: bool) -> dict:
    from crawlo.queue.backends.redis_stream import RedisStreamQueue

    name = f"stream_{'compact_' if compact else ''}{fmt}"
    q = RedisStreamQueue(
        redis_url=REDIS_URL,
        project_name=PROJECT,
        spider_name=name,
        serialization_format=fmt,
        stream_compact=compact,
    )
    await q.connect()
    requests = build_requests(spider)
    for req in requests:
        assert await q.put(req, priority=req.priority)
    await q.close()
    redis_data = await export_namespace(r, name)
    write_json(OUT_DIR / f'{name}.json', {'redis': redis_data})
    high = [x.url for x in requests if x.priority < 0]
    normal = [x.url for x in requests if x.priority >= 0]
    return {
        'kind': 'stream',
        'file': f'{name}.json',
        'source_project': PROJECT,
        'source_spider': name,
        'serialization_format': fmt,
        'stream_compact': compact,
        'description': f'RedisStreamQueue 队列，{fmt} 载荷，STREAM_COMPACT={compact}；'
        '内部优先级 < 0 进 :high 流，消息字段 priority 为内部优先级',
        'expected_order': high + normal,
        'request_urls': [x.url for x in requests],
    }


async def gen_legacy_zset(r, spider) -> dict:
    """1.7.3 以 pickle 写入 ZSET 队列 → 1.7.5 读取时隔离到 <queue>:legacy。"""
    from crawlo.queue.backends.redis_priority import RedisPriorityQueue

    spider_name = 'legacy_zset'
    q = RedisPriorityQueue(
        redis_url=REDIS_URL,
        project_name=PROJECT,
        spider_name=spider_name,
        serialization_format='msgpack',
        redis_shared_mode=False,
    )
    requests = build_requests(spider)[:3]
    await q.connect()
    for req in requests:
        key = q._get_request_key(req)
        # 1.7.3 的写法：pickle.dumps(request_serializer.prepare_for_serialization(req))
        await r.zadd(q.queue_name, {key: req.priority})
        await r.hset(
            q.key_manager.get_requests_data_key(), key, pickle.dumps(req.to_dict())
        )
    for _ in requests:
        assert await q.get(timeout=0.2) is None  # 1.7.5 只隔离、不返回
    assert await r.zcard(q.queue_name) == 0
    assert await r.zcard(f'{q.queue_name}:legacy') == len(requests)
    await q.close()
    redis_data = await export_namespace(r, spider_name)
    write_json(OUT_DIR / 'legacy_zset_pickle.json', {'redis': redis_data})
    return {
        'kind': 'legacy_zset',
        'file': 'legacy_zset_pickle.json',
        'source_project': PROJECT,
        'source_spider': spider_name,
        'serialization_format': 'msgpack',
        'description': '1.7.3 pickle 载荷（pickle.dumps(Request.to_dict())），已被 1.7.5 get() '
        '隔离：主 ZSET 为空，key 在 <queue>:legacy ZSET，载荷仍在 data HASH；'
        '1.8 经 crawlo migrate-queue（msgpack）迁回主队列后读取',
        'expected_order': [x.url for x in sorted(requests, key=lambda x: x.priority)],
        'request_urls': [x.url for x in requests],
    }


async def gen_legacy_stream(r, spider) -> dict:
    """1.7.3 以 pickle 写入 Stream 队列 → 1.7.5 读取时隔离到 stream:legacy。"""
    from crawlo.queue.backends.redis_stream import RedisStreamQueue

    name = 'legacy_stream'
    q = RedisStreamQueue(
        redis_url=REDIS_URL,
        project_name=PROJECT,
        spider_name=name,
        serialization_format='json',
        stream_compact=True,
    )
    await q.connect()
    requests = build_requests(spider)[:3]
    for req in requests:
        target = q.high_stream if req.priority < 0 else q.stream
        # 1.7.3 的写法：fields 同新版，data = pickle.dumps(dict)
        await r.xadd(
            target,
            {
                'data': pickle.dumps(req.to_dict()),
                'priority': str(req.priority),
                'enqueued_at': '1700000000.0',
                'retry_count': '0',
            },
        )
    for _ in requests:
        assert await q.get(timeout=0.05) is None  # 1.7.5 只隔离、不返回
    assert await r.xlen(q.legacy_stream) == len(requests)
    await q.close()
    redis_data = await export_namespace(r, name)
    write_json(OUT_DIR / 'legacy_stream_pickle.json', {'redis': redis_data})
    high = [x.url for x in requests if x.priority < 0]
    normal = [x.url for x in requests if x.priority >= 0]
    return {
        'kind': 'legacy_stream',
        'file': 'legacy_stream_pickle.json',
        'source_project': PROJECT,
        'source_spider': name,
        'serialization_format': 'json',
        'stream_compact': True,
        'description': '1.7.3 pickle 载荷的 Stream 消息，已被 1.7.5 get() 移入 stream:legacy'
        '（带 source_stream 字段，原消息 XACK+XDEL）；1.8 经 crawlo migrate-queue（json）'
        '放回来源 Stream 后读取',
        'expected_order': high + normal,
        'request_urls': [x.url for x in requests],
    }


def dedup_probe_requests(spider):
    """去重探针：前两个在 1.7.5 中已见过，第三个没有。"""
    seen = [
        Request('https://compat.example.com/seen/1', params={'p': 1}),
        Request(
            'https://compat.example.com/seen/form',
            method='POST',
            form_data={'a': '1', 'b': '中文'},
        ),
    ]
    unseen = [Request('https://compat.example.com/never-seen')]
    return seen, unseen


def probe_entry(request, filt, duplicate: bool) -> dict:
    return {
        'url': request.url,
        'method': request.method,
        'body_b64': b64(request.body or b''),
        'fingerprint_1_7_5': str(filt._get_fingerprint(request)),
        'expected_duplicate': duplicate,
    }


async def gen_dedup_redis(r, spider) -> dict:
    from crawlo.filters.aioredis_filter import AioRedisFilter
    from crawlo.utils.redis import RedisKeyManager

    spider_name = 'dedup_redis'
    km = RedisKeyManager(PROJECT, spider_name)
    filt = AioRedisFilter(redis_key=km.get_dedup_request_key(), client=r)
    seen, unseen = dedup_probe_requests(spider)
    for req in seen:
        assert await filt.requested_async(req) is False
        assert await filt.requested_async(req) is True
    redis_data = await export_namespace(r, spider_name)
    write_json(OUT_DIR / 'dedup_redis_request.json', {'redis': redis_data})
    return {
        'kind': 'dedup_redis_request',
        'file': 'dedup_redis_request.json',
        'source_project': PROJECT,
        'source_spider': spider_name,
        'description': 'AioRedisFilter 请求指纹集合 crawlo:<P>:<S>:dedup:request（SET）',
        'probes': [probe_entry(x, filt, True) for x in seen]
        + [probe_entry(x, filt, False) for x in unseen],
    }


async def gen_dedup_item(r) -> dict:
    from crawlo.items import Field, Item
    from crawlo.pipelines.dedup.redis import RedisDedupPipeline
    from crawlo.utils.redis import RedisKeyManager

    class CompatItem(Item):
        title = Field()
        price = Field()
        tags = Field()

    spider_name = 'dedup_item'
    km = RedisKeyManager(PROJECT, spider_name)
    pipe = object.__new__(
        RedisDedupPipeline
    )  # 只用指纹与 Redis 读写，不经 crawler 初始化
    pipe.redis_client = r
    pipe.redis_key = km.get_item_fingerprint_key()
    pipe.logger = SimpleNamespace(error=print, debug=lambda *a, **k: None)
    seen = [
        {'title': '商品A', 'price': 9.9, 'tags': ['x', 'y']},
        {'title': 'B', 'price': 10, 'tags': None},
    ]
    unseen = [{'title': '商品A', 'price': 9.91, 'tags': ['x', 'y']}]
    probes = []
    for data, dup in [(d, True) for d in seen] + [(d, False) for d in unseen]:
        item = CompatItem(**data)
        fp = pipe._generate_item_fingerprint(item)
        if dup:
            await pipe._record_fingerprint(fp)
        probes.append(
            {'item': data, 'fingerprint_1_7_5': fp, 'expected_duplicate': dup}
        )
    redis_data = await export_namespace(r, spider_name)
    write_json(OUT_DIR / 'dedup_redis_item.json', {'redis': redis_data})
    return {
        'kind': 'dedup_redis_item',
        'file': 'dedup_redis_item.json',
        'source_project': PROJECT,
        'source_spider': spider_name,
        'description': 'RedisDedupPipeline 数据项指纹集合 crawlo:<P>:<S>:dedup:item（SET，'
        '指纹 v1:sha256），Item 类 CompatItem(title, price, tags)',
        'probes': probes,
    }


def fake_crawler(settings: dict):
    from crawlo.settings.setting_manager import SettingManager

    return SimpleNamespace(settings=SettingManager(settings), stats=None, spider=None)


async def gen_dedup_memory_file(spider) -> dict:
    from crawlo.filters.memory_filter import MemoryFileFilter

    tmp = tempfile.mkdtemp(prefix='crawlo175_')
    try:
        filt = MemoryFileFilter(fake_crawler({'REQUEST_DIR': tmp}))
        seen, unseen = dedup_probe_requests(spider)
        for req in seen:
            await filt.add_fingerprint_async(filt._get_fingerprint(req))
        filt.close()
        dst = OUT_DIR / 'dedup_memory_file'
        dst.mkdir(parents=True, exist_ok=True)
        shutil.copy(os.path.join(tmp, 'request_fingerprints.txt'), dst)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {
        'kind': 'dedup_memory_file',
        'file': 'dedup_memory_file/request_fingerprints.txt',
        'description': 'MemoryFileFilter 持久化指纹文件 <REQUEST_DIR>/request_fingerprints.txt',
        'probes': [probe_entry(x, filt, True) for x in seen]
        + [probe_entry(x, filt, False) for x in unseen],
    }


class _ListQueueManager:
    """检查点保存所需的最小 queue_manager 替身（按内部优先级出队）。"""

    def __init__(self, requests):
        self._items = sorted(requests, key=lambda x: x.priority)

    async def size(self):
        return len(self._items)

    async def get(self):
        return self._items.pop(0) if self._items else None

    async def put(self, request, priority=0):
        self._items.append(request)
        self._items.sort(key=lambda x: x.priority)
        return True


async def gen_checkpoint(spider, storage: str) -> dict:
    from crawlo.checkpoint import CheckpointManager
    from crawlo.filters.memory_filter import MemoryFilter
    from crawlo.utils.request.request_serializer import RequestSerializer

    tmp = tempfile.mkdtemp(prefix='crawlo175_')
    project = 'compat175'
    try:
        settings = {
            'CHECKPOINT_ENABLED': True,
            'CHECKPOINT_STORAGE': storage,
            'CHECKPOINT_DIR': tmp,
            'PROJECT_NAME': project,
        }
        crawler = fake_crawler(settings)
        dupe = MemoryFilter(crawler)
        pending = build_requests(spider)
        seen, unseen = dedup_probe_requests(spider)
        # 已抓取的请求与入队时过滤的请求（dont_filter 的不进过滤器）都留下指纹
        for req in seen + [x for x in pending if not x.dont_filter]:
            assert dupe.requested(req) is False
        scheduler = SimpleNamespace(
            queue_manager=_ListQueueManager(pending),
            dupe_filter=dupe,
            request_serializer=RequestSerializer(),
        )
        mgr = CheckpointManager(spider.name, crawler.settings)
        assert await mgr.save(scheduler, None)
        src = Path(mgr.storage.filepath)
        dst = OUT_DIR / f'checkpoint_{storage}' / src.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(src, dst)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    probes = (
        [probe_entry(x, dupe, True) for x in seen]
        + [probe_entry(x, dupe, not x.dont_filter) for x in pending]
        + [probe_entry(x, dupe, False) for x in unseen]
    )
    return {
        'kind': f'checkpoint_{storage}',
        'file': f'checkpoint_{storage}/{dst.name}',
        'source_project': project,
        'source_spider': spider.name,
        'checkpoint_storage': storage,
        'description': f'CheckpointManager.save() 写出的 {storage} 检查点（待处理请求为 '
        'Request.to_dict() 格式 + MemoryFilter 指纹）',
        'request_urls': [x.url for x in pending],
        'probes': probes,
    }


async def main() -> None:
    import redis.asyncio as aioredis

    spider = CompatSpider()
    if OUT_DIR.exists():
        shutil.rmtree(OUT_DIR)
    OUT_DIR.mkdir(parents=True)

    r = aioredis.from_url(REDIS_URL)
    fixtures = {}
    try:
        for fmt in ('msgpack', 'json'):
            fixtures[f'zset_{fmt}'] = await gen_zset(r, spider, fmt)
        for compact in (False, True):
            for fmt in ('msgpack', 'json'):
                m = await gen_stream(r, spider, fmt, compact)
                fixtures[m['source_spider']] = m
        fixtures['legacy_zset_pickle'] = await gen_legacy_zset(r, spider)
        fixtures['legacy_stream_pickle'] = await gen_legacy_stream(r, spider)
        fixtures['dedup_redis_request'] = await gen_dedup_redis(r, spider)
        fixtures['dedup_redis_item'] = await gen_dedup_item(r)
        fixtures['dedup_memory_file'] = await gen_dedup_memory_file(spider)
        for storage in ('json', 'sqlite'):
            fixtures[f'checkpoint_{storage}'] = await gen_checkpoint(spider, storage)
        leftover = [k async for k in r.scan_iter(match=f'crawlo:{PROJECT}:*')]
        assert not leftover, leftover
    finally:
        await r.aclose()
        try:
            from crawlo.utils.redis.pool import close_all_pools

            await close_all_pools()
        except Exception:
            pass

    write_json(
        OUT_DIR / 'MANIFEST.json',
        {
            'crawlo_version': crawlo.__version__,
            'generator': 'tests/compat/generate_fixtures_1_7_5.py',
            'spider': {
                'class': 'CompatSpider',
                'name': CompatSpider.name,
                'methods': ['parse', 'parse_detail', 'parse_list', 'handle_error'],
            },
            'notes': [
                'Redis 夹具的 key 以 key_suffix 记录（相对 crawlo:<source_project>:<source_spider>:），'
                'ZSET member / HASH field 中的 <source_project>:<source_spider> 前缀装载时需替换为新命名空间',
                '所有字节串为 base64；requests 以 URL 为键，是 1.7.5 内存中 Request 对象的逻辑内容，'
                '各夹具的 request_urls 引用其中的条目',
                'priority_user 为用户传入值，priority_internal 为 Request.priority（取负后的内部值）',
                'errback：1.7.5 的 Request.to_dict() 不保存 errback（MW-B19），所有夹具载荷中都没有',
            ],
            'requests': {x.url: expected_request(x) for x in build_requests(spider)},
            'fixtures': fixtures,
        },
    )
    for p in sorted(OUT_DIR.rglob('*')):
        if p.is_file():
            print(f'{p.stat().st_size:>7}  {p.relative_to(OUT_DIR)}')


if __name__ == '__main__':
    asyncio.run(main())
