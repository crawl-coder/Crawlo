#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""LOG-02：全部 logger 共用一个文件 handler，轮转后备份只含本时段日志、无误报（修 [06 B11]）"""

import logging
import time
import uuid

import pytest

from crawlo.logging.factory import LoggerFactory, is_shared_file_handler
from crawlo.logging.manager import LogManager


@pytest.fixture
def file_logging(tmp_path):
    manager = LogManager()
    manager.reset()
    LoggerFactory.clear_cache()
    log_file = tmp_path / "app.log"
    manager.configure(
        LOG_FILE=str(log_file),
        LOG_LEVEL="INFO",
        LOG_CONSOLE_ENABLED=False,
        LOG_FILE_ENABLED=True,
        LOG_FILE_WHEN="S",
        LOG_FILE_BACKUP_COUNT=10,
    )
    yield log_file
    for name in list(LoggerFactory._logger_cache.keys()):
        for h in LoggerFactory.get_logger(name).handlers[:]:
            LoggerFactory.get_logger(name).removeHandler(h)
            h.close()
    manager.reset()
    LoggerFactory.clear_cache()


def _file_handlers(logger):
    return [h for h in logger.handlers if isinstance(h, logging.FileHandler)]


def test_loggers_share_one_file_handler(file_logging):
    names = [f"log02.{uuid.uuid4().hex[:6]}.{i}" for i in range(3)]
    handlers = {
        id(h) for n in names for h in _file_handlers(LoggerFactory.get_logger(n))
    }
    assert len(handlers) == 1
    assert is_shared_file_handler(_file_handlers(LoggerFactory.get_logger(names[0]))[0])


def test_rotation_keeps_each_period_in_its_own_file(file_logging, caplog):
    loggers = [LoggerFactory.get_logger(f"log02.rot.{i}") for i in range(3)]
    for i, lg in enumerate(loggers):
        lg.info(f"first-{i}")
    time.sleep(1.2)  # when='S'：跨过一个轮转周期
    for i, lg in enumerate(loggers):
        lg.info(f"second-{i}")

    current = file_logging.read_text(encoding="utf-8")
    backups = sorted(file_logging.parent.glob("app.log.*"))
    backup_text = "".join(p.read_text(encoding="utf-8") for p in backups)

    assert all(f"second-{i}" in current for i in range(3))
    assert not any(f"first-{i}" in current for i in range(3))
    assert all(f"first-{i}" in backup_text for i in range(3))
    assert not any(f"second-{i}" in backup_text for i in range(3))
    assert "重命名" not in caplog.text and "rename" not in caplog.text.lower()


def test_set_file_path_swaps_single_handler(file_logging, tmp_path):
    loggers = [LoggerFactory.get_logger(f"log02.swap.{i}") for i in range(2)]
    old = _file_handlers(loggers[0])[0]
    assert LogManager().set_file_path(str(tmp_path / "worker-1.log"))

    new_handlers = {id(_file_handlers(lg)[0]) for lg in loggers}
    assert len(new_handlers) == 1
    assert _file_handlers(loggers[0])[0] is not old
    loggers[1].info("after-swap")
    assert "after-swap" in (tmp_path / "worker-1.log").read_text(encoding="utf-8")
