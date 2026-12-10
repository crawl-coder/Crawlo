#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
Crawlo 框架初始化系统（从 crawlo.core.application 迁出）
=======================================================

子包结构：
- phases.py:     阶段定义 + 依赖校验
- context.py:    InitializationContext
- utils.py:      工具函数
- registry.py:   Initializer + InitializerRegistry
- built_in.py:   5 个内置初始化器
- core.py:       CoreInitializer

顶层公共接口：
- initialize_framework: 初始化框架主入口
- is_framework_ready: 检查框架是否就绪
- get_framework_context: 获取初始化上下文
"""

from crawlo.core.initialization.phases import (
    InitializationPhase,
    PhaseResult,
    PhaseDefinition,
    PHASE_DEFINITIONS,
    get_phase_definition,
    get_execution_order,
    validate_dependencies,
    detect_circular_dependencies,
    validate_phase_dependencies,
)
from crawlo.core.initialization.context import InitializationContext
from crawlo.core.initialization.utils import (
    create_initialization_result,
    InitializationTimer,
)
from crawlo.core.initialization.registry import (
    Initializer,
    BaseInitializer,
    InitializerRegistry,
    get_global_registry,
    register_initializer,
    register_phase_function,
)
from crawlo.core.initialization.built_in import (
    LoggingInitializer,
    SettingsInitializer,
    CoreComponentsInitializer,
    ExtensionsInitializer,
    FrameworkStartupLogger,
    register_built_in_initializers,
)
from crawlo.core.initialization.core import CoreInitializer


def initialize_framework(settings=None, **kwargs):
    """初始化框架的主要入口

    ``settings`` 传 SettingManager 时作为基础配置；传普通 dict 时视为运行时覆盖项
    （与 ``**kwargs`` 等价、优先级最高），项目 settings.py 照常加载。
    此前 dict 被当作 SettingManager 使用，初始化失败后退回原始 dict，
    导致 ``crawlo run --concurrency/--log-level/--no-stats`` 丢失全部项目配置。
    """
    if isinstance(settings, dict):
        overrides = {**settings, **kwargs}
        initializer = CoreInitializer()
        if initializer.is_ready:
            # 已初始化时 initialize() 会直接返回缓存的全局配置并忽略覆盖项；
            # 这里在其副本上应用覆盖项，不修改全局配置
            base = initializer.initialize()
            if hasattr(base, 'copy') and hasattr(base, 'update_attributes'):
                merged = base.copy()
                merged.update_attributes(overrides)
                return merged
        return initializer.initialize(None, **overrides)
    return CoreInitializer().initialize(settings, **kwargs)


def is_framework_ready():
    """检查框架是否已准备就绪"""
    return CoreInitializer().is_ready


def get_framework_context():
    """获取框架初始化上下文"""
    return CoreInitializer().context


__all__ = [
    # phases
    "InitializationPhase",
    "PhaseResult",
    "PhaseDefinition",
    "PHASE_DEFINITIONS",
    "get_phase_definition",
    "get_execution_order",
    "validate_dependencies",
    "detect_circular_dependencies",
    "validate_phase_dependencies",
    # context
    "InitializationContext",
    # utils
    "create_initialization_result",
    "InitializationTimer",
    # registry
    "Initializer",
    "BaseInitializer",
    "InitializerRegistry",
    "get_global_registry",
    "register_initializer",
    "register_phase_function",
    # built_in
    "LoggingInitializer",
    "SettingsInitializer",
    "CoreComponentsInitializer",
    "ExtensionsInitializer",
    "FrameworkStartupLogger",
    "register_built_in_initializers",
    # core
    "CoreInitializer",
    # 顶层公共接口
    "initialize_framework",
    "is_framework_ready",
    "get_framework_context",
]
