# -*- coding: UTF-8 -*-
"""STAB-14：现有引擎（LEGACY_ENGINE=True）分布式 ACK 必须晚于该请求产出的数据经过管道

并发的爬取任务共用 Processor 队列；用慢管道（每条数据 await 若干次）放大交错，
在 ACK 时检查该请求产出的数据是否都已离开管道链。

现有引擎不启动 Processor 的后台循环：``enqueue`` 入队后立即在调用方任务里 ``process_once``，
入队与取出之间没有 await，所以每条数据都由产出它的爬取任务送完管道、ACK 在其后。
若改为后台循环异步消费（``Processor.start()``），本用例 40 个请求全部提前 ACK。
"""

import asyncio
import random
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from crawlo import Item, Request
from crawlo.core.processor import Processor
from tests.unit.test_engine_phase5_coverage import _make_minimal_engine


class _Item(Item):
    def __init__(self, url, seq):
        super().__init__()
        self._data = {'url': url, 'seq': seq}


class _SlowPipelines:
    def __init__(self, rng):
        self.rng = rng
        self.done = []

    async def process_item(self, item):
        for _ in range(self.rng.randint(1, 4)):
            await asyncio.sleep(0)
        self.done.append((item._data['url'], item._data['seq']))


def _make_engine(n_items, rng):
    engine = _make_minimal_engine()
    # 用真实的输出处理（辅助函数默认替换成了 AsyncMock）
    del engine._handle_spider_output
    del engine._handle_errback_output
    crawler = Mock()
    crawler.settings = {}
    engine.crawler = crawler
    engine.spider = Mock()
    processor = Processor(crawler)
    pipelines = _SlowPipelines(rng)
    processor.pipelines = pipelines
    engine.processor = processor

    tasks = []

    async def create_task_nowait(coro):
        tasks.append(asyncio.ensure_future(coro))

    engine.task_manager = SimpleNamespace(
        create_task_nowait=create_task_nowait, record_response_time=lambda t: None
    )

    async def fetch(request):
        async def gen():
            for seq in range(n_items):
                for _ in range(rng.randint(0, 2)):
                    await asyncio.sleep(0)
                yield _Item(request.url, seq)

        return gen()

    engine._fetch = fetch

    early = []

    async def ack(request, success, error=None, **kwargs):
        if not success:
            return
        got = {s for u, s in pipelines.done if u == request.url}
        if len(got) != n_items:
            early.append((request.url, n_items - len(got)))

    engine._cluster_node = SimpleNamespace(ack=ack)
    return engine, tasks, early, pipelines


def _requests(n):
    reqs = []
    for i in range(n):
        r = Request(f'http://example.com/{i}')
        r.meta['__stream_message_id'] = f'1-{i}'
        reqs.append(r)
    return reqs


@pytest.mark.asyncio
@pytest.mark.parametrize('seed', range(5))
async def test_ack_after_all_items_passed_pipelines(seed):
    rng = random.Random(seed)
    engine, tasks, early, pipelines = _make_engine(5, rng)
    for r in _requests(40):
        await engine._crawl(r)
    await asyncio.gather(*tasks)
    assert len(pipelines.done) == 40 * 5
    assert not early, f"请求先于其数据被 ACK：{early[:5]}"
