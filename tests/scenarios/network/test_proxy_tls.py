"""SCN-A 代理与 TLS：本地 HTTP 代理（绝对 URI 转发 / CONNECT 隧道 / Basic 认证）验证 ``proxy=`` 生效；
代理不可用时的错误与重试；openssl 生成的测试 CA 签发的 HTTPS 站点，证书校验开 / 关两种配置。"""

from __future__ import annotations

import base64
import json

import pytest

from crawlo import Request

from .harness import assert_clean_logs, make_spider, record_measurement, run_crawl

pytestmark = pytest.mark.scenario


@pytest.fixture
def no_env_no_proxy(monkeypatch):
    """libcurl 即使显式设置了代理也遵守 NO_PROXY 环境变量：代理场景清掉它"""
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)


def _echo(response):
    try:
        return {"echo": json.loads(response.text)}
    except ValueError:
        return {"echo": None, "title": response.xpath("//title/text()").get()}


@pytest.mark.timeout(60)
def test_proxy_forwarding(servers, site, combo, no_env_no_proxy):
    """HTTP 目标经代理转发（带 Basic 认证）、HTTPS 目标经 CONNECT 隧道"""
    base = servers.base
    k = combo.id
    auth_proxy = servers.proxy_url.replace("http://", "http://scn:p%40ss@")

    def requests(spider):
        yield Request(
            f"{base}/echo?k=px-{k}",
            proxy=servers.proxy_url,
            errback=spider.on_error,
            meta={"case": "http"},
        )
        yield Request(
            f"{base}/echo?k=pxauth-{k}",
            proxy=auth_proxy,
            errback=spider.on_error,
            meta={"case": "auth"},
        )
        if servers.https_base:
            yield Request(
                f"{servers.https_base}/echo?k=pxs-{k}",
                proxy=servers.proxy_url,
                verify=False,
                errback=spider.on_error,
                meta={"case": "https"},
            )

    before = len(servers.proxy.snapshot())
    spider = make_spider(f"scn_proxy_{k}".replace("-", "_"), requests, extract=_echo)
    result = run_crawl(spider, combo)
    log = servers.proxy.snapshot()[before:]

    http = result.one("http")
    assert http["kind"] == "cb" and http["status"] == 200, http
    assert http["echo"]["headers"].get("Via") == "1.1 mini-proxy"
    assert any(e["target"].startswith(f"{base}/echo?k=px-{k}") for e in log), log

    auth = result.one("auth")
    assert auth["kind"] == "cb", auth
    sent = [e["proxy_auth"] for e in log if f"pxauth-{k}" in e["target"]]
    expected = "Basic " + base64.b64encode(b"scn:p@ss").decode()
    auth_ok = bool(sent) and sent[0] == expected

    if servers.https_base:
        https = result.one("https")
        assert https["kind"] == "cb" and https["status"] == 200, https
        assert any(e["method"] == "CONNECT" for e in log), log
    assert result.close_reason == "finished"
    assert_clean_logs(result)
    record_measurement(
        "proxy_forwarding", combo, result, proxy_auth_sent=sent[:1], auth_ok=auth_ok
    )
    assert auth_ok, (sent, expected)


@pytest.mark.timeout(60)
def test_dead_proxy_errors(servers, site, combo, no_env_no_proxy):
    """代理端口无服务、不重试：进入 errback（DownloadError），目标站未被直连"""
    base = servers.base
    k = combo.id

    def requests(spider):
        yield Request(
            f"{base}/page?k=deadpx0-{k}",
            proxy=servers.dead_proxy_url,
            errback=spider.on_error,
            meta={"case": "dead"},
        )

    spider = make_spider(f"scn_deadproxy0_{k}".replace("-", "_"), requests)
    result = run_crawl(spider, combo, {"MAX_RETRY_TIMES": 0})
    ev = result.one("dead")
    assert ev["kind"] == "eb" and ev["exc"] == "DownloadError", ev
    assert site.count(f"deadpx0-{k}") == 0
    assert result.close_reason == "finished"
    assert_clean_logs(result)
    record_measurement("dead_proxy", combo, result, original=ev["original"])


@pytest.mark.timeout(60)
def test_dead_proxy_retry_does_not_go_direct(servers, site, combo, no_env_no_proxy):
    base = servers.base
    k = combo.id

    def requests(spider):
        yield Request(
            f"{base}/page?k=deadpx-{k}",
            proxy=servers.dead_proxy_url,
            errback=spider.on_error,
            meta={"case": "dead"},
        )

    spider = make_spider(f"scn_deadproxy_{k}".replace("-", "_"), requests)
    result = run_crawl(spider, combo, {"MAX_RETRY_TIMES": 1})
    ev = result.one("dead")
    record_measurement(
        "dead_proxy_retry",
        combo,
        result,
        direct_hits=site.count(f"deadpx-{k}"),
        outcome=(ev["kind"], ev.get("exc"), ev.get("status")),
    )
    assert site.count(f"deadpx-{k}") == 0, "重试绕过了代理，直连了目标站"
    assert ev["kind"] == "eb"


