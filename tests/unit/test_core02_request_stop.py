#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""CORE-02：request_stop 与种子失败标记的原因优先级（shutdown 不被覆盖）"""

from tests.unit.test_engine_phase4 import _make_minimal_engine


def test_request_stop_sets_reason_and_wakes_loop():
    engine = _make_minimal_engine()
    engine.running = True

    engine.request_stop('error')

    assert engine.close_reason == 'error'
    assert engine.running is False
    assert engine._request_available.is_set()


def test_shutdown_reason_is_not_overwritten():
    engine = _make_minimal_engine()
    engine._close_reason = 'shutdown'

    engine.request_stop('error')
    engine._mark_seed_error()

    assert engine.close_reason == 'shutdown'


def test_seed_error_does_not_stop_running():
    """种子失败只记原因，已入队的请求继续处理"""
    engine = _make_minimal_engine()
    engine.running = True

    engine._mark_seed_error()

    assert engine.close_reason == 'error'
    assert engine.running is True
