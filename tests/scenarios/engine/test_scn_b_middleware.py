"""SCN-B 中间件：自定义下载中间件返回 Response / Request / 抛 IgnoreRequestError；
优先级插入位置（docs/concepts/middleware-chain.md：请求阶段数值大者先、响应阶段数值小者先）；与默认中间件合并 / 禁用。
"""

import pytest

from crawlo import Request, Spider
from crawlo.http.exceptions import IgnoreRequestError
from crawlo.http.response import Response
from crawlo.middleware import BaseMiddleware
from tests.scenarios.engine._scn_b import (
    assert_clean,
    make_settings,
    run_crawl,
    unique,
)

pytestmark = [pytest.mark.scenario, pytest.mark.timeout(60)]

EVENTS = []  # (中间件, 阶段, 路径, 额外信息)


def _path(request):
    return request.url.split("?")[0].rsplit("/", 1)[-1]


class _MW(BaseMiddleware):
    @classmethod
    def create_instance(cls, crawler):
        return cls()


class ShortCircuitMW(_MW):
    """路径 short → 直接返回 Response（不下载）；路径 redirect → 返回新 Request；路径 ignore → 抛 IgnoreRequestError"""

    def process_request(self, request, spider):
        p = _path(request)
        if p == "short":
            return Response(request.url, body=b"<html>fake</html>", request=request)
        if p == "redirect":
            return Request(
                request.url.replace("/redirect", "/redirected"),
                callback=request.callback,
            )
        if p == "ignore":
            raise IgnoreRequestError("ignored by middleware")
        return None


class Probe250(_MW):
    def process_request(self, request, spider):
        EVENTS.append(("250", "req", _path(request), request.headers.get("User-Agent")))

    def process_response(self, request, response, spider):
        EVENTS.append(("250", "resp", _path(request), None))
        return response


class Probe450(_MW):
    def process_request(self, request, spider):
        EVENTS.append(("450", "req", _path(request), request.headers.get("User-Agent")))

    def process_response(self, request, response, spider):
        EVENTS.append(("450", "resp", _path(request), None))
        return response


class Probe650Plus(_MW):
    """优先级 660：响应阶段在 ResponseCodeMiddleware(650) 之后，能看到它写的统计"""

    def process_response(self, request, response, spider):
        EVENTS.append(("660", "resp", _path(request), None))
        return response


def _mw(*pairs):
    return {f"{__name__}.{cls.__name__}": prio for cls, prio in pairs}


def test_middleware_short_circuit_paths(site, legacy_engine, queue_backend):
    """返回 Response：不下载、callback 收到该响应；返回 Request：原请求静默结束、新请求被抓取；
    抛 IgnoreRequestError：不下载、交给 errback"""
    tag = unique("mwsc")
    called, errbacks = [], []

    class S(Spider):
        name = unique("mwsc")

        def start_requests(self):
            for p in ("short", "redirect", "ignore", "normal"):
                yield Request(site.url(tag, p), callback=self.cb, errback=self.eb)

        def cb(self, response):
            called.append((_path(response.request), response.text))

        def eb(self, failure):
            errbacks.append(type(getattr(failure, "value", failure)).__name__)

    r = run_crawl(
        S,
        make_settings(
            legacy_engine, {**queue_backend, "MIDDLEWARES": _mw((ShortCircuitMW, 500))}
        ),
    )
    assert r.reason == "finished"
    assert sorted(site.paths(tag)) == ["normal", "redirected"]
    got = dict(called)
    assert got["short"] == "<html>fake</html>"
    assert "redirected" in got and "normal" in got and "redirect" not in got
    assert "ignore" not in got
    assert errbacks == ["IgnoreRequestError"], errbacks
    assert_clean(r)


def test_middleware_priority_insertion(site, legacy_engine):
    """250 位于 DefaultHeaderMiddleware(300) 之后执行请求阶段 → 能看到 USER_AGENT；450 在它之前 → 看不到。
    响应阶段数值小者先：250 → 450 → 660"""
    tag = unique("mwprio")
    EVENTS.clear()

    class S(Spider):
        name = unique("mwprio")

        def start_requests(self):
            yield Request(site.url(tag, "one"))

        def parse(self, response):
            pass

    r = run_crawl(
        S,
        make_settings(
            legacy_engine,
            {
                "USER_AGENT": "scn-b-ua/1.0",
                "MIDDLEWARES": _mw(
                    (Probe250, 250), (Probe450, 450), (Probe650Plus, 660)
                ),
            },
        ),
    )
    assert r.reason == "finished"
    req = [e for e in EVENTS if e[1] == "req"]
    resp = [e[0] for e in EVENTS if e[1] == "resp"]
    assert [e[0] for e in req] == ["450", "250"], req
    assert req[0][3] is None, f"450 不应看到 DefaultHeader(300) 设置的 UA：{req}"
    assert req[1][3] == "scn-b-ua/1.0", req
    assert resp == ["250", "450", "660"], resp
    assert site.hits(tag)[0].method == "GET"


def test_middleware_merge_and_disable_default(site, legacy_engine):
    """用户 MIDDLEWARES 与默认合并（默认 ResponseCodeMiddleware 的统计仍在）；
    值 None 禁用默认中间件（禁用 DefaultHeaderMiddleware 后站点收到的不再是 USER_AGENT）"""

    def run(middlewares):
        tag = unique("mwmerge")

        class S(Spider):
            name = unique("mwmerge")

            def start_requests(self):
                yield Request(site.url(tag, "x"))

            def parse(self, response):
                pass

        r = run_crawl(
            S,
            make_settings(
                legacy_engine,
                {"USER_AGENT": "scn-b-ua/2.0", "MIDDLEWARES": middlewares},
            ),
        )
        assert r.reason == "finished"
        return r, site.hits(tag)[0]

    seen_ua = []

    class UASpy(_MW):
        def process_request(self, request, spider):
            seen_ua.append(request.headers.get("User-Agent"))

    globals()["UASpy"] = UASpy
    r1, _ = run(_mw((UASpy, 150)))
    assert r1.stat("response_status_code/success_count") == 1  # 默认中间件仍在
    assert seen_ua[-1] == "scn-b-ua/2.0"
    r2, _ = run(
        {**_mw((UASpy, 150)), "crawlo.middleware.DefaultHeaderMiddleware": None}
    )
    assert seen_ua[-1] != "scn-b-ua/2.0", seen_ua
