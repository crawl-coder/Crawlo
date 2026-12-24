"""SCN-A 超时与连接故障：响应头前挂起、读 body 时挂起、RST、立刻关闭、非 HTTP 字节、
拒绝连接、DNS 解析失败；``DOWNLOAD_TIMEOUT`` / ``Request(timeout=)`` 生效与重试次数。"""

from __future__ import annotations

import socket

import pytest

from crawlo import Request

from .harness import assert_clean_logs, make_spider, record_measurement, run_crawl

pytestmark = pytest.mark.scenario

BACKOFF_FIRST = 1.0  # RetryMiddleware 第 1 次重试的退避（秒）


def _attempt_durations(site, key, eb_time):
    """服务端命中时间 → 每次尝试耗时（第 i 次 = 第 i+1 次命中 - 第 i 次命中 - 退避；最后一次 = errback - 命中）"""
    times = site.times(key)
    durations = []
    for i in range(len(times) - 1):
        durations.append(times[i + 1] - times[i] - BACKOFF_FIRST * (2**i))
    if times:
        durations.append(eb_time - times[-1])
    return durations


@pytest.mark.timeout(120)
def test_hang_timeouts_and_retry(servers, site, combo):
    """响应头前 / 读 body 时挂起：DOWNLOAD_TIMEOUT=2 内失败，MAX_RETRY_TIMES=1 → 服务端各 2 次命中，
    进入 errback（DownloadError），关闭原因 finished"""
    base = servers.base
    k = combo.id

    def requests(spider):
        for case, path in (
            ("hang_headers", "/hang_headers?s=8"),
            ("hang_body", "/hang_body?s=8"),
        ):
            yield Request(
                f"{base}{path}&k={case}-{k}",
                callback=spider.parse,
                errback=spider.on_error,
                meta={"case": case},
            )
        # 对照：正常页面不受影响
        yield Request(f"{base}/page?k=ok-{k}", meta={"case": "ok"})

    spider = make_spider(f"scn_timeout_{k}".replace("-", "_"), requests)
    result = run_crawl(
        spider, combo, {"DOWNLOAD_TIMEOUT": 2, "MAX_RETRY_TIMES": 1}, hard_timeout=90
    )

    durations = {}
    for case in ("hang_headers", "hang_body"):
        ev = result.one(case)
        assert ev["kind"] == "eb", ev
        assert ev["exc"] == "DownloadError", ev
        assert site.count(f"{case}-{k}") == 2  # 1 次 + 1 次重试
        durations[case] = [
            round(d, 2) for d in _attempt_durations(site, f"{case}-{k}", ev["t"])
        ]
        for d in durations[case]:
            # 每次尝试在 DOWNLOAD_TIMEOUT(2s) + 1s 余量内失败；下限放宽到 0.3s（各库分层超时比例不同）
            assert 0.3 <= d <= 3.0, (case, durations[case])
    assert result.one("ok")["status"] == 200
    assert result.close_reason == "finished"
    assert result.stat("retry_count") == 2
    assert result.stat("downloader/exception_count") == 2
    assert result.stat("response_received_count") == 1
    assert_clean_logs(result)
    record_measurement("timeouts", combo, result, attempt_durations=durations)


@pytest.mark.timeout(60)
def test_per_request_timeout_overrides_setting(servers, site, combo):
    """``Request(timeout=1)`` 优先于 DOWNLOAD_TIMEOUT=10：1 秒级失败"""
    base = servers.base
    k = combo.id

    def requests(spider):
        yield Request(
            f"{base}/hang_headers?s=6&k=req_timeout-{k}",
            timeout=1,
            errback=spider.on_error,
            meta={"case": "req_timeout"},
        )

    spider = make_spider(f"scn_reqtimeout_{k}".replace("-", "_"), requests)
    result = run_crawl(spider, combo, {"DOWNLOAD_TIMEOUT": 10})
    ev = result.one("req_timeout")
    assert ev["kind"] == "eb" and ev["exc"] == "DownloadError", ev
    took = ev["t"] - site.times(f"req_timeout-{k}")[0]
    assert took <= 2.5, took
    assert result.close_reason == "finished"
    assert_clean_logs(result)
    record_measurement("per_request_timeout", combo, result, took=round(took, 2))


