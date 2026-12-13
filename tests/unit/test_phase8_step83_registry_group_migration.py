"""
Phase 8 Step 8.3 验收：注册表组 + 通知组件存于默认上下文的子上下文
=====================================================================

BOOT-03 起框架内部不再读写 DI 容器 ``default_container``，各模块级 getter 直接读写
``Application.default()`` 兼容上下文（``get_global_context()``）的子上下文：

1. 懒初始化：getter 首次调用时构造实例并存进对应子上下文字段，之后返回同一引用；
2. 子上下文预填：ApplicationContext 已持有实例时，getter 直接返回它、不重复创建；
3. 子上下文属性：factories 的 components_registered 写入 RegistryContext；notifier /
   deduplicator reset 写入 NotificationContext 对应字段；config_loader 的
   bot_config_loaded 写入 NotificationContext；
4. getter 不再向全局容器注册任何实例。
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.filterwarnings(
    "ignore:crawlo\\.core\\..*已弃用:DeprecationWarning"
)  # 本文件测试的就是已弃用的组件注册表（BOOT-04）


@pytest.fixture(autouse=True)
def _fresh_global_ctx():
    from crawlo.core import application as app_mod

    app_mod.reset_global_context()
    yield
    app_mod.reset_global_context()


def _assert_container_untouched():
    from crawlo.core import application as app_mod

    if not app_mod._legacy_container_used:
        assert app_mod._default_container.registered_types() == []


# ---------- 组 A：注册表（ComponentRegistry / InitializerRegistry / JobRegistry） ----------


def test_component_registry_lazy_path_stores_in_registry_context():
    """get_component_registry() 懒创建并存进默认上下文的 RegistryContext。"""
    from crawlo.core.application import get_global_context
    from crawlo.core.component_registry import ComponentRegistry, get_component_registry

    reg = get_component_registry()
    assert isinstance(reg, ComponentRegistry)
    assert get_global_context().registries.component_registry is reg
    assert get_component_registry() is reg
    _assert_container_untouched()


def test_initializer_registry_lazy_path_stores_in_registry_context():
    """initialization.get_global_registry() 懒创建并存进 RegistryContext。"""
    from crawlo.core.application import (
        InitializerRegistry,
        get_global_context,
        get_global_registry,
    )

    reg = get_global_registry()
    assert isinstance(reg, InitializerRegistry)
    assert get_global_context().registries.initializer_registry is reg
    assert get_global_registry() is reg


def test_job_registry_is_module_level_and_getter_deprecated():
    """CLI-09：定时任务注册表由 commands.registry 自管（不进 DI 容器），get_job_registry 弃用"""
    from crawlo.commands.registry import (
        JobRegistry,
        default_job_registry,
        get_job_registry,
    )

    reg = default_job_registry()
    assert isinstance(reg, JobRegistry)
    assert default_job_registry() is reg
    with pytest.warns(DeprecationWarning, match="default_job_registry"):
        assert get_job_registry() is reg


def test_context_prefilled_registry_is_served_directly():
    """默认上下文已预填注册表时，getter 直接返回它、不再重复创建。"""
    from crawlo.core import application as app_mod
    from crawlo.core.application import ApplicationContext
    from crawlo.core.component_registry import ComponentRegistry, get_component_registry
    from crawlo.core.application import InitializerRegistry, get_global_registry

    ctx = ApplicationContext()
    ctx.registries.component_registry = ComponentRegistry()
    ctx.registries.initializer_registry = InitializerRegistry()
    app_mod.set_global_context(ctx)

    assert get_component_registry() is ctx.registries.component_registry
    assert get_global_registry() is ctx.registries.initializer_registry


def test_factories_ensure_components_registered_writes_to_registry_context():
    """factories._ensure_components_registered 写默认上下文的 RegistryContext。"""
    from crawlo.core import application as app_mod
    from crawlo.core.application import ApplicationContext
    from crawlo.core.factories import _ensure_components_registered

    ctx = ApplicationContext()
    app_mod.set_global_context(ctx)
    assert ctx.registries.components_registered is False

    _ensure_components_registered()

    assert ctx.registries.components_registered is True


# ---------- 组 B：bot 通知子系统 getter（5 channels + 2 managers + 1 handler + 1 deduplicator + 1 notifier） ----------


def test_all_five_channels_lazy_singletons_in_notification_context():
    """5 个通知渠道 getter 懒创建并存进 NotificationContext，再调用返回同一引用。"""
    from crawlo.core.application import get_global_context
    from crawlo.extensions.notifications.channels.dingtalk import (
        DingTalkChannel,
        get_dingtalk_channel,
    )
    from crawlo.extensions.notifications.channels.email import (
        EmailChannel,
        get_email_channel,
    )
    from crawlo.extensions.notifications.channels.feishu import (
        FeishuChannel,
        get_feishu_channel,
    )
    from crawlo.extensions.notifications.channels.sms import SmsChannel
    from crawlo.extensions.notifications.channels.sms import (
        _sms_channel as get_sms_channel,
    )

    # get_sms_channel() 已弃用（b1 核对补警告）；这里核对状态落点，用不告警的内部取值函数
    from crawlo.extensions.notifications.channels.wecom import (
        WeComChannel,
        get_wecom_channel,
    )

    nctx = get_global_context().notifications
    chs = [
        (DingTalkChannel, get_dingtalk_channel, 'dingtalk_channel'),
        (EmailChannel, get_email_channel, 'email_channel'),
        (FeishuChannel, get_feishu_channel, 'feishu_channel'),
        (SmsChannel, get_sms_channel, 'sms_channel'),
        (WeComChannel, get_wecom_channel, 'wecom_channel'),
    ]
    for cls, getter, field_name in chs:
        inst = getter()
        assert isinstance(inst, cls)
        assert getattr(nctx, field_name) is inst
        assert getter() is inst
    _assert_container_untouched()


def test_template_manager_and_resource_monitor_lazy_singletons():
    """templates.manager.get_template_manager + monitoring.templates.get_resource_monitor_manager。"""
    from crawlo.core.application import get_global_context
    from crawlo.extensions.notifications.templates.manager import (
        MessageTemplateManager,
        get_template_manager,
    )
    from crawlo.extensions.notifications.monitoring.templates import (
        ResourceMonitorTemplateManager,
        get_resource_monitor_manager,
    )

    nctx = get_global_context().notifications
    m1 = get_template_manager(custom_templates={"a": 1})
    assert isinstance(m1, MessageTemplateManager)
    assert nctx.template_manager is m1

    m2 = get_resource_monitor_manager()
    assert isinstance(m2, ResourceMonitorTemplateManager)
    assert nctx.resource_monitor_manager is m2
    assert get_resource_monitor_manager() is m2


def test_notification_handler_and_deduplicator_lazy_singletons():
    """handlers.get_notification_handler + deduplicator.get_deduplicator 懒创建（DCL）。"""
    from crawlo.core.application import get_global_context
    from crawlo.extensions.notifications.core.handlers import (
        CrawlerNotificationHandler,
        get_notification_handler,
    )
    from crawlo.extensions.notifications.utils.deduplicator import (
        MessageDeduplicator,
        get_deduplicator,
    )

    nctx = get_global_context().notifications
    h = get_notification_handler()
    assert isinstance(h, CrawlerNotificationHandler)
    assert nctx.notification_handler is h
    assert get_notification_handler() is h

    d = get_deduplicator(time_window=10)
    assert isinstance(d, MessageDeduplicator)
    assert nctx.deduplicator is d


def test_notifier_built_lazy_registers_five_channels():
    """notifier 懒构造时注册 5 个 channels，并存进 NotificationContext。"""
    from crawlo.core.application import get_global_context
    from crawlo.extensions.notifications.core.notifier import (
        NotificationDispatcher,
        get_notifier,
    )
    from crawlo.extensions.notifications.channels import (
        get_dingtalk_channel,
        get_feishu_channel,
        get_wecom_channel,
        get_email_channel,
    )
    from crawlo.extensions.notifications.channels.sms import (
        _sms_channel as get_sms_channel,
    )

    dispatcher = get_notifier()
    assert isinstance(dispatcher, NotificationDispatcher)
    assert get_global_context().notifications.notifier is dispatcher
    # NotificationDispatcher 通过 _channels: Dict[str, Channel] 存储；values() 即实例集
    expected = {
        get_dingtalk_channel(),
        get_feishu_channel(),
        get_wecom_channel(),
        get_email_channel(),
        get_sms_channel(),
    }
    actual = set(getattr(dispatcher, "_channels", {}).values())
    assert expected.issubset(actual)
    _assert_container_untouched()


def test_reset_notifier_and_deduplicator_via_notification_context():
    """reset_notifier / reset_deduplicator 通过 NotificationContext 属性写位。"""
    from crawlo.core import application as app_mod
    from crawlo.core.application import ApplicationContext
    from crawlo.extensions.notifications.core.notifier import (
        get_notifier,
        reset_notifier,
    )
    from crawlo.extensions.notifications.utils.deduplicator import (
        get_deduplicator,
        reset_deduplicator,
    )

    ctx = ApplicationContext()
    app_mod.set_global_context(ctx)

    _ = get_notifier()
    _ = get_deduplicator(60)
    assert ctx.notifications.notifier is not None
    assert ctx.notifications.deduplicator is not None

    reset_notifier()
    reset_deduplicator()
    assert ctx.notifications.notifier is None
    assert ctx.notifications.deduplicator is None


def test_config_loader_bot_config_loaded_writes_to_notification_context():
    """config_loader.ensure_config_loaded 通过 NotificationContext 读写 bot_config_loaded。"""
    from crawlo.core import application as app_mod
    from crawlo.core.application import ApplicationContext
    from crawlo.extensions.notifications.utils.config_loader import ensure_config_loaded

    ctx = ApplicationContext()
    app_mod.set_global_context(ctx)
    assert ctx.notifications.bot_config_loaded is False
    ensure_config_loaded()
    # bot_config_loaded 默认是 True（要么 dingtalk webhook 有设置早返回，要么 apply_settings_config 跑完）
    assert ctx.notifications.bot_config_loaded is True
