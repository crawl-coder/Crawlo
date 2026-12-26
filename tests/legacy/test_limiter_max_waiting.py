"""
TEST-11 开关矩阵：LIMITER_MAX_WAITING 两种取值的行为用例

默认 1000：已出队、尚未拿到 Limiter 槽的请求较多（都在等域名延迟）时派发循环仍继续出队；
调小（如 10）：等待总量达到上限即停止出队，防止把整个队列拉进内存（CORE-04，方案 3.2）。
上限不低于就绪窗口 2 × CONCURRENCY。
"""

from unittest.mock import MagicMock

from crawlo.core.runtime import RuntimeEngine
from crawlo.settings.setting_manager import SettingManager


def _engine(max_waiting=None):
    crawler = MagicMock()
    crawler.settings = SettingManager()
    crawler.settings.set("CONCURRENCY", 2)
    if max_waiting is not None:
        crawler.settings.set("LIMITER_MAX_WAITING", max_waiting)
    return RuntimeEngine(crawler)


def _simulate_delayed(engine, count):
    """count 个已出队请求都在等域名延迟：不占就绪窗口，只计入等待总量"""
    engine._unslotted = count
    engine.limiter.delayed = count


def test_default_value_keeps_dispatching_with_many_delayed():
    engine = _engine()
    _simulate_delayed(engine, 20)
    assert engine._dispatcher._can_dispatch() is True


def test_small_value_stops_dispatching_at_cap():
    engine = _engine(10)
    _simulate_delayed(engine, 9)
    assert engine._dispatcher._can_dispatch() is True
    _simulate_delayed(engine, 10)
    assert engine._dispatcher._can_dispatch() is False


def test_value_below_ready_window_is_raised_to_window():
    engine = _engine(1)
    assert engine._max_waiting == 4  # 2 × CONCURRENCY
    _simulate_delayed(engine, 3)
    assert engine._dispatcher._can_dispatch() is True
