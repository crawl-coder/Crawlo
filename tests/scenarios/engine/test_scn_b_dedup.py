"""SCN-B 去重：参数顺序 / fragment / 大小写、dont_filter、POST body 参与指纹、内存与 Redis 去重、
跨运行保留（Redis）。``crawlo run`` 的 ``--fresh`` / ``--mode standalone`` 与 FILTER_DEBUG 见 test_scn_b_cli.py
（FILTER_DEBUG 放在子进程验证：日志配置是进程级的，同一进程中后续爬取的 LOG_FILE / LOG_LEVEL 只部分生效）。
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


def _filtered(result):
    return result.stat("MemoryFilter/filtered_count", 0) + result.stat(
        "AioRedisFilter/filtered_count", 0
    )


def _run_requests(site, legacy, queue_backend, build, extra=None):
    """build(tag) -> [Request, ...]：全部作为种子产出，返回 (tag, result)"""
    tag = unique("dd")

    class S(Spider):
        name = unique("dd")

        def start_requests(self):
            yield from build(tag)

        def parse(self, response):
            pass

    r = run_crawl(S, make_settings(legacy, {**queue_backend, **(extra or {})}))
    assert r.reason == "finished"
    assert_clean(r)
    return tag, r


def test_url_canonicalization(site, legacy_engine, queue_backend):
    """查询参数顺序、fragment、scheme / 主机名大小写、params 与查询串等价 → 只抓一次；路径大小写不同 → 各抓一次"""

    def build(tag):
        base = site.url(tag, "Page")
        yield Request(base + "?a=1&b=2")
        yield Request(base + "?b=2&a=1")
        yield Request(base + "?a=1&b=2#frag")
        yield Request(base.replace("http://127.0.0.1", "HTTP://127.0.0.1") + "?a=1&b=2")
        yield Request(base, params={"a": 1, "b": 2})
        yield Request(site.url(tag, "page") + "?a=1&b=2")  # 路径大小写不同

    tag, r = _run_requests(site, legacy_engine, queue_backend, build)
    paths = sorted(site.paths(tag))
    assert paths == ["Page", "page"], paths
    assert _filtered(r) == 4


def test_localhost_vs_ip_are_distinct(site, legacy_engine):
    """localhost 与 127.0.0.1 是不同的 URL（不做 DNS 归并）→ 各抓一次"""

    def build(tag):
        yield Request(site.url(tag, "x"))
        yield Request(site.url(tag, "x", host="localhost"))

    tag, r = _run_requests(site, legacy_engine, {}, build)
    assert sorted(h.host for h in site.hits(tag)) == ["127.0.0.1", "localhost"]


def test_dont_filter(site, legacy_engine, queue_backend):
    """dont_filter=True 的请求不经去重：同 URL 3 次 dont_filter + 2 次普通 → 抓 4 次（普通的第二次被过滤）"""

    def build(tag):
        url = site.url(tag, "same")
        for _ in range(3):
            yield Request(url, dont_filter=True)
        yield Request(url)
        yield Request(url)

    tag, r = _run_requests(site, legacy_engine, queue_backend, build)
    assert site.count(tag) == 4
    assert _filtered(r) == 1


def test_post_body_in_fingerprint(site, legacy_engine, queue_backend):
    """POST：body 不同 → 各抓一次；body 相同 → 去重；同 URL 的 GET 与 POST 不同"""

    def build(tag):
        url = site.url(tag, "api")
        yield Request(url, method="POST", body=b"a=1")
        yield Request(url, method="POST", body=b"a=2")
        yield Request(url, method="POST", body=b"a=1")
        yield Request(url, method="POST", json_body={"k": "v"})
        yield Request(url, method="POST", json_body={"k": "v"})
        yield Request(url)

    tag, r = _run_requests(site, legacy_engine, queue_backend, build)
    hits = site.hits(tag)
    bodies = sorted((h.method, h.body) for h in hits)
    assert len(hits) == 4, bodies
    assert ("GET", b"") in bodies
    assert ("POST", b"a=1") in bodies and ("POST", b"a=2") in bodies
    assert _filtered(r) == 2


def test_form_data_key_order(site, legacy_engine):
    """form_data 键顺序不同、内容相同：当前实现按序列化后的 body 计算指纹，视为两个请求（观察项 SCN-B-OBS-2）"""

    def build(tag):
        url = site.url(tag, "form")
        yield Request(url, method="POST", form_data={"a": "1", "b": "2"})
        yield Request(url, method="POST", form_data={"b": "2", "a": "1"})

    tag, r = _run_requests(site, legacy_engine, {}, build)
    assert site.count(tag) == 2


@pytest.mark.filterwarnings("ignore:爬虫名称")  # 有意用同名爬虫运行两次
def test_redis_dedup_persists_across_runs(site, legacy_engine, redis_server):
    """Redis 去重（auto / distributed 模式）：同一项目同名爬虫第二次运行，已抓过的 URL 全部被过滤；
    新 URL 照常抓取。内存去重的第二次运行重新抓取全部"""
    project = unique("persist")
    spider_name = unique("persist")
    tag = unique("persist")
    redis_settings = {
        "QUEUE_TYPE": "redis",
        "FILTER_CLASS": "crawlo.filters.aioredis_filter.AioRedisFilter",
        "REDIS_URL": redis_server["url"],
        "PROJECT_NAME": project,
    }

    def spider(urls):
        class S(Spider):
            name = spider_name

            def start_requests(self):
                for u in urls:
                    yield Request(site.url(tag, u))

            def parse(self, response):
                pass

        return S

    r1 = run_crawl(
        spider(["a", "b", "c"]), make_settings(legacy_engine, redis_settings)
    )
    assert r1.reason == "finished" and site.count(tag) == 3
    r2 = run_crawl(
        spider(["a", "b", "c", "d"]), make_settings(legacy_engine, redis_settings)
    )
    assert r2.reason == "finished"
    assert sorted(site.paths(tag)) == ["a", "b", "c", "d"]
    assert r2.stat("AioRedisFilter/filtered_count") == 3
    # 内存去重：每次运行从零开始
    r3 = run_crawl(spider(["a", "b"]), make_settings(legacy_engine))
    assert r3.reason == "finished"
    assert sorted(site.paths(tag)) == ["a", "a", "b", "b", "c", "d"]
    redis_server["client"].delete(*redis_server["client"].keys(f"crawlo:{project}*"))
