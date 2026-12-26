#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
CoreInitializer — 核心初始化器
==============================
协调整个框架的初始化过程，用 SingletonMeta 保证单例。
阶段化编排 + 依赖校验 + fallback 兜底。

BOOT-02：各阶段在调用线程内同步执行（不再为每个阶段起守护线程、不再有阶段超时）；
失败阶段只记录一次；整体失败走 fallback 时打 ERROR 日志，而不是静默返回原输入。
项目 settings 模块导入失败（``_SettingsModuleError``）不走 fallback，直接抛出。
"""

import logging
import threading
import time as _time
from typing import Any, Optional

from crawlo.utils.singleton import SingletonMeta
from crawlo.core.initialization.phases import (
    InitializationPhase,
    PhaseResult,
    get_phase_definition,
    get_execution_order,
    validate_phase_dependencies,
)
from crawlo.core.initialization.context import InitializationContext
from crawlo.core.initialization.registry import get_global_registry
from crawlo.core.initialization.built_in import register_built_in_initializers


class CoreInitializer(metaclass=SingletonMeta):
    """核心初始化器 — 协调整个框架的初始化过程"""

    def __init__(self):
        self._context: Optional[InitializationContext] = None
        self._is_ready = False
        self._init_lock = threading.RLock()

        is_valid, error_msg = validate_phase_dependencies()
        if not is_valid:
            raise RuntimeError(f"初始化阶段配置错误: {error_msg}")

        register_built_in_initializers()

    @property
    def context(self) -> Optional[InitializationContext]:
        return self._context

    @property
    def is_ready(self) -> bool:
        return self._is_ready

    def initialize(self, settings=None, **kwargs) -> Any:
        with self._init_lock:
            if self._is_ready and self._context and self._context.settings:
                return self._context.settings

            # 防御：全局注册表可能被测试替换为空实例（InitializerRegistry()），
            # 此时确保内置 initializer 已注册，否则阶段执行静默跳过 → 返回空 settings。
            from crawlo.core.initialization.registry import get_global_registry
            from crawlo.core.initialization.phases import InitializationPhase

            if not get_global_registry().has_initializer(InitializationPhase.SETTINGS):
                from crawlo.core.initialization.built_in import (
                    register_built_in_initializers,
                )

                register_built_in_initializers()

            context = InitializationContext()
            context.custom_settings = kwargs
            context.settings = settings
            self._context = context

            try:
                self._execute_initialization_phases(context)

                if not context.is_phase_completed(InitializationPhase.SETTINGS):
                    raise RuntimeError("Settings initialization failed")

                self._is_ready = True
                context.finish()

                return context.settings

            except Exception as e:
                context.add_error(f"Framework initialization failed: {e}")
                context.finish()
                settings_error = self._settings_module_error(context)
                if settings_error is not None:
                    # 项目 settings 模块导入失败：直接抛出，不用默认配置继续运行
                    logging.getLogger("crawlo.framework").error(
                        "项目 settings 加载失败：%s", settings_error
                    )
                    raise settings_error
                self._log_fallback(context, e)

                return self._fallback_initialization(settings, **kwargs)

    def _execute_initialization_phases(self, context: InitializationContext):
        registry = get_global_registry()
        execution_order = get_execution_order()

        registered_phases = set(registry.get_all_phases())

        for phase in execution_order:
            if phase == InitializationPhase.ERROR:
                continue

            if phase not in registered_phases:
                continue

            context.set_current_phase(phase)

            if not self._check_dependencies(phase, context):
                phase_def = get_phase_definition(phase)
                if not (phase_def and phase_def.optional):
                    raise RuntimeError(f"Dependencies not satisfied for phase {phase}")
                else:
                    continue

            start_time = _time.time()
            try:
                result = self._execute_phase(phase, context, registry)
            except Exception as e:
                result = PhaseResult(phase=phase, success=False, error=e)
            result.duration = _time.time() - start_time
            # 每个阶段只记录一次结果（成功或失败）
            context.mark_phase_completed(phase, result)

            if not result.success and not self._is_phase_optional(phase):
                raise RuntimeError(f"Phase {phase} failed: {result.error}")

    def _execute_phase(
        self, phase: InitializationPhase, context: InitializationContext, registry
    ) -> PhaseResult:
        """在调用线程内同步执行单个阶段（BOOT-02：不再起线程、不再有超时）"""
        result = registry.execute_phase(phase, context)
        if result is None:
            raise RuntimeError(f"Phase {phase.value} returned None result")
        return result

    def _check_dependencies(
        self, phase: InitializationPhase, context: InitializationContext
    ) -> bool:
        phase_def = get_phase_definition(phase)
        if not phase_def:
            return True

        for dependency in phase_def.dependencies or []:
            if not context.is_phase_completed(dependency):
                return False

        return True

    def _is_phase_optional(self, phase: InitializationPhase) -> bool:
        phase_def = get_phase_definition(phase)
        return phase_def.optional if phase_def else False

    @staticmethod
    def _settings_module_error(
        context: InitializationContext,
    ) -> Optional[BaseException]:
        """SETTINGS 阶段因项目 settings 模块导入失败而失败时返回该异常"""
        from crawlo.project import _SettingsModuleError  # noqa: WPS433

        settings_result = context.phase_results.get(InitializationPhase.SETTINGS)
        error = getattr(settings_result, "error", None)
        return error if isinstance(error, _SettingsModuleError) else None

    @staticmethod
    def _log_fallback(context: InitializationContext, exc: Exception) -> None:
        """走兜底配置前记录原因：未找到项目（脚本方式运行）属正常情况记 DEBUG，其余记 ERROR"""
        from crawlo.project import _ProjectNotFound  # noqa: WPS433

        settings_result = context.phase_results.get(InitializationPhase.SETTINGS)
        logger = logging.getLogger("crawlo.framework")
        if settings_result is not None and isinstance(
            settings_result.error, _ProjectNotFound
        ):
            logger.debug("未找到 Crawlo 项目，使用默认配置")
            return
        logger.error(
            "框架初始化失败，改用兜底配置（项目 settings 可能未加载）：%s", exc
        )

    def _fallback_initialization(self, settings=None, **kwargs):
        try:
            from crawlo.settings.setting_manager import SettingManager  # noqa: WPS433

            if settings:
                return settings
            else:
                fallback_settings = SettingManager()
                if kwargs:
                    fallback_settings.update_attributes(kwargs)
                return fallback_settings

        except Exception:
            return None

    def reset(self):
        with self._init_lock:
            self._context = None
            self._is_ready = False


__all__ = ["CoreInitializer"]
