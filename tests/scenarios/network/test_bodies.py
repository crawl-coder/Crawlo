"""SCN-A 响应体：超过 DOWNLOAD_MAXSIZE（带 / 不带 Content-Length、gzip 炸弹）、空 body、
分块传输、gzip / deflate / br、错误的压缩头、二进制、截断、半截 HTML、畸形 JSON；
以及 ``response.headers`` 的键大小写跨下载器一致性。"""

from __future__ import annotations

import hashlib

import pytest

from crawlo import Request

from .harness import assert_clean_logs, make_spider, record_measurement, run_crawl

pytestmark = pytest.mark.scenario

MAXSIZE = 1024 * 1024


def _extract(response):
    out = {}
    try:
        out["text_len"] = len(response.text)
        out["title"] = response.xpath("//title/text()").get()
        out["p_count"] = len(response.css("p").getall())
        out["has_zh"] = "压缩内容" in response.text
        out["sha"] = hashlib.sha256(response.body).hexdigest()
        out["links"] = response.css("a::attr(href)").getall()
    except Exception as exc:  # 记录而不是吞掉：断言里要求没有
        out["extract_error"] = f"{type(exc).__name__}: {exc}"
    return out


def _extract_json(response):
    out = {}
    try:
        out["json"] = response.json()
    except Exception as exc:
        out["json_error"] = type(exc).__name__
    out["json_default"] = response.json(default={"fallback": True})
    return out


@pytest.mark.timeout(90)
def test_body_size_limits(servers, site, combo):
    """超过 DOWNLOAD_MAXSIZE=1MB：带 Content-Length、chunked、gzip 炸弹（4KB → 4MB）都失败进 errback
    （OverflowError，不重试）；900KB 正常"""
    base = servers.base
    k = combo.id
    cases = {
        "big_cl": f"/big?size={2 * MAXSIZE}",
        "big_chunked": f"/big?size={2 * MAXSIZE}&chunked=1",
        "bomb": f"/gzipbomb?size={4 * MAXSIZE}",
        "fits": f"/big?size={900 * 1024}",
        "fits_chunked": f"/big?size={900 * 1024}&chunked=1",
    }

    def requests(spider):
        for case, path in cases.items():
            yield Request(
                f"{base}{path}&k={case}-{k}",
                errback=spider.on_error,
                meta={"case": case},
            )

    spider = make_spider(f"scn_maxsize_{k}".replace("-", "_"), requests)
    result = run_crawl(
        spider, combo, {"DOWNLOAD_MAXSIZE": MAXSIZE, "MAX_RETRY_TIMES": 1}
    )
    outcome = {}
    for case in ("big_cl", "big_chunked", "bomb"):
        ev = result.one(case)
        outcome[case] = (ev["kind"], ev.get("exc"))
        assert ev["kind"] == "eb" and ev["exc"] == "OverflowError", (case, ev)
        assert site.count(f"{case}-{k}") == 1, case  # 体积超限不重试
    assert result.one("fits")["body_len"] == 900 * 1024
    assert result.one("fits_chunked")["body_len"] == 900 * 1024
    assert result.close_reason == "finished"
    assert result.stat("retry_count") == 0
    assert_clean_logs(result)
    record_measurement("body_size_limits", combo, result, outcome=outcome)


@pytest.mark.timeout(90)
def test_body_variants(servers, site, combo):
    base = servers.base
    k = combo.id
    cases = {
        "empty": "/empty",
        "chunked": "/chunked?parts=5",
        "gzip": "/gzip",
        "deflate": "/deflate",
        "binary": "/binary",
        "halfhtml": "/halfhtml",
    }

    def requests(spider):
        for case, path in cases.items():
            sep = "&" if "?" in path else "?"
            yield Request(
                f"{base}{path}{sep}k={case}-{k}",
                errback=spider.on_error,
                meta={"case": case},
            )

    spider = make_spider(
        f"scn_bodies_{k}".replace("-", "_"), requests, extract=_extract
    )
    result = run_crawl(spider, combo, {"MAX_RETRY_TIMES": 0})
    evs = {case: result.one(case) for case in cases}
    for case, ev in evs.items():
        assert ev["kind"] == "cb" and ev["status"] == 200, (case, ev)
        assert "extract_error" not in ev, (case, ev)

    assert evs["empty"]["body_len"] == 0 and evs["empty"]["text_len"] == 0
    assert evs["empty"]["title"] is None
    assert evs["chunked"]["title"] == "chunked" and evs["chunked"]["p_count"] == 5
    for case in ("gzip", "deflate"):
        assert evs[case]["title"] == case and evs[case]["has_zh"], (case, evs[case])
    assert evs["binary"]["sha"] == hashlib.sha256(bytes(range(256)) * 16).hexdigest()
    assert evs["halfhtml"]["title"] == "半截"
    assert evs["halfhtml"]["links"] == ["/page?x=1"]
    assert result.close_reason == "finished"
    assert result.stat("response_received_count") == len(cases)
    assert result.stat("item_successful_count") == len(cases)
    assert_clean_logs(result)
    record_measurement(
        "body_variants",
        combo,
        result,
        response_total_bytes=result.stat("response_total_bytes"),
    )


