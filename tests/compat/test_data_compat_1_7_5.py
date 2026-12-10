"""TEST-12：1.7 → 1.8 数据兼容。

夹具由 ``tests/compat/generate_fixtures_1_7_5.py`` 在 v1.7.5 代码上生成（命令见该
文件 docstring），存放在 ``tests/compat/fixtures/1.7.5/``，``MANIFEST.json`` 记录
每个夹具的期望逻辑内容。本文件在**当前分支**上运行：把每个夹具装入全新的
Redis 命名空间 / 临时目录，再走当前代码的正常读取路径——

- ZSET / Stream 队列：``RedisPriorityQueue.get`` / ``RedisStreamQueue.get``，
  之后与调度器一致地调用 ``RequestSerializer.restore_after_deserialization``
  恢复回调；
- legacy pickle 隔离区：先确认 Worker 不会处理隔离数据，再执行
  ``crawlo migrate-queue`` 的迁移函数，迁回主队列后照常出队；
- 检查点：``CheckpointManager.load`` → ``restore_request`` / ``restore_fingerprints``；
- 去重：``AioRedisFilter.requested_async``、``MemoryFileFilter`` 的指纹文件、
  ``RedisDedupPipeline`` 的数据项指纹、检查点恢复后的 ``MemoryFilter``。

每个夹具一条用例。当前代码读不对 1.7.5 数据时保留断言并标
strict xfail（raises=AssertionError），reason 引用 docs/roadmap/v1.8.md §7 的缺陷编号。
127.0.0.1:6379 不可达时 Redis 相关用例自动 skip。HTTP-04 / QUE-07 / CKPT-02
合并前本文件必须通过。
"""

import base64
import json
import shutil
import socket
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from crawlo import Request, Spider
from crawlo.utils.request.request_serializer import RequestSerializer

REDIS_URL = "redis://127.0.0.1:6379/0"
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "1.7.5"
MANIFEST = json.loads((FIXTURE_DIR / "MANIFEST.json").read_text("utf-8"))
REQUESTS = MANIFEST["requests"]
FIXTURES = MANIFEST["fixtures"]


def _redis_reachable() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", 6379), timeout=0.5):
            return True
    except OSError:
        return False


REDIS_UP = _redis_reachable()
_SKIP_NO_REDIS = pytest.mark.skipif(
    not REDIS_UP, reason="Redis (127.0.0.1:6379) 不可达，跳过 Redis 夹具"
)


class CompatSpider(Spider):
    """与生成脚本中同名同方法的爬虫，用于恢复回调。"""

    name = "compat_spider"

    def parse(self, response):
        pass

    def parse_detail(self, response, **kwargs):
        pass

    def parse_list(self, response, **kwargs):
        pass

    def handle_error(self, failure):
        pass


def _xfail(reason: str):
    return pytest.mark.xfail(strict=True, raises=AssertionError, reason=reason)


def _b64(s: str) -> bytes:
    return base64.b64decode(s)


# ---------------------------------------------------------------------------
# 比较
# ---------------------------------------------------------------------------