@pytest.mark.timeout(60)
@pytest.mark.xfail(
    strict=True,
    reason="SCN-A-01: DOWNLOAD_TIMEOUT 被三个协议下载器按 int() 读取，"
    "小数超时被截断（0.5 → 0、1.5 → 1），0 时请求立即超时失败",
)
def test_fractional_download_timeout(servers, site, combo):
    """DOWNLOAD_TIMEOUT=0.8（schema 未限定整数）：正常页面（延迟 0.1s）应成功、挂起页面应在 1s 级失败"""
    base = servers.base
    k = combo.id

    def requests(spider):
        yield Request(
            f"{base}/delay?s=0.1&k=frac_ok-{k}",
            errback=spider.on_error,
            meta={"case": "frac_ok"},
        )

    spider = make_spider(f"scn_fractimeout_{k}".replace("-", "_"), requests)
    result = run_crawl(spider, combo, {"DOWNLOAD_TIMEOUT": 0.8})
    ev = result.one("frac_ok")
    record_measurement("fractional_timeout", combo, result, event=ev)
    assert ev["kind"] == "cb" and ev["status"] == 200, ev


@pytest.mark.timeout(60)
def test_timeout_semantics_consistent(servers, site, combo, request):
    """同一个超时值在各下载器上应有相同含义：响应头前挂起时，DOWNLOAD_TIMEOUT=2 与
    Request(timeout=2) 都应在约 2 秒（≥1.6s）时失败"""
    if combo.lib in ("aiohttp", "httpx"):
        request.applymarker(
            pytest.mark.xfail(
                strict=True,
                reason="SCN-A-11: 超时语义随下载器不同——aiohttp 的 sock_read=50%×超时"
                "（DOWNLOAD_TIMEOUT 与 Request(timeout=) 都在一半时失败），httpx 的 read=50%×DOWNLOAD_TIMEOUT"
                "（重试时 33%），curl_cffi 为完整超时（重试时 67%）",
            )
        )
    base = servers.base
    k = combo.id

    def requests(spider):
        yield Request(
            f"{base}/hang_headers?s=6&k=sem_global-{k}",
            errback=spider.on_error,
            meta={"case": "global"},
        )
        yield Request(
            f"{base}/hang_headers?s=6&k=sem_req-{k}",
            timeout=2,
            errback=spider.on_error,
            meta={"case": "per_request"},
        )

    spider = make_spider(f"scn_tsem_{k}".replace("-", "_"), requests)
    result = run_crawl(spider, combo, {"DOWNLOAD_TIMEOUT": 2})
    took = {}
    for case, key in (("global", "sem_global"), ("per_request", "sem_req")):
        ev = result.one(case)
        assert ev["kind"] == "eb", ev
        took[case] = round(ev["t"] - site.times(f"{key}-{k}")[0], 2)
    record_measurement("timeout_semantics", combo, result, took=took)
    assert result.close_reason == "finished"
    for case, value in took.items():
        assert 1.6 <= value <= 3.0, took


def _dns_is_fake() -> bool:
    """本机 DNS 若把 .invalid 也解析出地址（如代理工具的 fake-ip 模式），DNS 失败无法在本地构造"""
    try:
        socket.getaddrinfo("scn-a-probe.invalid", 80)
    except OSError:
        return False
    return True


