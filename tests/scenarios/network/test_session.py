"""SCN-A Cookie / 会话与请求方法：多个 Set-Cookie（过期、Max-Age=0、子路径）、``cookies=`` 参数、
登录后的会话保持；POST 表单、JSON body、大 body、自定义头、HEAD / PUT / PATCH / DELETE。"""

from __future__ import annotations

import hashlib
import json

import pytest

from crawlo import Request

from .harness import assert_clean_logs, make_spider, record_measurement, run_crawl

pytestmark = pytest.mark.scenario


def _json_or_none(response):
    try:
        return json.loads(response.text) if response.body else None
    except ValueError:
        return None


def _cookie_crawl(servers, combo, name, follow_cases, settings=None):
    """先访问 /setcookies（6 个 Set-Cookie），再按 follow_cases 顺序访问后续地址"""
    base = servers.base
    k = combo.id

    def requests(spider):
        yield Request(f"{base}/setcookies?k=set-{name}-{k}", meta={"case": "set"})

    def extract(response):
        out = {"json": _json_or_none(response)}
        if response.meta.get("case") == "set":
            out["set_cookie_names"] = sorted(response.get_cookies())
            out["set_cookie_headers"] = len(response.get_header_list("Set-Cookie"))
        return out

    def follow(spider, response):
        if response.meta.get("case") == "set":
            for case, path, kwargs in follow_cases:
                yield Request(f"{base}{path}", meta={"case": case}, **kwargs)

    spider = make_spider(
        f"scn_cookie_{name}_{k}".replace("-", "_"),
        requests,
        extract=extract,
        on_response=follow,
    )
    return run_crawl(spider, combo, {"CONCURRENCY": 1, **(settings or {})})


@pytest.mark.timeout(60)
def test_set_cookie_jar_paths_and_expiry(servers, site, combo, request):
    """多个 Set-Cookie：a（/）、b（/cookies/sub）、c（Expires=1970-01-01）、d（Max-Age=0）、
    e（HttpOnly）、f（Expires=2000-01-01）。/cookies/show 只应带 a、e；子路径另带 b"""
    if combo.lib == "aiohttp":
        request.applymarker(
            pytest.mark.xfail(
                strict=True,
                reason="SCN-A-07: aiohttp 下载器（含默认 HybridDownloader）的 CookieJar 不丢弃 "
                "Expires=Thu, 01 Jan 1970 00:00:00 GMT 的 Cookie（Expires=2000 年的会丢弃），"
                "服务端用于删除 Cookie 的惯用写法失效",
            )
        )
    result = _cookie_crawl(
        servers,
        combo,
        "jar",
        [
            ("show", f"/cookies/show?k=show-{combo.id}", {}),
            ("sub", f"/cookies/sub/show?k=sub-{combo.id}", {}),
        ],
    )
    setev = result.one("set")
    assert setev["set_cookie_headers"] == 6  # 多个 Set-Cookie 全部保留（DL-B14）
    assert setev["set_cookie_names"] == ["a", "b", "c", "d", "e", "f"]
    show = result.one("show")["json"]["cookies"]
    sub = result.one("sub")["json"]["cookies"]
    record_measurement("cookie_jar", combo, result, show=show, sub=sub)
    assert result.close_reason == "finished"
    assert_clean_logs(result)
    assert sub == {"a": "1", "b": "2", "e": "5"}, sub
    assert show == {"a": "1", "e": "5"}, show


@pytest.mark.timeout(60)
def test_cookies_param_merges_with_session(servers, site, combo, request):
    """``Request(cookies={...})`` 应与会话中已有的 Cookie 合并发送，而不是替换"""
    if combo.lib == "httpx":
        request.applymarker(
            pytest.mark.xfail(
                strict=True,
                reason="SCN-A-06: httpx 下载器把 request.cookies 拼成显式 Cookie 请求头，"
                "httpx 不再附加 Cookie 罐中的会话 Cookie——传 cookies= 的请求丢失登录态",
            )
        )
    result = _cookie_crawl(
        servers,
        combo,
        "param",
        [
            (
                "manual",
                f"/cookies/show?k=manual-{combo.id}",
                {"cookies": {"manual": "v1"}},
            )
        ],
    )
    manual = result.one("manual")["json"]["cookies"]
    record_measurement("cookie_param", combo, result, manual=manual)
    assert result.close_reason == "finished"
    assert_clean_logs(result)
    assert manual.get("manual") == "v1", manual
    assert manual.get("a") == "1" and manual.get("e") == "5", manual


