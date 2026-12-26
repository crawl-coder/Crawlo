# -*- coding: utf-8 -*-
"""
重新入队时优先级不再重复按深度扣减：

``set_request`` 只在请求首次入队时按 ``depth * DEPTH_PRIORITY`` 调整优先级；
重试（requeue）/ 中间件重新调度 / 检查点恢复把同一请求（或其副本）再次入队时保持原优先级。
引擎派生子请求时清除复制自父请求 meta 的标记，子请求照常按深度调整。
"""

from crawlo import Request
from crawlo.utils.request.request import request_from_dict, request_to_dict, set_request


def test_reenqueue_does_not_deduct_again():
    req = Request("http://a.example/x", meta={"depth": 3})
    set_request(req, 1)
    assert req.priority == -3
    set_request(req, 1)  # 重新入队
    assert req.priority == -3


def test_retry_copy_keeps_priority():
    req = Request("http://a.example/x", meta={"depth": 2})
    set_request(req, 1)
    retry = req.copy()
    retry.priority = req.priority - 1  # RetryMiddleware 的 RETRY_PRIORITY 调整
    set_request(retry, 1)
    assert retry.priority == -3


def test_serialized_roundtrip_keeps_priority():
    """检查点 / Redis 队列序列化后重新入队"""
    req = Request("http://a.example/x", meta={"depth": 2})
    set_request(req, -1)
    restored = request_from_dict(request_to_dict(req))
    set_request(restored, -1)
    assert restored.priority == req.priority == 2


def test_zero_depth_priority_does_not_mark():
    req = Request("http://a.example/x", meta={"depth": 2})
    set_request(req, 0)
    assert req.priority == 0
    set_request(req, 1)  # 不按深度调整时不留标记，之后的调整仍生效
    assert req.priority == -2


async def test_child_request_with_copied_meta_is_adjusted():
    """子请求复制了父请求 meta（含标记）时，引擎清除标记，子请求照常按深度调整"""
    from types import SimpleNamespace

    from crawlo.core.runtime.outputs import OutputHandler

    parent = Request("http://a.example/p", meta={"depth": 1})
    set_request(parent, 1)
    child = Request("http://a.example/c", meta=dict(parent.meta))

    enqueued = []

    class _Sink:
        async def enqueue(self, request, *, origin="seed", delay=0.0):
            enqueued.append(request)
            return True

    engine = SimpleNamespace(request_sink=_Sink(), spider=None, crawler=None)

    async def outputs():
        yield child

    handler = OutputHandler(engine)
    await handler.handle(outputs(), parent)
    assert enqueued == [child]
    set_request(child, 1)
    assert child.priority == -1