@pytest.mark.timeout(60)
def test_explicit_proxy_wins_over_proxy_middleware(
    servers, site, combo, no_env_no_proxy
):
    """SCN-A-08：显式 proxy 与 ProxyMiddleware（代理池为可用代理）同时存在时以显式为准：
    重试不换成池内代理、也不降级直连"""
    base = servers.base
    k = combo.id

    def requests(spider):
        yield Request(
            f"{base}/page?k=deadpxmw-{k}",
            proxy=servers.dead_proxy_url,
            errback=spider.on_error,
            meta={"case": "dead"},
        )

    before = len(servers.proxy.snapshot())
    spider = make_spider(f"scn_deadproxymw_{k}".replace("-", "_"), requests)
    result = run_crawl(
        spider,
        combo,
        {
            "MAX_RETRY_TIMES": 2,
            "MIDDLEWARES": {"crawlo.middleware.ProxyMiddleware": 500},
            "PROXY_LIST": [servers.proxy_url],
            "PROXY_MAX_FAILED_ATTEMPTS": 1,
        },
    )
    log = servers.proxy.snapshot()[before:]
    ev = result.one("dead")
    assert site.count(f"deadpxmw-{k}") == 0, "重试绕过显式代理直连了目标站"
    assert not any(f"deadpxmw-{k}" in e["target"] for e in log), "重试改用了代理池代理"
    assert ev["kind"] == "eb", ev


def _tls_requests(servers, k, *, request_verify=True):
    def requests(spider):
        yield Request(
            f"{servers.https_base}/page?title=tls&k=tls-{k}",
            verify=request_verify,
            errback=spider.on_error,
            meta={"case": "tls"},
        )

    return requests


def _tls_extract(response):
    return {"title": response.xpath("//title/text()").get()}


@pytest.mark.timeout(60)
@pytest.mark.parametrize(
    "mode", ["verify_on", "verify_off_setting", "verify_off_request"]
)
def test_tls_verification(servers, site, combo, mode):
    """自签 CA 签发的证书：VERIFY_SSL=True（默认）校验失败进 errback；VERIFY_SSL=False 或
    Request(verify=False) 时成功"""
    if not servers.https_base:
        pytest.skip("openssl 不可用，未生成测试证书")
    k = f"{combo.id}-{mode}"
    settings = {"MAX_RETRY_TIMES": 1}
    if mode == "verify_off_setting":
        settings["VERIFY_SSL"] = False
    spider = make_spider(
        f"scn_tls_{k}".replace("-", "_"),
        _tls_requests(servers, k, request_verify=(mode != "verify_off_request")),
        extract=_tls_extract,
    )
    result = run_crawl(spider, combo, settings)
    ev = result.one("tls")
    record_measurement(
        "tls",
        combo,
        result,
        mode=mode,
        outcome=(
            ev["kind"],
            ev.get("exc"),
            ev.get("original"),
            (ev.get("msg") or "")[:120],
        ),
    )
    if mode == "verify_on":
        assert ev["kind"] == "eb" and ev["exc"] == "DownloadError", ev
        assert site.count(f"tls-{k}") == 0
    else:
        assert ev["kind"] == "cb" and ev["status"] == 200 and ev["title"] == "tls", ev
    assert result.close_reason == "finished"
    assert_clean_logs(result)


@pytest.mark.timeout(60)
def test_tls_trust_custom_ca_via_env(servers, site, combo, monkeypatch):
    """框架没有"信任自定义 CA"的配置项；记录各库是否认 SSL_CERT_FILE / CURL_CA_BUNDLE 环境变量
    （只对本测试进程生效）。认的库应校验通过，不认的记为"不支持"。"""
    if not servers.https_base:
        pytest.skip("openssl 不可用，未生成测试证书")
    monkeypatch.setenv("SSL_CERT_FILE", servers.certs["ca"])
    monkeypatch.setenv("CURL_CA_BUNDLE", servers.certs["ca"])
    k = f"{combo.id}-ca"
    spider = make_spider(
        f"scn_tls_ca_{combo.id}".replace("-", "_"),
        _tls_requests(servers, k),
        extract=_tls_extract,
    )
    result = run_crawl(spider, combo, {"MAX_RETRY_TIMES": 0})
    ev = result.one("tls")
    supported = ev["kind"] == "cb"
    record_measurement(
        "tls_custom_ca_env",
        combo,
        result,
        supported=supported,
        original=ev.get("original"),
    )
    assert result.close_reason == "finished"
    assert_clean_logs(result)
    if not supported:
        pytest.skip(
            f"{combo.lib} 不认 SSL_CERT_FILE / CURL_CA_BUNDLE（不支持）：{ev.get('original')}"
        )
    assert ev["status"] == 200 and ev["title"] == "tls"
