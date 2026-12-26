"""
BOOT-02：CoreInitializer 同步执行、日志只配置一次、扩展只校验、失败阶段只记一次、兜底打 ERROR
"""

import logging
import threading

import pytest

from crawlo.core.initialization import built_in
from crawlo.core.initialization.context import InitializationContext
from crawlo.core.initialization.core import CoreInitializer
from crawlo.core.initialization.phases import InitializationPhase, PhaseResult
from crawlo.core.initialization.registry import InitializerRegistry
from crawlo.logging import manager as log_manager


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "crawlo.cfg").write_text("[settings]\ndefault = b02proj.settings\n")
    pkg = tmp_path / "b02proj"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "settings.py").write_text(
        "PROJECT_NAME = 'b02proj'\nLOG_LEVEL = 'WARNING'\nLOG_FILE_ENABLED = False\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delenv("CRAWLO_SETTINGS_MODULE", raising=False)
    init = CoreInitializer()
    init.reset()
    yield tmp_path
    init.reset()
    log_manager.reset()


def test_initialization_starts_no_threads_and_configures_logging_once(
    project, monkeypatch
):
    calls = []
    orig = log_manager.LogManager.configure

    def spy(self, *a, **k):
        cfg = orig(self, *a, **k)
        calls.append(cfg.level)
        return cfg

    monkeypatch.setattr(log_manager.LogManager, "configure", spy)

    started = []
    orig_start = threading.Thread.start

    def start_spy(self):
        started.append(self.name)
        return orig_start(self)

    monkeypatch.setattr(threading.Thread, "start", start_spy)

    settings = CoreInitializer().initialize()

    assert settings.get("PROJECT_NAME") == "b02proj"
    assert started == []  # 初始化期间新增线程数 0
    assert calls == ["WARNING"]  # 日志只按项目配置配置一次


def test_extensions_initializer_only_resolves_paths():
    created = []

    class Ext:
        def __init__(self):
            created.append(self)

    import types
    import sys

    mod = types.ModuleType("_boot02_ext_mod")
    mod.Ext = Ext
    sys.modules["_boot02_ext_mod"] = mod
    try:
        ctx = InitializationContext()
        ctx.custom_settings = {"EXTENSIONS": ["_boot02_ext_mod.Ext", "no.such.Ext"]}
        result = built_in.ExtensionsInitializer().initialize(ctx)
    finally:
        del sys.modules["_boot02_ext_mod"]

    assert result.success
    assert created == []  # 不再无参实例化
    assert ctx.get_shared_data("extensions") == [Ext]
    assert any("no.such.Ext" in w for w in ctx.warnings)


def _registry_with_failing_settings(error):
    reg = InitializerRegistry()

    class Ok(built_in.BaseInitializer):
        def initialize(self, context):
            return self._create_result(success=True)

    class Fail(built_in.BaseInitializer):
        def initialize(self, context):
            return self._create_result(success=False, error=error)

    reg.register(Ok(InitializationPhase.LOGGING))
    reg.register(Fail(InitializationPhase.SETTINGS))
    return reg


def test_failed_phase_recorded_once_and_fallback_logs_error(monkeypatch, caplog):
    reg = _registry_with_failing_settings(ValueError("boom"))
    monkeypatch.setattr(
        "crawlo.core.initialization.core.get_global_registry", lambda: reg
    )
    monkeypatch.setattr(
        "crawlo.core.initialization.registry.get_global_registry", lambda: reg
    )
    init = CoreInitializer()
    init.reset()
    try:
        with caplog.at_level(logging.ERROR, logger="crawlo.framework"):
            settings = init.initialize()
        ctx = init.context
        assert ctx.failed_phases == [InitializationPhase.SETTINGS]
        assert isinstance(ctx.phase_results[InitializationPhase.SETTINGS], PhaseResult)
        assert settings is not None  # 兜底配置
        assert any("boom" in r.getMessage() for r in caplog.records)
    finally:
        init.reset()


def test_missing_project_falls_back_quietly(monkeypatch, caplog):
    from crawlo.project import _ProjectNotFound

    reg = _registry_with_failing_settings(_ProjectNotFound("Crawlo project not found"))
    monkeypatch.setattr(
        "crawlo.core.initialization.core.get_global_registry", lambda: reg
    )
    monkeypatch.setattr(
        "crawlo.core.initialization.registry.get_global_registry", lambda: reg
    )
    init = CoreInitializer()
    init.reset()
    try:
        with caplog.at_level(logging.ERROR, logger="crawlo.framework"):
            assert init.initialize() is not None
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    finally:
        init.reset()


@pytest.mark.parametrize(
    "body",
    [
        "raise RuntimeError('settings boom')\n",
        # -W error 把弃用告警变成异常时同样不能静默改用默认配置
        "import warnings\nwarnings.warn('old', DeprecationWarning)\n",
    ],
)
def test_broken_project_settings_raise_instead_of_fallback(project, body, caplog):
    """项目 settings 模块导入失败时直接抛出，不再改用兜底配置继续运行"""
    import sys
    import warnings

    from crawlo.project import _SettingsModuleError

    (project / "b02proj" / "settings.py").write_text(
        "PROJECT_NAME = 'b02proj'\nLOG_FILE_ENABLED = False\n" + body
    )
    # 前面的用例可能已导入另一个临时目录下的 b02proj 包
    for name in ("b02proj", "b02proj.settings"):
        sys.modules.pop(name, None)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            with pytest.raises(_SettingsModuleError, match="b02proj.settings"):
                CoreInitializer().initialize()
    finally:
        for name in ("b02proj", "b02proj.settings"):
            sys.modules.pop(name, None)
    assert not CoreInitializer().is_ready
    assert not any("兜底配置" in r.getMessage() for r in caplog.records)