@pytest.mark.timeout(60)
def test_brotli(servers, site, combo, request):
    """Content-Encoding: br（未安装 brotli 包时，aiohttp / httpx 无法解码）"""
    import importlib.util

    has_brotli = any(importlib.util.find_spec(m) for m in ("brotli", "brotlicffi"))
    base = servers.base
    k = combo.id

    def requests(spider):
        yield Request(
            f"{base}/br?k=br-{k}", errback=spider.on_error, meta={"case": "br"}
        )

    spider = make_spider(f"scn_br_{k}".replace("-", "_"), requests, extract=_extract)
    result = run_crawl(spider, combo, {"MAX_RETRY_TIMES": 0})
    ev = result.one("br")
    record_measurement(
        "brotli",
        combo,
        result,
        event={x: ev.get(x) for x in ("kind", "exc", "title", "body_len")},
        has_brotli=has_brotli,
    )
    assert result.close_reason == "finished"
    assert_clean_logs(result)
    if combo.lib == "curl_cffi" or has_brotli:
        assert ev["kind"] == "cb" and ev["title"] == "br", ev
    else:
        # 不支持：不崩溃，或者明确失败（errback），或者拿到未解码的原始字节
        assert ev["kind"] in ("cb", "eb")


@pytest.mark.timeout(60)
def test_broken_transfers(servers, site, combo):
    """错误的压缩头（声明 gzip、实际明文）、截断（Content-Length 5000 只发 1000）：errback DownloadError"""
    base = servers.base
    k = combo.id

    def requests(spider):
        yield Request(
            f"{base}/badgzip?k=badgzip-{k}",
            errback=spider.on_error,
            meta={"case": "badgzip"},
        )
        yield Request(
            f"{base}/truncated?k=trunc-{k}",
            errback=spider.on_error,
            meta={"case": "trunc"},
        )

    spider = make_spider(
        f"scn_broken_{k}".replace("-", "_"), requests, extract=_extract
    )
    result = run_crawl(spider, combo, {"MAX_RETRY_TIMES": 0})
    detail = {}
    for case in ("badgzip", "trunc"):
        ev = result.one(case)
        detail[case] = (ev["kind"], ev.get("exc"), ev.get("original"))
        assert ev["kind"] == "eb" and ev["exc"] == "DownloadError", (case, ev)
    assert result.close_reason == "finished"
    assert_clean_logs(result)
    record_measurement("broken_transfers", combo, result, detail=detail)


@pytest.mark.timeout(60)
def test_json_bodies(servers, site, combo):
    """正常 JSON 与畸形 JSON：``response.json()`` 失败时抛 DecodeError，``default=`` 生效"""
    base = servers.base
    k = combo.id

    def requests(spider):
        yield Request(
            f"{base}/json?k=json-{k}", errback=spider.on_error, meta={"case": "json"}
        )
        yield Request(
            f"{base}/badjson?k=badjson-{k}",
            errback=spider.on_error,
            meta={"case": "badjson"},
        )

    spider = make_spider(
        f"scn_json_{k}".replace("-", "_"), requests, extract=_extract_json
    )
    result = run_crawl(spider, combo, {"MAX_RETRY_TIMES": 0})
    good = result.one("json")
    bad = result.one("badjson")
    assert good["json"] == {"ok": True, "中文": "值", "n": [1, 2, 3]}
    assert bad["json_error"] == "DecodeError"
    assert bad["json_default"] == {"fallback": True}
    assert result.close_reason == "finished"
    assert_clean_logs(result)


@pytest.mark.timeout(60)
@pytest.mark.xfail(
    strict=True,
    reason="SCN-A-05: Response.headers 是区分大小写的普通 dict，键的大小写取决于下载器"
    "（aiohttp 保留原样 'Content-Type'，httpx / curl_cffi 全小写），"
    "headers.get('Content-Type') / headers.get('content-type') 总有一种返回 None",
)
def test_response_headers_case_insensitive(servers, site, combo):
    """``response.headers.get('Content-Type')`` 与 ``get('content-type')`` 都应取到值、与下载器无关"""
    base = servers.base
    k = combo.id

    def requests(spider):
        yield Request(f"{base}/page?k=hdr-{k}", meta={"case": "hdr"})

    def extract(response):
        return {
            "ct_title": response.headers.get("Content-Type"),
            "ct_lower": response.headers.get("content-type"),
            "ct_prop": response.content_type,
        }

    spider = make_spider(
        f"scn_headers_{k}".replace("-", "_"), requests, extract=extract
    )
    result = run_crawl(spider, combo)
    ev = result.one("hdr")
    record_measurement(
        "headers_case",
        combo,
        result,
        event={x: ev[x] for x in ("ct_title", "ct_lower", "ct_prop")},
    )
    assert ev["ct_prop"].startswith("text/html")
    assert ev["ct_title"] and ev["ct_lower"], ev
