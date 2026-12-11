#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
新运行时（1.8，CORE-13；方案 3.15）
==================================

1.8 的引擎重写不在 ``core/engine*.py`` 上原地改写，而是在本包中写新运行时，
由 ``LEGACY_ENGINE`` 开关选择：

- ``LEGACY_ENGINE = True``（a2 默认）：现有引擎原样运行；
- ``LEGACY_ENGINE = False``：新运行时（对外仍是 ``Engine`` 的公开方法，用户代码无需修改）。

b1 起默认值改为 False，2.0 删除旧引擎与开关。

a2 期间新运行时逐个 PR 补齐（Limiter、Dispatcher、RequestRunner、SeedFeeder、OutputHandler、
RequestSink、RuntimeBuilder）；尚未替换的部分沿用现有引擎的实现。
"""

from crawlo.core.runtime.builder import build_engine, use_legacy_engine
from crawlo.core.runtime.engine import RuntimeEngine

__all__ = ["RuntimeEngine", "build_engine", "use_legacy_engine"]
