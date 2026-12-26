"""SCN-B 调度：priority 与 DEPTH_PRIORITY 出队顺序、DEPTH_LIMIT、种子水位、队列上限与 ENQUEUE_FULL_POLICY、
10 万个种子（懒加载、内存与耗时）。

出队顺序类用例用 CONCURRENCY=1，并由一个"闸门"请求（站点侧 sleep）占住唯一的槽，
其间所有待测请求入队，闸门结束后观察站点收到请求的顺序。
"""

import time

import pytest

from crawlo import Request, Spider
from tests.scenarios.engine._scn_b import (
    FAKE_MW,
    RssSampler,
    assert_clean,
    make_settings,
    run_crawl,
    unique,
)

pytestmark = [pytest.mark.scenario, pytest.mark.timeout(180)]


def _order_settings(legacy, queue_backend, **extra):
    return make_settings(legacy, {**queue_backend, "CONCURRENCY": 1, **extra})


def test_priority_order(site, legacy_engine, queue_backend):
    """priority 数值越大越先出队（同一批入队后，按优先级降序到达站点）"""
    tag = unique("prio")
    prios = [0, 50, -10, 100, 10, -50, 30, 70, -100, 5]

    class S(Spider):
        name = unique("prio")

        def start_requests(self):
            yield Request(site.url(tag, "root"), callback=self.root)

        def root(self, response):
            # 闸门先占住唯一的并发槽
            yield Request(
                site.url(tag, "gate", sleep=0.6), priority=1000, callback=self.noop
            )
            for p in prios:
                yield Request(site.url(tag, f"p{p}"), priority=p, callback=self.noop)

        def noop(self, response):
            pass

    r = run_crawl(S, _order_settings(legacy_engine, queue_backend))
    assert r.reason == "finished"
    paths = site.paths(tag)
    assert paths[:2] == ["root", "gate"], paths
    got = [int(p[1:]) for p in paths[2:]]
    # 闸门下载期间派发器可预取至多 2×CONCURRENCY=2 个请求进入等待（Redis 入队有 I/O，
    # 预取会发生在其余请求入队之前），其余请求必须严格按优先级降序
    assert sorted(got) == sorted(prios)
    if legacy_engine and queue_backend["QUEUE_TYPE"] == "redis":
        # 现有引擎在并发槽被占时仍持续出队（Redis 入队有 I/O，子请求边入队边被取走），
        # 取走的请求在引擎内按 FIFO 等槽，优先级只在"同时在队列中"的请求之间生效。
        # 记录为观察项 SCN-B-OBS-1（旧引擎只修缺陷，不调整）
        return
    rest = got[2:]
    assert rest == sorted(rest, reverse=True), (
        got,
        [(h.path, round(h.start, 3)) for h in site.hits(tag)],
    )
    assert_clean(r)


@pytest.mark.parametrize("depth_priority", [1, -1])
def test_depth_priority_dfs_bfs(site, legacy_engine, queue_backend, depth_priority):
    """DEPTH_PRIORITY=1 深度优先（子请求先于剩余的同层兄弟）；-1 广度优先（同层先完）。

    第一层 30 个请求（多于现有引擎每批出队的 10 个与新运行时的预取窗口），每个产出 2 个第二层请求。
    第一层页面站点侧 sleep 20ms，保证回调产出的子请求在剩余兄弟出队前入队（Redis 入队有 I/O）。
    """
    tag = unique("depth")
    n1 = 30

    class S(Spider):
        name = unique("depth")

        def start_requests(self):
            yield Request(site.url(tag, "root"), callback=self.level1)

        def level1(self, response):
            yield Request(
                site.url(tag, "gate", sleep=0.5), priority=1000, callback=self.noop
            )
            for i in range(n1):
                yield Request(
                    site.url(tag, f"L1_{i}", sleep=0.02), callback=self.level2
                )

        def level2(self, response):
            name = response.url.rsplit("/", 1)[-1].split("?")[0]
            for j in range(2):
                yield Request(site.url(tag, f"L2_{name[3:]}_{j}"), callback=self.noop)

        def noop(self, response):
            pass

    r = run_crawl(
        S, _order_settings(legacy_engine, queue_backend, DEPTH_PRIORITY=depth_priority)
    )
    assert r.reason == "finished"
    paths = [p for p in site.paths(tag) if p not in ("root", "gate")]
    assert len(paths) == n1 * 3, paths
    first_l2 = next(i for i, p in enumerate(paths) if p.startswith("L2"))
    last_l1 = max(i for i, p in enumerate(paths) if p.startswith("L1"))
    if depth_priority > 0:
        assert first_l2 < last_l1 - 10, f"深度优先：第二层应远早于第一层结束 {paths}"
    else:
        assert first_l2 > last_l1, f"广度优先：第一层应全部先完成 {paths}"
    assert_clean(r)


