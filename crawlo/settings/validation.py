#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
配置项校验（1.7.5 起）

方案（自研、轻量，不引入 pydantic）：

- **类型**：以 ``default_settings.py`` 中的默认值推断期望类型（bool / int / float / str /
  list / dict），对最终生效的配置逐项校验；默认值为 None 的配置不做类型推断。
  与框架读取方式一致的写法视为合法，例如整数写成 ``"8"``（环境变量注入）、
  列表写成逗号分隔字符串、布尔写成 ``"true"`` / ``1``。
- **拼写**：不在已知配置集合中、但与某个已知配置名高度相似的键，提示"是否想写 X"。
  只提示疑似拼写错误，用户自定义的业务配置键不会被报告。
- **无效配置**：设置了框架从不读取的配置项时提示"此配置当前不生效"。

``SETTINGS_VALIDATION`` 控制行为：``"warn"``（默认，只记录警告）/ ``"strict"``
（发现问题时 Crawler 抛出 ConfigValidationError）/ ``"off"``。

1.8 将在此基础上补齐配置元数据（说明、引入版本、文档生成），2.0 起默认 strict。
"""

import difflib
import re
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Tuple

from crawlo.logging import get_logger

__all__ = [
    'validate_settings',
    'collect_issues',
    'settings_validation_mode',
    'format_issues',
    'SettingIssue',
    'INEFFECTIVE_SETTINGS',
    'EXTRA_KNOWN_SETTINGS',
]

_logger = get_logger(__name__)

# 框架会读取、但 default_settings.py 中没有默认值的配置项
# （由 tests/arch/test_settings_validation_registry.py 守护：代码新增读取点时必须登记到
#  default_settings.py 或这里，否则架构测试失败）
EXTRA_KNOWN_SETTINGS: FrozenSet[str] = frozenset(
    {
        'ALLOWED_RESPONSE_CODES',
        'ATTACHMENT_ALLOWED_EXTENSIONS',
        'ENGINE_DISPATCHER_CLASS',
        'ATTACHMENT_CREATE_DIRS',
        'ATTACHMENT_MAX_FILE_SIZE',
        'ATTACHMENT_RENAME_DUPLICATES',
        'ATTACHMENT_VERIFY_CONTENT_TYPE',
        'CRAWLO_MODE',
        'CRAWLO_REDIS_URL',
        'CSV_EXTRASACTION',
        'CSV_FIELDNAMES',
        'DEDUP_DEBUG',
        'DENIED_RESPONSE_CODES',
        'DOWNLOADER_TYPE',
        'DOWNLOAD_DELAY_OVERRIDES',
        'EMAIL_FROM',
        'EMAIL_HOST',
        'EMAIL_PASSWORD',
        'EMAIL_PORT',
        'EMAIL_TO',
        'EMAIL_USERNAME',
        'EMAIL_USE_TLS',
        'EXTENSIONS_STRICT',
        'HOST',
        'LOG_DIR',
        'LOG_ENABLE_CUSTOM',
        'LOG_LEVEL_NUM',
        'MEMORY_FILTER_CLEANUP_THRESHOLD',
        'MEMORY_FILTER_MAX_CAPACITY',
        'MEMORY_LEAK_THRESHOLD_MB',
        'MEMORY_MIN_TREND_POINTS',
        'MEMORY_STABLE_THRESHOLD_PCT',
        'MONGO_DATABASE',
        'PIPELINE_BATCH_SIZE',
        'PIPELINE_USE_BATCH',
        'PLAYWRIGHT_PROXY',
        'PROCESSOR_BATCH_SIZE',
        'PROCESSOR_TIMEOUT',
        'REDIS_URL',
        'REDIS_USERNAME',
        'REQUEST_DIR',
        'REQUEST_RECORDER_ENABLED',
        'REQUEST_RECORDER_MAX_FILE_SIZE',
        'SCHEDULER_QUEUE_NAME',
        'SMS_ACCESS_KEY_ID',
        'SMS_ACCESS_KEY_SECRET',
        'SMS_PHONE_NUMBERS',
        'SMS_PROVIDER',
        'SMS_SIGN_NAME',
        'SMS_TEMPLATE_CODE',
        'SPIDER_BATCH_SIZE',
        'SPIDER_NAME',
        'STATS_REDIS_EXPIRE',
        'STATS_REDIS_KEY',
        'USER_AGENT_ROTATION',
        'USER_AGENT_TYPE',
        'WORKER_ID',
        # 框架在初始化过程中写入的运行时配置
        'PROJECT_NAME',
        'RUN_MODE',
        'QUEUE_TYPE',
    }
)

# 在 default_settings.py 中定义、但框架从未读取的配置项：用户设置了也不会生效。
# 值为替代配置（无则为 None）。按弃用政策，2.0 之前不会删除这些键。
INEFFECTIVE_SETTINGS: Dict[str, Optional[str]] = {
    'SCHEDULER_ERROR_LOG_RETENTION_DAYS': None,
    'SCHEDULER_ERROR_RETRY_DELAY': None,
    'SCHEDULER_GRACEFUL_SHUTDOWN_TIMEOUT': 'CLUSTER_GRACEFUL_SHUTDOWN_TIMEOUT',
    'SCHEDULER_HEARTBEAT_INTERVAL': 'CLUSTER_HEARTBEAT_INTERVAL',
    'SCHEDULER_MAX_RESOURCE_AGE': None,
    'SCHEDULER_RESOURCE_CLEANUP_ON_STOP': None,
    'SCHEDULER_STATS_LOGGING_INTERVAL': None,
    'SCHEDULER_STATS_RETENTION_HOURS': None,
    'SCHEDULER_TASK_CLEANUP_INTERVAL': None,
    'MYSQL_BATCH_TIMEOUT': None,
    'MYSQL_CHECK_TABLE_EXISTS': None,
    'MYSQL_HEALTH_CHECK_INTERVAL': None,
    'MYSQL_POOL_REPAIR_ATTEMPTS': None,
    'MYSQL_POOL_SHARED_MODE': None,
    'REDIS_POOL_SHARED_MODE': None,
    'CLUSTER_AUTO_DEREGISTER': None,
    'CLUSTER_CLEANUP_ON_SHUTDOWN': None,
    'DISTRIBUTED_LOCK_TIMEOUT': 'CLUSTER_FAILOVER_LOCK_TIMEOUT',
    'DECODE_RESPONSES': None,
    'DOWNLOAD_RETRY_TIMES': 'MAX_RETRY_TIMES',
    'ADAPTIVE_BACKPRESSURE_ENABLED': None,
    'CLOAKBROWSER_BACKEND': None,
}

# 浏览器下载器通过 get_browser_config(prefix, key) 读取 "{PREFIX}_{KEY}"，
# 回退到 BROWSER_{KEY}（crawlo/utils/misc.py）
_BROWSER_PREFIXES = ('PLAYWRIGHT', 'CAMOUFOX', 'CLOAKBROWSER', 'DRISSIONPAGE')
_BROWSER_KEYS = (
    'AUTO_SCROLL',
    'BLOCK_RESOURCES',
    'HEADLESS',
    'HUMANIZE',
    'LOAD_TIMEOUT',
    'MAX_PAGES',
    'PROXY',
    'SCROLL_DELAY',
    'STEALTH_LEVEL',
    'TIMEOUT',
    'VIEWPORT_HEIGHT',
    'VIEWPORT_WIDTH',
    'WAIT_FOR_ELEMENT',
    'WAIT_STRATEGY',
    'WAIT_TIMEOUT',
)
_BROWSER_SETTINGS: FrozenSet[str] = frozenset(
    f"{prefix}_{key}" for prefix in _BROWSER_PREFIXES for key in _BROWSER_KEYS
)

# 默认值的类型不足以表达合法取值的配置项：显式声明允许的类型
_TYPE_OVERRIDES: Dict[str, Tuple[str, ...]] = {
    # 组件配置既可写成 {路径: 优先级} 字典，也可写成路径列表（SettingManager 会统一归一）
    'MIDDLEWARES': ('dict', 'list'),
    'PIPELINES': ('dict', 'list'),
    'EXTENSIONS': ('dict', 'list'),
}

from crawlo.settings.coerce import BOOL_STRINGS as _BOOL_STRINGS  # noqa: E402  与读取端共用词表（SET-03）

_INT_RE = re.compile(r'^\s*[-+]?\d+\s*$')

_reported: set = set()


class SettingIssue:
    """一条配置问题"""

    __slots__ = ('key', 'kind', 'message')

    def __init__(self, key: str, kind: str, message: str):
        self.key = key
        self.kind = kind  # 'type' | 'typo' | 'ineffective'
        self.message = message

    def __repr__(self) -> str:
        return f"<SettingIssue {self.kind} {self.key}: {self.message}>"


def _kind_of(default: Any) -> Optional[str]:
    if isinstance(default, bool):
        return 'bool'
    if isinstance(default, int):
        return 'int'
    if isinstance(default, float):
        return 'float'
    if isinstance(default, str):
        return 'str'
    if isinstance(default, (list, tuple, set, frozenset)):
        return 'list'
    if isinstance(default, dict):
        return 'dict'
    return None  # None / 类 / 其他：不推断


def _is_float_str(value: str) -> bool:
    try:
        float(value)
        return True
    except ValueError:
        return False


def _accepts(kind: str, value: Any) -> bool:
    """value 是否能被框架按 kind 正常读取"""
    if kind == 'bool':
        return (
            isinstance(value, bool)
            or (isinstance(value, int) and value in (0, 1))
            or (isinstance(value, str) and value.strip().lower() in _BOOL_STRINGS)
        )
    if kind == 'int':
        if isinstance(value, bool):
            return False
        return (
            isinstance(value, int)
            or (isinstance(value, float) and value.is_integer())
            or (isinstance(value, str) and bool(_INT_RE.match(value)))
        )
    if kind == 'float':
        if isinstance(value, bool):
            return False
        return isinstance(value, (int, float)) or (
            isinstance(value, str) and _is_float_str(value)
        )
    if value is None:
        return True  # str / list / dict 配置普遍以 None 表示"不启用"
    if kind == 'str':
        return isinstance(value, str)
    if kind == 'list':
        return isinstance(value, (list, tuple, set, frozenset, str))
    if kind == 'dict':
        return isinstance(value, dict)
    return True


_KIND_NAMES = {
    'bool': '布尔值',
    'int': '整数',
    'float': '数字',
    'str': '字符串',
    'list': '列表',
    'dict': '字典',
}


def _defaults() -> Dict[str, Any]:
    from crawlo.settings import default_settings

    return {
        k: getattr(default_settings, k) for k in dir(default_settings) if k.isupper()
    }


def collect_issues(
    settings: Mapping[str, Any], defaults: Optional[Dict[str, Any]] = None
) -> List[SettingIssue]:
    """检查配置，返回问题列表（不记录日志、不抛异常）"""
    defaults = _defaults() if defaults is None else defaults
    known = set(defaults) | EXTRA_KNOWN_SETTINGS | _BROWSER_SETTINGS
    issues: List[SettingIssue] = []

    for key in settings:
        if not isinstance(key, str) or not key.isupper():
            continue
        value = settings.get(key) if hasattr(settings, 'get') else settings[key]

        if key in INEFFECTIVE_SETTINGS:
            if value != defaults.get(key):
                replacement = INEFFECTIVE_SETTINGS[key]
                hint = f"，请改用 {replacement}" if replacement else ""
                issues.append(
                    SettingIssue(
                        key, 'ineffective', f"{key} 当前不会被框架读取，设置无效{hint}"
                    )
                )
            continue

        if key not in known:
            match = difflib.get_close_matches(key, known, n=1, cutoff=0.9)
            if match:
                issues.append(
                    SettingIssue(
                        key, 'typo', f"未知配置项 {key}，是否想写 {match[0]}？"
                    )
                )
            continue

        allowed = _TYPE_OVERRIDES.get(key)
        if allowed is None:
            kind = _kind_of(defaults.get(key))
            if kind is None:
                continue
            allowed = (kind,)
        if not any(_accepts(kind, value) for kind in allowed):
            expected = ' 或 '.join(_KIND_NAMES.get(k, k) for k in allowed)
            issues.append(
                SettingIssue(
                    key,
                    'type',
                    f"{key} 期望{expected}，实际为 {type(value).__name__}: {value!r:.60}",
                )
            )
    return issues


def settings_validation_mode(settings: Mapping[str, Any]) -> str:
    """SETTINGS_VALIDATION 的取值：warn / strict / off"""
    mode = str(settings.get('SETTINGS_VALIDATION', 'warn') or 'warn').lower()
    return mode if mode in ('warn', 'strict', 'off') else 'warn'


def format_issues(issues: List[SettingIssue]) -> str:
    return "配置校验未通过（SETTINGS_VALIDATION='strict'）：\n" + "\n".join(
        f"  - {i.message}" for i in issues
    )


def validate_settings(settings: Mapping[str, Any]) -> List[SettingIssue]:
    """按 SETTINGS_VALIDATION 模式校验配置

    - off：不检查，返回空列表；
    - warn：记录警告（同一进程内同一问题只提示一次）并返回问题列表；
    - strict：不记录日志，返回问题列表，由调用方抛出 ConfigValidationError
      （crawlo.settings 位于分层架构底层，不依赖 crawlo.errors）。
    """
    mode = settings_validation_mode(settings)
    if mode == 'off':
        return []
    issues = collect_issues(settings)
    if mode == 'warn':
        for issue in issues:
            if issue.message not in _reported:
                _reported.add(issue.message)
                _logger.warning(f"[配置校验] {issue.message}")
    return issues
