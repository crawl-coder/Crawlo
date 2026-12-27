# -*- coding: UTF-8 -*-
"""STAB-05：关闭结果可见——中断不算成功、检查点保存失败以 1 退出（真实进程见 tests/cli/test_stab05_shutdown_result.py）"""

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from crawlo.commands.run import _crawl_results, _exit_failed
from crawlo.core.checkpoint_coordinator import CheckpointCoordinator
from crawlo.settings.setting_manager import SettingManager


def _fake(reason, checkpoint_saved=None):
    return SimpleNamespace(
        spider_cls=type("S", (), {"name": "a"}),
        close_reason=reason,
        final_stats={},
        checkpoint_saved=checkpoint_saved,
    )


def test_shutdown_is_not_success_but_exit_zero():
    [r] = _crawl_results(_fake("shutdown"), ["a"])
    assert r["success"] is False and r["reason"] == "shutdown"
    assert "checkpoint_saved" not in r
    assert _exit_failed(r) is False


def test_checkpoint_saved_field_and_exit_code():
    [ok] = _crawl_results(_fake("shutdown", True), ["a"])
    assert ok["checkpoint_saved"] is True and ok["success"] is False
    assert _exit_failed(ok) is False
    [bad] = _crawl_results(_fake("shutdown", False), ["a"])
    assert bad["checkpoint_saved"] is False and bad["success"] is False
    assert _exit_failed(bad) is True


def test_finished_and_closespider_still_success():
    for reason in ("finished", "closespider_itemcount"):
        [r] = _crawl_results(_fake(reason), ["a"])
        assert r["success"] is True and not _exit_failed(r)


def _coordinator(tmp_path, **settings):
    base = {
        "CHECKPOINT_ENABLED": True,
        "CHECKPOINT_DIR": str(tmp_path / "ckpt"),
        "PROJECT_NAME": "p",
    }
    base.update(settings)
    logger = logging.getLogger("stab05.coordinator")
    return CheckpointCoordinator(SettingManager(base), logger), logger


def test_coordinator_records_save_failure(tmp_path, caplog):
    coord, _ = _coordinator(tmp_path)
    spider = SimpleNamespace(name="s")
    with patch(
        "crawlo.core.checkpoint_coordinator.CheckpointManager.save",
        AsyncMock(return_value=False),
    ):
        with caplog.at_level(logging.ERROR, logger="stab05.coordinator"):
            result = asyncio.run(coord.save_checkpoint(None, spider, None, True))
    assert result is False and coord.saved is False
    assert any("Checkpoint NOT saved" in r.getMessage() for r in caplog.records)


def test_coordinator_records_exception_as_failure(tmp_path):
    coord, _ = _coordinator(tmp_path)
    with patch(
        "crawlo.core.checkpoint_coordinator.CheckpointManager.save",
        AsyncMock(side_effect=OSError(28, "No space left on device")),
    ):
        result = asyncio.run(
            coord.save_checkpoint(None, SimpleNamespace(name="s"), None, True)
        )
    assert result is False and coord.saved is False


def test_coordinator_not_attempted_stays_none(tmp_path):
    coord, _ = _coordinator(tmp_path)
    assert (
        asyncio.run(coord.save_checkpoint(None, SimpleNamespace(name="s"), None, False))
        is None
    )
    assert coord.saved is None
    disabled, _ = _coordinator(tmp_path, CHECKPOINT_ENABLED=False)
    assert (
        asyncio.run(
            disabled.save_checkpoint(None, SimpleNamespace(name="s"), None, True)
        )
        is None
    )
    assert disabled.saved is None


def test_crawler_records_checkpoint_result():
    from crawlo.crawler._crawler import Crawler

    crawler = Crawler.__new__(Crawler)
    crawler.checkpoint_saved = None
    crawler._engine = SimpleNamespace(_checkpoint=SimpleNamespace(saved=False))
    crawler._record_checkpoint_result()
    assert crawler.checkpoint_saved is False
    crawler._engine = SimpleNamespace(_checkpoint=SimpleNamespace(saved=None))
    crawler.checkpoint_saved = None
    crawler._record_checkpoint_result()
    assert crawler.checkpoint_saved is None
