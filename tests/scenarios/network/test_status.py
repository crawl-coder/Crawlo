"""SCN-A 状态码：5xx / 429 重试与耗尽后的去向（``LEGACY_RESPONSE_PASSTHROUGH`` 两种取值、
``handle_httpstatus_list``）、404 / 410 / 418 不重试、Retry-After（秒数 / 日期）。"""

from __future__ import annotations

import pytest

from crawlo import Request

from .harness import assert_clean_logs, make_spider, record_measurement, run_crawl

pytestmark = pytest.mark.scenario

# case → (路径, 期望服务端命中次数, 是否可重试)
CASES = {
    "s500": ("/status/500", 3),
    "s503": ("/status/503", 3),
    "s429": ("/status/429", 3),
    "s404": ("/status/404", 1),
    "s410": ("/status/410", 1),
    "s418": ("/status/418", 1),
    "h404": ("/status/404", 1),  # meta['handle_httpstatus_list'] = [404]
    "h503": (
        "/status/503",
        3,
    ),  # meta['handle_httpstatus_list'] = [503]：仍先重试，耗尽后进 callback
    "flaky": ("/flaky/503?fail=1", 2),  # 第 2 次成功
}


@pytest.mark.timeout(120)
@pytest.mark.parametrize("passthrough", [True, False], ids=["passthrough", "errback"])
def test_status_codes_routing(servers, site, combo, passthrough):
    base = servers.base
    k = f"{combo.id}-{passthrough}"

    def requests(spider):
        for case, (path, _hits) in CASES.items():
            sep = "&" if "?" in path else "?"
            meta = {"case": case}
            if case == "h404":
                meta["handle_httpstatus_list"] = [404]
            if case == "h503":
                meta["handle_httpstatus_list"] = [503]
            yield Request(
                f"{base}{path}{sep}k={case}-{k}",
                errback=spider.on_error,
                meta=meta,
            )

    spider = make_spider(f"scn_status_{k}".replace("-", "_"), requests)
    result = run_crawl(
        spider,
        combo,
        {"MAX_RETRY_TIMES": 2, "LEGACY_RESPONSE_PASSTHROUGH": passthrough},
        hard_timeout=90,
    )

    routes = {}
    for case, (_path, hits) in CASES.items():
        assert site.count(f"{case}-{k}") == hits, (case, site.count(f"{case}-{k}"))
        ev = result.one(case)
        routes[case] = (ev["kind"], ev["status"], ev.get("exc"))

    # 处理过的状态码、恢复成功的请求：两种模式都进 callback
    assert routes["h404"] == ("cb", 404, None)
    assert routes["h503"] == ("cb", 503, None)
    assert routes["flaky"] == ("cb", 200, None)
    for case in ("s500", "s503", "s429", "s404", "s410", "s418"):
        code = int(case[1:])
        if passthrough:
            assert routes[case] == ("cb", code, None), (case, routes[case])
        else:
            assert routes[case] == ("eb", code, "HttpError"), (case, routes[case])
            if not combo.legacy:  # 现有引擎不计该键，见 SCN-A-03
                assert result.stat(f"response_filtered/{code}") == 1, case

    assert result.close_reason == "finished"
    assert result.stat("retry_count") == 2 * 4 + 1
    assert result.stat("response_received_count") == sum(h for _p, h in CASES.values())
    assert result.stat("response_status_code/503") == 3 + 3 + 1
    assert result.stat("response_status_code/404") == 2
    if (
        passthrough or not combo.legacy
    ):  # 现有引擎把 HttpError 计为下载异常，见 SCN-A-03
        assert result.stat("downloader/exception_count") == 0
    assert_clean_logs(result)
    record_measurement(
        "status_codes", combo, result, passthrough=passthrough, routes=routes
    )


