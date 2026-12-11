#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
项目定位与 settings 模块解析（BOOT-01）
======================================

框架里"找项目根目录 / 读 crawlo.cfg / 决定 settings 模块"的唯一实现，
``crawlo.project``、``CrawloFramework``、初始化器、通知配置加载、``crawlo run`` /
``crawlo shell`` 均转发到这里。

查找规则：

1. 环境变量 ``CRAWLO_SETTINGS_MODULE`` 指定 settings 模块时直接使用，不查找项目；
2. 从起点（默认当前目录）**只向上**查找 ``crawlo.cfg``（或 ``__init__.py`` + ``settings.py``
   的包结构），再从入口脚本所在目录向上查找一次；
3. 找不到即"非项目目录"，调用方使用框架默认配置。

1.7 及以前会先用 ``os.walk`` 遍历起点下的整棵子树：在 ``$HOME`` 等大目录下运行很慢，
并可能误用某个子目录（如示例项目）的配置。设置环境变量
``CRAWLO_LEGACY_PROJECT_ROOT_SEARCH=1`` 恢复旧行为（计划 2.0 删除）。
"""

import configparser
import os
import sys
from typing import Optional

from crawlo.logging import get_logger

ENV_SETTINGS_MODULE = 'CRAWLO_SETTINGS_MODULE'
ENV_LEGACY_ROOT_SEARCH = 'CRAWLO_LEGACY_PROJECT_ROOT_SEARCH'
CFG_FILENAME = 'crawlo.cfg'


def _logger():
    return get_logger(__name__)


def read_crawlo_cfg(cfg_path: str) -> Optional[str]:
    """读取 crawlo.cfg 的 ``[settings] default``，返回 settings 模块路径；文件不存在或无效时返回 None"""
    if not os.path.exists(cfg_path):
        return None
    try:
        config = configparser.ConfigParser()
        config.read(cfg_path, encoding='utf-8')
        if config.has_section('settings') and config.has_option('settings', 'default'):
            module_path = config.get('settings', 'default').strip()
            if module_path:
                return module_path
    except Exception as e:
        _logger().debug("Suppressed exception: %s", e)
    return None


def settings_module_from_env() -> Optional[str]:
    value = os.environ.get(ENV_SETTINGS_MODULE, '').strip()
    return value or None


def legacy_root_search_enabled() -> bool:
    return os.environ.get(ENV_LEGACY_ROOT_SEARCH, '').strip().lower() in (
        '1',
        'true',
        'yes',
    )


def search_upward(start_path: str) -> Optional[str]:
    """从 start_path 向上查找项目根目录（crawlo.cfg 优先，其次包结构）"""
    path = os.path.abspath(start_path)
    while True:
        if os.path.isfile(os.path.join(path, CFG_FILENAME)):
            return path
        if os.path.isfile(os.path.join(path, 'settings.py')) and os.path.isfile(
            os.path.join(path, '__init__.py')
        ):
            parent = os.path.dirname(path)
            if parent != path and os.path.isfile(os.path.join(parent, CFG_FILENAME)):
                return parent
            return path
        parent = os.path.dirname(path)
        if parent == path:
            return None
        path = parent


def find_project_root(start_path: Optional[str] = None) -> Optional[str]:
    """查找项目根目录；非项目目录返回 None（只向上查找，见模块说明）"""
    start = os.path.abspath(start_path or os.getcwd())
    found = search_upward(start)
    if found:
        return found
    try:
        script_dir = os.path.dirname(os.path.abspath(sys.argv[0]))
    except Exception:
        script_dir = None
    if script_dir and script_dir != start:
        return search_upward(script_dir)
    return None


def settings_module_for_root(project_root: str) -> Optional[str]:
    """项目根目录对应的 settings 模块：crawlo.cfg 声明优先，否则按 <目录名>.settings 推断"""
    module = read_crawlo_cfg(os.path.join(project_root, CFG_FILENAME))
    if module:
        return module
    return f"{os.path.basename(project_root)}.settings"


__all__ = [
    'ENV_SETTINGS_MODULE',
    'ENV_LEGACY_ROOT_SEARCH',
    'read_crawlo_cfg',
    'settings_module_from_env',
    'legacy_root_search_enabled',
    'search_upward',
    'find_project_root',
    'settings_module_for_root',
]
