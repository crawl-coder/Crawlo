"""P3-4 Engine 组合可配置化测试"""

from unittest.mock import Mock

import pytest

from crawlo.core.engine import Engine
from tests.fixtures.engine_components import DummyDispatcher, DummyDistributed


def _make_crawler():
    crawler = Mock()
    crawler.settings = Mock()
    crawler.settings.get = Mock(side_effect=lambda key, default=None: default)
    crawler.settings.get_int = Mock(side_effect=lambda key, default=0: default)
    crawler.settings.get_float = Mock(side_effect=lambda key, default=0.0: default)
    crawler.settings.get_bool = Mock(side_effect=lambda key, default=False: default)
    return crawler


def test_inject_instances():
    crawler = _make_crawler()
    dispatcher = DummyDispatcher(crawler)
    distributed = DummyDistributed(crawler)
    with pytest.warns(DeprecationWarning, match='dispatcher= / distributed='):
        engine = Engine(crawler, dispatcher=dispatcher, distributed=distributed)
    assert engine._dispatcher is dispatcher
    assert engine._distributed is distributed


def test_inject_classes():
    crawler = _make_crawler()
    engine = Engine(
        crawler,
        dispatcher_cls=DummyDispatcher,
        distributed_cls=DummyDistributed,
    )
    assert isinstance(engine._dispatcher, DummyDispatcher)
    assert isinstance(engine._distributed, DummyDistributed)


def test_settings_class_path():
    crawler = _make_crawler()
    crawler.settings.get = Mock(
        side_effect=lambda key, default=None: {
            'ENGINE_DISPATCHER_CLASS': 'tests.fixtures.engine_components.DummyDispatcher',
            'ENGINE_DISTRIBUTED_CLASS': 'tests.fixtures.engine_components.DummyDistributed',
        }.get(key, default)
    )
    engine = Engine(crawler)
    assert isinstance(engine._dispatcher, DummyDispatcher)
    assert isinstance(engine._distributed, DummyDistributed)


def test_default_composition():
    crawler = _make_crawler()
    engine = Engine(crawler)
    from crawlo.core.cluster_node import ClusterNode
    from crawlo.core.engine_dispatch import RequestDispatcher

    assert isinstance(engine._dispatcher, RequestDispatcher)
    # CLU-03：分布式协调并入 ClusterNode，默认不再构造 DistributedCoordinator
    assert isinstance(engine._cluster_node, ClusterNode)
    assert engine._cluster_node.legacy_coordinator is None
    # 旧属性 _distributed 经 __getattr__ 转发到 ClusterNode 并发弃用警告
    with pytest.warns(DeprecationWarning, match='_distributed'):
        assert engine._distributed is engine._cluster_node


def test_injected_distributed_becomes_legacy_coordinator():
    """注入的 1.x 协调器交给 ClusterNode：实现了旧方法时优先调用"""
    crawler = _make_crawler()
    distributed = DummyDistributed(crawler)
    with pytest.warns(DeprecationWarning, match='distributed='):
        engine = Engine(crawler, distributed=distributed)
    assert engine._cluster_node.legacy_coordinator is distributed


def test_distributed_coordinator_shim_warns_and_delegates():
    """DistributedCoordinator 保留可导入；构造发弃用警告，方法转发到 ClusterNode"""
    import asyncio

    from crawlo.core.engine_distributed import DistributedCoordinator

    crawler = _make_crawler()
    with pytest.warns(DeprecationWarning, match='DistributedCoordinator'):
        engine = Engine(crawler, distributed_cls=DistributedCoordinator)
    assert isinstance(engine._distributed, DistributedCoordinator)
    # 非分布式：没有 dynamic_config，control state 恒为继续运行；无调度器时回收 0 条
    assert asyncio.run(engine._cluster_node.check_control_state()) is True
    assert asyncio.run(engine._cluster_node.claim_stale_pending()) == 0
