# -*- coding: UTF-8 -*-
"""SCN-C 单机极限规模（``-m extreme``；结果写到 ``$SCN_C_TMP/reports``）。

- 10 万页面（新运行时 / 现有引擎各一次）：吞吐、RSS 峰值与曲线、结束后回落、FD、事件循环延迟；
- ``CONCURRENCY=1000``：稳定性、FD / 连接是否泄漏；
- 1 万个不同域名：下载器不支持自定义 DNS 解析（aiohttp 默认解析器），改为经 mock 站点做 HTTP 代理
  （客户端不解析目标域名，mock 站点按 Host 头计数），框架侧看到的是 1 万个真实不同的域名；
- 超大单页（50MB HTML）与一页 10 万个链接的解析与入队。

断言宽松：不崩溃、不重不漏、内存有界；具体数据见报告。
"""

import time
from pathlib import Path

import pytest

from tests.scenarios._scn_c.harness import run_inproc, tree_paths, write_report

pytestmark = [pytest.mark.scenario, pytest.mark.extreme]

STANDALONE = {
    "RUN_MODE": "standalone",
    "QUEUE_TYPE": "memory",
    "FILTER_CLASS": "crawlo.filters.MemoryFilter",
    "DEFAULT_DEDUP_PIPELINE": "crawlo.pipelines.MemoryDedupPipeline",
    "LOG_LEVEL": "WARNING",
    "STATS_DUMP": False,
    "DOWNLOAD_DELAY": 0,
    "RANDOMNESS": False,
    "DOWNLOADER": "crawlo.downloader.AioHttpDownloader",
    "DOWNLOAD_TIMEOUT": 30,
}


def _settings(**overrides):
    s = dict(STANDALONE)
    s.update(overrides)
    return s


def _summary(report):
    return {
        k: report.get(k)
        for k in (
            "reason",
            "elapsed_s",
            "pages",
            "pages_per_s",
            "rss_start_mb",
            "rss_peak_mb",
            "rss_after_gc_mb",
            "fd_peak",
            "fd_after",
            "lag",
        )
    }


@pytest.mark.parametrize("engine", ["runtime", "legacy"])
def test_100k_pages_standalone(site, workdir, engine):
    n, f = 100_000, 10
    conf = {
        "base": site.base,
        "seeds": [f"/t/0?n={n}&f={f}"],
        "follow": True,
        "log_parsed": False,
        "out_dir": str(workdir / "out"),
    }
    settings = _settings(CONCURRENCY=64, LEGACY_ENGINE=(engine == "legacy"))
    report = run_inproc(conf, settings, f"standalone_100k_{engine}", timeout=900)
    counts = site.counts()
    pages = {k: v for k, v in counts.items() if k.startswith("/t/")}
    summary = _summary(report)
    summary["distinct_fetched"] = len(pages)
    summary["max_fetch_per_url"] = max(pages.values()) if pages else 0
    write_report(
        f"standalone_100k_{engine}", {**summary, "rss_curve": report["rss_curve"]}
    )
    print(summary)
    assert report["reason"] == "finished"
    assert set(pages) == set(tree_paths(n, f))
    assert summary["max_fetch_per_url"] == 1
    assert report["rss_peak_mb"] < 1500
    assert report["fd_after"] <= 64


def test_concurrency_1000_no_fd_leak(site, workdir):
    """CONCURRENCY=1000、连接池 1000（单主机不限）、每页 200ms：峰值在途应接近 1000，结束后 FD 回落"""
    n = 20_000
    conf = {
        "base": site.base,
        "seed_range": ["/s/", 0, n, "?d=200"],
        "follow": False,
        "log_parsed": False,
        "out_dir": str(workdir / "out"),
    }
    settings = _settings(
        CONCURRENCY=1000,
        CONNECTION_POOL_LIMIT=1000,
        CONNECTION_POOL_LIMIT_PER_HOST=0,
    )
    report = run_inproc(conf, settings, "standalone_c1000", timeout=900)
    time.sleep(1.3)
    snap = site.snapshot()
    pages = {k: v for k, v in snap["counts"].items() if k.startswith("/s/")}
    summary = _summary(report)
    summary["site_max_inflight_sum"] = snap["max_inflight"]
    summary["distinct_fetched"] = len(pages)
    summary["errors"] = {
        k: v for k, v in report["stats"].items() if "error" in k or "exception" in k
    }
    write_report("standalone_c1000", {**summary, "rss_curve": report["rss_curve"]})
    print(summary)
    assert report["reason"] == "finished"
    assert len(pages) == n and max(pages.values()) == 1
    # 理论上限 1000 / 0.2s = 5000 页/秒；至少达到 1/4（mock 站点 4 进程与爬虫同机竞争 CPU）
    assert report["pages_per_s"] > 1000, report["pages_per_s"]
    assert report["fd_peak"] < 1500
    assert report["fd_after"] <= 64, "爬取结束后仍有大量 FD 未关闭（连接泄漏）"