@pytest.mark.timeout(60)
def test_login_session_kept(servers, site, combo):
    """表单登录下发 HttpOnly 会话 Cookie，之后访问 /private 带上会话（登录态保持）"""
    base = servers.base
    k = combo.id

    def requests(spider):
        yield Request(
            f"{base}/login?k=login-{k}",
            method="POST",
            form_data={"user": "alice", "password": "secret"},
            meta={"case": "login"},
        )

    def follow(spider, response):
        if response.meta.get("case") == "login":
            yield Request(f"{base}/private?k=private-{k}", meta={"case": "private"})
            yield Request(
                f"{base}/private?k=private2-{k}",
                meta={"case": "private_again"},
                dont_filter=True,
            )

    spider = make_spider(
        f"scn_login_{k}".replace("-", "_"),
        requests,
        extract=lambda r: {"json": _json_or_none(r)},
        on_response=follow,
    )
    result = run_crawl(spider, combo, {"CONCURRENCY": 1})
    assert result.one("login")["json"] == {"login": "ok"}
    assert result.one("private")["status"] == 200
    assert result.one("private_again")["status"] == 200
    assert result.close_reason == "finished"
    assert_clean_logs(result)
    record_measurement("login_session", combo, result)


@pytest.mark.timeout(60)
def test_methods_and_bodies(servers, site, combo):
    base = servers.base
    k = combo.id
    big = bytes(range(256)) * (5 * 1024 * 1024 // 256)  # 5MB

    def requests(spider):
        yield Request(
            f"{base}/echo?k=form-{k}",
            method="POST",
            form_data={"a": "1", "b": "中文", "c": "x&y=z"},
            meta={"case": "form"},
        )
        yield Request(
            f"{base}/echo?k=json-{k}",
            json_body={"name": "爬虫", "n": [1, 2]},
            meta={"case": "json"},
        )
        yield Request(
            f"{base}/echo?k=big-{k}",
            method="POST",
            body=big,
            headers={"Content-Type": "application/octet-stream"},
            meta={"case": "big"},
        )
        yield Request(
            f"{base}/echo?k=hdr-{k}",
            headers={"X-Scn-Custom": "abc 123", "User-Agent": "scn-a-agent/1.0"},
            meta={"case": "headers"},
        )
        for method in ("PUT", "PATCH", "DELETE"):
            yield Request(
                f"{base}/echo?k={method}-{k}",
                method=method,
                body=b"x=1",
                meta={"case": method},
            )
        yield Request(f"{base}/echo?k=head-{k}", method="HEAD", meta={"case": "head"})

    def extract(response):
        return {"json": _json_or_none(response)}

    spider = make_spider(
        f"scn_methods_{k}".replace("-", "_"), requests, extract=extract
    )
    result = run_crawl(spider, combo)

    form = result.one("form")["json"]
    assert form["method"] == "POST"
    assert form["headers"]["Content-Type"].startswith(
        "application/x-www-form-urlencoded"
    )
    import base64

    body = base64.b64decode(form["body_b64"]).decode()
    assert body == "a=1&b=%E4%B8%AD%E6%96%87&c=x%26y%3Dz", body

    js = result.one("json")["json"]
    assert js["method"] == "POST"
    assert js["headers"]["Content-Type"].startswith("application/json")
    assert json.loads(base64.b64decode(js["body_b64"])) == {"name": "爬虫", "n": [1, 2]}

    bigev = result.one("big")["json"]
    assert bigev["body_len"] == len(big)
    assert bigev["body_sha"] == hashlib.sha256(big).hexdigest()

    hdr = result.one("headers")["json"]["headers"]
    assert hdr.get("X-Scn-Custom") == "abc 123"
    assert hdr.get("User-Agent") == "scn-a-agent/1.0"

    for method in ("PUT", "PATCH", "DELETE"):
        ev = result.one(method)["json"]
        assert ev["method"] == method and ev["body_len"] == 3, (method, ev)

    head = result.one("head")
    assert head["status"] == 200 and head["body_len"] == 0, head
    assert site.hits[f"head-{k}"][0]["method"] == "HEAD"
    assert result.close_reason == "finished"
    assert result.stat("response_received_count") == 8
    assert_clean_logs(result)
    record_measurement("methods", combo, result)
