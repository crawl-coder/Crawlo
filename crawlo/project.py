import os
import sys
import warnings
from typing import Any, Callable, Dict, Optional, Set

from crawlo.settings.setting_manager import SettingManager
from crawlo.logging import get_logger
from crawlo.utils.aio import common_call  # noqa: F401  兼容旧导入路径（1.8 迁至 utils.aio）

# Module-level logger (logging system is configured during framework startup)
_logger = get_logger(__name__)


def load_class(path: str) -> Any:
    """
    动态加载类

    Args:
        path: 类的完整路径，如 'package.module.ClassName'

    Returns:
        加载的类对象

    .. deprecated:: 1.8
        请改用 ``crawlo.utils.misc.load_object``；计划 2.0 删除。
    """
    warnings.warn(
        "crawlo.project.load_class 已弃用，请改用 crawlo.utils.misc.load_object（计划 2.0 删除）",
        DeprecationWarning,
        stacklevel=2,
    )
    # 使用工具模块的实现，避免循环依赖
    from crawlo.utils.misc import load_object as _load_class

    return _load_class(path)


def merge_settings(spider, settings):
    """
    合并爬虫的自定义设置到全局设置中

    Args:
        spider: 爬虫实例
        settings: 全局设置管理器

    .. deprecated:: 1.8
        框架已在 CrawlerProcess 中合并 ``Spider.custom_settings``，无需手动调用；计划 2.0 删除。
    """
    warnings.warn(
        "crawlo.project.merge_settings 已弃用：CrawlerProcess 会自动合并 "
        "Spider.custom_settings（计划 2.0 删除）",
        DeprecationWarning,
        stacklevel=2,
    )
    spider_name = getattr(spider, 'name', 'UnknownSpider')
    # Check if settings is SettingManager instance
    if not hasattr(settings, 'update_attributes'):
        _logger.warning(
            f"merge_settings received non-SettingManager instance: {type(settings)}"
        )
        # If dict, create new SettingManager instance
        if isinstance(settings, dict):
            # SettingManager 已在顶部导入
            new_settings = SettingManager()
            new_settings.update_attributes(settings)
            settings = new_settings
        else:
            _logger.error("Unable to handle settings type")
            return

    if hasattr(spider, 'custom_settings'):
        custom_settings = getattr(spider, 'custom_settings')
        settings.update_attributes(custom_settings)
    else:
        _logger.debug(f"Spider '{spider_name}' has no custom_settings, skipping merge")


# read_crawlo_cfg 实现迁至 crawlo.settings.loader（BOOT-01），此处保留导入路径
from crawlo.settings.loader import read_crawlo_cfg  # noqa: E402,F401


def _get_settings_module_from_cfg(cfg_path: str) -> str:
    """Read settings module path from crawlo.cfg (internal use, raises on failure)"""
    module_path = read_crawlo_cfg(cfg_path)
    if module_path:
        _logger.debug(f"Loaded settings module from crawlo.cfg: {module_path}")
        return module_path
    raise RuntimeError(f"Failed to parse or invalid crawlo.cfg: {cfg_path}")


def _search_project_in_path(
    start_path: str, checked_paths: set = None
) -> Optional[str]:
    """
    在指定路径中搜索项目根目录

    Args:
        start_path: 起始搜索路径
        checked_paths: 已检查的路径集合（避免循环）

    Returns:
        项目根目录路径，未找到则返回 None
    """
    if checked_paths is None:
        checked_paths = set()

    path = os.path.abspath(start_path)

    while True:
        # 避免无限循环
        if path in checked_paths:
            break
        checked_paths.add(path)

        # Check crawlo.cfg
        cfg_file = os.path.join(path, "crawlo.cfg")
        if os.path.isfile(cfg_file):
            _logger.debug(f"Found project config file: {cfg_file}")
            return path

        # Check settings.py and __init__.py
        settings_file = os.path.join(path, "settings.py")
        init_file = os.path.join(path, "__init__.py")
        if os.path.isfile(settings_file) and os.path.isfile(init_file):
            _logger.debug(f"Found project module: {path}")
            # Continue searching upward for crawlo.cfg
            parent = os.path.dirname(path)
            if parent != path:
                parent_cfg = os.path.join(parent, "crawlo.cfg")
                if os.path.isfile(parent_cfg):
                    _logger.debug(
                        f"Found project config in parent directory: {parent_cfg}"
                    )
                    return parent
            return path

        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent

    return None