def test_depth_limit_setting_not_supported(site, legacy_engine):
    """DEPTH_LIMIT：Crawlo 没有这个配置项（Scrapy 有）。设置后不生效，链式跟进照常进行；
    SETTINGS_VALIDATION='strict' 时应作为未知配置项报错（见 test_scn_b_config）"""
    tag = unique("dlim")

    class S(Spider):
        name = unique("dlim")

        def start_requests(self):
            yield Request(site.url(tag, "0"))

        def parse(self, response):
            n = int(response.url.rsplit("/", 1)[-1])
            if n < 6:
                yield Request(site.url(tag, str(n + 1)))

    r = run_crawl(S, make_settings(legacy_engine, {"DEPTH_LIMIT": 2}))
    assert r.reason == "finished"
    assert site.count(tag) == 7  # 不受 DEPTH_LIMIT 影响


def test_depth_meta_propagation(site, legacy_engine, queue_backend):
    """meta['depth']：种子为 1（入队时补），每跟进一层 +1"""
    tag = unique("dmeta")
    depths = {}

    class S(Spider):
        name = unique("dmeta")

        def start_requests(self):
            yield Request(site.url(tag, "0"))

        def parse(self, response):
            n = int(response.url.rsplit("/", 1)[-1])
            depths[n] = response.request.meta.get("depth")
            if n < 4:
                yield Request(site.url(tag, str(n + 1)))

    r = run_crawl(S, make_settings(legacy_engine, queue_backend))
    assert r.reason == "finished"
    assert depths == {0: 1, 1: 2, 2: 3, 3: 4, 4: 5}, depths


def test_seed_watermark_interleaves_children(site, legacy_engine, queue_backend):
    """种子水位：SCHEDULER_MAX_QUEUE_SIZE=20、SEED_QUEUE_WATERMARK=0.5 → 队列中种子不超过 10 个，
    子请求（DEPTH_PRIORITY=1 优先）与种子交错，第一个子请求远早于最后一个种子被抓取。
    新运行时断言交错；现有引擎有自己的生成水位，只验证计数与生成器未被一次性展开"""
    tag = unique("wm")
    generated = []
    max_ahead = []

    class S(Spider):
        name = unique("wm")

        def start_requests(self):
            for i in range(200):
                generated.append(i)
                yield Request(site.url(tag, f"s{i}"))

        def parse(self, response):
            max_ahead.append(
                len(generated) - len([p for p in site.paths(tag) if p.startswith("s")])
            )
            name = response.url.rsplit("/", 1)[-1]
            yield Request(site.url(tag, f"c{name[1:]}"), callback=self.child)

        def child(self, response):
            pass

    r = run_crawl(
        S,
        make_settings(
            legacy_engine,
            {
                **queue_backend,
                "CONCURRENCY": 4,
                "SCHEDULER_MAX_QUEUE_SIZE": 20,
                "SEED_QUEUE_WATERMARK": 0.5,
            },
        ),
    )
    assert r.reason == "finished"
    paths = site.paths(tag)
    assert len(paths) == 400
    first_child = next(i for i, p in enumerate(paths) if p.startswith("c"))
    last_seed = max(i for i, p in enumerate(paths) if p.startswith("s"))
    assert first_child < 50, f"第一个子请求在第 {first_child} 位"
    assert last_seed > 300, f"最后一个种子在第 {last_seed} 位，说明种子被提前灌入"
    # 生成器懒加载：任一时刻"已生成未抓取"的种子数有上界
    assert max(max_ahead) <= 60, f"已生成未抓取的种子最多 {max(max_ahead)}"
    assert_clean(r)


