"""Pytest 全局 conftest。

原 collect_ignore_glob 排除清单（40 个 pre-existing bug 文件）已于 2026-08-09
清零：16 个测试"已删除 API"的过期文件被移除，其余修复导入路径/重写/加环境守卫。
"""

import os as _os
import sys as _sys

import pytest as _pytest


@_pytest.fixture(autouse=True)
def _restore_global_logging():
    """每个测试后还原进程级日志状态（LogManager 配置、共享文件 handler、logger 缓存）。

    初始化框架 / ``configure_logging`` / ``ClusterNode.apply_worker_id_to_log_file`` 会改写
    进程级日志配置（如 ``LOG_FILE='logs/crawlo.log'`` 这种相对路径）。不还原时，之后的测试
    新建 logger 会按当时的 cwd 懒创建文件 handler，在别的测试的临时目录里建出 ``logs/``，
    测试结果随执行顺序变化。
    """
    from crawlo.logging import factory as _log_factory
    from crawlo.logging.manager import LogManager

    manager = LogManager()
    config = manager._config
    config_fields = dict(vars(config)) if config is not None else None
    configured = manager._configured
    shared_file = dict(_log_factory._shared_file)
    yield
    changed = (
        manager._config is not config
        or manager._configured != configured
        or (config is not None and vars(config) != config_fields)
        or _log_factory._shared_file != shared_file
    )
    if not changed:
        return
    if config is not None:
        # set_file_path 等会原地修改配置对象：恢复字段值
        vars(config).clear()
        vars(config).update(config_fields)
    manager._config = config
    manager._configured = configured
    _log_factory._shared_file.update(shared_file)
    _log_factory.LoggerFactory.clear_cache()
    cluster_node = _sys.modules.get("crawlo.core.cluster_node")
    if cluster_node is not None:
        cluster_node._reset_worker_log_state()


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