def _find_project_root(start_path: str = ".") -> Optional[str]:
    """查找项目根目录（BOOT-01：默认只向上查找，见 crawlo.settings.loader）。

    设置环境变量 CRAWLO_LEGACY_PROJECT_ROOT_SEARCH=1 时使用下面的旧实现
    （先 os.walk 遍历起点下整棵子树），计划 2.0 删除。
    """
    from crawlo.settings import loader

    if not loader.legacy_root_search_enabled():
        found = loader.find_project_root(start_path)
        if not found:
            _logger.debug("Crawlo project root not found (searched upward only)")
        return found
    return _legacy_find_project_root(start_path)


def _legacy_find_project_root(start_path: str = ".") -> Optional[str]:
    """
    从指定路径向上查找项目根目录

    项目识别依据（按优先级）：
    1. 存在 'crawlo.cfg' 配置文件
    2. 存在 '__init__.py' 和 'settings.py'（Python 包结构）

    查找策略：
    1. 首先检查当前目录及其子目录
    2. 向上递归查找父目录
    3. 如果没找到，尝试从脚本所在目录查找
    4. 最后尝试从当前工作目录查找

    Args:
        start_path: 起始搜索路径

    Returns:
        项目根目录路径，未找到则返回 None
    """
    original_path = os.path.abspath(start_path)
    checked_paths = set()

    # First check current directory and subdirectories
    for root, dirs, files in os.walk(original_path):
        if "crawlo.cfg" in files:
            cfg_path = os.path.join(root, "crawlo.cfg")
            _logger.debug(f"Found project config file: {cfg_path}")
            return root

    # 向上查找
    result = _search_project_in_path(original_path, checked_paths)
    if result:
        return result

    # 如果向上查找也没找到，尝试从脚本所在目录查找
    try:
        script_path = os.path.dirname(os.path.abspath(sys.argv[0]))
        if script_path != original_path:
            result = _search_project_in_path(script_path, set())
            if result:
                return result
    except Exception as e:
        get_logger(__name__).debug("Suppressed exception: %s", e)

    # 最后尝试从当前工作目录查找
    try:
        cwd = os.getcwd()
        if cwd != original_path and cwd != script_path:
            result = _search_project_in_path(cwd, set())
            if result:
                return result
    except Exception as e:
        get_logger(__name__).debug("Suppressed exception: %s", e)

    _logger.warning(
        "Crawlo project root directory not found. Ensure you're running in a directory containing 'crawlo.cfg' or 'settings.py'."
    )
    return None


def _get_mode_settings(settings: SettingManager, run_mode: str) -> dict:
    """
    获取运行模式对应的配置

    Args:
        settings: 当前设置管理器
        run_mode: 运行模式

    Returns:
        模式配置字典
    """
    from crawlo.core.config import CrawloConfig

    # 获取模式配置
    project_name = settings.get('PROJECT_NAME', 'crawlo')

    if run_mode == 'distributed':
        config = CrawloConfig.distributed(project_name=project_name)
    elif run_mode == 'auto':
        config = CrawloConfig.auto(project_name=project_name)
    else:
        config = CrawloConfig.standalone(project_name=project_name)

    # 只返回模式预设；是否保留用户显式设置的 QUEUE_TYPE 等由 _apply_mode_settings 决定（BOOT-B8）
    return config.to_dict()


