#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
按 ``LEGACY_ENGINE`` 构造引擎（CORE-13）
======================================
Engine 只在这里构造：``Crawler`` 与（已弃用的）``crawlo.core.factories`` 都调用 :func:`build_engine`。
"""


def use_legacy_engine(settings) -> bool:
    """``LEGACY_ENGINE`` 的取值（缺省 True：a2 期间默认运行现有引擎）"""
    if settings is None:
        return True
    getter = getattr(settings, "get_bool", None)
    if getter is not None:
        return bool(getter("LEGACY_ENGINE", True))
    from crawlo.utils.coerce import parse_bool

    value = settings.get("LEGACY_ENGINE", True) if hasattr(settings, "get") else True
    parsed = parse_bool(value)
    return True if parsed is None else parsed


def build_engine(crawler):
    """按 ``crawler.settings`` 的 ``LEGACY_ENGINE`` 构造现有引擎或新运行时"""
    if use_legacy_engine(getattr(crawler, "settings", None)):
        from crawlo.core.engine import Engine

        return Engine(crawler)
    from crawlo.core.runtime.engine import RuntimeEngine

    return RuntimeEngine(crawler)


__all__ = ["build_engine", "use_legacy_engine"]