@pytest.mark.timeout(60)
@pytest.mark.parametrize("fmt", ["seconds", "date"])
@pytest.mark.xfail(
    strict=True,
    reason="SCN-A-02: RetryMiddleware 不读取 429/503 的 Retry-After，"
    "固定按 1s/2s/4s 指数退避重试",
)
def test_retry_after_respected(servers, site, combo, fmt):
    """429 + Retry-After: 3（秒数或 HTTP 日期）→ 第 2 次请求应在约 3 秒后才发出"""
    base = servers.base
    k = f"{combo.id}-{fmt}"
    query = "ra=3" if fmt == "seconds" else "ra_date=4"

    def requests(spider):
        yield Request(
            f"{base}/status/429?{query}&k=ra-{k}",
            errback=spider.on_error,
            meta={"case": "ra"},
        )

    spider = make_spider(f"scn_retry_after_{k}".replace("-", "_"), requests)
    result = run_crawl(spider, combo, {"MAX_RETRY_TIMES": 1})
    times = site.times(f"ra-{k}")
    assert len(times) == 2
    gap = times[1] - times[0]
    record_measurement("retry_after", combo, result, fmt=fmt, gap=round(gap, 2))
    assert gap >= 2.5, f"Retry-After 未生效：重试间隔 {gap:.2f}s"


@pytest.mark.timeout(60)
def test_spider_handle_httpstatus_list_attribute(servers, site, combo):
    """Spider.handle_httpstatus_list = [404, 410]：LEGACY_RESPONSE_PASSTHROUGH=False 时也进 callback"""
    base = servers.base
    k = combo.id

    def requests(spider):
        for code in (404, 410, 500):
            yield Request(
                f"{base}/status/{code}?k=attr{code}-{k}",
                errback=spider.on_error,
                meta={"case": f"c{code}"},
            )

    spider = make_spider(
        f"scn_hsl_{k}".replace("-", "_"),
        requests,
        attrs={"handle_httpstatus_list": [404, 410]},
    )
    result = run_crawl(
        spider, combo, {"MAX_RETRY_TIMES": 0, "LEGACY_RESPONSE_PASSTHROUGH": False}
    )
    assert result.one("c404")["kind"] == "cb"
    assert result.one("c410")["kind"] == "cb"
    ev = result.one("c500")
    assert ev["kind"] == "eb" and ev["exc"] == "HttpError" and ev["status"] == 500
    assert result.close_reason == "finished"
    assert_clean_logs(result)
    record_measurement("handle_httpstatus_list_attr", combo, result)


@pytest.mark.timeout(60)
@pytest.mark.parametrize("engine", ["runtime", "legacy"])
def test_filtered_response_stats_and_logs(servers, site, engine, request):
    """LEGACY_RESPONSE_PASSTHROUGH=False：被过滤的 404 进 errback(HttpError)，
    计 ``response_filtered/404``、不记 ERROR、不计下载异常（方案 3.3 表，两种引擎应一致）"""
    from .harness import Combo

    combo = Combo("aiohttp", engine, engine == "legacy")
    if engine == "legacy":
        request.applymarker(
            pytest.mark.xfail(
                strict=True,
                reason="SCN-A-03: 现有引擎（LEGACY_ENGINE=True）过滤响应进 errback 时不计 "
                "response_filtered/<code>（新运行时计），且记 ERROR + 计 downloader/exception_*",
            )
        )
    base = servers.base

    def requests(spider):
        yield Request(
            f"{base}/status/404?k=filtered-{engine}",
            errback=spider.on_error,
            meta={"case": "f404"},
        )

    spider = make_spider(f"scn_filtered_{engine}", requests)
    result = run_crawl(
        spider, combo, {"MAX_RETRY_TIMES": 0, "LEGACY_RESPONSE_PASSTHROUGH": False}
    )
    ev = result.one("f404")
    assert ev["kind"] == "eb" and ev["exc"] == "HttpError"
    record_measurement(
        "filtered_stats",
        combo,
        result,
        errors=result.error_messages(),
        exc_count=result.stat("downloader/exception_count"),
    )
    assert result.stat("response_filtered/404") == 1
    assert result.stat("downloader/exception_count") == 0
    assert not result.error_messages(), result.error_messages()
