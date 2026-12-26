"""SCN-B 并发与限速：CONCURRENCY 上限、DOWNLOAD_DELAY / RANDOM_RANGE / DOWNLOAD_DELAY_OVERRIDES、
按域名槽位并行、CONCURRENCY_PER_DOMAIN、LIMITER_MAX_WAITING、热点域名不堵住其他域名。

"域名"用 ``meta['download_slot']`` 构造（两种引擎的限流都按它取域名），mock 站点按 ``?slot=`` 统计各槽位峰值。
"""

import time

import pytest

from crawlo import Request, Spider
from tests.scenarios.engine._scn_b import (
    assert_clean,
    make_settings,
    run_crawl,
    unique,
)

pytestmark = [pytest.mark.scenario, pytest.mark.timeout(120)]


def _spider(urls_and_slots, record=None):
    """按 (url, slot) 列表产出种子；slot 为 None 时不设 download_slot"""

    class S(Spider):
        name = unique("conc")

        def start_requests(self):
            for url, slot in urls_and_slots:
                meta = {"download_slot": slot} if slot else {}
                yield Request(url, meta=meta, dont_filter=True)

        def parse(self, response):
            if record is not None:
                record.append(
                    (response.request.meta.get("download_slot"), time.monotonic())
                )

    return S


def _starts(site, tag, slot=None):
    hits = [h for h in site.hits(tag) if slot is None or h.query.get("slot") == slot]
    return sorted(h.start for h in hits)


def _gaps(starts):
    return [b - a for a, b in zip(starts, starts[1:])]


@pytest.mark.parametrize("concurrency", [1, 4, 16])
def test_concurrency_cap_is_respected(site, legacy_engine, concurrency):
    """站点侧观测到的同时在途请求峰值不超过 CONCURRENCY，且确实能并行到接近上限"""
    tag = unique("cap")
    n = concurrency * 6
    urls = [(site.url(tag, f"p{i}", sleep=0.15), None) for i in range(n)]
    r = run_crawl(
        _spider(urls), make_settings(legacy_engine, {"CONCURRENCY": concurrency})
    )
    assert r.reason == "finished"
    assert site.count(tag) == n
    peak = site.peak(tag)
    assert peak <= concurrency, f"峰值 {peak} 超过 CONCURRENCY={concurrency}"
    assert peak >= max(1, concurrency - 1), f"峰值 {peak} 远低于上限"
    assert_clean(r)


@pytest.mark.parametrize(
    "legacy_engine",
    [
        pytest.param(
            False,
            id="runtime",
            marks=pytest.mark.xfail(
                strict=True,
                reason="SCN-B-02（= EXT-API-06，已登记 1.8.2）：新运行时 max_concurrent_seen 统计请求任务数，"
                "超过 CONCURRENCY（实际下载峰值不超）",
            ),
        ),
        pytest.param(True, id="legacy"),
    ],
)
def test_max_concurrent_seen_stat_within_limit(site, legacy_engine):
    """统计 max_concurrent_seen 不应超过 CONCURRENCY（站点侧实际峰值不超过上限）"""
    tag = unique("seen")
    urls = [(site.url(tag, f"p{i}", sleep=0.05), None) for i in range(60)]
    r = run_crawl(_spider(urls), make_settings(legacy_engine, {"CONCURRENCY": 4}))
    assert r.reason == "finished"
    assert site.peak(tag) <= 4
    seen = r.stat("max_concurrent_seen", 0)
    assert seen <= 4, (
        f"max_concurrent_seen={seen}, utilization={r.stat('concurrency_utilization')}"
    )


def test_download_delay_same_domain(site, legacy_engine):
    """DOWNLOAD_DELAY=0.2、无随机：同域名相邻两次请求开始间隔 ≥ 0.2s（容差 20ms）"""
    tag = unique("delay")
    urls = [(site.url(tag, f"p{i}"), None) for i in range(6)]
    r = run_crawl(
        _spider(urls),
        make_settings(
            legacy_engine,
            {"DOWNLOAD_DELAY": 0.2, "RANDOMNESS": False, "CONCURRENCY": 8},
        ),
    )
    assert r.reason == "finished"
    gaps = _gaps(_starts(site, tag))
    assert len(gaps) == 5
    assert min(gaps) >= 0.18, f"间隔 {gaps}"
    assert max(gaps) < 0.6, f"间隔过大 {gaps}"


