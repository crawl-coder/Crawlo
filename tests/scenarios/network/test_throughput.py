"""SCN-A 慢速站点 + 高并发、下载延迟精度：

- 100 个请求、每个响应延迟 1 秒、CONCURRENCY=32：总耗时接近理论值 ceil(100/32)=4 秒，
  服务端观测到的在途峰值不超过 CONCURRENCY；
- DOWNLOAD_DELAY=0.5（关闭随机）：同一域名相邻两次请求到达服务端的间隔 ≥ 0.5s（误差 -30ms 以内），
  两个域名各自独立计时（按域名槽位）。
"""

from __future__ import annotations

import math

import pytest

from crawlo import Request

from .harness import assert_clean_logs, make_spider, record_measurement, run_crawl

pytestmark = pytest.mark.scenario

N_REQUESTS = 100
CONCURRENCY = 32
DELAY = 1.0


@pytest.mark.timeout(120)
@pytest.mark.parametrize("pool_per_host", ["default", "raised"])
def test_slow_site_high_concurrency(servers, site, combo, pool_per_host, request):
    """pool_per_host=default 时 CONNECTION_POOL_LIMIT_PER_HOST=20（默认）< CONCURRENCY=32；
    raised 时设为 64，只看并发调度本身"""
    base = servers.base
    k = f"conc-{combo.id}-{pool_per_host}"
    if pool_per_host == "default" and combo.lib == "aiohttp":
        request.applymarker(
            pytest.mark.xfail(
                strict=True,
                reason="SCN-A-10: aiohttp 下载器（含默认 HybridDownloader）的连接池单主机上限 "
                "CONNECTION_POOL_LIMIT_PER_HOST 默认 20，静默把 CONCURRENCY=32 压到 20，"
                "100×1s 需要 5 轮而不是 4 轮",
            )
        )

    def requests(spider):
        for i in range(N_REQUESTS):
            yield Request(f"{base}/delay?s={DELAY}&k={k}&i={i}", meta={"case": "slow"})

    settings = {"CONCURRENCY": CONCURRENCY, "DOWNLOAD_TIMEOUT": 20}
    if pool_per_host == "raised":
        settings["CONNECTION_POOL_LIMIT_PER_HOST"] = 64
    spider = make_spider(f"scn_{k}".replace("-", "_"), requests)
    result = run_crawl(spider, combo, settings, hard_timeout=90)

    times = site.times(k)
    assert len(times) == N_REQUESTS
    last_cb = max(ev["t"] for ev in result.events)
    span = last_cb - times[0]
    rounds = math.ceil(N_REQUESTS / CONCURRENCY)
    theoretical = rounds * DELAY
    peak = site.max_inflight.get(k)
    record_measurement(
        "slow_site_concurrency",
        combo,
        result,
        pool_per_host=pool_per_host,
        span=round(span, 3),
        theoretical=theoretical,
        server_peak_inflight=peak,
        max_concurrent_seen=result.stat("max_concurrent_seen"),
    )
    assert result.close_reason == "finished"
    assert result.stat("response_received_count") == N_REQUESTS
    assert result.stat("item_successful_count") == N_REQUESTS
    assert_clean_logs(result)
    assert peak <= CONCURRENCY, f"服务端在途峰值 {peak} 超过 CONCURRENCY={CONCURRENCY}"
    # 并发确实生效：峰值接近上限；总耗时不超过理论值 + 余量（新运行时 0.5s；
    # 现有引擎补位较慢，实测普遍多出约 1 轮，放宽到 1.5s）
    assert peak >= CONCURRENCY - 2, peak
    slack = 1.5 if combo.legacy else 0.5
    assert theoretical - 0.05 <= span <= theoretical + slack, (span, theoretical)


@pytest.mark.timeout(120)
def test_download_delay_precision(servers, site, combo):
    """DOWNLOAD_DELAY=0.5、RANDOMNESS=False、CONCURRENCY=8：两个域名（127.0.0.1 / localhost）
    各 6 个请求。同域相邻到达间隔 ≥ 0.47s；两域并行，总耗时约 5×0.5s 而非 11×0.5s"""
    k = combo.id
    hosts = {"a": servers.base, "b": servers.alt_base}

    def requests(spider):
        for i in range(6):
            for name, base in hosts.items():
                yield Request(
                    f"{base}/page?k=delay-{name}-{k}&i={i}", meta={"case": f"{name}{i}"}
                )

    spider = make_spider(f"scn_delay_{k}".replace("-", "_"), requests)
    result = run_crawl(
        spider,
        combo,
        {"DOWNLOAD_DELAY": 0.5, "RANDOMNESS": False, "CONCURRENCY": 8},
        hard_timeout=60,
    )
    gaps = {}
    for name in hosts:
        times = sorted(site.times(f"delay-{name}-{k}"))
        assert len(times) == 6, (name, len(times))
        gaps[name] = [round(b - a, 3) for a, b in zip(times, times[1:])]
    all_times = sorted(site.times(f"delay-a-{k}") + site.times(f"delay-b-{k}"))
    total = all_times[-1] - all_times[0]
    flat = [g for v in gaps.values() for g in v]
    record_measurement(
        "download_delay",
        combo,
        result,
        gaps=gaps,
        min_gap=min(flat),
        max_gap=max(flat),
        mean_gap=round(sum(flat) / len(flat), 3),
        total_span=round(total, 3),
    )
    assert result.close_reason == "finished"
    assert result.stat("response_received_count") == 12
    assert_clean_logs(result)
    # 同一域名：间隔不小于 DOWNLOAD_DELAY（容许 30ms 计时误差），也不应远大于它
    assert min(flat) >= 0.47, gaps
    assert max(flat) <= 0.5 + 0.35, gaps
    # 按域名独立计时：两个域名并行推进
    assert total <= 5 * 0.5 + 0.6, (total, gaps)
