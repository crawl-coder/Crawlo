"""
QUE-12：队列/过滤器旧公开名弃用 + 内部死代码删除
==================================================

- 旧公开名经模块 ``__getattr__`` 访问时发 DeprecationWarning，返回同一个类对象
  （用户的 isinstance / issubclass 判断不受影响）；
- ``import crawlo`` 与框架内部导入不触发任何 DeprecationWarning；
- 已删除的内部死代码不可再访问。
"""

import importlib
import subprocess
import sys

import pytest

DEPRECATED = [
    ('crawlo.queue.interfaces', 'IQueue', '_IQueue'),
    (
        'crawlo.queue.interfaces',
        'BackpressureableQueueMixin',
        '_BackpressureableQueueMixin',
    ),
    ('crawlo.queue.interfaces', 'IRequestQueue', '_IRequestQueue'),
    ('crawlo.queue.queue_types', 'QueuePriority', '_QueuePriority'),
    ('crawlo.queue.backends.memory', 'MemoryQueue', '_MemoryQueue'),
    ('crawlo.queue.backends.memory', 'DomainAwareQueue', '_DomainAwareQueue'),
    ('crawlo.queue.queue_helper', 'QueueHelper', '_QueueHelper'),
    ('crawlo.queue.queue_helper', 'QueuePresets', '_QueuePresets'),
    ('crawlo.queue.queue_helper', 'apply_queue_config', '_apply_queue_config'),
    ('crawlo.filters.interfaces', 'IFilter', '_IFilter'),
]

INTELLIGENT_TRIO = [
    ('BackpressureMetricsCollector', 'metrics_collector'),
    ('QueueMetrics', 'metrics_collector'),
    ('IntelligentBackpressureCalculator', 'intelligent_calculator'),
    ('BackpressureMonitor', 'monitor'),
]


@pytest.mark.parametrize('module, name, private', DEPRECATED)
def test_deprecated_name_warns_and_returns_same_object(module, name, private):
    mod = importlib.import_module(module)
    with pytest.warns(DeprecationWarning, match='2.0'):
        obj = getattr(mod, name)
    assert obj is getattr(mod, private)
    assert name not in getattr(mod, '__all__', [])


@pytest.mark.parametrize('name, submodule', INTELLIGENT_TRIO)
def test_intelligent_backpressure_trio_deprecated(name, submodule):
    pkg = importlib.import_module('crawlo.queue.backpressure')
    with pytest.warns(DeprecationWarning, match='2.0'):
        obj = getattr(pkg, name)
    sub = importlib.import_module(f'crawlo.queue.backpressure.{submodule}')
    assert obj is getattr(sub, name)
    assert name not in pkg.__all__


def test_from_import_deprecated_name_warns():
    with pytest.warns(DeprecationWarning):
        from crawlo.queue.interfaces import IQueue  # noqa: F401


def test_isinstance_issubclass_still_work():
    from crawlo.queue.backends.disk import DiskQueue

    with pytest.warns(DeprecationWarning):
        from crawlo.queue.interfaces import BackpressureableQueueMixin, IQueue
    assert issubclass(DiskQueue, IQueue)
    assert issubclass(DiskQueue, BackpressureableQueueMixin)

    with pytest.warns(DeprecationWarning):
        from crawlo.queue.backends.memory import MemoryQueue
    assert isinstance(MemoryQueue(max_size=1), IQueue)


def test_unknown_attribute_still_raises():
    for module in {m for m, _, _ in DEPRECATED} | {'crawlo.queue.backpressure'}:
        mod = importlib.import_module(module)
        with pytest.raises(AttributeError):
            mod.__getattr__('definitely_missing')


def test_framework_imports_emit_no_deprecation_warning():
    code = (
        "import crawlo, crawlo.queue, crawlo.queue.queue_manager, "
        "crawlo.queue.backends.memory, crawlo.queue.backends.disk, "
        "crawlo.queue.backends.redis_stream, crawlo.queue.backends.redis_priority, "
        "crawlo.filters, crawlo.filters.interfaces, crawlo.queue.interfaces, "
        "crawlo.queue.queue_types, crawlo.queue.queue_helper, crawlo.queue.backpressure; "
        "from crawlo.queue.interfaces import *; "
        "from crawlo.queue.backends.memory import *; "
        "from crawlo.queue.backpressure import *; "
        "from crawlo.filters.interfaces import *; "
        "from crawlo.queue.queue_types import *"
    )
    subprocess.run(
        [sys.executable, '-W', 'error::DeprecationWarning', '-c', code], check=True
    )


def test_queue_manager_intelligent_calculator_no_warning():
    """MEMORY_MONITOR_ENABLED=True 时 QueueManager 内部走子模块导入，不发警告。"""
    from crawlo.queue.config import QueueConfig
    from crawlo.queue.queue_manager import QueueManager

    config = QueueConfig(
        queue_type='memory',
        settings={'MEMORY_MONITOR_ENABLED': True, 'BACKPRESSURE_ENABLED': True},
    )
    qm = QueueManager(config)  # pytest 已把 DeprecationWarning 视为错误
    assert qm._backpressure_controller._intelligent_calc is not None


@pytest.mark.parametrize(
    'module, attr',
    [
        ('crawlo.queue.backends.redis_priority', 'get_module_error_handler'),
        ('crawlo.queue.backends.redis_priority', '_QueueErrorHandlerTag'),
        ('crawlo.utils.redis.stream_utils', 'dual_stream_read'),
    ],
)
def test_dead_module_functions_removed(module, attr):
    assert not hasattr(importlib.import_module(module), attr)


@pytest.mark.parametrize(
    'cls_path, attr',
    [
        (
            'crawlo.queue.backends.redis_priority.RedisPriorityQueue',
            '_execute_with_cluster_support',
        ),
        (
            'crawlo.filters.aioredis_filter.AioRedisFilter',
            '_execute_with_cluster_support',
        ),
        ('crawlo.queue.backends.redis_stream.RedisStreamQueue', '_read_with_priority'),
        ('crawlo.queue.backends.redis_stream.RedisStreamQueue', '_resolve_stats'),
    ],
)
def test_dead_methods_removed(cls_path, attr):
    module, cls_name = cls_path.rsplit('.', 1)
    cls = getattr(importlib.import_module(module), cls_name)
    assert not hasattr(cls, attr)
