# -*- coding: utf-8 -*-
"""
===================================
通知消息模板管理器
===================================

提供可配置的消息模板和变量替换功能，支持用户自定义消息格式。
"""

from typing import Dict, Any, Optional, List
import re

from crawlo.extensions.notifications.templates.enums import (
    TemplateName,
    TemplateVariable,
)
from crawlo.logging import get_logger

logger = get_logger(__name__)


class MessageTemplateManager:
    """消息模板管理器"""

    # 默认模板配置
    DEFAULT_TEMPLATES = {
        # 任务通知模板
        'task_startup': {
            'title': '🚀 {task_name} 开始执行',
            'content': '▶️ 目标：{target}\n⏱️ 预计时长：{estimated_time}',
        },
        'task_completion': {
            'title': '✅ {task_name} 执行完成',
            'content': '📊 结果：成功抓取 {success_count} 条数据\n⏱️ 耗时：{duration}',
        },
        'task_progress': {
            'title': '📊 {task_name} 执行进度',
            'content': '📈 已完成：{percentage}%\n🔢 当前数量：{current_count} 条',
        },
        # 异常通知模板
        'error_alert': {
            'title': '🚨 {task_name} 执行异常',
            'content': '❌ 错误：{error_message}\n⏰ 时间：{error_time}',
        },
        'performance_warning': {
            'title': '⚠️ 系统性能异常',
            'content': '📉 {metric_name}：{current_value} (阈值：{threshold})',
        },
        # 统计报告模板
        'daily_report': {
            'title': '📊 {date} 数据统计',
            'content': '📈 新增：{new_count} 条\n🔢 总量：{total_count} 条\n🎯 成功率：{success_rate}%',
        },
        'weekly_report': {
            'title': '📅 {period} 统计报告',
            'content': '📊 总抓取：{total_count} 条\n📈 日均：{daily_avg} 条\n✅ 成功率：{success_rate}%',
        },
        # 系统通知模板
        'config_update': {
            'title': '🔧 配置更新',
            'content': '📝 {config_item}：{old_value} → {new_value}\n⏰ 生效时间：{update_time}',
        },
        'system_maintenance': {
            'title': '🛠️ 系统维护通知',
            'content': '📅 维护时间：{maintenance_time}\n⚠️ 影响范围：{impact_scope}',
        },
        # 爬虫特定模板
        'http_error': {
            'title': '🌐 HTTP请求异常',
            'content': '❌ 状态码：{status_code}\n🔗 URL：{url}\n⏱️ 响应时间：{response_time}ms\n🔄 重试次数：{retry_count}',
        },
        'login_failed': {
            'title': '🔐 登录失败告警',
            'content': '👤 登录状态：{login_status}\n🍪 Cookie状态：{cookie_status}\n🌐 会话状态：{session_status}\n⏰ 时间：{error_time}',
        },
        'proxy_issue': {
            'title': '网络异常',
            'content': '使用网络：{proxy_used}\n📶 代理状态：{proxy_status}\n🔒 认证状态：{auth_status}\n📊 失败次数：{retry_count}',
        },
        'captcha_detected': {
            'title': '🤖 验证码拦截',
            'content': '🛡️ 验证码状态：{captcha_status}\n🔗 URL：{url}\n📱 用户代理：{user_agent}\n⚠️ 需要人工处理',
        },
        'parse_failure': {
            'title': '📄 数据解析失败',
            'content': '🔍 解析成功：{parse_success}\n📊 数据条数：{data_count}\n❌ 错误类型：{error_type}\n📄 URL：{url}',
        },
        'resource_monitor': {
            'title': '📊 资源监控告警',
            'content': '💾 内存使用：{memory_usage}%\n⚙️ CPU使用：{cpu_usage}%\n📂 磁盘使用：{disk_usage}%\n🔗 活跃连接：{active_connections}',
        },
        'db_connection_error': {
            'title': '🗄️ 数据库连接异常',
            'content': '🔌 连接状态：{db_connection}\n⏱️ 查询时间：{db_query_time}ms\n❌ 错误信息：{db_error}\n📋 表名：{table_name}',
        },
        'security_alert': {
            'title': '🔒 安全告警',
            'content': '🚨 告警类型：{security_alert}\n🛡️ 认证状态：{auth_status}\n🚫 访问拒绝：{access_denied}\n⏱️ 时间：{error_time}',
        },
    }

    def __init__(self, custom_templates: Optional[Dict] = None):
        """
        初始化模板管理器

        Args:
            custom_templates: 自定义模板配置，会与默认模板合并
        """
        self.templates = self.DEFAULT_TEMPLATES.copy()
        if custom_templates:
            self.templates.update(custom_templates)
        logger.debug(f"[TemplateManager] 已加载 {len(self.templates)} 个模板")

    def get_template(self, template_name: str) -> Optional[Dict[str, str]]:
        """
        获取指定名称的模板

        Args:
            template_name: 模板名称

        Returns:
            模板字典，包含title和content
        """
        return self.templates.get(template_name)

    def render_template(self, template_name: str, **kwargs) -> Optional[Dict[str, str]]:
        """
        渲染指定模板

        Args:
            template_name: 模板名称
            **kwargs: 模板变量

        Returns:
            渲染后的消息字典
        """
        template = self.get_template(template_name)
        if not template:
            logger.warning(f"[TemplateManager] 未找到模板: {template_name}")
            return None

        try:
            rendered = {
                'title': self._render_string(template['title'], kwargs),
                'content': self._render_string(template['content'], kwargs),
            }
            logger.debug(f"[TemplateManager] 成功渲染模板: {template_name}")
            return rendered
        except Exception as e:
            logger.error(f"[TemplateManager] 渲染模板失败: {template_name}, 错误: {e}")
            return None

    def _render_string(self, template_str: str, variables: Dict[str, Any]) -> str:
        """
        渲染字符串模板

        Args:
            template_str: 模板字符串
            variables: 变量字典

        Returns:
            渲染后的字符串
        """
        # re 已在顶部导入

        # 支持 {变量名} 和 {{变量名}} 两种格式
        pattern = r'\{(\w+)\}|\{\{(\w+)\}\}'

        def replace_var(match):
            var_name = match.group(1) or match.group(2)
            value = variables.get(var_name)
            if value is None:
                # 如果变量不存在，保持原样
                return match.group(0)
            return str(value)

        return re.sub(pattern, replace_var, template_str)

    def list_templates(self) -> Dict[str, str]:
        """
        列出所有可用模板

        Returns:
            模板名称和简要描述的字典
        """
        # 描述唯一数据源：TemplateName.get_template_descriptions()（EXT-10）
        descriptions = TemplateName.get_template_descriptions()
        return {
            name: descriptions.get(name, '未命名模板') for name in self.templates.keys()
        }

    def add_template(self, name: str, title: str, content: str):
        """
        添加新模板

        Args:
            name: 模板名称
            title: 标题模板
            content: 内容模板
        """
        self.templates[name] = {'title': title, 'content': content}
        logger.info(f"[TemplateManager] 添加新模板: {name}")

    def remove_template(self, name: str) -> bool:
        """
        删除模板

        Args:
            name: 模板名称

        Returns:
            是否删除成功
        """
        if name in self.templates and name not in self.DEFAULT_TEMPLATES:
            del self.templates[name]
            logger.info(f"[TemplateManager] 删除模板: {name}")
            return True
        logger.warning(f"[TemplateManager] 无法删除模板: {name}")
        return False

    def get_template_parameters(self, template_name: str) -> Optional[List[str]]:
        """获取模板所需的参数列表"""
        template = self.templates.get(template_name)
        if not template:
            return None

        # 从标题和内容中提取变量
        # re 已在顶部导入
        title_params = re.findall(r'\{([^}]+)\}', template['title'])
        content_params = re.findall(r'\{([^}]+)\}', template['content'])

        # 合并并去重，保持顺序
        all_params = []
        seen = set()
        for param in title_params + content_params:
            if param not in seen:
                all_params.append(param)
                seen.add(param)

        return all_params


