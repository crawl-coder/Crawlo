"""SCN-B 回调与错误：callback / errback 抛异常、各种返回形态、start_requests 抛异常 / 为空、
超深跟进链（1 万层）、同一响应产出 1 万个子请求。

``crawlo run`` 下 start_requests 抛异常的退出码见 test_scn_b_cli.py。
"""

import asyncio
import time

import pytest

from crawlo import Item, Request, Spider
from tests.scenarios.engine._scn_b import (
    FAKE_MW,
    assert_clean,
    make_settings,
    run_crawl,
    unique,
)

pytestmark = [pytest.mark.scenario, pytest.mark.timeout(120)]


class CollectPipeline:
    """把 item 收集到类属性（按爬虫名分组）"""

    items = {}

    @classmethod
    def from_crawler(cls, crawler):
        return cls()

    async def process_item(self, item, spider):
        CollectPipeline.items.setdefault(spider.name, []).append(dict(item))
        return item


COLLECT = {f"{__name__}.CollectPipeline": 100}


def _settings(legacy, extra=None):
    return make_settings(
        legacy, {"PIPELINES": COLLECT, "DEFAULT_DEDUP_PIPELINE": None, **(extra or {})}
    )


def test_callback_exception_isolated(site, legacy_engine, queue_backend):
    """一个回调抛异常：其他请求照常处理，关闭原因 finished；新运行时交给 errback 并计 spider_exceptions"""
    tag = unique("cbexc")
    errbacks = []

    class S(Spider):
        name = unique("cbexc")

        def start_requests(self):
            for i in range(6):
                yield Request(site.url(tag, f"p{i}"), errback=self.on_error)

        def parse(self, response):
            if response.url.endswith("p3"):
                raise ValueError("boom in callback")
            yield {"url": response.url}

        def on_error(self, failure):
            errbacks.append(failure)

    r = run_crawl(S, _settings(legacy_engine, queue_backend))
    assert r.reason == "finished"
    assert site.count(tag) == 6
    assert len(CollectPipeline.items[S.name]) == 5
    if not legacy_engine:
        assert r.stat("spider_exceptions/ValueError") == 1
        assert len(errbacks) == 1
    assert_clean(r)


def test_errback_exception_isolated(site, legacy_engine):
    """errback 自身抛异常：只记录日志，不影响其他请求与关闭原因"""
    tag = unique("ebexc")

    class S(Spider):
        name = unique("ebexc")

        def start_requests(self):
            for i in range(4):
                yield Request(site.url(tag, f"ok{i}"))
            # 连接被拒绝 → errback
            yield Request("http://127.0.0.1:9/refused", errback=self.bad_errback)

        def parse(self, response):
            yield {"url": response.url}

        def bad_errback(self, failure):
            raise RuntimeError("boom in errback")

    r = run_crawl(S, _settings(legacy_engine, {"DOWNLOAD_TIMEOUT": 3}))
    assert r.reason == "finished"
    assert len(CollectPipeline.items[S.name]) == 4
    assert_clean(r)