def request_mismatches(req, url: str, spider) -> list:
    """返回 req 与 MANIFEST 期望值不一致的字段列表（空 = 完全一致）。"""
    exp = REQUESTS[url]
    problems = []

    def check(field, actual, expected):
        if actual != expected:
            problems.append(f"{url} {field}: 实际 {actual!r}，期望 {expected!r}")

    check("url", req.url, exp["url"])
    check("method", req.method, exp["method"])
    check("body", req.body or b"", _b64(exp["body_b64"]))
    check("headers", dict(req.headers), exp["headers"])
    check("cookies", dict(req.cookies), exp["cookies"])
    # __stream_* 是 Stream 后端出队时注入的投递信息，不属于用户数据
    meta = {k: v for k, v in req.meta.items() if not k.startswith("__stream")}
    check("meta", meta, exp["meta"])
    check("cb_kwargs", req.cb_kwargs, exp["cb_kwargs"])
    check("priority", req.priority, exp["priority_internal"])
    check("dont_filter", req.dont_filter, exp["dont_filter"])

    cb = req.callback
    if exp["callback"] is None:
        check("callback", cb, None)
    elif getattr(cb, "__self__", None) is not spider:
        problems.append(f"{url} callback: 实际 {cb!r}，期望 spider.{exp['callback']}")
    else:
        check("callback", cb.__name__, exp["callback"])

    # 1.7.5 的 Request.to_dict() 不写 errback（MW-B19），夹具载荷里没有这一信息，
    # 任何版本都无法还原；这里只要求不会被绑定到错误的方法上。
    eb = req.errback
    if eb is not None and getattr(eb, "__name__", None) != exp["errback"]:
        problems.append(f"{url} errback: 实际 {eb!r}，期望 None 或 {exp['errback']}")
    return problems


def assert_requests(restored, fixture, spider, *, ordered: bool) -> None:
    urls = [r.url for r in restored]
    if ordered:
        assert urls == fixture["expected_order"], f"出队顺序: {urls}"
    else:
        assert sorted(urls) == sorted(fixture["request_urls"]), f"请求集合: {urls}"
    problems = []
    for req in restored:
        problems.extend(request_mismatches(req, req.url, spider))
    assert not problems, "\n".join(problems)


def probe_request(probe) -> Request:
    return Request(probe["url"], method=probe["method"], body=_b64(probe["body_b64"]))


# ---------------------------------------------------------------------------
# Redis 装载 / 清理
# ---------------------------------------------------------------------------


class Namespace:
    """把夹具装载到 crawlo:<project>:<spider>:*，project 为 uuid 唯一。"""

    def __init__(self, fixture: dict):
        self.fixture = fixture
        self.project = f"compat18_{uuid.uuid4().hex[:10]}"
        self.spider = fixture["source_spider"]
        src = f"{fixture['source_project']}:{fixture['source_spider']}"
        dst = f"{self.project}:{self.spider}"
        self._src = src.encode()
        self._dst = dst.encode()

    def key(self, suffix: str) -> str:
        return f"crawlo:{self.project}:{self.spider}:{suffix}"

    def rewrite(self, value: bytes) -> bytes:
        """ZSET member / HASH field / 组名 / source_stream 中的命名空间前缀换成新的。"""
        for prefix in (b"crawlo:", b""):
            old = prefix + self._src + b":"
            if value.startswith(old):
                return prefix + self._dst + b":" + value[len(old) :]
        return value

    async def load(self, r) -> None:
        data = json.loads((FIXTURE_DIR / self.fixture["file"]).read_text("utf-8"))
        for item in data["redis"]:
            key = self.key(item["key_suffix"])
            kind = item["type"]
            if kind == "zset":
                members = {self.rewrite(_b64(m)): s for m, s in item["members"]}
                if members:
                    await r.zadd(key, members)
            elif kind == "hash":
                mapping = {self.rewrite(_b64(f)): _b64(v) for f, v in item["fields"]}
                if mapping:
                    await r.hset(key, mapping=mapping)
            elif kind == "set":
                await r.sadd(key, *[_b64(m) for m in item["members"]])
            elif kind == "stream":
                for msg_id, fields in item["entries"]:
                    decoded = {}
                    for f, v in fields:
                        f, v = _b64(f), _b64(v)
                        decoded[f] = self.rewrite(v) if f == b"source_stream" else v
                    await r.xadd(key, decoded, id=msg_id)
                for g in item["groups"]:
                    await r.xgroup_create(
                        key,
                        self.rewrite(g["name"].encode()),
                        id=g["last_delivered_id"],
                        mkstream=True,
                    )
            elif kind == "list":
                await r.rpush(key, *[_b64(v) for v in item["items"]])
            else:  # pragma: no cover
                raise AssertionError(f"未知 key 类型 {kind}")


