#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
RuntimeEngine — 新运行时的引擎外壳（CORE-13）
============================================

``LEGACY_ENGINE = False`` 时由 :func:`crawlo.core.runtime.build_engine` 构造。
对外保持 ``Engine`` 的全部公开方法与属性（继承而来），因此用户代码、扩展与
``isinstance(engine, Engine)`` 判断都不需要修改。

a2 期间按方案 3.15 逐步替换内部实现：每个主线 PR 在这里接入一个新组件
（Limiter → Dispatcher → RequestRunner …），尚未接入的部分沿用现有引擎的实现。
"""

from typing import Any, Optional

from crawlo.core.engine import Engine


class RuntimeEngine(Engine):
    """新运行时（a2 进行中；当前行为与现有引擎相同）"""

    #: 是否为新运行时（下层组件据此判断，见 :attr:`limiter`）
    is_runtime_engine = True

    def __init__(self, crawler):
        super().__init__(crawler)
        # 唯一限流点（CORE-04 接入）。下层组件按"是否注入了 Limiter"切换行为：
        # 注入后下载器信号量、DownloadDelayMiddleware 占槽睡眠、QueueManager 背压延迟
        # 全部让位给 Limiter；未注入（旧引擎）时保持 1.7 行为
        self.limiter: Optional[Any] = None


__all__ = ["RuntimeEngine"]