def _update_queue_related_settings(
    mode_settings: dict, queue_type: str, settings: SettingManager
) -> None:
    """
    根据队列类型更新相关配置（FILTER_CLASS / DEFAULT_DEDUP_PIPELINE）

    Args:
        mode_settings: 模式配置字典（会被原地修改）
        queue_type: 队列类型
        settings: 设置管理器
    """
    queue_config_map = {
        'redis': {
            'FILTER_CLASS': 'crawlo.filters.AioRedisFilter',
            'DEFAULT_DEDUP_PIPELINE': 'crawlo.pipelines.RedisDedupPipeline',
        },
        'memory': {
            'FILTER_CLASS': 'crawlo.filters.MemoryFilter',
            'DEFAULT_DEDUP_PIPELINE': 'crawlo.pipelines.MemoryDedupPipeline',
        },
    }
    # Stream 队列与 ZSET 队列一样需要 Redis 去重（与 CrawloConfig.distributed 预设一致）
    queue_config_map['redis_stream'] = queue_config_map['redis']

    if queue_type in ('memory', 'redis', 'redis_stream'):
        mode_settings.update(queue_config_map[queue_type])
    elif queue_type == 'auto':
        # auto 模式：主动探测 Redis 可用性
        # 用户显式设置自定义值则保留，否则用探测结果
        default_filter = 'crawlo.filters.MemoryFilter'
        default_dedup = 'crawlo.pipelines.MemoryDedupPipeline'

        if _is_redis_available(settings):
            config = queue_config_map['redis']
        else:
            config = queue_config_map['memory']

        # FILTER_CLASS
        filter_val = settings.get('FILTER_CLASS', default_filter)
        if filter_val == default_filter:
            mode_settings['FILTER_CLASS'] = config['FILTER_CLASS']
        else:
            mode_settings['FILTER_CLASS'] = filter_val

        # DEFAULT_DEDUP_PIPELINE
        dedup_val = settings.get('DEFAULT_DEDUP_PIPELINE', default_dedup)
        if dedup_val == default_dedup:
            mode_settings['DEFAULT_DEDUP_PIPELINE'] = config['DEFAULT_DEDUP_PIPELINE']
        else:
            mode_settings['DEFAULT_DEDUP_PIPELINE'] = dedup_val


def _is_redis_available(settings: SettingManager) -> bool:
    """
    探测 Redis 是否可用（同步方式，仅在配置加载阶段使用）

    Args:
        settings: 设置管理器

    Returns:
        Redis 是否可用
    """
    try:
        from crawlo.utils.redis import RedisConfig
        import redis

        redis_host = settings.get('REDIS_HOST', '127.0.0.1')
        redis_port = settings.get_int('REDIS_PORT', 6379)
        redis_password = settings.get('REDIS_PASSWORD') or None
        redis_db = settings.get_int('REDIS_DB', 0)

        redis_config = RedisConfig(
            host=redis_host,
            port=redis_port,
            password=redis_password,
            db=redis_db,
        )

        client = redis.Redis.from_url(
            redis_config.to_url(),
            socket_connect_timeout=2,
            socket_timeout=2,
        )
        client.ping()
        client.close()
        _logger.debug("auto mode: Redis available, using Redis filter & dedup")
        return True
    except Exception:
        _logger.debug("auto mode: Redis unavailable, using Memory filter & dedup")
        return False


# 由 RUN_MODE 决定的组件键：预设只填补用户未显式设置的值（BOOT-B8）；
# LEGACY_RUN_MODE_OVERRIDES=True 时恢复 1.7 的无条件覆盖
_MODE_GOVERNED_KEYS = ('QUEUE_TYPE', 'FILTER_CLASS', 'DEFAULT_DEDUP_PIPELINE')


def _legacy_run_mode_overrides(settings: Any) -> bool:
    from crawlo.settings.coerce import parse_bool

    return bool(parse_bool(settings.get('LEGACY_RUN_MODE_OVERRIDES', False)))


def _apply_mode_settings(
    settings: SettingManager,
    run_mode: str,
    is_explicit: Callable[[str], bool],
) -> None:
    """把 ``run_mode`` 的预设合并进 ``settings``（原地修改）。

    - ``_MODE_GOVERNED_KEYS``：``is_explicit(key)`` 为真的键保留用户值，其余用预设值；
      FILTER_CLASS / DEFAULT_DEDUP_PIPELINE 的预设按"实际生效的" QUEUE_TYPE 推导
      （用户显式写了 QUEUE_TYPE 时去重组件与之匹配）；
    - 其他预设键：只在 settings 中完全没有该键时补上（与 1.7 相同）。
    """
    queue_type = None
    if is_explicit('QUEUE_TYPE'):
        queue_type = str(settings.get('QUEUE_TYPE') or '').lower() or None
    mode_settings = _get_mode_settings(settings, run_mode)
    # schema-fallback: mode_settings 是运行模式预设字典，不是完整配置
    preset_queue_type = mode_settings.get('QUEUE_TYPE', 'memory')
    _update_queue_related_settings(
        mode_settings, queue_type or preset_queue_type, settings
    )
    for key, value in mode_settings.items():
        if key in _MODE_GOVERNED_KEYS:
            if is_explicit(key):
                _logger.debug(f"Kept user {key} = {settings.get(key)!r} ({run_mode})")
                continue
        elif key in settings.attributes:
            continue
        settings.set(key, value)
        _logger.debug(f"Applied {run_mode} mode config: {key} = {value}")

    if run_mode == 'distributed':
        explicit_memory = [
            key
            for key, memory_value in (
                ('QUEUE_TYPE', 'memory'),
                ('FILTER_CLASS', 'crawlo.filters.MemoryFilter'),
                ('DEFAULT_DEDUP_PIPELINE', 'crawlo.pipelines.MemoryDedupPipeline'),
            )
            if is_explicit(key) and settings.get(key) == memory_value
        ]
        if explicit_memory:
            _logger.warning(
                f"RUN_MODE='distributed' but {', '.join(explicit_memory)} explicitly "
                f"set to in-memory component(s); kept as configured (1.8). Remove them "
                f"to use the distributed preset, or set LEGACY_RUN_MODE_OVERRIDES=True "
                f"to restore 1.7 behavior"
            )


