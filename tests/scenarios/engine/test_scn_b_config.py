"""SCN-B 配置边界：非法取值在 SETTINGS_VALIDATION=warn / strict 下的行为（进程内）。

``crawlo run -s`` 的覆盖优先级与 strict 下的退出码见 test_scn_b_cli.py。
"""

import pytest

from crawlo import Request, Spider
from tests.scenarios.engine._scn_b import (
    make_settings,
    run_child,
    run_crawl,
    unique,
)

pytestmark = [pytest.mark.scenario, pytest.mark.timeout(60)]

BAD_VALUES = {
    "concurrency_0": {"CONCURRENCY": 0},
    "concurrency_negative": {"CONCURRENCY": -3},
    "delay_negative": {"DOWNLOAD_DELAY": -1},
    "log_level_invalid": {"LOG_LEVEL": "FOO"},
    "enqueue_policy_invalid": {"ENQUEUE_FULL_POLICY": "bogus"},
    "watermark_above_1": {"SEED_QUEUE_WATERMARK": 2.0},
    "max_queue_0": {"SCHEDULER_MAX_QUEUE_SIZE": 0},
    "random_range_reversed": {"RANDOMNESS": True, "RANDOM_RANGE": [2.0, 0.5]},
}


def _spider(site, tag, n=5):
    class S(Spider):
        name = unique("cfg")

        def start_requests(self):
            for i in range(n):
                yield Request(site.url(tag, f"p{i}"))

        def parse(self, response):
            yield {"i": response.url}

    return S


_SCN_B_03 = (
    "SCN-B-03：现有引擎 CONCURRENCY<=0（warn 模式只告警）：0 时挂死（wait_for 超时与首个 SIGINT 都无法结束，"
    "需第二个信号强制退出），负数时 asyncio.Semaphore 抛 ValueError 导致爬取失败；新运行时按 max(1, n) 兜底"
)
_SCN_B_04 = (
    "SCN-B-04：SCHEDULER_MAX_QUEUE_SIZE=0 校验不报告（schema 无 min），QueueManager 按容量 0 处理："
    "每个种子等待 ENQUEUE_DROP_TIMEOUT（默认 50s）后被丢弃，表现为挂死 / 0 页（内存后端注释称 0=不限制）"
)
_XFAIL_WARN = {
    ("legacy", "concurrency_0"): _SCN_B_03,
    ("legacy", "concurrency_negative"): _SCN_B_03,
    ("runtime", "max_queue_0"): _SCN_B_04,
    ("legacy", "max_queue_0"): _SCN_B_04,
}


def _warn_params():
    for engine in ("runtime", "legacy"):
        for case in sorted(BAD_VALUES):
            reason = _XFAIL_WARN.get((engine, case))
            marks = [pytest.mark.xfail(strict=True, reason=reason)] if reason else []
            yield pytest.param(
                engine == "legacy", case, id=f"{engine}-{case}", marks=marks
            )


@pytest.mark.parametrize("legacy_engine, case", list(_warn_params()))
def test_bad_value_warn_mode_still_runs(site, legacy_engine, case):
    """warn（默认）：非法取值只告警，爬虫照常完成、不挂死（框架按下限兜底）。

    在子进程中运行（爬取 8 秒超时，14 秒未结束即判定挂死并杀掉），避免挂死拖住 pytest 进程。
    """
    extra = {**BAD_VALUES[case], "SETTINGS_VALIDATION": "warn", "LOG_LEVEL": "CRITICAL"}
    if case == "random_range_reversed":
        extra["DOWNLOAD_DELAY"] = 0.01
    out = run_child(site, legacy_engine, extra, n=5)
    assert not out["hung"], f"挂死：{out}"
    assert out.get("error") is None, out
    assert out["reason"] == "finished", out
    assert out["pages"] == 5, out


@pytest.mark.parametrize(
    "case",
    [
        "concurrency_0",
        "concurrency_negative",
        "delay_negative",
        "log_level_invalid",
        "enqueue_policy_invalid",
    ],
)
def test_bad_value_strict_mode_rejected(site, legacy_engine, case):
    """strict：schema 声明了取值约束的非法值在启动时报错（ConfigValidationError），不发出任何请求"""
    tag = unique("cfgs")
    extra = {**BAD_VALUES[case], "SETTINGS_VALIDATION": "strict"}
    with pytest.raises(Exception) as exc_info:
        run_crawl(_spider(site, tag), make_settings(legacy_engine, extra), timeout=30)
    assert "ConfigValidationError" in type(
        exc_info.value
    ).__name__ or "配置校验未通过" in str(exc_info.value), repr(exc_info.value)
    assert site.count(tag) == 0


def test_typo_key_strict_rejected(site, legacy_engine):
    """strict：疑似拼写错误（CONCURENCY）报错"""
    tag = unique("cfgt")
    with pytest.raises(Exception) as exc_info:
        run_crawl(
            _spider(site, tag),
            make_settings(
                legacy_engine, {"CONCURENCY": 3, "SETTINGS_VALIDATION": "strict"}
            ),
            timeout=30,
        )
    assert "CONCURRENCY" in str(exc_info.value)
    assert site.count(tag) == 0


def test_unknown_scrapy_key_depth_limit_not_reported(site, legacy_engine):
    """DEPTH_LIMIT 不是 Crawlo 的配置项且与已知配置名不相似：strict 下也不报告（按设计不报告业务自定义键），
    也不生效——Scrapy 用户迁移时可能误以为生效（观察项 SCN-B-OBS-3）"""
    tag = unique("cfgd")
    r = run_crawl(
        _spider(site, tag),
        make_settings(
            legacy_engine, {"DEPTH_LIMIT": 1, "SETTINGS_VALIDATION": "strict"}
        ),
        timeout=30,
    )
    assert r.reason == "finished"
    assert site.count(tag) == 5
