#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
UTIL-09：time_utils 用 zoneinfo / 手写月份加法 / 懒导入 dateparser；
LogStats 用 monotonic，关闭路径不加载 dateparser（[10 UB-8]）。
"""

import asyncio
import subprocess
import sys
import textwrap
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from crawlo.utils import time_utils as tu

ROOT = Path(__file__).resolve().parents[2]


def _run(code: str) -> str:
    result = subprocess.run(
        [sys.executable, '-c', textwrap.dedent(code)],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=ROOT,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_import_time_utils_does_not_load_pytz_dateutil_dateparser():
    out = _run("""
        import sys
        import crawlo.utils.time_utils
        print(sorted(m for m in ('pytz', 'dateparser', 'dateutil.relativedelta')
                     if m in sys.modules))
    """)
    assert out.strip() == '[]'


def test_log_stats_lifecycle_does_not_load_dateparser():
    out = _run("""
        import sys, asyncio
        from unittest.mock import MagicMock
        from crawlo.extensions.log_stats import LogStats
        crawler = MagicMock()
        crawler.stats = {}
        ext = LogStats(crawler)
        asyncio.run(ext.spider_closed('finished'))
        assert isinstance(crawler.stats['cost_time(s)'], int)
        print('dateparser' in sys.modules, 'crawlo.utils.time_utils' in sys.modules)
    """)
    assert out.split() == ['False', 'False']


def test_log_stats_uses_monotonic(monkeypatch):
    from crawlo.extensions import log_stats

    clock = iter([100.0, 107.9])
    monkeypatch.setattr(
        log_stats, 'time', SimpleNamespace(monotonic=lambda: next(clock))
    )
    crawler = MagicMock()
    crawler.stats = {}
    ext = log_stats.LogStats(crawler)
    asyncio.run(ext.spider_closed('shutdown'))
    stats = crawler.stats
    assert stats['cost_time(s)'] == 7
    assert stats['reason'] == 'shutdown'
    for key in ('start_time', 'end_time'):
        datetime.strptime(stats[key], '%Y-%m-%d %H:%M:%S')


@pytest.mark.parametrize(
    'start, months, expected',
    [
        (datetime(2025, 1, 31), 1, datetime(2025, 2, 28)),
        (datetime(2024, 1, 31), 1, datetime(2024, 2, 29)),
        (datetime(2025, 3, 31), -1, datetime(2025, 2, 28)),
        (datetime(2025, 11, 15, 8, 30), 3, datetime(2026, 2, 15, 8, 30)),
        (datetime(2025, 1, 15), -13, datetime(2023, 12, 15)),
        (datetime(2025, 5, 10), 0, datetime(2025, 5, 10)),
        (datetime(2025, 12, 31), 12, datetime(2026, 12, 31)),
    ],
)
def test_add_months_clamps_like_relativedelta(start, months, expected):
    assert tu.TimeUtils.add(start, months=months) == expected


def test_add_days_and_months():
    assert tu.TimeUtils.add(datetime(2025, 1, 30), days=2, months=1) == datetime(
        2025, 3, 1
    )


def test_from_timestamp_with_tz_no_lmt_and_correct_instant():
    dt = tu.from_timestamp_with_tz(0, 'Asia/Shanghai')
    assert dt.utcoffset() == timedelta(hours=8)
    assert dt.replace(tzinfo=None) == datetime(1970, 1, 1, 8, 0, 0)
    assert dt.timestamp() == 0
    assert tu.from_timestamp_with_tz(0, 'UTC') == datetime(
        1970, 1, 1, tzinfo=timezone.utc
    )
    assert tu.from_timestamp_with_tz(0, 'No/Such_Zone') is None
    assert tu.from_timestamp_with_tz(0).tzinfo is None


def test_timezone_conversions_use_zoneinfo():
    src = datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)
    assert tu.to_timezone(src, 'Asia/Shanghai').utcoffset() == timedelta(hours=8)
    assert tu.to_local(src).utcoffset() == timedelta(hours=8)  # 默认时区不变
    assert tu.to_utc(tu.to_local(src)) == src
    assert tu.to_utc(src).utcoffset() == timedelta(0)
    assert tu.to_timezone(src, 'Invalid/Zone') is None


def test_time_diff_mixed_aware_naive_does_not_raise():
    aware = datetime(2025, 1, 1, tzinfo=timezone.utc)
    naive = aware.astimezone().replace(tzinfo=None) + timedelta(seconds=90)
    assert tu.time_diff(aware, naive) == 90
    assert tu.time_diff(aware, naive, unit='minutes') == 1


def test_is_recent_future_and_aware():
    assert tu.is_recent(datetime.now() - timedelta(days=1)) is True
    assert tu.is_recent(datetime.now() - timedelta(days=10)) is False
    assert tu.is_recent(datetime.now() + timedelta(days=1)) is False
    aware = datetime.now(timezone.utc) - timedelta(hours=1)
    assert tu.is_recent(aware) is True


def test_parse_still_handles_common_formats():
    assert tu.parse_time('2025-01-02 03:04:05') == datetime(2025, 1, 2, 3, 4, 5)
    assert tu.parse_time('2025年01月02日') == datetime(2025, 1, 2)
    assert tu.parse_time('') is None
