"""
MW-05：DownloadDelayMiddleware 薄壳——
- 现有引擎：同一域名的并发请求按 DOWNLOAD_DELAY 依次排开（此前同时计算等待、同时醒来一起发出，[05 B14]）；
- 新运行时：中间件放行，由 Limiter 保证间隔（两种引擎间隔规则相同）；
- 延迟规则与 Limiter 共用（通配 *.example.com 不再误匹配 badexample.com）。
"""

import asyncio
import time

import pytest

from crawlo import Request
from crawlo.core.runtime.limiter import DelayPolicy as LimiterPolicy
from crawlo.middleware.download_delay import DownloadDelayMiddleware
from crawlo.utils.request.delay import DelayPolicy
from tests.integration.test_core04_runtime_limiter import _crawl, site  # noqa: F401


@pytest.mark.parametrize("legacy", [True, False], ids=["legacy", "runtime"])
def test_concurrent_same_domain_requests_are_spaced(site, legacy):  # noqa: F811
    _crawl(
        site,
        [(i, "one") for i in range(6)],
        CONCURRENCY=8,
        DOWNLOAD_DELAY=0.2,
        LEGACY_ENGINE=legacy,
    )
    times = sorted(site.starts["one"])
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert len(times) == 6
    # 全量套件负载下 mock 站线程记录到达时间可能抖动，0.12 仍能检出无间隔并发
    assert min(gaps) >= 0.12, gaps


def test_delay_rules_shared_with_limiter():
    assert LimiterPolicy is DelayPolicy
    mw = DownloadDelayMiddleware(
        delay=1.0, domain_overrides={"*.example.com": 0.3, "api.example.com": 0.1}
    )
    assert mw._get_delay("api.example.com") == 0.1
    assert mw._get_delay("www.example.com") == 0.3
    assert mw._get_delay("example.com") == 0.3
    assert mw._get_delay("badexample.com") == 1.0  # 此前误匹配为 0.3（[05 B13]）
    assert mw.default_delay == 1.0 and mw.domain_overrides["api.example.com"] == 0.1


@pytest.mark.asyncio
async def test_reservation_spaces_concurrent_calls():
    mw = DownloadDelayMiddleware(delay=0.1)
    starts = []

    async def one():
        await mw.process_request(Request("http://a.com/x"), None)
        starts.append(time.monotonic())

    await asyncio.gather(*(one() for _ in range(4)))
    starts.sort()
    assert min(b - a for a, b in zip(starts, starts[1:])) >= 0.09
    assert mw._calculate_wait_time("a.com") > 0  # 下一次仍需等待