@pytest.fixture
def spider():
    return CompatSpider()


@pytest.fixture
async def redis_ns(request):
    """工厂：redis_ns(fixture) → (client, Namespace)，夹具数据已装载；结束后删 key。"""
    import redis.asyncio as aioredis

    from crawlo.utils.redis.pool import close_all_pools

    client = aioredis.from_url(REDIS_URL)
    namespaces = []

    async def _load(fixture):
        ns = Namespace(fixture)
        namespaces.append(ns)
        await ns.load(client)
        return client, ns

    yield _load

    try:
        for ns in namespaces:
            keys = [k async for k in client.scan_iter(match=f"crawlo:{ns.project}:*")]
            if keys:
                await client.delete(*keys)
    finally:
        await client.aclose()
        await close_all_pools()


async def drain(queue, limit: int, timeout: float) -> list:
    got = []
    for _ in range(limit + 2):
        req = await queue.get(timeout=timeout)
        if req is None:
            break
        got.append(req)
    return got


# ---------------------------------------------------------------------------
# ZSET 队列
# ---------------------------------------------------------------------------


def _zset_queue(ns, fmt):
    from crawlo.queue.backends.redis_priority import RedisPriorityQueue

    return RedisPriorityQueue(
        redis_url=REDIS_URL,
        project_name=ns.project,
        spider_name=ns.spider,
        serialization_format=fmt,
    )  # 共享连接池由 redis_ns 夹具结束时 close_all_pools() 关闭


async def _read_zset(r, ns, fixture, spider):
    queue = _zset_queue(ns, fixture["serialization_format"])
    try:
        got = await drain(queue, len(fixture["request_urls"]), timeout=0.2)
    finally:
        await queue.close()
    # 出队后载荷从 data HASH 删除，队列与 HASH 都应为空
    assert await r.zcard(ns.key("queue:requests")) == 0
    assert await r.hlen(ns.key("queue:requests:data")) == 0
    serializer = RequestSerializer()
    return [serializer.restore_after_deserialization(x, spider) for x in got]


@_SKIP_NO_REDIS
@pytest.mark.parametrize("name", ["zset_msgpack", "zset_json"])
async def test_zset_queue(name, redis_ns, spider):
    fixture = FIXTURES[name]
    r, ns = await redis_ns(fixture)
    restored = await _read_zset(r, ns, fixture, spider)
    assert_requests(restored, fixture, spider, ordered=True)


# ---------------------------------------------------------------------------
# Stream 队列
# ---------------------------------------------------------------------------


async def _read_stream(ns, fixture, spider):
    from crawlo.queue.backends.redis_stream import RedisStreamQueue

    queue = RedisStreamQueue(
        redis_url=REDIS_URL,
        project_name=ns.project,
        spider_name=ns.spider,
        serialization_format=fixture["serialization_format"],
        stream_compact=fixture["stream_compact"],
    )
    await queue.connect()
    try:
        got = await drain(queue, len(fixture["request_urls"]), timeout=0.05)
    finally:
        await queue.close()
    serializer = RequestSerializer()
    return [serializer.restore_after_deserialization(x, spider) for x in got]


_QUE_B30 = (
    "QUE-B30：Stream 精简格式载荷不含 priority（只在消息字段里），1.8 出队不读消息字段，"
    "Request.priority 变为 0（HTTP-04 / QUE-05）"
)


@_SKIP_NO_REDIS
@pytest.mark.parametrize(
    "name",
    [
        "stream_msgpack",
        "stream_json",
        pytest.param("stream_compact_msgpack", marks=_xfail(_QUE_B30)),
        pytest.param("stream_compact_json", marks=_xfail(_QUE_B30)),
    ],
)
async def test_stream_queue(name, redis_ns, spider):
    fixture = FIXTURES[name]
    _, ns = await redis_ns(fixture)
    restored = await _read_stream(ns, fixture, spider)
    assert_requests(restored, fixture, spider, ordered=True)