@pytest.mark.parametrize("policy", ["block", "drop_with_counter", "raise"])
def test_queue_full_policy_seeds_not_lost(site, legacy_engine, queue_backend, policy):
    """SCHEDULER_MAX_QUEUE_SIZE=5：种子入队遵守上限（等待），各 ENQUEUE_FULL_POLICY 下都不应丢种子"""
    tag = unique("full")

    class S(Spider):
        name = unique("full")

        def start_requests(self):
            for i in range(60):
                yield Request(site.url(tag, f"s{i}", sleep=0.01))

        def parse(self, response):
            pass

    r = run_crawl(
        S,
        make_settings(
            legacy_engine,
            {
                **queue_backend,
                "CONCURRENCY": 2,
                "SCHEDULER_MAX_QUEUE_SIZE": 5,
                "ENQUEUE_FULL_POLICY": policy,
                "ENQUEUE_DROP_TIMEOUT": 2.0,
                "ENQUEUE_BLOCK_TIMEOUT": 10,
            },
        ),
    )
    assert r.reason == "finished"
    assert site.count(tag) == 60
    assert r.stat("scheduler/enqueue_dropped_count", 0) == 0
    assert_clean(r)


@pytest.mark.parametrize("policy", ["block", "drop_with_counter", "raise"])
def test_queue_full_policy_children_burst(site, legacy_engine, queue_backend, policy):
    """一个响应产出 60 个子请求、SCHEDULER_MAX_QUEUE_SIZE=5、ENQUEUE_DROP_TIMEOUT=0.3：
    新运行时文档：子请求不受队列上限阻塞（超过 2 倍上限 WARNING 一次）→ 应全部抓取。
    记录丢弃计数；子请求被丢弃即为数据丢失。"""
    tag = unique("burst")

    class S(Spider):
        name = unique("burst")

        def start_requests(self):
            yield Request(site.url(tag, "root"), callback=self.root)

        def root(self, response):
            for i in range(60):
                yield Request(site.url(tag, f"c{i}", sleep=0.02), callback=self.noop)

        def noop(self, response):
            pass

    r = run_crawl(
        S,
        make_settings(
            legacy_engine,
            {
                **queue_backend,
                "CONCURRENCY": 2,
                "SCHEDULER_MAX_QUEUE_SIZE": 5,
                "ENQUEUE_FULL_POLICY": policy,
                "ENQUEUE_DROP_TIMEOUT": 0.3,
                "ENQUEUE_BLOCK_TIMEOUT": 10,
            },
        ),
    )
    assert r.reason == "finished"
    dropped = r.stat("scheduler/enqueue_dropped_count", 0)
    assert site.count(tag) == 61, (
        f"抓取 {site.count(tag) - 1}/60 个子请求，丢弃计数 {dropped}"
    )
    assert_clean(r)