def _resolve_notification_context():
    """优先从容器拿 NotificationContext，否则 fallback ctx.notifications。"""
    try:
        from crawlo.core.application import default_container
        from crawlo.core.application import NotificationContext

        if default_container.is_registered(NotificationContext):
            return default_container.resolve(NotificationContext)
    except Exception as e:
        logger.debug("Suppressed exception: %s", e)
    from crawlo.core.application import get_global_context

    return get_global_context().notifications


def get_template_manager(
    custom_templates: Optional[Dict] = None,
) -> MessageTemplateManager:
    """
    获取全局模板管理器实例（DI 容器优先 + NotificationContext fallback）。
    """
    try:
        from crawlo.core.application import default_container

        if default_container.is_registered(MessageTemplateManager):
            return default_container.resolve(MessageTemplateManager)
    except Exception as e:
        logger.debug("Suppressed exception: %s", e)
    nctx = _resolve_notification_context()
    if nctx.template_manager is None:
        inst = MessageTemplateManager(custom_templates)
        nctx.template_manager = inst
        try:
            from crawlo.core.application import default_container as _c

            _c.register_instance(MessageTemplateManager, inst)
        except Exception as e:
            logger.debug("Suppressed exception: %s", e)
    return nctx.template_manager


def render_message(template_name: str, **kwargs) -> Optional[Dict[str, str]]:
    """
    便捷函数：渲染消息模板

    Args:
        template_name: 模板名称
        **kwargs: 模板变量

    Returns:
        渲染后的消息字典
    """
    manager = get_template_manager()
    if manager.get_template(template_name) is None:
        # 资源监控模板不再在 ResourceMonitorTemplateManager 构造时写入全局管理器
        # （EXT-10）；按名字回落到资源监控模板，保证 send_template_notification
        # 使用资源模板名时的结果不再依赖调用顺序。
        from crawlo.extensions.notifications.monitoring.templates import (
            ResourceMonitorTemplateManager,
            get_resource_monitor_manager,
        )

        if template_name in ResourceMonitorTemplateManager.RESOURCE_TEMPLATES:
            return get_resource_monitor_manager().render_resource_template(
                template_name, **kwargs
            )
    return manager.render_template(template_name, **kwargs)


def list_available_templates() -> Dict[str, str]:
    """
    便捷函数：列出所有可用模板

    Returns:
        模板名称和描述的字典
    """
    manager = get_template_manager()
    return manager.list_templates()


# 预定义的常用模板变量（变量名 → 中文描述）。
# 由 TemplateVariable.get_variable_info() 生成，与枚举共用同一数据源（EXT-10）。
COMMON_VARIABLES: Dict[str, str] = TemplateVariable.get_variable_info()


def get_template_parameters(template_name: str) -> Optional[List[str]]:
    """
    便捷函数：获取模板所需的参数列表

    Args:
        template_name: 模板名称

    Returns:
        模板所需参数列表
    """
    manager = get_template_manager()
    return manager.get_template_parameters(template_name)
