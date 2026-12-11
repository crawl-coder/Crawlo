#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
RuntimeEngine — 新运行时的引擎（CORE-13 骨架，CORE-04 接入 Limiter）
====================================================================

``LEGACY_ENGINE = False`` 时由 :func:`crawlo.core.runtime.build_engine` 构造。
对外保持 ``Engine`` 的全部公开方法与属性（继承而来），因此用户代码、扩展与
``isinstance(engine, Engine)`` 判断都不需要修改。

已接入：

- **Limiter**（CORE-04）：全局 ``CONCURRENCY`` + ``CONCURRENCY_PER_DOMAIN`` + 槽外域名延迟
  （``DOWNLOAD_DELAY`` / ``DOWNLOAD_DELAY_OVERRIDES`` / ``RANDOMNESS``）是唯一限流点；
  每请求一个任务；TaskManager 只做在途登记（不再有自适应并发）；
  ``DownloadDelayMiddleware`` 检测到 Limiter 后直接放行。

尚未接入的部分（种子供给、输出处理、退出状态机、ClusterNode）沿用现有引擎的实现。
"""

from collections import Counter

from crawlo.core.engine import Engine
from crawlo.core.runtime.dispatch import RuntimeDispatcher
from crawlo.core.runtime.limiter import DelayPolicy, Limiter
from crawlo.utils.request.slot import request_slot


class RuntimeEngine(Engine):
    """新运行时（a2 进行中）"""

    #: 是否为新运行时（下层组件据此判断，见 :attr:`limiter`）
    is_runtime_engine = True

    def __init__(
        self,
        crawler,
        dispatcher=None,
        distributed=None,
        dispatcher_cls=None,
        distributed_cls=None,
    ):
        settings = crawler.settings
        # 用户经 ENGINE_DISPATCHER_CLASS 指定了派发器时尊重之，否则用新运行时的派发器
        if (
            dispatcher is None
            and dispatcher_cls is None
            and not settings.get("ENGINE_DISPATCHER_CLASS")
        ):
            dispatcher_cls = RuntimeDispatcher
        concurrency = max(1, settings.get_int("CONCURRENCY", 8))
        per_domain = settings.get_int("CONCURRENCY_PER_DOMAIN", 0) or concurrency
        self._unslotted = 0  # 已派发、尚未拿到 Limiter 槽的请求数
        # 已出队、尚未进入 Limiter.acquire 的请求数（按域名），计入饱和判断（CORE-11）
        self._pending_by_domain: Counter = Counter()
        self._saturated_skips = 0
        self._ready_window = 2 * concurrency
        self._max_waiting = max(
            self._ready_window, settings.get_int("LIMITER_MAX_WAITING", 1000)
        )
        self.delay_policy = DelayPolicy.from_settings(settings)
        # 唯一限流点。下层组件按"是否注入了 Limiter"切换行为：注入后 DownloadDelayMiddleware
        # 占槽睡眠等让位给 Limiter；未注入（现有引擎）时保持 1.7 行为
        self.limiter: Limiter = Limiter(
            concurrency,
            per_domain=per_domain,
            delay_fn=self.delay_policy,
            on_change=self._on_limiter_change,
        )
        super().__init__(
            crawler,
            dispatcher=dispatcher,
            distributed=distributed,
            dispatcher_cls=dispatcher_cls,
            distributed_cls=distributed_cls,
        )

    def _on_limiter_change(self) -> None:
        dispatcher = getattr(self, "_dispatcher", None)
        notify = getattr(dispatcher, "_notify_slot_available", None)
        if notify is not None:
            notify()
        # 饱和域名的等待请求减少后，主循环需要重新出队（否则会按空闲节奏等待）
        if self._saturated_skips:
            self._saturated_skips = 0
            self._request_available.set()

    async def _get_next_request(self):
        """按域名感知地出队：跳过等待数已满的域名（CORE-11 / QUE-16）"""
        if self.scheduler is None:
            return None
        saturated = self.limiter.saturated_domains(self._pending_by_domain)
        if saturated:
            request = await self.scheduler.next_request(saturated=saturated)
            if request is None:
                self._saturated_skips += 1
        else:
            request = await self.scheduler.next_request()
        if request is not None:
            self._pending_by_domain[request_slot(request)] += 1
        return request

    def _request_entered_limiter(self, request) -> None:
        domain = request_slot(request)
        remaining = self._pending_by_domain[domain] - 1
        if remaining > 0:
            self._pending_by_domain[domain] = remaining
        else:
            self._pending_by_domain.pop(domain, None)


__all__ = ["RuntimeEngine"]