def test_random_range_bounds(site, legacy_engine):
    """RANDOMNESS + RANDOM_RANGE=[1.0, 2.0]、DOWNLOAD_DELAY=0.1：间隔落在 [0.1, 0.2]（容差）且有抖动"""
    tag = unique("rand")
    urls = [(site.url(tag, f"p{i}"), None) for i in range(12)]
    r = run_crawl(
        _spider(urls),
        make_settings(
            legacy_engine,
            {"DOWNLOAD_DELAY": 0.1, "RANDOMNESS": True, "RANDOM_RANGE": [1.0, 2.0]},
        ),
    )
    assert r.reason == "finished"
    gaps = _gaps(_starts(site, tag))
    assert min(gaps) >= 0.09, gaps
    assert max(gaps) <= 0.3, gaps
    assert max(gaps) - min(gaps) > 0.01, f"没有随机抖动: {gaps}"


def test_delay_overrides_exact_and_wildcard(site, legacy_engine):
    """DOWNLOAD_DELAY_OVERRIDES：精确域名 0、通配 *.slow.example.com 0.25（匹配子域与自身），
    不匹配 badslow.example.com（走默认 0.05）"""
    tag = unique("ovr")
    slots = {
        "api.example.com": 0.0,
        "a.slow.example.com": 0.25,
        "slow.example.com": 0.25,
        "badslow.example.com": 0.05,
    }
    urls = [
        (site.url(tag, f"{slot}/{i}", slot=slot), slot)
        for slot in slots
        for i in range(4)
    ]
    r = run_crawl(
        _spider(urls),
        make_settings(
            legacy_engine,
            {
                "DOWNLOAD_DELAY": 0.05,
                "RANDOMNESS": False,
                "CONCURRENCY": 16,
                "DOWNLOAD_DELAY_OVERRIDES": {
                    "api.example.com": 0,
                    "*.slow.example.com": 0.25,
                    "*.example.com": 0.05,
                },
            },
        ),
    )
    assert r.reason == "finished"
    assert site.count(tag) == 16
    for slot, delay in slots.items():
        gaps = _gaps(_starts(site, tag, slot))
        assert min(gaps) >= delay - 0.02, (slot, gaps)
        if delay == 0:
            assert max(gaps) < 0.1, (slot, gaps)
        else:
            assert max(gaps) < delay + 0.3, (slot, gaps)


def test_domains_run_in_parallel(site, legacy_engine):
    """两个域名各 4 个请求、DOWNLOAD_DELAY=0.3：按域名槽位并行，总耗时≈单域名的 0.9s，而非串行 2.1s"""
    tag = unique("par")
    urls = []
    for i in range(4):
        for slot in ("d1", "d2"):
            urls.append((site.url(tag, f"{slot}/{i}", slot=slot), slot))
    r = run_crawl(
        _spider(urls),
        make_settings(legacy_engine, {"DOWNLOAD_DELAY": 0.3, "RANDOMNESS": False}),
    )
    assert r.reason == "finished"
    d1, d2 = _starts(site, tag, "d1"), _starts(site, tag, "d2")
    span = max(d1[-1], d2[-1]) - min(d1[0], d2[0])
    assert span < 1.5, f"两个域名没有并行：总跨度 {span:.2f}s"
    assert abs(d1[0] - d2[0]) < 0.25


def test_concurrency_per_domain(site, legacy_engine):
    """CONCURRENCY_PER_DOMAIN=2、CONCURRENCY=8：新运行时每个槽位峰值 ≤ 2，全局可到 4；
    现有引擎文档写明不读取本项（峰值只受 CONCURRENCY 限制）"""
    tag = unique("pdom")
    urls = [
        (site.url(tag, f"{slot}/{i}", slot=slot, sleep=0.15), slot)
        for i in range(8)
        for slot in ("x", "y")
    ]
    r = run_crawl(
        _spider(urls),
        make_settings(legacy_engine, {"CONCURRENCY": 8, "CONCURRENCY_PER_DOMAIN": 2}),
    )
    assert r.reason == "finished"
    peaks = site.slot_peak(tag)
    if legacy_engine:
        assert site.peak(tag) <= 8
    else:
        assert peaks["x"] <= 2 and peaks["y"] <= 2, peaks
        assert site.peak(tag) >= 3, f"两个域名应可同时在途：{peaks}"