def _explicit_module_keys(module_path: str) -> Set[str]:
    """settings 模块中用户写出的大写配置键（BOOT-B8 判定"显式设置"的来源）。

    ``from crawlo.settings.default_settings import *`` 带进来的、与默认值为同一对象的键不算。
    """
    from importlib import import_module

    from crawlo.settings import default_settings

    module = import_module(module_path)
    keys = set()
    for key in dir(module):
        if not key.isupper():
            continue
        if getattr(module, key) is getattr(default_settings, key, object()):
            continue
        keys.add(key)
    return keys


def _apply_runtime_run_mode(
    base: Optional[Any], merged: SettingManager, overrides: Dict[str, Any]
) -> None:
    """进程层合并 Spider.custom_settings / crawl(settings=...) 后，RUN_MODE 与基础配置不同时
    按同样规则补齐新模式的预设（BOOT-B19）。

    显式设置的判定：``overrides`` 中的键一定是显式的；其余键的值若等于框架默认值或基础配置
    所在模式的预设值，视为框架提供的值（由新模式预设替换），否则视为用户在 settings.py 中显式
    设置（保留）。LEGACY_RUN_MODE_OVERRIDES=True 时只有 ``overrides`` 中的键被保留。
    """
    new_mode = merged.get('RUN_MODE', 'standalone')
    old_mode = base.get('RUN_MODE', 'standalone') if base is not None else 'standalone'
    if not new_mode or new_mode == old_mode:
        return

    if _legacy_run_mode_overrides(merged):

        def is_explicit(key: str) -> bool:
            return key in overrides

    else:
        from crawlo.settings import default_settings

        old_preset = _get_mode_settings(merged, old_mode)
        framework_values: Dict[str, list] = {}
        for key in _MODE_GOVERNED_KEYS:
            candidates = [getattr(default_settings, key, None)]
            if key in old_preset:
                candidates.append(old_preset[key])
            framework_values[key] = candidates

        def is_explicit(key: str) -> bool:
            if key in overrides:
                return True
            if key not in _MODE_GOVERNED_KEYS:
                return False
            return merged.get(key) not in framework_values[key]

    _apply_mode_settings(merged, new_mode, is_explicit)
    _logger.debug(f"Applied runtime {new_mode} mode configuration (was {old_mode})")


class _ProjectNotFound(RuntimeError):
    """未找到 Crawlo 项目（脚本方式运行时属正常情况，初始化走默认配置）"""


class _SettingsModuleError(ImportError):
    """找到了项目、但其 settings 模块导入失败（含 ``-W error`` 把告警变成异常）。

    框架初始化不对它走兜底配置：用默认配置继续爬取会掩盖错误（写错库、漏掉管道等）。
    """


