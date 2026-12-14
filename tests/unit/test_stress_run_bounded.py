#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""scripts/stress_run.py 自身内存有上限（rc1 24 小时长跑 RSS 线性上涨的根因）

此前 LagProbe 把每个事件循环延迟样本（每 0.1 秒一个）存进列表、每轮快照也全部留在
report 中，脚本自身约 3 KB/轮线性增长，被误读为框架泄漏。
"""

import importlib.util
import random
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load():
    spec = importlib.util.spec_from_file_location(
        "stress_run_under_test", ROOT / "scripts" / "stress_run.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_lag_probe_memory_does_not_grow_with_samples():
    mod = _load()
    probe = mod.LagProbe()
    rng = random.Random(0)

    def feed(n):
        for _ in range(n):
            probe.record(rng.expovariate(1 / 0.5))  # 典型亚毫秒级延迟

    feed(20_000)  # 预热：直方图桶基本建满
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        feed(200_000)  # 相当于约 5.5 小时的采样
        grown = tracemalloc.get_traced_memory()[0] - before
    finally:
        tracemalloc.stop()
    assert probe.count == 220_000
    # 列表实现下 20 万个 float 约 6 MB；直方图只会新增少量尾部桶
    assert grown < 64 * 1024, grown
    assert len(probe.histogram) < 2_000


def test_lag_probe_percentiles_match_exact():
    mod = _load()
    rng = random.Random(1)
    values = [rng.uniform(0, 50) for _ in range(5_000)] + [123.4567]
    probe = mod.LagProbe()
    for v in values:
        probe.record(v)
    exact = mod._percentiles(values)
    approx = probe.percentiles()
    assert approx["max_ms"] == exact["max_ms"]
    for key in ("p50_ms", "p95_ms", "p99_ms"):
        # 直方图桶为 3 位有效数字
        assert abs(approx[key] - exact[key]) <= max(0.06, exact[key] * 0.01), key

    probe.record(-3.0)  # 负值按 0 计
    assert probe.count == len(values) + 1
    probe.reset()
    assert probe.count == 0
    assert probe.percentiles()["p99_ms"] == -1


def test_bounded_series_keeps_evenly_spaced_points():
    mod = _load()
    series = mod.BoundedSeries(max_points=100)
    for i in range(10_000):
        series.append(i)
    assert series.seen == 10_000
    assert 50 <= len(series) < 100
    assert series.items[0] == 0
    steps = {b - a for a, b in zip(series.items, series.items[1:])}
    assert steps == {series.stride}

    small = mod.BoundedSeries(max_points=100)
    for i in range(10):
        small.append(i)
    assert small.items == list(range(10))
