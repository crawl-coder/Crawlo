#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""
rc1：`crawlo run` 按关闭原因决定退出码，`--json` 输出关闭原因与最终统计

- Crawler 在 cleanup 后仍保留 ``close_reason`` 与 ``final_stats``（cleanup 会断开 ``_stats``）；
- ``_crawl_results`` 把 CrawlerProcess.crawl 的返回值（单个 Crawler / 含异常的列表）整理为结果；
- 关闭原因为 error 或爬取抛异常时 success=False，``main`` 返回 1。
"""

import asyncio
import json
import os
from types import SimpleNamespace

import pytest

from crawlo import Spider
from crawlo.commands.run import _crawl_results, main as run_main
from crawlo.core import application as app_mod
from crawlo.crawler import CrawlerProcess


# ---------------------------------------------------------------- _crawl_results


def _fake(name, reason, stats=None):
    return SimpleNamespace(
        spider_cls=type("S", (), {"name": name}), close_reason=reason, final_stats=stats
    )


def test_single_finished_is_success():
    [r] = _crawl_results(_fake("a", "finished", {"item_scraped_count": 3}), ["a"])
    assert r == {
        "spider": "a",
        "success": True,
        "reason": "finished",
        "stats": {"item_scraped_count": 3},
    }


def test_error_reason_is_failure():
    [r] = _crawl_results(_fake("a", "error"), ["a"])
    assert r["success"] is False and r["reason"] == "error"


def test_shutdown_and_missing_reason_are_not_failures():
    r1, r2 = _crawl_results([_fake("a", "shutdown"), SimpleNamespace()], ["a", "b"])
    # STAB-05：被中断（shutdown）不算成功，但退出码仍为 0（见 test_stab05_run_result）
    assert r1["success"] is False and r1["reason"] == "shutdown"
    # 取不到 Crawler 信息时按名字列表兜底、原因记 finished
    assert r2 == {"spider": "b", "success": True, "reason": "finished", "stats": None}


def test_exception_in_multi_results_is_failure():
    results = _crawl_results([_fake("a", "finished"), RuntimeError("boom")], ["a", "b"])
    assert results[0]["success"] is True
    assert results[1]["spider"] == "b" and results[1]["success"] is False
    assert (
        results[1]["reason"] == "error" and "RuntimeError: boom" in results[1]["error"]
    )


# ---------------------------------------------------------------- Crawler 保留结果


@pytest.fixture
def project(tmp_path, monkeypatch):
    pkg = tmp_path / "rc1_run_pkg"
    pkg.mkdir()
    (tmp_path / "crawlo.cfg").write_text(
        "[settings]\ndefault = rc1_run_pkg.settings\n", encoding="utf-8"
    )
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "settings.py").write_text(
        "PROJECT_NAME = 'rc1_run_pkg'\nSPIDER_MODULES = []\nRUN_MODE = 'standalone'\n"
        "LOG_LEVEL = 'ERROR'\nSTATS_DUMP = False\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    app_mod.reset_global_context()
    yield tmp_path
    app_mod.reset_global_context()


class _EmptySpider(Spider):
    name = "rc1_empty"

    def start_requests(self):
        return []


class _SeedErrorSpider(Spider):
    name = "rc1_seed_error"

    def start_requests(self):
        raise RuntimeError("seed failure")
        yield  # noqa: unreachable，使其成为生成器


class _ImmediateSeedErrorSpider(Spider):
    name = "rc1_immediate_seed_error"

    def start_requests(self):
        raise RuntimeError("seed failure at prepare")


def test_crawler_keeps_reason_and_stats_after_cleanup(project):
    crawler = asyncio.run(CrawlerProcess().crawl(_EmptySpider))
    assert crawler.close_reason == "finished"
    assert (
        isinstance(crawler.final_stats, dict)
        and crawler.final_stats.get("reason") == "finished"
    )
    assert crawler.stats is None  # cleanup 仍断开引用


def test_seed_error_reason_is_error(project):
    crawler = asyncio.run(CrawlerProcess().crawl(_SeedErrorSpider))
    assert crawler.close_reason == "error"
    [r] = _crawl_results(crawler, ["rc1_seed_error"])
    assert r["success"] is False and r["spider"] == "rc1_seed_error"


@pytest.mark.skipif(
    os.environ.get("CRAWLO_TEST_LEGACY_ENGINE", "").lower() in ("1", "true", "yes"),
    reason="只针对新运行时的 LifecycleStack；旧引擎测试轮（CRAWLO_TEST_LEGACY_ENGINE=1）不适用",
)
def test_seed_error_closes_lifecycle_stack(project, monkeypatch):
    """新运行时 start_requests 抛错时也要关闭 LifecycleStack，不泄漏下载器 session"""
    from crawlo.core.runtime.lifecycle import LifecycleStack

    orig_aclose = LifecycleStack.aclose

    async def spy_aclose(self):
        closed.extend(self.close_order)
        return await orig_aclose(self)

    closed = []
    monkeypatch.setattr(LifecycleStack, "aclose", spy_aclose)
    with pytest.raises(RuntimeError, match="seed failure at prepare"):
        asyncio.run(CrawlerProcess().crawl(_ImmediateSeedErrorSpider))
    assert "downloader.HybridDownloader" in closed


def test_run_all_json_warnings_go_to_stderr(project, capsys):
    """--json 的 stdout 只留一个 JSON 对象，-a / --config 警告走 stderr"""
    assert run_main(["all", "--json", "-a", "foo=bar", "--config", "x"]) == 1
    out = capsys.readouterr()
    data = json.loads(out.out)
    assert data["success"] is False and data["error"] == "未找到爬虫。"
    assert "-a 爬虫参数只对单个爬虫生效" in out.err
    assert "--config 参数暂不支持" in out.err


def test_run_all_console_warnings_stay_on_stdout(project, capsys):
    """非 --json 模式仍按原样在 stdout 提示警告"""
    assert run_main(["all", "-a", "foo=bar", "--config", "x"]) == 1
    out = capsys.readouterr()
    assert "-a 爬虫参数只对单个爬虫生效" in out.out
    assert "--config 参数暂不支持" in out.out
