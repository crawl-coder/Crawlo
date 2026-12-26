"""SCN-A URL：中文 / 百分号编码 / 空格与特殊字符 / fragment / 超长 URL / IDN 域名（经本地代理）/
非法 URL（无 scheme、不支持的 scheme、空主机）——不崩溃、给出明确错误。"""

from __future__ import annotations

import json

import pytest

from crawlo import Request

from .harness import assert_clean_logs, make_spider, record_measurement, run_crawl

pytestmark = pytest.mark.scenario


def _echo(response):
    try:
        data = json.loads(response.text)
    except ValueError:
        return {"echo": None}
    return {"echo": data}


@pytest.mark.timeout(60)
def test_url_encoding_variants(servers, site, combo):
    base = servers.base
    k = combo.id
    cases = {
        # case: (原始 URL, 服务端应看到的 raw_path 前缀, 解码后的 path)
        "zh": (
            f"{base}/echo/中文路径?q=爬虫&k=zh-{k}",
            "/echo/%E4%B8%AD%E6%96%87",
            "/echo/中文路径",
        ),
        "pct": (
            f"{base}/echo/a%20b?x=%E4%B8%AD&k=pct-{k}",
            "/echo/a%20b?x=%E4%B8%AD",
            "/echo/a b",
        ),
        "space": (
            f"{base}/echo/a b?q=a b&c=x|y&k=space-{k}",
            "/echo/a%20b?q=a%20b",
            "/echo/a b",
        ),
        "frag": (
            f"{base}/echo/frag?k=frag-{k}#section-1",
            "/echo/frag?k=",
            "/echo/frag",
        ),
        "long": (
            f"{base}/echo/long?k=long-{k}&pad={'x' * 7900}",
            "/echo/long?k=",
            "/echo/long",
        ),
    }

    def requests(spider):
        for case, (url, _raw, _path) in cases.items():
            yield Request(url, errback=spider.on_error, meta={"case": case})

    spider = make_spider(f"scn_url_{k}".replace("-", "_"), requests, extract=_echo)
    result = run_crawl(spider, combo)
    seen = {}
    for case, (_url, raw_prefix, path) in cases.items():
        ev = result.one(case)
        assert ev["kind"] == "cb" and ev["status"] == 200, (case, ev)
        echo = ev["echo"]
        seen[case] = echo["raw_path"][:80]
        assert echo["raw_path"].startswith(raw_prefix), (case, echo["raw_path"][:120])
        assert echo["path"] == path, (case, echo["path"])
        assert "#" not in echo["raw_path"], case  # fragment 不发给服务端
    assert "q=%E7%88%AC%E8%99%AB" in result.one("zh")["echo"]["raw_path"]
    assert len(result.one("long")["echo"]["query"]) > 7900
    assert result.close_reason == "finished"
    assert_clean_logs(result)
    record_measurement("url_variants", combo, result, raw_paths=seen)


@pytest.mark.timeout(60)
def test_idn_domain_via_proxy(servers, combo):
    """IDN 域名：框架把主机名转为 punycode（经本地代理观察请求目标，不依赖 DNS）"""

    def requests(spider):
        yield Request(
            "http://例子.测试/路径?q=1",
            proxy=servers.proxy_url,
            errback=spider.on_error,
            meta={"case": "idn"},
        )

    spider = make_spider(
        f"scn_idn_{combo.id}".replace("-", "_"), requests, extract=_echo
    )
    before = len(servers.proxy.snapshot())
    result = run_crawl(spider, combo)
    ev = result.one("idn")
    assert ev["kind"] == "cb" and ev["status"] == 200, ev
    assert ev["echo"]["via"] == "mini-proxy"
    assert "xn--fsqu00a.xn--0zwm56d" in ev["echo"]["target"], ev["echo"]
    assert ev["echo"]["host"].startswith("xn--fsqu00a.xn--0zwm56d"), ev["echo"]
    assert len(servers.proxy.snapshot()) > before
    assert result.close_reason == "finished"
    assert_clean_logs(result)
    record_measurement("idn", combo, result, proxy_target=ev["echo"]["target"])


INVALID_AT_CONSTRUCTION = {
    "no_scheme": "example.com/x",
    "ftp": "ftp://127.0.0.1/x",
    "mailto": "mailto:a@b.c",
    "javascript": "javascript:alert(1)",
    "typo_scheme": "htp://127.0.0.1/x",
    "bad_ipv6": "http://[::1",
    "bad_port": "http://127.0.0.1:99999/",
    "space_host": "http://exa mple.com/",
    "too_long": "http://127.0.0.1:19100/" + "a" * 9000,
}


@pytest.mark.timeout(60)
def test_invalid_urls(servers, site, combo):
    """非法 URL 在 ``Request()`` 构造时抛 ValueError（带明确信息）；构造得出但无法下载的
    （空主机 ``http://``）进入 errback；同一爬虫的正常请求不受影响"""
    base = servers.base
    k = combo.id
    construct_errors = {}

    def requests(spider):
        for case, url in INVALID_AT_CONSTRUCTION.items():
            try:
                Request(url)
            except ValueError as exc:
                construct_errors[case] = str(exc)[:80]
        yield Request("http://", errback=spider.on_error, meta={"case": "empty_host"})
        yield Request(f"{base}/page?k=ok-{k}", meta={"case": "ok"})

    spider = make_spider(f"scn_badurl_{k}".replace("-", "_"), requests)
    result = run_crawl(spider, combo)
    assert set(construct_errors) == set(INVALID_AT_CONSTRUCTION), construct_errors
    for case, msg in construct_errors.items():
        assert msg, case
    ev = result.one("empty_host")
    assert ev["kind"] == "eb", ev
    assert result.one("ok")["status"] == 200
    assert result.close_reason == "finished"
    assert_clean_logs(result)
    record_measurement(
        "invalid_urls",
        combo,
        result,
        empty_host=(ev["exc"], ev["original"], ev["msg"][:120]),
    )


@pytest.mark.timeout(60)
def test_invalid_url_in_callback_and_seeds(servers, site, combo):
    """回调里构造非法 URL：记 spider_exceptions、调用 errback、爬虫正常结束；
    start_requests 里构造非法 URL：种子生成失败，已产出的种子照常完成，关闭原因 error"""
    base = servers.base
    k = combo.id

    def requests(spider):
        yield Request(
            f"{base}/page?k=seed1-{k}", meta={"case": "seed1"}, errback=spider.on_error
        )
        yield Request("example.com/no-scheme")  # 抛 ValueError，生成器终止

    def follow(spider, response):
        if response.meta.get("case") == "seed1":
            yield Request("ftp://127.0.0.1/x")  # 回调中抛 ValueError

    spider = make_spider(
        f"scn_badurl_cb_{k}".replace("-", "_"), requests, on_response=follow
    )
    result = run_crawl(spider, combo)
    assert site.count(f"seed1-{k}") == 1
    errors = result.error_messages()
    record_measurement(
        "invalid_url_seeds_callback",
        combo,
        result,
        errors=[e[:120] for e in errors],
        spider_exceptions=result.stat("spider_exceptions/count"),
    )
    # 两处 ValueError 都以 ERROR 记录、带有明确信息
    assert any("缺少 HTTP(S) scheme" in e for e in errors), errors
    assert any("不安全" in e for e in errors), errors
    # 文档约定：种子生成失败 → 关闭原因 error（两种引擎一致）
    assert result.close_reason == "error"
    if not combo.legacy:
        assert result.stat("spider_exceptions/count") == 1