@pytest.mark.parametrize(
    "nofile",
    [
        0,
        pytest.param(
            1024,
            marks=pytest.mark.xfail(
                strict=True,
                reason=(
                    "SCN-C-08: 大量不同域名时 aiohttp 按主机保留空闲 keep-alive 连接（keepalive_timeout=15s，"
                    "CONNECTION_POOL_LIMIT 只限制在用连接），并发 128 下 FD 仍涨到约 1 万；FD 上限 1024 时 "
                    "'Too many open files'，约 90% 页面下载失败，运行仍以 finished 结束"
                ),
            ),
        ),
    ],
)
def test_10k_domains_via_proxy(site, workdir, nofile):
    """1 万个不同域名（d<i>.scn.test，每域名 2 页）经 mock 站点代理：全部抓到且只抓一次，
    内存有界（Limiter / 下载器按域名的状态不随域名数无界增长）。

    ``nofile=1024``：爬虫进程 FD 软限制取 Linux 常见默认值 1024（并发只有 128）。"""
    domains = 10_000
    conf = {
        "base": "",
        "seed_range": ["http://d", 0, domains, ".scn.test/t/0?n=2&f=1"],
        "follow": True,
        "proxy": site.base,
        "log_parsed": False,
        "out_dir": str(workdir / "out"),
    }
    settings = _settings(CONCURRENCY=128)
    name = f"standalone_10k_domains_nofile{nofile}"
    report = run_inproc(conf, settings, name, timeout=900, nofile=nofile)
    time.sleep(1.3)
    snap = site.snapshot()
    counts = snap["counts"]
    summary = _summary(report)
    summary["distinct_fetched"] = len(counts)
    summary["max_fetch_per_url"] = max(counts.values()) if counts else 0
    summary["hosts_seen"] = snap["hosts"]
    write_report(name, {**summary, "rss_curve": report["rss_curve"]})
    print(summary)
    assert report["reason"] == "finished"
    assert len(counts) == domains * 2, len(counts)
    assert summary["max_fetch_per_url"] == 1
    assert report["rss_peak_mb"] < 1500


@pytest.mark.parametrize("maxsize", ["default", "64MB"])
def test_50mb_single_page(site, workdir, maxsize):
    """50MB HTML：默认 DOWNLOAD_MAXSIZE=10MB 时被拒（不崩溃、正常结束）；调到 64MB 后能下载并解析"""
    conf = {
        "base": site.base,
        "seeds": ["/big?mb=50"],
        "follow": False,
        "out_dir": str(workdir / "out"),
    }
    extra = {} if maxsize == "default" else {"DOWNLOAD_MAXSIZE": 64 * 1024 * 1024}
    settings = _settings(CONCURRENCY=4, MAX_RETRY_TIMES=0, **extra)
    report = run_inproc(conf, settings, f"standalone_50mb_{maxsize}", timeout=600)
    parsed = (workdir / "out").glob("parsed.*.txt")
    parsed_lines = sum(len(Path(p).read_text().splitlines()) for p in parsed)
    summary = _summary(report)
    summary["parsed"] = parsed_lines
    summary["response_bytes"] = report["stats"].get("response_total_bytes")
    write_report(f"standalone_50mb_{maxsize}", summary)
    print(summary)
    assert report["reason"] == "finished"
    if maxsize == "default":
        assert parsed_lines == 0
    else:
        assert parsed_lines == 1
        assert report["rss_peak_mb"] < 2048


def test_100k_links_on_one_page(site, workdir):
    """一页 10 万个链接：解析 + 入队 + 抓取全部叶子页，不重不漏"""
    n = 100_000
    conf = {
        "base": site.base,
        "seeds": [f"/links?n={n}&p=/s/"],
        "follow": True,
        "log_parsed": False,
        "out_dir": str(workdir / "out"),
    }
    settings = _settings(CONCURRENCY=64)
    report = run_inproc(conf, settings, "standalone_100k_links", timeout=900)
    counts = site.counts()
    leafs = {k: v for k, v in counts.items() if k.startswith("/s/")}
    summary = _summary(report)
    summary["distinct_fetched"] = len(leafs)
    write_report("standalone_100k_links", {**summary, "rss_curve": report["rss_curve"]})
    print(summary)
    assert report["reason"] == "finished"
    assert len(leafs) == n and max(leafs.values()) == 1
    assert report["rss_peak_mb"] < 1500
