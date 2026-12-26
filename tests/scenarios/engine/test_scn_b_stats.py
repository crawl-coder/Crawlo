"""SCN-B 统计正确性：请求数 / 响应数 / 条目数 / 重试数 / 过滤数与 mock 站点侧计数一致；
以及同一进程中连续多次爬取（多次 asyncio.run）时统计与去重不串扰。
"""

import pytest

from crawlo import Request, Spider
from tests.scenarios.engine._scn_b import (
    assert_clean,
    make_settings,
    run_crawl,
    unique,
)

pytestmark = [pytest.mark.scenario, pytest.mark.timeout(120)]


def _mixed_spider(site, tag):
    class S(Spider):
        name = unique("stats")

        def start_requests(self):
            for i in range(30):
                yield Request(site.url(tag, f"ok{i}"))
            for i in range(5):
                yield Request(site.url(tag, f"nf{i}", status=404))
            for i in range(4):
                yield Request(site.url(tag, f"err{i}", status=503))
            for i in range(10):  # 重复（被去重过滤）
                yield Request(site.url(tag, f"ok{i}"))

        def parse(self, response):
            if response.status == 200:
                yield {"url": response.url}

    return S


def test_stats_match_site_counts(site, legacy_engine, queue_backend):
    """30 个 200 + 5 个 404 + 4 个 503（MAX_RETRY_TIMES=2 → 每个 3 次）+ 10 个重复：
    站点侧 30+5+12=47 次；统计的响应数 / 重试数 / 过滤数 / 条目数与之一致"""
    tag = unique("stats")
    r = run_crawl(
        _mixed_spider(site, tag),
        make_settings(
            legacy_engine,
            {
                **queue_backend,
                "MAX_RETRY_TIMES": 2,
                "RETRY_HTTP_CODES": [503],
                "RETRY_BACKOFF_BASE": 0.01,
                "RETRY_BACKOFF_MAX": 0.02,
                "DEFAULT_DEDUP_PIPELINE": None,
            },
        ),
    )
    assert r.reason == "finished"
    hits = site.hits(tag)
    assert len(hits) == 47
    filtered = r.stat("MemoryFilter/filtered_count", 0) + r.stat(
        "AioRedisFilter/filtered_count", 0
    )
    summary = {
        "site_hits": len(hits),
        "request_scheduler_count": r.stat("request_scheduler_count"),
        "response_received_count": r.stat("response_received_count"),
        "retry_count": r.stat("retry_count"),
        "filtered": filtered,
        "item_successful_count": r.stat("item_successful_count"),
        "status/404": r.stat("response_status_code/404"),
        "status/503": r.stat("response_status_code/503"),
    }
    print(
        f"\n[SCN-B stats] legacy={legacy_engine} queue={queue_backend['QUEUE_TYPE']} {summary}"
    )
    assert summary["response_received_count"] == 47, summary
    assert summary["retry_count"] == 8, summary
    assert summary["filtered"] == 10, summary
    assert summary["item_successful_count"] == 30, summary
    assert summary["request_scheduler_count"] == 39, summary  # 不含重试副本与被过滤的
    assert summary["status/404"] == 5 and summary["status/503"] == 12, summary
    # STAB-12：结束统计队列积压归零（此前新运行时停在第一个 tick 的值）；
    # HealthCheck 的请求数（入队 + 重试）不小于响应数
    assert r.stat("queue_size", 0) == 0 and r.stat("queue/backlog", 0) == 0, r.stat(
        "queue/backlog"
    )
    assert (
        summary["request_scheduler_count"] + summary["retry_count"]
        == summary["response_received_count"]
    ), summary
    assert_clean(r)


def test_sequential_runs_same_process_redis(site, legacy_engine, redis_server):
    """同一进程连续两次爬取（各自 asyncio.run）、同一 Redis：第二次的去重应正常（不放行重复请求）

    SCN-B-01（1.8.1 STAB-06 修复）：共享 Redis 连接池按事件循环区分，爬取结束时释放。"""
    results = []
    for _ in range(2):
        tag = unique("seq")

        class S(Spider):
            name = unique("seq")
            scn_tag = tag

            def start_requests(self):
                for i in range(20):
                    yield Request(site.url(self.scn_tag, f"p{i}"))

            def parse(self, response):
                for i in range(3):  # 20 个页面产出同样的 3 个子请求 → 去重后只抓 3 次
                    yield Request(site.url(self.scn_tag, f"c{i}"), callback=self.leaf)

            def leaf(self, response):
                pass

        r = run_crawl(
            S,
            make_settings(
                legacy_engine,
                {
                    "QUEUE_TYPE": "redis",
                    "FILTER_CLASS": "crawlo.filters.aioredis_filter.AioRedisFilter",
                    "REDIS_URL": redis_server["url"],
                    "PROJECT_NAME": unique("seq"),
                },
            ),
            close_pools=False,  # 不手动关闭共享池（用户代码不会这样做）
        )
        results.append((r, site.count(tag)))
    # 爬取结束时已释放本循环的共享池，不残留绑定已关闭循环的池
    from crawlo.utils.app_state import runtime_state

    assert not runtime_state().connection_pools
    for r, count in results:
        assert r.stat("AioRedisFilter/dedup_bypassed_count", 0) == 0, r.stats
        assert count == 23
