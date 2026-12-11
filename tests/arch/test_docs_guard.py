#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
DOC-02 文档守护测试（推广 test_settings_doc_consistency.py 中只检查 ``PROXY_*`` 的做法）：

1. 文档中以配置形式出现的大写键（行内代码 `` `KEY` ``、代码块中的 ``KEY = ...`` /
   ``'KEY': ...``、``settings.get('KEY')``）必须在配置 schema 中（含浏览器分层键）。
   代码常量、事件名、框架读取的环境变量自动放行；历史遗留的幻影键登记在
   ``KNOWN_DOC_DEBT``，只减不增：新增幻影键或清单中的键已从文档消失（应从清单删除）都会失败。
2. 文档代码块里的 ``from crawlo... import ...`` 必须可导入。

``docs/roadmap``、``docs/releases``、``docs/migration`` 记录历史与计划（会提到已删除或改名的键），不扫描。
单行可用 ``<!-- doc-keys: ignore -->`` 豁免（否定式说明，如"不存在名为 X 的配置"）。
"""

import importlib
import re
import warnings
from pathlib import Path

from crawlo.event import CrawlerEvent
from crawlo.settings.schema import BROWSER_LAYERED_SETTINGS, SCHEMA

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
SKIP_DIRS = {"roadmap", "releases", "migration"}

_KEY = r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+"
INLINE = re.compile(rf"`({_KEY})`")
ASSIGN = re.compile(rf"^\s*({_KEY})\s*(?::[^=]*)?=(?!=)")
DICT_KEY = re.compile(rf"""['"]({_KEY})['"]\s*:""")
GET_KEY = re.compile(rf"""settings\.(?:get\w*|set)\(\s*['"]({_KEY})['"]""")
IMPORT = re.compile(
    r"^[ \t]*from[ \t]+(crawlo(?:\.\w+)*)[ \t]+import[ \t]+(\([^)]*\)|[^\n#]+)",
    re.M,
)

# 教程 / 示例中由用户自行定义并读取的键（不是框架配置）
USER_EXAMPLE_KEYS = frozenset(
    {
        "CATALOG_BASE_URL",
        "CATALOG_OUTPUT_PATH",
        "NUM_WORKERS",
        "STATE_FILE",
        "WORKER_COUNT",
    }
)

# 文档中仍在宣传、但 schema 中不存在的配置键（存量，只减不增；逐篇清理后从这里删除）
KNOWN_DOC_DEBT = frozenset(
    {
        "BACKPRESSURE_ADAPTIVE",
        "BACKPRESSURE_ADAPTIVE_INTERVAL",
        "BACKPRESSURE_ALERT_CHANNELS",
        "BACKPRESSURE_ALERT_ENABLED",
        "BACKPRESSURE_ALERT_THRESHOLD",
        "BACKPRESSURE_CPU_MAX_DELAY",
        "BACKPRESSURE_CPU_THRESHOLD",
        "BACKPRESSURE_CURRENT_DELAY",
        "BACKPRESSURE_ERROR_MAX_DELAY",
        "BACKPRESSURE_ERROR_THRESHOLD",
        "BACKPRESSURE_LOG_INTERVAL",
        "BACKPRESSURE_LOG_LEVEL",
        "BACKPRESSURE_MAX_DELAY",
        "BACKPRESSURE_MEMORY_THRESHOLD",
        "BACKPRESSURE_STRATEGIES",
        "BATCH_SIZE",
        "CHECKPOINT_INTERVAL",
        "CLOSE_SPIDER_ON_SIGNAL",
        "CLOUDFLARE_BYPASS_DOMAIN_PATTERNS",
        "CLOUDFLARE_BYPASS_ENABLED",
        "CLOUDFLARE_BYPASS_TIMEOUT",
        "CRAWLO_MCP_DEFAULT_MODE",
        "CRAWLO_MCP_FETCH_TIMEOUT",
        "CRAWLO_MCP_MAX_CONTENT",
        "DEFAULT_USE_DYNAMIC_LOADER",
        "DOWNLOADER_MIDDLEWARES",
        "DUPEFILTER_CLASS",
        "DYNAMIC_LOADER_ENABLED",
        "DYNAMIC_LOADER_URL_PATTERNS",
        "FILE_PIPELINE_THREADS",
        "HEALTH_CHECK_CRITICAL_TASKS_THRESHOLD",
        "INTELLIGENT_BACKPRESSURE_CONFIG",
        "INTELLIGENT_BACKPRESSURE_ENABLED",
        "ITEM_PIPELINES",
        "LOG_INTERVAL",
        "LOG_TO_CONSOLE",
        "MEMORY_FILTER_MAX_SIZE",
        "MEMORY_MONITOR_CHECK_INTERVAL",
        "MEMORY_MONITOR_THRESHOLD_MB",
        "MYSQL_DATABASE",
        "MYSQL_MAX_OVERFLOW",
        "MYSQL_POOL_SIZE",
        "NON_RETRYABLE_ERRORS",
        "NOTIFICATION_ERROR_THRESHOLD",
        "NOTIFICATION_ON_ERROR",
        "PERFORMANCE_MONITOR_INTERVAL",
        "PLAYWRIGHT_MAX_PAGES_PER_BROWSER",
        "RANDOM_UA",
        "REDIS_POOL_SIZE",
        "REQUEST_RECORDER_DIR",
        "REQUEST_RECORDER_FORMAT",
        "RETRYABLE_ERRORS",
        "RETRY_ENABLED",
        "RETRY_TIMES",
        "STATS_CLASS",
        "STATS_ENABLED",
        "STATS_INTERVAL",
        "TCP_KEEPALIVE",
    }
)