@pytest.mark.parametrize("max_queue", [2000, None], ids=["q2000", "qdefault"])
def test_100k_seeds_lazy_generator(legacy_engine, max_queue):
    """10 万个种子（不走网络：FakeResponseMiddleware 直接构造响应）：
    - 生成器懒加载：任一时刻已生成未处理的种子数 ≤ 队列上限 × 水位 + 窗口；
    - 全部处理完成、耗时与 RSS 增长在合理范围（记录实测值）。"""
    n = 100_000
    state = {"generated": 0, "parsed": 0, "max_ahead": 0}

    class S(Spider):
        name = unique("seeds100k")

        def start_requests(self):
            for i in range(n):
                state["generated"] += 1
                yield Request(f"http://seed.invalid/{i}")

        def parse(self, response):
            state["parsed"] += 1
            ahead = state["generated"] - state["parsed"]
            if ahead > state["max_ahead"]:
                state["max_ahead"] = ahead

    settings = make_settings(
        legacy_engine,
        {
            "CONCURRENCY": 32,
            "MIDDLEWARES": FAKE_MW,
            "SEED_QUEUE_WATERMARK": 0.5,
            **({"SCHEDULER_MAX_QUEUE_SIZE": max_queue} if max_queue else {}),
        },
    )
    # 默认队列上限 50000 × 水位 0.5：最多提前生成约 25000 个种子
    ahead_limit = 5000 if max_queue else 26000
    with RssSampler() as rss:
        started = time.monotonic()
        r = run_crawl(S, settings, timeout=170)
        elapsed = time.monotonic() - started
    print(
        f"\n[SCN-B 100k seeds] legacy={legacy_engine} elapsed={elapsed:.1f}s "
        f"rate={n / elapsed:.0f}/s rss_base={rss.base:.0f}MB peak_growth={rss.growth:.0f}MB "
        f"max_ahead={state['max_ahead']}"
    )
    assert r.reason == "finished"
    assert state["parsed"] == n
    assert r.stat("response_received_count") == n
    assert state["max_ahead"] <= ahead_limit, (
        f"已生成未处理的种子最多 {state['max_ahead']}"
    )
    assert rss.growth < 400, f"RSS 增长 {rss.growth:.0f}MB"
    assert_clean(r)


@pytest.mark.parametrize("filter_kind", ["memory", "redis"])
def test_multi_spider_shared_process_redis_queue_isolated(
    site, legacy_engine, redis_server, filter_kind
):
    """同一 CrawlerProcess 里多个没有 custom_settings 的爬虫共用 Redis 队列：每个爬虫只处理
    自己的请求、一个不丢（之前共享同一个 settings 对象，调度器写入的 SPIDER_NAME 被后启动的爬虫
    覆盖，队列键 / 去重键串到别的爬虫：结果 6/21/33 且错配，旧引擎 20/20/20）"""
    import asyncio

    from crawlo.crawler import CrawlerProcess
    from crawlo.settings.setting_manager import SettingManager
    from crawlo.utils.redis import close_all_pools

    tag = unique("multi")
    n = 30
    got = []

    def mk(nm):
        class S(Spider):
            name = nm

            def start_requests(self):
                for i in range(n):
                    yield Request(site.url(tag, str(i)), meta={"origin": nm})

            def parse(self, response):
                got.append((self.name, response.meta.get("origin")))

        return S

    names = [unique("alpha"), unique("beta"), unique("gamma")]
    spiders = [mk(nm) for nm in names]
    project = unique("multi")
    extra = {
        "QUEUE_TYPE": "redis",
        "REDIS_URL": redis_server["url"],
        "PROJECT_NAME": project,
    }
    if filter_kind == "redis":
        extra["FILTER_CLASS"] = "crawlo.filters.aioredis_filter.AioRedisFilter"
    settings = make_settings(legacy_engine, extra)

    async def go():
        try:
            # 不传 crawl(settings=...)：三个爬虫直接使用进程级配置（缺陷的复现路径）
            return await asyncio.wait_for(
                CrawlerProcess(SettingManager(settings)).crawl(spiders), 120
            )
        finally:
            await close_all_pools()

    results = asyncio.run(go())
    assert all(not isinstance(r, BaseException) for r in results), results
    mismatched = [g for g in got if g[0] != g[1]]
    assert not mismatched, f"请求被别的爬虫处理: {mismatched[:5]}"
    counts = {nm: sum(1 for g in got if g[0] == nm) for nm in names}
    assert counts == dict.fromkeys(names, n), counts
    keys = redis_server["client"].keys(f"crawlo:{project}*")
    if keys:
        redis_server["client"].delete(*keys)
