"""
TEST-11 开关矩阵：LEGACY_ENGINE 两种取值的行为用例

True（1.8.0a2 默认，旧行为）由 build_engine 构造现有引擎 Engine；
False（新行为）构造新运行时 RuntimeEngine（CORE-13）。
"""

from crawlo.core.engine import Engine
from crawlo.core.runtime import RuntimeEngine, build_engine
from crawlo.settings.setting_manager import SettingManager


class _Crawler:
    def __init__(self, legacy):
        self.settings = SettingManager()
        self.settings.set("LEGACY_ENGINE", legacy)


def _stub_engine_init(monkeypatch):
    """只验证选择结果：跳过 Engine.__init__ 的组件构造"""
    monkeypatch.setattr(Engine, "__init__", lambda self, crawler, **kw: None)


def test_legacy_engine_true_builds_existing_engine(monkeypatch):
    _stub_engine_init(monkeypatch)
    engine = build_engine(_Crawler(True))
    assert type(engine) is Engine


def test_legacy_engine_false_builds_runtime_engine(monkeypatch):
    _stub_engine_init(monkeypatch)
    engine = build_engine(_Crawler(False))
    assert type(engine) is RuntimeEngine