def _docs():
    for md in sorted(DOCS.rglob("*.md")):
        if not set(md.relative_to(DOCS).parts) & SKIP_DIRS:
            yield md


def _documented_keys():
    found = {}
    for md in _docs():
        in_fence, lang = False, ""
        for number, line in enumerate(md.read_text(encoding="utf-8").splitlines(), 1):
            if "doc-keys: ignore" in line or "phantom-guard: ignore" in line:
                continue
            stripped = line.strip()
            if stripped.startswith("```"):
                in_fence = not in_fence
                lang = stripped[3:].strip().lower()
                continue
            keys = set(GET_KEY.findall(line))
            if in_fence:
                if lang in ("python", "py", ""):
                    keys |= set(ASSIGN.findall(line)) | set(DICT_KEY.findall(line))
            else:
                keys |= set(INLINE.findall(line))
            for key in keys:
                found.setdefault(key, f"{md.relative_to(ROOT)}:{number}")
    return found


def _source_text():
    return "\n".join(
        py.read_text(encoding="utf-8")
        for py in (ROOT / "crawlo").rglob("*.py")
        if "__pycache__" not in py.parts
    )


def _is_code_name(key, source):
    """代码常量 / 类属性、事件名，或框架读取的环境变量（源码中以字符串或赋值出现）"""
    if key in CrawlerEvent.__members__:
        return True
    if re.search(rf"^\s*{key}\s*[:=]", source, re.M):
        return True
    return f"'{key}'" in source or f'"{key}"' in source


def _unknown_keys():
    known = set(SCHEMA) | set(BROWSER_LAYERED_SETTINGS) | USER_EXAMPLE_KEYS
    source = _source_text()
    return {
        key: where
        for key, where in _documented_keys().items()
        if key not in known and not _is_code_name(key, source)
    }


def test_documented_keys_are_known():
    unknown = _unknown_keys()
    new = {k: v for k, v in unknown.items() if k not in KNOWN_DOC_DEBT}
    assert not new, (
        "文档中出现了配置 schema 中不存在的键（新增幻影配置）：\n"
        + "\n".join(f"  {k}  ({v})" for k, v in sorted(new.items()))
        + "\n要么在 crawlo/settings/schema.py 登记并实现，要么修改文档；"
        "否定式说明可在该行加 <!-- doc-keys: ignore -->"
    )


def test_known_doc_debt_only_shrinks():
    stale = sorted(KNOWN_DOC_DEBT - set(_unknown_keys()))
    assert not stale, f"以下键已从文档清理，请从 KNOWN_DOC_DEBT 删除：{stale}"


def test_doc_imports_resolve():
    broken = []
    for md in _docs():
        text = md.read_text(encoding="utf-8")
        for block in re.findall(r"```(?:python|py)?\n(.*?)```", text, re.S):
            for module_name, names in IMPORT.findall(block):
                names = [
                    n.strip().split(" as ")[0].strip()
                    for n in names.strip("()").replace("\n", ",").split(",")
                ]
                names = [n for n in names if n and n != "*" and n.isidentifier()]
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    try:
                        module = importlib.import_module(module_name)
                    except Exception as e:
                        broken.append(f"{md.relative_to(ROOT)}: {module_name} ({e})")
                        continue
                    for name in names:
                        if hasattr(module, name):
                            continue
                        try:
                            importlib.import_module(f"{module_name}.{name}")
                        except Exception:
                            broken.append(
                                f"{md.relative_to(ROOT)}: {module_name}.{name}"
                            )
    assert not broken, "文档中的导入失效：\n" + "\n".join(sorted(set(broken)))