def test_callback_output_shapes(site, legacy_engine, queue_backend):
    """返回 None / 单个 dict / Item / list 混合 / 同步生成器 / 异步生成器 / 协程返回列表 / 非法对象（int、str）"""
    tag = unique("shape")

    class S(Spider):
        name = unique("shape")

        def start_requests(self):
            for kind in (
                "none",
                "dict",
                "item",
                "list",
                "sync_gen",
                "async_gen",
                "coro",
                "bad_int",
                "bad_str",
                "bad_in_gen",
            ):
                yield Request(site.url(tag, kind), callback=getattr(self, f"cb_{kind}"))

        def cb_none(self, response):
            return None

        def cb_dict(self, response):
            return {"kind": "dict"}

        def cb_item(self, response):
            return Item(kind="item")

        def cb_list(self, response):
            return [
                {"kind": "list"},
                Request(site.url(tag, "from_list"), callback=self.cb_none),
                "ignored",
                42,
            ]

        def cb_sync_gen(self, response):
            yield {"kind": "sync_gen"}
            yield Request(site.url(tag, "from_sync_gen"), callback=self.cb_none)

        async def cb_async_gen(self, response):
            await asyncio.sleep(0)
            yield {"kind": "async_gen"}
            yield Request(site.url(tag, "from_async_gen"), callback=self.cb_none)

        async def cb_coro(self, response):
            await asyncio.sleep(0)
            return [{"kind": "coro"}]

        def cb_bad_int(self, response):
            return 42

        def cb_bad_str(self, response):
            return "not an item"

        def cb_bad_in_gen(self, response):
            yield {"kind": "before_bad"}
            yield 42  # 生成器中产出非法对象
            yield {"kind": "after_bad"}

    r = run_crawl(S, _settings(legacy_engine, queue_backend))
    assert r.reason == "finished"
    kinds = sorted(i["kind"] for i in CollectPipeline.items[S.name])
    assert {
        "dict",
        "item",
        "list",
        "sync_gen",
        "async_gen",
        "coro",
        "before_bad",
    } <= set(kinds), kinds
    paths = set(site.paths(tag))
    assert {"from_list", "from_sync_gen", "from_async_gen"} <= paths
    assert_clean(r)
    # 生成器中途产出非法对象：新运行时抛 OutputError 中断该回调（after_bad 不处理）
    print(
        f"\n[SCN-B shapes] legacy={legacy_engine} after_bad 处理={'after_bad' in kinds}"
    )


@pytest.mark.parametrize("mode", ["generator_midway", "plain_function"])
def test_start_requests_raises(site, legacy_engine, mode):
    """start_requests 抛异常：关闭原因 error；已产出的种子照常处理；不挂死"""
    tag = unique("srexc")

    class S(Spider):
        name = unique("srexc")
        closed = []

        if mode == "generator_midway":

            def start_requests(self):
                for i in range(3):
                    yield Request(site.url(tag, f"p{i}"))
                raise RuntimeError("seed boom")

        else:

            def start_requests(self):
                raise RuntimeError("seed boom before first yield")

        def parse(self, response):
            pass

        def spider_closed(self):
            type(self).closed.append(True)

    started = time.monotonic()
    try:
        r = run_crawl(S, _settings(legacy_engine), timeout=30)
        reason = r.reason
        stats_reason = r.stat("reason", None)
    except Exception as e:  # 爬取抛出异常：crawlo run 记为 error（退出码 1）
        reason, stats_reason = f"raised:{type(e).__name__}", None
    assert time.monotonic() - started < 20
    if mode == "generator_midway":
        assert site.count(tag) == 3
        assert reason == "error", reason
    else:
        assert site.count(tag) == 0
        assert reason == "error" or reason.startswith("raised:"), reason
    if mode == "generator_midway":
        assert S.closed, "spider_closed 应被调用"
    print(
        f"\n[SCN-B start_requests raises] legacy={legacy_engine} mode={mode} reason={reason} stats.reason={stats_reason}"
    )


def test_start_requests_plain_raise_calls_spider_closed(site, legacy_engine, request):
    """普通函数 start_requests 立即抛异常：仍应走关闭流程（spider_closed 被调用、关闭原因 error）"""
    if legacy_engine:
        # 新运行时已修复（早期失败走 close_spider(reason="error")），现有引擎仍有此问题
        request.applymarker(
            pytest.mark.xfail(
                strict=True,
                reason="SCN-B-05：现有引擎 start_requests 是普通函数且在返回迭代器前抛异常时，"
                "crawl() 直接抛 RuntimeError，close_spider 未执行：spider_closed 钩子不调用、"
                "统计无 reason；生成器中途抛异常时正常",
            )
        )

    class S(Spider):
        name = unique("srplain")
        closed = []

        def start_requests(self):
            raise RuntimeError("seed boom before first yield")

        def parse(self, response):
            pass

        def spider_closed(self):
            type(self).closed.append(True)

    try:
        run_crawl(S, _settings(legacy_engine), timeout=30)
    except Exception:
        pass
    assert S.closed, "spider_closed 未被调用"