@pytest.mark.timeout(90)
def test_connection_failures(servers, site, combo):
    """RST / 立即关闭 / 非 HTTP 字节 / 拒绝连接：进入 errback（DownloadError）、各重试 1 次、
    不影响同一爬虫的正常请求"""
    base = servers.base
    k = combo.id
    cases = {
        "reset": f"{base}/reset?k=reset-{k}",
        "close": f"{base}/close?k=close-{k}",
        "garbage": f"{base}/garbage?k=garbage-{k}",
        "refused": f"{servers.refused_base}/x?k={k}",
    }

    def requests(spider):
        for case, url in cases.items():
            yield Request(url, errback=spider.on_error, meta={"case": case})
        yield Request(f"{base}/page?k=ok-{k}", meta={"case": "ok"})

    spider = make_spider(f"scn_conn_{k}".replace("-", "_"), requests)
    result = run_crawl(spider, combo, {"MAX_RETRY_TIMES": 1, "DOWNLOAD_TIMEOUT": 5})
    originals = {}
    for case in cases:
        ev = result.one(case)
        assert ev["kind"] == "eb", (case, ev)
        assert ev["exc"] == "DownloadError", (case, ev)
        originals[case] = ev["original"]
    hits = {}
    for case in ("reset", "close", "garbage"):
        # 1 次 + 1 次重试；aiohttp / curl 对"复用的 keep-alive 连接被断开"会在库内静默重发一次，
        # 服务端可能看到 2-4 次
        hits[case] = site.count(f"{case}-{k}")
        assert 2 <= hits[case] <= 4, (case, hits[case])
    assert result.one("ok")["status"] == 200
    assert result.close_reason == "finished"
    assert result.stat("retry_count") == 4
    assert result.stat("downloader/exception_count") == 4
    assert result.stat("downloader/exception_type_count/DownloadError") == 4
    assert result.stat("response_received_count") == 1
    assert_clean_logs(result)
    record_measurement(
        "connection_failures", combo, result, originals=originals, server_hits=hits
    )


@pytest.mark.timeout(60)
def test_dns_failure(servers, combo):
    """``.invalid`` 域名解析失败：errback（DownloadError），关闭原因 finished"""
    if _dns_is_fake():
        pytest.skip("本机 DNS 把 .invalid 解析到地址（fake-ip），无法离线构造 DNS 失败")

    def requests(spider):
        yield Request(
            "http://scn-a-nonexistent.invalid/x",
            errback=spider.on_error,
            meta={"case": "dns"},
        )

    spider = make_spider(f"scn_dns_{combo.id}".replace("-", "_"), requests)
    result = run_crawl(spider, combo, {"MAX_RETRY_TIMES": 1, "DOWNLOAD_TIMEOUT": 5})
    ev = result.one("dns")
    assert ev["kind"] == "eb" and ev["exc"] == "DownloadError", ev
    assert result.close_reason == "finished"
    assert_clean_logs(result)
    record_measurement("dns_failure", combo, result, original=ev["original"])


@pytest.mark.timeout(60)
@pytest.mark.xfail(
    strict=True,
    reason="SCN-A-09: 下载器把协议库的所有异常统一包装为 DownloadError，RetryMiddleware 一律重试，"
    "确定性错误（证书校验失败、重定向环 / 超过最大跳数、URL 无主机）也按退避重试 MAX_RETRY_TIMES 次",
)
def test_deterministic_errors_not_retried(servers, site, combo):
    base = servers.base
    k = combo.id

    def requests(spider):
        yield Request(
            f"{base}/loop/a?k=detloop-{k}",
            errback=spider.on_error,
            meta={"case": "loop"},
        )
        yield Request("http://", errback=spider.on_error, meta={"case": "nohost"})
        if servers.https_base:
            yield Request(
                f"{servers.https_base}/page?k=detcert-{k}",
                errback=spider.on_error,
                meta={"case": "cert"},
            )

    spider = make_spider(f"scn_detretry_{k}".replace("-", "_"), requests)
    result = run_crawl(spider, combo, {"MAX_RETRY_TIMES": 1})
    for case in ("loop", "nohost") + (("cert",) if servers.https_base else ()):
        assert result.one(case)["kind"] == "eb", case
    record_measurement(
        "deterministic_errors_retry",
        combo,
        result,
        retry_count=result.stat("retry_count"),
    )
    assert result.stat("retry_count") == 0, result.stat("retry_count")
