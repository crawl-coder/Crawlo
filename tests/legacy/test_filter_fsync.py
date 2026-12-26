"""
TEST-11 开关矩阵：FILTER_FSYNC 两种取值的行为用例

'always'（1.7 旧行为）：MemoryFileFilter 每写入一条指纹都 flush+fsync；
'interval'（1.8 默认，新行为）：写入缓冲，至多每 FSYNC_INTERVAL 秒落盘一次，定时回调保证最后一批落盘；
'close'：只在关闭时落盘（QUE-09）。
"""

import asyncio

import pytest

from crawlo import Request
from crawlo.filters import memory_filter as mf_module
from crawlo.filters.memory_filter import MemoryFileFilter
from crawlo.settings.setting_manager import SettingManager


class _Crawler:
    def __init__(self, request_dir, mode):
        self.settings = SettingManager()
        self.settings.set("REQUEST_DIR", str(request_dir))
        if mode is not None:
            self.settings.set("FILTER_FSYNC", mode)
        self.stats = None


@pytest.fixture
def fsync_calls(monkeypatch):
    calls = []
    real = mf_module.os.fsync

    def _spy(fd):
        calls.append(fd)
        real(fd)

    monkeypatch.setattr(mf_module.os, "fsync", _spy)
    return calls


def _lines(path):
    return [x for x in path.read_text(encoding="utf-8").splitlines() if x]


async def test_always_old_value_fsyncs_every_fingerprint(tmp_path, fsync_calls):
    f = MemoryFileFilter(_Crawler(tmp_path, "always"))
    try:
        for i in range(5):
            await f.requested_async(Request(f"http://example.com/{i}"))
        assert len(fsync_calls) == 5
        assert len(_lines(tmp_path / "request_fingerprints.txt")) == 5
    finally:
        f.close()


async def test_interval_new_default_batches_fsync(tmp_path, fsync_calls):
    f = MemoryFileFilter(_Crawler(tmp_path, None))
    assert f._fsync_mode == "interval"
    f.FSYNC_INTERVAL = 0.05
    try:
        for i in range(100):
            await f.requested_async(Request(f"http://example.com/{i}"))
        assert len(fsync_calls) <= 2  # 不是每条一次
        await asyncio.sleep(0.2)  # 定时回调把最后一批落盘
        assert not f._dirty
        assert len(_lines(tmp_path / "request_fingerprints.txt")) == 100
    finally:
        f.close()


async def test_close_value_fsyncs_only_on_close(tmp_path, fsync_calls):
    f = MemoryFileFilter(_Crawler(tmp_path, "close"))
    for i in range(20):
        await f.requested_async(Request(f"http://example.com/{i}"))
    assert fsync_calls == []
    await f.closed()
    assert len(fsync_calls) == 1
    assert len(_lines(tmp_path / "request_fingerprints.txt")) == 20