def test_start_requests_empty(site, legacy_engine, queue_backend):
    """start_requests 不产出任何请求：立即以 finished 结束"""

    class S(Spider):
        name = unique("srempty")

        def start_requests(self):
            return iter(())

        def parse(self, response):
            pass

    r = run_crawl(S, _settings(legacy_engine, queue_backend), timeout=30)
    assert r.reason == "finished"
    assert r.elapsed < 10
    assert r.stat("response_received_count", 0) == 0
    assert_clean(r)


def test_spider_without_start_requests_or_urls(site, legacy_engine):
    """没有 start_urls / start_requests 的爬虫：同样立即 finished"""

    class S(Spider):
        name = unique("nourls")

        def parse(self, response):
            pass

    r = run_crawl(S, _settings(legacy_engine), timeout=30)
    assert r.reason == "finished"
    assert r.elapsed < 10


def test_deep_follow_chain_10k(legacy_engine):
    """1 万层跟进链（每个回调产出下一层）：不递归爆栈、不挂死，深度正确累加（不走网络）。

    现有引擎串行链每层约 12ms（空闲轮询节奏，实测 1000 层 12s），1 万层约 2 分钟：只跑 1000 层并记录耗时。
    """
    depth_n = 1_000 if legacy_engine else 10_000
    seen = {"max_depth": 0, "count": 0}

    class S(Spider):
        name = unique("deep")

        def start_requests(self):
            yield Request("http://deep.invalid/0")

        def parse(self, response):
            n = int(response.url.rsplit("/", 1)[-1])
            seen["count"] += 1
            seen["max_depth"] = max(
                seen["max_depth"], response.request.meta.get("depth", 0)
            )
            if n + 1 < depth_n:
                yield Request(f"http://deep.invalid/{n + 1}")

    r = run_crawl(
        S, make_settings(legacy_engine, {"MIDDLEWARES": FAKE_MW}), timeout=110
    )
    print(f"\n[SCN-B deep chain] legacy={legacy_engine} elapsed={r.elapsed:.1f}s")
    assert r.reason == "finished"
    assert seen["count"] == depth_n
    assert seen["max_depth"] == depth_n
    assert_clean(r)


@pytest.mark.parametrize("max_queue", [None, 1000], ids=["qdefault", "q1000"])
def test_one_response_10k_children(legacy_engine, max_queue):
    """同一响应产出 1 万个子请求：全部处理（子请求不受队列上限阻塞 / 不被丢弃），不挂死（不走网络）"""
    n = 10_000
    got = {"children": 0}

    class S(Spider):
        name = unique("fanout")

        def start_requests(self):
            yield Request("http://fan.invalid/root", callback=self.root)

        def root(self, response):
            for i in range(n):
                yield Request(f"http://fan.invalid/c{i}", callback=self.child)

        def child(self, response):
            got["children"] += 1

    extra = {"MIDDLEWARES": FAKE_MW, "CONCURRENCY": 16}
    if max_queue:
        extra["SCHEDULER_MAX_QUEUE_SIZE"] = max_queue
    r = run_crawl(S, make_settings(legacy_engine, extra), timeout=110)
    print(
        f"\n[SCN-B 10k children] legacy={legacy_engine} max_queue={max_queue} "
        f"elapsed={r.elapsed:.1f}s dropped={r.stat('scheduler/enqueue_dropped_count', 0)}"
    )
    assert r.reason == "finished"
    assert got["children"] == n, (
        f"处理 {got['children']}/{n}，丢弃 {r.stat('scheduler/enqueue_dropped_count', 0)}"
    )
    assert_clean(r)
