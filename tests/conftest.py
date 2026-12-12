"""Pytest 全局 conftest。

原 collect_ignore_glob 排除清单（40 个 pre-existing bug 文件）已于 2026-08-09
清零：16 个测试"已删除 API"的过期文件被移除，其余修复导入路径/重写/加环境守卫。
"""

import os as _os

import pytest as _pytest

_LEGACY_ENGINE_RUN = _os.environ.get("CRAWLO_TEST_LEGACY_ENGINE", "").lower() in (
    "1",
    "true",
    "yes",
)


@_pytest.fixture(autouse=True)
def _legacy_engine_default(request):
    """``CRAWLO_TEST_LEGACY_ENGINE=1`` 时整套测试改用现有引擎（1.8.0b1 起默认是新运行时，
    CI 另跑一遍旧引擎，保证 2.0 删除前旧引擎持续可用）。

    每个测试前设置（而不是只在启动时设置一次）：部分测试会重新加载 default_settings 模块。
    """
    # 自己按参数切换引擎的测试（使用 ``legacy_engine`` fixture）不覆盖
    if not _LEGACY_ENGINE_RUN or "legacy_engine" in request.fixturenames:
        yield
        return
    from crawlo.settings import default_settings

    default_settings.LEGACY_ENGINE = True
    yield
