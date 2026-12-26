# -*- coding: utf-8 -*-
"""EXT-10：通知模板描述单一数据源、Deduplicator 改 OrderedDict、
ResourceMonitorTemplateManager 构造不写全局。"""

from collections import OrderedDict
from unittest.mock import patch

from crawlo.extensions.notifications.monitoring.templates import (
    ResourceMonitorTemplateManager,
)
from crawlo.extensions.notifications.templates.enums import (
    TemplateName,
    TemplateVar,
    TemplateVariable,
)
from crawlo.extensions.notifications.templates.manager import (
    COMMON_VARIABLES,
    MessageTemplateManager,
    get_template_manager,
    render_message,
)
from crawlo.extensions.notifications.utils.deduplicator import MessageDeduplicator

# 内置通用模板（MessageTemplateManager.DEFAULT_TEMPLATES）：共 17 个
EXPECTED_DEFAULT_TEMPLATES = [
    'task_startup',
    'task_completion',
    'task_progress',
    'error_alert',
    'performance_warning',
    'daily_report',
    'weekly_report',
    'config_update',
    'system_maintenance',
    'http_error',
    'login_failed',
    'proxy_issue',
    'captcha_detected',
    'parse_failure',
    'resource_monitor',
    'db_connection_error',
    'security_alert',
]


# ── 模板 / 变量描述单一数据源 ───────────────────────────────


def test_default_templates_enum_and_descriptions_agree():
    names = list(MessageTemplateManager.DEFAULT_TEMPLATES)
    assert names == EXPECTED_DEFAULT_TEMPLATES
    assert [m.value for m in TemplateName] == names
    assert list(TemplateName.get_template_descriptions()) == names


def test_list_templates_uses_enum_descriptions():
    manager = MessageTemplateManager(
        custom_templates={'my_tpl': {'title': 't', 'content': 'c'}}
    )
    listed = manager.list_templates()
    descriptions = TemplateName.get_template_descriptions()
    for name in EXPECTED_DEFAULT_TEMPLATES:
        assert listed[name] == descriptions[name]
    assert listed['my_tpl'] == '未命名模板'


def test_description_getters_return_copies():
    TemplateName.get_template_descriptions()['task_startup'] = 'x'
    TemplateVariable.get_variable_info()['task_name'] = 'x'
    assert TemplateName.get_template_descriptions()['task_startup'] == '任务启动通知'
    assert TemplateVariable.get_variable_info()['task_name'] == '任务名称'


def test_common_variables_generated_from_enum():
    assert COMMON_VARIABLES == TemplateVariable.get_variable_info()
    assert set(COMMON_VARIABLES) == {m.value for m in TemplateVariable}


def test_template_var_covers_every_variable():
    for member in TemplateVariable:
        assert getattr(TemplateVar, member.value) is member


def test_default_template_variables_are_documented():
    manager = MessageTemplateManager()
    for name in EXPECTED_DEFAULT_TEMPLATES:
        for param in manager.get_template_parameters(name):
            assert param in COMMON_VARIABLES, (name, param)


# ── ResourceMonitorTemplateManager 构造不写全局 ─────────────


def test_resource_manager_construction_has_no_global_side_effect():
    global_manager = get_template_manager()
    before = dict(global_manager.templates)
    with patch.object(MessageTemplateManager, 'add_template') as add_template:
        ResourceMonitorTemplateManager()
    add_template.assert_not_called()
    assert global_manager.templates == before
    for name in ResourceMonitorTemplateManager.RESOURCE_TEMPLATES:
        assert global_manager.get_template(name) is None


def test_resource_manager_renders_and_lists():
    rm = ResourceMonitorTemplateManager()
    raw = rm.get_template('mysql_deadlock_alert')
    assert (
        raw == ResourceMonitorTemplateManager.RESOURCE_TEMPLATES['mysql_deadlock_alert']
    )
    raw['title'] = 'mutated'
    assert rm.get_template('mysql_deadlock_alert')['title'] != 'mutated'

    rendered = rm.render_resource_template('mysql_deadlock_alert', transaction_id='T1')
    assert 'T1' in rendered['content']

    listed = rm.list_resource_templates()
    assert list(listed) == list(ResourceMonitorTemplateManager.RESOURCE_TEMPLATES)
    assert len(listed) == 14
    assert listed['mysql_connection_pool_monitor'] == 'MySQL 连接池监控'
    assert listed['redis_key_ttl_monitor'] == 'Redis Key 过期监控'
    assert listed['general_resource_leak_alert'] == '通用资源泄露告警'
    assert set(rm.get_mysql_templates()) == {k for k in listed if k.startswith('mysql')}


def test_render_message_falls_back_to_resource_templates():
    # 不依赖"先构造过 ResourceMonitorTemplateManager"这一调用顺序
    rendered = render_message('redis_key_ttl_monitor', key_name='k1', ttl_seconds=5)
    assert rendered is not None
    assert 'k1' in rendered['content']
    assert render_message('no_such_template') is None


# ── MessageDeduplicator：OrderedDict ───────────────────────


class _Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _dedup(clock, **kw):
    d = MessageDeduplicator(**kw)
    d._now = clock  # 实例级替换时钟
    return d


def test_storage_is_ordered_dict():
    assert isinstance(MessageDeduplicator()._seen_messages, OrderedDict)


def test_expiry_from_head():
    clock = _Clock()
    d = _dedup(clock, time_window=10)
    assert d.is_duplicate('a', '', 'c') is False
    clock.t += 5
    assert d.is_duplicate('b', '', 'c') is False
    clock.t += 3
    assert d.is_duplicate('a', '', 'c') is True  # 窗口内
    clock.t += 3  # a 已 11s，b 6s
    assert d.is_duplicate('x', '', 'c') is False
    assert len(d._seen_messages) == 2  # a 被从头部清掉
    assert d.is_duplicate('a', '', 'c') is False  # 过期后重新视为新消息
    assert d.is_duplicate('b', '', 'c') is True


def test_capacity_evicts_oldest_first():
    clock = _Clock()
    d = _dedup(clock, time_window=1000, max_size=10)
    for i in range(10):
        clock.t += 1
        d.is_duplicate(f't{i}', '', 'c')
    clock.t += 1
    assert d.is_duplicate('new', '', 'c') is False
    assert len(d._seen_messages) == 9  # 淘汰最旧 2 条后加入 1 条
    assert d.is_duplicate('t0', '', 'c') is False  # 最旧的已被淘汰
    assert d.is_duplicate('t9', '', 'c') is True  # 较新的仍在


def test_small_capacity_still_bounded():
    clock = _Clock()
    d = _dedup(clock, time_window=1000, max_size=3)
    for i in range(20):
        d.is_duplicate(f'm{i}', '', 'c')
        assert len(d._seen_messages) <= 3


def test_add_message_refreshes_position():
    clock = _Clock()
    d = _dedup(clock, time_window=10)
    d.is_duplicate('a', '', 'c')
    clock.t += 1
    d.is_duplicate('b', '', 'c')
    clock.t += 8
    d.add_message('a', '', 'c')  # a 刷新到 t=1009 并移到尾部
    clock.t += 3  # b 已 11s 过期，a 3s
    assert d.is_duplicate('a', '', 'c') is True
    assert d.is_duplicate('b', '', 'c') is False