def test_limiter_max_waiting_bounds_prefetch(site, legacy_engine):
    """LIMITER_MAX_WAITING=6：新运行时已出队未开始下载的请求数（Limiter.waiting）不超过
    max(6, 2×CONCURRENCY)；对照 LIMITER_MAX_WAITING=1000 时会预取更多。现有引擎不读取本项（只验证完成）"""

    def run(max_waiting):
        tag = unique("lmw")
        observed = []

        class S(Spider):
            name = unique("lmw")

            def start_requests(self):
                for i in range(40):
                    slot = f"s{i % 20}"
                    yield Request(
                        site.url(tag, f"{slot}/{i}", slot=slot),
                        meta={"download_slot": slot},
                    )

            def parse(self, response):
                limiter = getattr(self.crawler.engine, "limiter", None)
                if limiter is not None:
                    observed.append(limiter.waiting)

        r = run_crawl(
            S,
            make_settings(
                legacy_engine,
                {
                    "CONCURRENCY": 2,
                    "LIMITER_MAX_WAITING": max_waiting,
                    "DOWNLOAD_DELAY": 0.4,
                    "RANDOMNESS": False,
                },
            ),
        )
        assert r.reason == "finished"
        assert site.count(tag) == 40
        return max(observed) if observed else 0

    small = run(6)
    if legacy_engine:
        return
    big = run(1000)
    assert small <= 6, f"LIMITER_MAX_WAITING=6 时等待数峰值 {small}"
    assert big > small, (small, big)


def test_hot_domain_does_not_block_others(site, legacy_engine, queue_backend):
    """热点域名（200 个请求、间隔 0.2s）排在队列前面，冷门域名的 5 个请求应在几秒内完成。

    新运行时 + 内存队列：按域名出队跳过饱和域名，冷门域名几乎立即完成。
    Redis ZSET 队列不支持按域名出队（文档 concurrency.md 第 4 节"已知局限"），只验证结束与计数；
    现有引擎的 DownloadDelayMiddleware 占槽睡眠（文档写明），同样只验证结束与计数。
    """
    tag = unique("hot")
    cold_done = []

    class S(Spider):
        name = unique("hot")

        def start_requests(self):
            for i in range(200):
                yield Request(
                    site.url(tag, f"hot/{i}", slot="hot"), meta={"download_slot": "hot"}
                )
            for i in range(5):
                yield Request(
                    site.url(tag, f"cold/{i}", slot="cold"),
                    meta={"download_slot": "cold"},
                    callback=self.cold,
                )

        def parse(self, response):
            pass

        def cold(self, response):
            cold_done.append(time.monotonic())

    started = time.monotonic()
    settings = make_settings(
        legacy_engine,
        {
            **queue_backend,
            "CONCURRENCY": 4,
            "DOWNLOAD_DELAY": 0.2,
            "RANDOMNESS": False,
        },
    )

    # 冷门域名完成后不必等热点域名跑完（200×0.2s=40s）：完成 5 个冷门请求即停止
    class Stopper(S):
        name = unique("hot")

        def cold(self, response):
            super().cold(response)
            if len(cold_done) == 5:
                self.crawler.engine.request_stop("shutdown")

    if not legacy_engine and queue_backend["QUEUE_TYPE"] == "memory":
        r = run_crawl(Stopper, settings, timeout=60)
        assert len(cold_done) == 5
        assert cold_done[-1] - started < 5, (
            f"冷门域名被热点域名堵住 {cold_done[-1] - started:.1f}s"
        )
    else:
        # 只验证不挂死、计数正确：缩小热点数量
        S.start_requests = lambda self: iter(
            [
                Request(
                    site.url(tag, f"hot/{i}", slot="hot"), meta={"download_slot": "hot"}
                )
                for i in range(15)
            ]
            + [
                Request(
                    site.url(tag, f"cold/{i}", slot="cold"),
                    meta={"download_slot": "cold"},
                    callback=self.cold,
                )
                for i in range(5)
            ]
        )
        r = run_crawl(S, settings, timeout=60)
        assert r.reason == "finished"
        assert len(cold_done) == 5
    assert_clean(r)
