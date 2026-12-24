"""SCN-A 重定向：301/302/303/307/308、POST 在各状态码下的方法保持、相对 Location、
链式重定向、重定向环、超过最大次数、``allow_redirects=False``、跨域重定向与 ``allowed_domains``。

框架没有自己的重定向中间件：重定向由各协议库在下载器内部跟随（aiohttp 默认最多 10 次、
httpx 20 次、curl_cffi 由 libcurl 决定），框架也没有统一的最大次数配置。"""

from __future__ import annotations

import json

import pytest

from crawlo import Request

from .harness import assert_clean_logs, make_spider, record_measurement, run_crawl

pytestmark = pytest.mark.scenario


def _extract(response):
    out = {"title": None, "echo_method": None}
    ctype = (
        response.content_type
    )  # headers 是普通 dict、键大小写随下载器而异（SCN-A-05）
    if "json" in ctype:
        try:
            data = json.loads(response.text)
            out["echo_method"] = data.get("method")
            out["echo_body_len"] = data.get("body_len")
        except ValueError:
            pass
    elif response.body:
        out["title"] = response.xpath("//title/text()").get()
    return out


@pytest.mark.timeout(90)
def test_redirect_codes_and_locations(servers, site, combo):
    base = servers.base
    k = combo.id
    gets = {f"get{c}": f"/redirect/{c}?k=r{c}-{k}" for c in (301, 302, 303, 307, 308)}
    gets["rel_path"] = f"/redirect/302?to=../page%3Ftitle%3Drel&k=rel-{k}"
    # Location 为同目录相对地址 "302?to=/page?title=rel2"（再跳一次到 /page）
    gets["rel_noslash"] = (
        f"/redirect/302?to=302%3Fto%3D%2Fpage%253Ftitle%253Drel2&k=rel2-{k}"
    )
    gets["chain5"] = f"/chain/5?k=chain5-{k}"

    def requests(spider):
        for case, path in gets.items():
            yield Request(f"{base}{path}", errback=spider.on_error, meta={"case": case})
        # POST 经各状态码重定向到 /echo：303 一律改 GET；307/308 必须保持 POST 与 body
        for code in (301, 302, 303, 307, 308):
            yield Request(
                f"{base}/redirect/{code}?to=/echo&k=post{code}-{k}",
                method="POST",
                body=b"payload=1",
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                errback=spider.on_error,
                meta={"case": f"post{code}"},
                dont_filter=True,
            )
        yield Request(
            f"{base}/redirect/302?k=noredir-{k}",
            allow_redirects=False,
            errback=spider.on_error,
            meta={"case": "noredir"},
        )

    spider = make_spider(
        f"scn_redirect_{k}".replace("-", "_"), requests, extract=_extract
    )
    result = run_crawl(spider, combo, {"MAX_RETRY_TIMES": 0})

    for case in [c for c in gets if c.startswith("get")]:
        ev = result.one(case)
        assert ev["kind"] == "cb" and ev["status"] == 200, (case, ev)
        assert ev["title"] == "redirected", (case, ev)
        assert "/page" in ev["url"], (case, ev["url"])  # response.url 是最终地址
    assert result.one("rel_path")["title"] == "rel"
    assert result.one("rel_noslash")["title"] == "rel2"
    assert result.one("chain5")["title"] == "chain-end"

    methods = {
        c: result.one(f"post{c}")["echo_method"] for c in (301, 302, 303, 307, 308)
    }
    assert methods[303] == "GET"
    assert methods[307] == "POST" and methods[308] == "POST"
    assert result.one("post307")["echo_body_len"] == len(b"payload=1")
    assert methods[301] in ("GET", "POST") and methods[302] in ("GET", "POST")

    noredir = result.one("noredir")
    assert noredir["kind"] == "cb" and noredir["status"] == 302
    assert noredir["headers"].get("location")
    assert site.count(f"noredir-{k}") == 1

    assert result.close_reason == "finished"
    assert result.stat("downloader/exception_count") == 0
    assert_clean_logs(result)
    record_measurement("redirects", combo, result, post_methods=methods)


@pytest.mark.timeout(90)
def test_redirect_loop_and_limit(servers, site, combo):
    """重定向环与 40 跳长链：不挂死，进入 errback 并给出明确的异常；记录各库实际允许的跳数"""
    base = servers.base
    k = combo.id

    def requests(spider):
        yield Request(
            f"{base}/loop/a?k=loop-{k}", errback=spider.on_error, meta={"case": "loop"}
        )
        yield Request(
            f"{base}/chain/40?k=chain40-{k}",
            errback=spider.on_error,
            meta={"case": "chain40"},
        )
        yield Request(
            f"{base}/chain/9?k=chain9-{k}",
            errback=spider.on_error,
            meta={"case": "chain9"},
        )

    spider = make_spider(
        f"scn_redirloop_{k}".replace("-", "_"), requests, extract=_extract
    )
    result = run_crawl(spider, combo, {"MAX_RETRY_TIMES": 0})
    loop = result.one("loop")
    chain40 = result.one("chain40")
    assert loop["kind"] == "eb" and loop["exc"] == "DownloadError", loop
    assert chain40["kind"] == "eb" and chain40["exc"] == "DownloadError", chain40
    # 9 跳在三个库的默认上限之内
    assert result.one("chain9")["title"] == "chain-end"
    hops = {"loop": site.count(f"loop-{k}"), "chain40": site.count(f"chain40-{k}")}
    assert 5 <= hops["loop"] <= 40, hops
    assert result.close_reason == "finished"
    assert_clean_logs(result)
    record_measurement(
        "redirect_limits",
        combo,
        result,
        server_hops=hops,
        loop_original=loop["original"],
        loop_msg=loop["msg"][:160],
    )


@pytest.mark.timeout(60)
@pytest.mark.xfail(
    strict=True,
    reason="SCN-A-04: 重定向在下载器内部跟随，OffsiteMiddleware 只检查原始请求，"
    "跳转到 allowed_domains 之外的站点不会被拦截（目标站被实际请求且进 callback）",
)
def test_cross_domain_redirect_respects_allowed_domains(servers, site, combo):
    base = servers.base
    k = combo.id
    target = f"{servers.alt_base}/page?title=offsite%26k%3Doff-{k}"

    def requests(spider):
        yield Request(
            f"{base}/redirect/302?to={target}&k=xdom-{k}",
            errback=spider.on_error,
            meta={"case": "xdom"},
        )
        # 直接请求外域：被 OffsiteMiddleware 拦截（对照）
        yield Request(
            f"{servers.alt_base}/page?k=direct-{k}",
            errback=spider.on_error,
            meta={"case": "direct"},
        )

    spider = make_spider(
        f"scn_xdomain_{k}".replace("-", "_"),
        requests,
        extract=_extract,
        attrs={"allowed_domains": ["127.0.0.1"]},
    )
    result = run_crawl(spider, combo, {"MAX_RETRY_TIMES": 0})
    record_measurement(
        "cross_domain_redirect",
        combo,
        result,
        xdom=result.by_case().get("xdom"),
        direct=result.by_case().get("direct"),
        offsite_target_hits=site.count(f"off-{k}"),
    )
    assert site.count(f"direct-{k}") == 0  # 直接请求外域确实被拦截
    assert site.count(f"off-{k}") == 0, "跳转到外域的目标被实际请求了"
    assert result.one("xdom")["kind"] == "eb"
