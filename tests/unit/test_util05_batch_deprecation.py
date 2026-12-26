#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
UTIL-05：batch 子包弃用
- `import crawlo.utils` 不告警、不加载 batch / aioredis；
- 取用 batch 符号发 DeprecationWarning，但仍可用；
- batch_processor.py（弃用转发副本）已删除；
- [09 B18]：process_batch 失败项不再以 None 留在结果中；process_in_batches 参数错位给出可读错误。
"""

import asyncio
import importlib
import subprocess
import sys
import textwrap
import warnings
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _run(code: str) -> str:
    result = subprocess.run(
        [sys.executable, '-c', textwrap.dedent(code)],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=ROOT,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


def test_import_crawlo_utils_does_not_warn_or_load_batch():
    out = _run("""
        import sys, warnings
        warnings.simplefilter('error', DeprecationWarning)
        import crawlo.utils
        print(any(m.startswith('crawlo.utils.batch') for m in sys.modules))
        print('aioredis' in sys.modules)
    """)
    assert out.split() == ['False', 'False']


def test_lazy_attr_warns_and_works():
    out = _run("""
        import sys, warnings
        import crawlo.utils
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter('always')
            cls = crawlo.utils.BatchProcessor
        assert callable(cls)
        cats = [x.category.__name__ for x in w]
        assert cats == ['DeprecationWarning'], cats
        # stacklevel 指向调用方，而不是 crawlo/utils/__init__.py
        assert w[0].filename == '<string>', w[0].filename
        print('aioredis' in sys.modules)
    """)
    assert out.split() == ['False']


def test_direct_subpackage_import_warns():
    _run("""
        import warnings
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter('always')
            import crawlo.utils.batch as b
        assert any(x.category is DeprecationWarning for x in w)
        assert callable(b.process_in_batches)
    """)


@pytest.mark.filterwarnings('ignore::DeprecationWarning')
def test_batch_processor_module_removed():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module('crawlo.utils.batch.batch_processor')


@pytest.mark.filterwarnings('ignore::DeprecationWarning')
def test_no_aioredis_attribute_in_batch_manager():
    from crawlo.utils.batch import batch_manager

    assert not hasattr(batch_manager, 'aioredis')


@pytest.mark.filterwarnings('ignore::DeprecationWarning')
def test_process_batch_drops_failed_items_instead_of_none():
    from crawlo.utils.batch import BatchProcessor

    def f(x):
        if x == 2:
            raise ValueError('boom')
        return x * 10

    results = asyncio.run(BatchProcessor(10, 2).process_batch([1, 2, 3], f))
    assert results == [10, 30]


@pytest.mark.filterwarnings('ignore::DeprecationWarning')
def test_process_batch_keeps_legit_none_results():
    from crawlo.utils.batch import BatchProcessor

    results = asyncio.run(BatchProcessor().process_batch([1, 2], lambda x: None))
    assert results == [None, None]


@pytest.mark.filterwarnings('ignore::DeprecationWarning')
def test_process_in_batches_positional_extra_arg_clear_error():
    from crawlo.utils.batch import process_in_batches

    with pytest.raises(TypeError, match='batch_size'):
        asyncio.run(process_in_batches([1, 2], lambda x, y: x + y, 'extra'))


@pytest.mark.filterwarnings('ignore::DeprecationWarning')
def test_process_in_batches_extra_args_after_sizes():
    from crawlo.utils.batch import process_in_batches

    results = asyncio.run(process_in_batches([1, 2, 3], lambda x, y: x + y, 2, 1, 100))
    assert results == [101, 102, 103]


@pytest.mark.filterwarnings('ignore::DeprecationWarning')
def test_batch_process_decorator_sync_and_inside_running_loop():
    from crawlo.utils.batch import batch_process

    @batch_process(batch_size=2)
    def double(x):
        return x * 2

    with warnings.catch_warnings():
        warnings.simplefilter('error', DeprecationWarning)
        assert double([1, 2, 3]) == [2, 4, 6]

    async def inside_loop():
        return double([4, 5])

    assert asyncio.run(inside_loop()) == [8, 10]