def _load_project_settings(custom_settings: Optional[dict] = None) -> SettingManager:
    """
    内部函数：加载项目配置（不处理日志初始化）
    这个函数专门负责配置加载逻辑，避免与初始化管理器产生循环依赖

    配置加载优先级（从低到高）：
    1. default_settings.py (框架默认配置)
    2. settings.py (用户项目配置)
    3. RUN_MODE 决定的配置
    4. custom_settings (运行时自定义配置 - 最高优先级)

    Args:
        custom_settings: 运行时自定义配置，会覆盖 settings.py

    Returns:
        SettingManager: 已加载配置的实例
    """
    _logger.debug("Loading Crawlo project configuration...")

    from crawlo.settings import loader

    # 1. CRAWLO_SETTINGS_MODULE 显式指定时不查找项目（BOOT-01）
    env_module = loader.settings_module_from_env()
    project_root = os.getcwd() if env_module else _find_project_root()
    if not project_root:
        raise _ProjectNotFound(
            "Crawlo project not found, please check project structure"
        )

    # 2. Determine settings module
    settings_module_path = env_module
    cfg_file = os.path.join(project_root, "crawlo.cfg")

    if settings_module_path:
        pass
    elif os.path.isfile(cfg_file):
        settings_module_path = _get_settings_module_from_cfg(cfg_file)
    else:
        # Infer: project_name.settings
        project_name = os.path.basename(project_root)
        settings_module_path = f"{project_name}.settings"
        _logger.warning(
            f"crawlo.cfg not found, inferring settings module: {settings_module_path}"
        )

    # 3. Inject sys.path
    project_root_str = os.path.abspath(project_root)
    if project_root_str not in sys.path:
        sys.path.insert(0, project_root_str)
        _logger.debug(f"Project root added to sys.path: {project_root_str}")

    # 4. Load SettingManager
    _logger.debug(f"Loading configuration module: {settings_module_path}")
    settings = SettingManager()

    try:
        settings.set_settings(settings_module_path)
        _logger.debug("Settings module loaded successfully")
    except Exception as e:
        raise _SettingsModuleError(
            f"Failed to load settings module '{settings_module_path}': "
            f"{type(e).__name__}: {e}"
        ) from e

    # 5. Apply RUN_MODE configuration
    # 优先级：默认配置 < RUN_MODE 预设 < settings.py 显式设置 < custom_settings（BOOT-B8）
    custom = custom_settings or {}
    legacy_source = custom if 'LEGACY_RUN_MODE_OVERRIDES' in custom else settings
    if _legacy_run_mode_overrides(legacy_source):
        # 1.7 行为：QUEUE_TYPE / FILTER_CLASS / DEFAULT_DEDUP_PIPELINE 无条件取预设值
        run_mode = settings.get('RUN_MODE', 'standalone')
        if run_mode:
            _apply_mode_settings(settings, run_mode, lambda key: False)
            _logger.debug(f"Applied {run_mode} mode configuration (legacy overrides)")
    else:
        run_mode = custom.get('RUN_MODE') or settings.get('RUN_MODE', 'standalone')
        if run_mode:
            explicit_keys = _explicit_module_keys(settings_module_path) | set(custom)
            if 'QUEUE_TYPE' in custom:
                # 去重组件按实际生效的 QUEUE_TYPE 推导（custom_settings 在第 6 步正式合并）
                settings.set('QUEUE_TYPE', custom['QUEUE_TYPE'])
            _apply_mode_settings(settings, run_mode, explicit_keys.__contains__)
            _logger.debug(f"Applied {run_mode} mode configuration")

    # 6. Merge runtime configuration
    # custom_settings has highest priority, overrides all previous configs
    if custom_settings:
        settings.update_attributes(custom_settings)
        _logger.debug(
            f"Runtime custom configuration applied: {list(custom_settings.keys())}"
        )

    _logger.debug("Crawlo project configuration loading completed")
    return settings


def get_settings(custom_settings: Optional[dict] = None) -> SettingManager:
    """
    获取配置管理器实例（主入口函数）

    注意：这个函数现在作为向后兼容的入口，实际的初始化逻辑已经移到
    crawlo.core.application 模块中。建议使用新的初始化方式：

    >>> from crawlo.core.application import initialize_framework
    >>> settings = initialize_framework(custom_settings)

    Args:
        custom_settings: 运行时自定义配置，会覆盖 settings.py

    Returns:
        SettingManager: 已加载配置的实例
    """
    # 转发到 Application 的配置来源（即 crawlo.core.application.initialize_framework）；
    # 经 utils.app_state 登记的取值函数获取，本模块不再静态依赖 core（BOOT-05）
    from crawlo.utils.app_state import framework_settings

    return framework_settings(custom_settings)