# ---------------------------------------------------------------------------
# 隔离区中的 legacy pickle
# ---------------------------------------------------------------------------


@_SKIP_NO_REDIS
async def test_legacy_zset_pickle_quarantine(redis_ns, spider):
    from crawlo.commands.migrate_queue import migrate_priority_queue

    fixture = FIXTURES["legacy_zset_pickle"]
    r, ns = await redis_ns(fixture)
    n = len(fixture["request_urls"])
    legacy_key = ns.key("queue:requests:legacy")

    # Worker 不处理隔离数据，也不删除
    queue = _zset_queue(ns, fixture["serialization_format"])
    try:
        assert await queue.get(timeout=0.1) is None
    finally:
        await queue.close()
    assert await r.zcard(legacy_key) == n
    assert await r.hlen(ns.key("queue:requests:data")) == n

    report = await migrate_priority_queue(
        r, ns.project, ns.spider, fixture["serialization_format"]
    )
    assert (report.converted, report.restored, report.failed) == (n, n, [])
    assert await r.zcard(legacy_key) == 0

    restored = await _read_zset(r, ns, fixture, spider)
    assert_requests(restored, fixture, spider, ordered=True)


@_SKIP_NO_REDIS
async def test_legacy_stream_pickle_quarantine(redis_ns, spider):
    from crawlo.commands.migrate_queue import migrate_stream_queue

    fixture = FIXTURES["legacy_stream_pickle"]
    r, ns = await redis_ns(fixture)
    n = len(fixture["request_urls"])
    legacy_key = ns.key("stream:legacy")
    assert await r.xlen(legacy_key) == n

    report = await migrate_stream_queue(
        r, ns.project, ns.spider, fixture["serialization_format"]
    )
    assert (report.converted, report.restored, report.failed) == (0, n, [])
    assert await r.xlen(legacy_key) == 0

    restored = await _read_stream(ns, fixture, spider)
    assert_requests(restored, fixture, spider, ordered=True)


# ---------------------------------------------------------------------------
# 去重
# ---------------------------------------------------------------------------


def _fingerprint_problems(filt, probes) -> list:
    problems = []
    for p in probes:
        fp = str(filt._get_fingerprint(probe_request(p)))
        if fp != p["fingerprint_1_7_5"]:
            problems.append(
                f"{p['url']} 指纹: 1.8 {fp}，1.7.5 {p['fingerprint_1_7_5']}"
            )
    return problems


@_SKIP_NO_REDIS
async def test_dedup_redis_request(redis_ns):
    from crawlo.filters.aioredis_filter import AioRedisFilter
    from crawlo.utils.redis import RedisKeyManager

    fixture = FIXTURES["dedup_redis_request"]
    r, ns = await redis_ns(fixture)
    key = RedisKeyManager(ns.project, ns.spider).get_dedup_request_key()
    assert key == ns.key("dedup:request")
    filt = AioRedisFilter(redis_key=key, client=r)

    problems = _fingerprint_problems(filt, fixture["probes"])
    for p in fixture["probes"]:
        dup = await filt.requested_async(probe_request(p))
        if dup != p["expected_duplicate"]:
            problems.append(
                f"{p['url']} 判重: 实际 {dup}，期望 {p['expected_duplicate']}"
            )
    assert not problems, "\n".join(problems)


