#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
命令行的项目上下文（CLI-02）
============================

此前 run / check / list / genspider / stats / shell / schedule 各自实现"找项目根 →
sys.path → 读 crawlo.cfg → import 项目包 → 加载 settings"，行为互不一致（[11 X1]）：
check / list 把爬虫模块硬编码为 ``<包>.spiders``，项目自定义 ``SPIDER_MODULES``
时 ``crawlo list`` 看不到 ``crawlo run`` 能跑的爬虫（[11 X2]）。

``ProjectContext`` 是这些步骤在命令层的唯一实现：

- 项目根查找转发 ``crawlo.project._find_project_root``（即 ``crawlo.settings.loader``，
  只向上查找；``CRAWLO_LEGACY_PROJECT_ROOT_SEARCH=1`` 时使用旧实现）；
- settings 模块只认 ``crawlo.cfg`` 的 ``[settings] default``；
- 爬虫模块统一为 ``settings.SPIDER_MODULES``，为空时回退 ``<包>.spiders``。

``discover`` / ``load_settings`` 的可选参数用于注入查找 / 导入 / 初始化函数
（``crawlo run`` 把自己模块级的同名函数传进来，保持既有测试的 mock 点）。
"""

import os
import sys
from importlib import import_module
from pathlib import Path
from typing import Any, Callable, List, Mapping, Optional

CFG_FILENAME = 'crawlo.cfg'
STATS_SUBDIR = os.path.join('logs', 'stats')

# ProjectError.kind
NOT_FOUND = 'not_found'
INVALID_CFG = 'invalid_cfg'
IMPORT_FAILED = 'import'

# utils.validate_project_environment 历史上的英文提示（list / genspider 保持原样输出）
_LEGACY_MESSAGES = {
    NOT_FOUND: "Cannot find 'crawlo.cfg'. Please run this command in project directory.",
    INVALID_CFG: "crawlo.cfg is invalid or missing: no [settings] section or 'default' option",
}


class ProjectError(Exception):
    """项目定位 / 加载失败；``kind`` 为 not_found / invalid_cfg / import"""

    def __init__(
        self, kind: str, message: str, package: Optional[str] = None, cause=None
    ):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.package = package
        self.cause = cause

    @property
    def legacy_message(self) -> str:
        """``validate_project_environment`` 的英文提示（list / genspider 使用）"""
        if self.kind == IMPORT_FAILED:
            return f"Failed to import project package '{self.package}': {self.cause}"
        return _LEGACY_MESSAGES[self.kind]


def _default_find_root(start: Optional[str] = None) -> Optional[str]:
    from crawlo.project import _find_project_root

    return _find_project_root(start or '.')


def _default_read_cfg(cfg_path: str) -> Optional[str]:
    from crawlo.settings.loader import read_crawlo_cfg

    return read_crawlo_cfg(cfg_path)


def _default_settings_loader(overrides: Optional[dict] = None):
    # 调用时再取 crawlo.project.get_settings（可被测试替换）
    import crawlo.project

    return crawlo.project.get_settings(overrides)


class ProjectContext:
    """一个已定位、项目包可导入的 Crawlo 项目"""

    def __init__(self, root, settings_module: str):
        self.root = Path(root)
        self.settings_module = settings_module
        self.package = settings_module.split('.')[0]
        self._settings = None

    def __repr__(self) -> str:
        return f"ProjectContext(root={str(self.root)!r}, package={self.package!r})"

    # ------------------------------------------------------------------ 定位

    @classmethod
    def discover(
        cls,
        start: Optional[str] = None,
        *,
        find_root: Optional[Callable[[], Any]] = None,
        read_cfg: Optional[Callable[[str], Optional[str]]] = None,
        importer: Optional[Callable[[str], Any]] = None,
    ) -> 'ProjectContext':
        """定位项目并导入项目包，失败抛 ``ProjectError``

        Args:
            start: 查找起点（默认当前目录）；``find_root`` 给出时忽略
            find_root / read_cfg / importer: 注入的查找、读 cfg、导入函数
        """
        root = find_root() if find_root is not None else _default_find_root(start)
        if not root:
            raise ProjectError(NOT_FOUND, "未找到项目根目录")

        root_str = str(root)
        if root_str not in sys.path:
            sys.path.insert(0, root_str)

        settings_module = (read_cfg or _default_read_cfg)(
            os.path.join(root_str, CFG_FILENAME)
        )
        if not settings_module:
            raise ProjectError(INVALID_CFG, "crawlo.cfg 无效或不存在")

        ctx = cls(root, settings_module)
        try:
            (importer or import_module)(ctx.package)
        except ImportError as e:
            raise ProjectError(
                IMPORT_FAILED,
                f"导入项目包 '{ctx.package}' 失败: {e}",
                package=ctx.package,
                cause=e,
            ) from e
        return ctx

    @classmethod
    def discover_optional(cls, start: Optional[str] = None):
        """同 ``discover``，不在项目内（或项目无法加载）时返回 None"""
        try:
            return cls.discover(start)
        except ProjectError:
            return None

    # ------------------------------------------------------------------ settings

    def load_settings(
        self, overrides: Optional[dict] = None, *, loader: Optional[Callable] = None
    ):
        """初始化框架并加载项目 settings（``overrides`` 覆盖项目 settings.py）"""
        load = loader or _default_settings_loader
        self._settings = load(overrides if overrides else None)
        return self._settings

    @property
    def settings(self):
        """项目 settings（首次访问时加载）"""
        if self._settings is None:
            self.load_settings()
        return self._settings

    def spider_modules(self, settings: Optional[Mapping] = None) -> List[str]:
        """爬虫模块：``SPIDER_MODULES``，未配置或为空时回退 ``<包>.spiders``"""
        settings = self.settings if settings is None else settings
        modules = settings.get('SPIDER_MODULES') if hasattr(settings, 'get') else None
        if isinstance(modules, str):
            modules = [m.strip() for m in modules.split(',') if m.strip()]
        return list(modules) if modules else [f"{self.package}.spiders"]

    # ------------------------------------------------------------------ 路径

    @property
    def package_dir(self) -> Path:
        return self.root / self.package

    @property
    def spiders_dir(self) -> Path:
        return self.package_dir / 'spiders'

    @property
    def stats_dir(self) -> Path:
        """``crawlo run`` 记录、``crawlo stats`` 读取的统计目录"""
        return self.root / STATS_SUBDIR


def _module_file(module: str) -> Optional[str]:
    """导入失败的模块对应的源文件（找不到时返回 None）"""
    import importlib.util

    try:
        spec = importlib.util.find_spec(module)
    except Exception:
        return None
    return spec.origin if spec is not None and spec.origin else None


def spider_import_errors(spider_modules: List[str]) -> List[dict]:
    """爬虫模块（及其下的爬虫文件）导入失败的记录

    来自爬虫发现过程（``SpiderDiscoveryState``），只保留 ``spider_modules`` 范围内的，
    每个模块一条：``{"module", "file", "error"}``。
    """
    from crawlo.spider import SpiderDiscoveryState

    errors: List[dict] = []
    seen = set()
    for raw in SpiderDiscoveryState.get_discovery_errors():
        module, _, error = str(raw).partition(': ')
        if module in seen or not any(
            module == m or module.startswith(m + '.') for m in spider_modules
        ):
            continue
        seen.add(module)
        errors.append({'module': module, 'file': _module_file(module), 'error': error})
    return errors


def load_settings_optional(start: Optional[str] = None):
    """在项目内返回 (ctx, 项目 settings)，否则返回 (None, 框架默认 settings)"""
    ctx = ProjectContext.discover_optional(start)
    if ctx is not None:
        return ctx, ctx.settings
    return None, _default_settings_loader(None)


def find_project_root(start: Optional[str] = None) -> Optional[Path]:
    """只定位项目根目录（不读 cfg、不导入），找不到返回 None"""
    root = _default_find_root(start)
    return Path(root) if root else None


__all__ = [
    'ProjectContext',
    'ProjectError',
    'NOT_FOUND',
    'INVALID_CFG',
    'IMPORT_FAILED',
    'find_project_root',
    'load_settings_optional',
]