@_SKIP_NO_REDIS
async def test_dedup_redis_item(redis_ns):
    from crawlo.items import Field, Item
    from crawlo.pipelines.dedup.redis import RedisDedupPipeline
    from crawlo.utils.redis import RedisKeyManager

    class CompatItem(Item):
        title = Field()
        price = Field()
        tags = Field()

    fixture = FIXTURES["dedup_redis_item"]
    r, ns = await redis_ns(fixture)
    pipe = object.__new__(
        RedisDedupPipeline
    )  # 只用指纹与 Redis 读取，不经 crawler 初始化
    pipe.redis_client = r
    pipe.redis_key = RedisKeyManager(ns.project, ns.spider).get_item_fingerprint_key()
    pipe.logger = SimpleNamespace(error=print, debug=lambda *a, **k: None)
    assert pipe.redis_key == ns.key("dedup:item")

    problems = []
    for p in fixture["probes"]:
        fp = pipe._generate_item_fingerprint(CompatItem(**p["item"]))
        if fp != p["fingerprint_1_7_5"]:
            problems.append(
                f"{p['item']} 指纹: 1.8 {fp}，1.7.5 {p['fingerprint_1_7_5']}"
            )
        dup = await pipe._check_fingerprint_exists(fp)
        if dup != p["expected_duplicate"]:
            problems.append(
                f"{p['item']} 判重: 实际 {dup}，期望 {p['expected_duplicate']}"
            )
    assert not problems, "\n".join(problems)


def _crawler(settings: dict):
    from crawlo.settings.setting_manager import SettingManager

    return SimpleNamespace(settings=SettingManager(settings), stats=None, spider=None)


def test_dedup_memory_file(tmp_path):
    from crawlo.filters.memory_filter import MemoryFileFilter

    fixture = FIXTURES["dedup_memory_file"]
    shutil.copy(FIXTURE_DIR / fixture["file"], tmp_path / "request_fingerprints.txt")
    filt = MemoryFileFilter(_crawler({"REQUEST_DIR": str(tmp_path)}))
    try:
        problems = _fingerprint_problems(filt, fixture["probes"])
        for p in fixture["probes"]:
            # 用 "指纹 in 过滤器" 判断：requested() 对新请求会触发 DeprecationWarning（QUE-B18）
            dup = str(filt._get_fingerprint(probe_request(p))) in filt
            if dup != p["expected_duplicate"]:
                problems.append(
                    f"{p['url']} 判重: 实际 {dup}，期望 {p['expected_duplicate']}"
                )
    finally:
        filt.close()
    assert not problems, "\n".join(problems)


# ---------------------------------------------------------------------------
# 检查点
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["checkpoint_json", "checkpoint_sqlite"])
async def test_checkpoint(name, tmp_path, spider):
    from crawlo.checkpoint import CheckpointManager
    from crawlo.filters.memory_filter import MemoryFilter

    fixture = FIXTURES[name]
    src = FIXTURE_DIR / fixture["file"]
    dst_dir = tmp_path / fixture["source_project"]
    dst_dir.mkdir()
    shutil.copy(src, dst_dir / src.name)

    crawler = _crawler(
        {
            "CHECKPOINT_ENABLED": True,
            "CHECKPOINT_STORAGE": fixture["checkpoint_storage"],
            "CHECKPOINT_DIR": str(tmp_path),
            "PROJECT_NAME": fixture["source_project"],
        }
    )
    mgr = CheckpointManager(fixture["source_spider"], crawler.settings)
    assert await mgr.has_checkpoint()
    data = await mgr.load()
    assert data is not None

    restored = [mgr.restore_request(d, spider) for d in data["requests"]]
    assert_requests(restored, fixture, spider, ordered=False)

    dupe = MemoryFilter(crawler)
    try:
        scheduler = SimpleNamespace(dupe_filter=dupe)
        assert mgr.restore_fingerprints(data["fingerprints"], scheduler)
        problems = _fingerprint_problems(dupe, fixture["probes"])
        for p in fixture["probes"]:
            dup = await dupe.requested_async(probe_request(p))
            if dup != p["expected_duplicate"]:
                problems.append(
                    f"{p['url']} 判重: 实际 {dup}，期望 {p['expected_duplicate']}"
                )
        assert not problems, "\n".join(problems)
    finally:
        dupe.close()
