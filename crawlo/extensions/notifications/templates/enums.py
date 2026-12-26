# -*- coding: utf-8 -*-
"""
===================================
模板变量枚举定义
===================================

提供预定义的模板变量枚举，方便用户在IDE中查看和选择变量。
"""

from enum import Enum
from typing import Dict, List


class TemplateVariable(Enum):
    """模板变量枚举"""

    # 任务相关变量
    TASK_NAME = "task_name"
    TARGET = "target"
    ESTIMATED_TIME = "estimated_time"
    SUCCESS_COUNT = "success_count"
    DURATION = "duration"
    PERCENTAGE = "percentage"
    CURRENT_COUNT = "current_count"

    # 爬虫特定变量
    STATUS_CODE = "status_code"
    RESPONSE_TIME = "response_time"
    URL = "url"
    USER_AGENT = "user_agent"
    PROXY_USED = "proxy_used"
    RETRY_COUNT = "retry_count"
    PROXY_STATUS = "proxy_status"
    LOGIN_STATUS = "login_status"
    COOKIE_STATUS = "cookie_status"
    SESSION_STATUS = "session_status"
    CAPTCHA_STATUS = "captcha_status"
    PARSE_SUCCESS = "parse_success"
    DATA_COUNT = "data_count"
    ERROR_TYPE = "error_type"
    REQUEST_METHOD = "request_method"

    # 错误相关变量
    ERROR_MESSAGE = "error_message"
    ERROR_TIME = "error_time"
    ERROR_DETAIL = "error_detail"
    STACK_TRACE = "stack_trace"
    FAILED_URL = "failed_url"
    EXCEPTION_TYPE = "exception_type"
    METRIC_NAME = "metric_name"
    CURRENT_VALUE = "current_value"
    THRESHOLD = "threshold"

    # 统计相关变量
    DATE = "date"
    NEW_COUNT = "new_count"
    TOTAL_COUNT = "total_count"
    SUCCESS_RATE = "success_rate"
    PERIOD = "period"
    DAILY_AVG = "daily_avg"
    AVG_RESPONSE_TIME = "avg_response_time"
    MAX_RESPONSE_TIME = "max_response_time"
    MIN_RESPONSE_TIME = "min_response_time"
    THROUGHPUT = "throughput"

    # 系统相关变量
    CONFIG_ITEM = "config_item"
    OLD_VALUE = "old_value"
    NEW_VALUE = "new_value"
    UPDATE_TIME = "update_time"
    MAINTENANCE_TIME = "maintenance_time"
    IMPACT_SCOPE = "impact_scope"
    MEMORY_USAGE = "memory_usage"
    CPU_USAGE = "cpu_usage"
    DISK_USAGE = "disk_usage"
    NETWORK_STATUS = "network_status"

    # 数据库相关变量
    DB_CONNECTION = "db_connection"
    DB_QUERY_TIME = "db_query_time"
    DB_ERROR = "db_error"
    TABLE_NAME = "table_name"
    RECORD_COUNT = "record_count"
    INSERT_COUNT = "insert_count"
    UPDATE_COUNT = "update_count"
    DELETE_COUNT = "delete_count"

    # 资源相关变量
    CONNECTION_POOL = "connection_pool"
    ACTIVE_CONNECTIONS = "active_connections"
    IDLE_CONNECTIONS = "idle_connections"
    QUEUE_SIZE = "queue_size"
    RESOURCE_LEAK = "resource_leak"
    FILE_HANDLE = "file_handle"
    THREAD_COUNT = "thread_count"
    PROCESS_COUNT = "process_count"

    # 安全相关变量
    SECURITY_ALERT = "security_alert"
    AUTH_STATUS = "auth_status"
    PERMISSION_LEVEL = "permission_level"
    ACCESS_DENIED = "access_denied"
    RATE_LIMIT = "rate_limit"
    BLOCKED_IP = "blocked_ip"

    # 业务相关变量
    BUSINESS_TYPE = "business_type"
    DATA_SOURCE = "data_source"
    DATA_QUALITY = "data_quality"
    COMPLETENESS_RATE = "completeness_rate"
    ACCURACY_RATE = "accuracy_rate"
    CONSISTENCY_RATE = "consistency_rate"
    FRESHNESS = "freshness"
    LAST_UPDATE = "last_update"

    # 监控相关变量
    MONITOR_ITEM = "monitor_item"
    MONITOR_STATUS = "monitor_status"
    ALERT_LEVEL = "alert_level"
    RECOVERY_TIME = "recovery_time"
    DOWNTIME = "downtime"
    AVAILABILITY = "availability"
    SLA_STATUS = "sla_status"

    @classmethod
    def get_variable_info(cls) -> Dict[str, str]:
        """获取所有变量的详细信息（变量名 → 中文描述）。

        唯一数据源是模块级 ``_VARIABLE_DESCRIPTIONS``；``COMMON_VARIABLES``
        也由它生成。返回副本，调用方修改不会影响其他使用方。
        """
        return dict(_VARIABLE_DESCRIPTIONS)

    @classmethod
    def get_category_variables(cls, category: str) -> List['TemplateVariable']:
        """根据类别获取变量列表"""
        categories = {
            'task': [
                cls.TASK_NAME,
                cls.TARGET,
                cls.ESTIMATED_TIME,
                cls.SUCCESS_COUNT,
                cls.DURATION,
                cls.PERCENTAGE,
                cls.CURRENT_COUNT,
            ],
            'spider': [
                cls.STATUS_CODE,
                cls.RESPONSE_TIME,
                cls.URL,
                cls.USER_AGENT,
                cls.PROXY_USED,
                cls.RETRY_COUNT,
                cls.PROXY_STATUS,
                cls.LOGIN_STATUS,
                cls.COOKIE_STATUS,
                cls.SESSION_STATUS,
                cls.CAPTCHA_STATUS,
                cls.PARSE_SUCCESS,
                cls.DATA_COUNT,
                cls.ERROR_TYPE,
                cls.REQUEST_METHOD,
            ],
            'error': [
                cls.ERROR_MESSAGE,
                cls.ERROR_TIME,
                cls.ERROR_DETAIL,
                cls.STACK_TRACE,
                cls.FAILED_URL,
                cls.EXCEPTION_TYPE,
                cls.METRIC_NAME,
                cls.CURRENT_VALUE,
                cls.THRESHOLD,
            ],
            'stats': [
                cls.DATE,
                cls.NEW_COUNT,
                cls.TOTAL_COUNT,
                cls.SUCCESS_RATE,
                cls.PERIOD,
                cls.DAILY_AVG,
                cls.AVG_RESPONSE_TIME,
                cls.MAX_RESPONSE_TIME,
                cls.MIN_RESPONSE_TIME,
                cls.THROUGHPUT,
            ],
            'system': [
                cls.CONFIG_ITEM,
                cls.OLD_VALUE,
                cls.NEW_VALUE,
                cls.UPDATE_TIME,
                cls.MAINTENANCE_TIME,
                cls.IMPACT_SCOPE,
                cls.MEMORY_USAGE,
                cls.CPU_USAGE,
                cls.DISK_USAGE,
                cls.NETWORK_STATUS,
            ],
            'database': [
                cls.DB_CONNECTION,
                cls.DB_QUERY_TIME,
                cls.DB_ERROR,
                cls.TABLE_NAME,
                cls.RECORD_COUNT,
                cls.INSERT_COUNT,
                cls.UPDATE_COUNT,
                cls.DELETE_COUNT,
            ],
            'resource': [
                cls.CONNECTION_POOL,
                cls.ACTIVE_CONNECTIONS,
                cls.IDLE_CONNECTIONS,
                cls.QUEUE_SIZE,
                cls.RESOURCE_LEAK,
                cls.FILE_HANDLE,
                cls.THREAD_COUNT,
                cls.PROCESS_COUNT,
            ],
            'security': [
                cls.SECURITY_ALERT,
                cls.AUTH_STATUS,
                cls.PERMISSION_LEVEL,
                cls.ACCESS_DENIED,
                cls.RATE_LIMIT,
                cls.BLOCKED_IP,
            ],
            'business': [
                cls.BUSINESS_TYPE,
                cls.DATA_SOURCE,
                cls.DATA_QUALITY,
                cls.COMPLETENESS_RATE,
                cls.ACCURACY_RATE,
                cls.CONSISTENCY_RATE,
                cls.FRESHNESS,
                cls.LAST_UPDATE,
            ],
            'monitor': [
                cls.MONITOR_ITEM,
                cls.MONITOR_STATUS,
                cls.ALERT_LEVEL,
                cls.RECOVERY_TIME,
                cls.DOWNTIME,
                cls.AVAILABILITY,
                cls.SLA_STATUS,
            ],
        }

        return categories.get(category, [])

    @classmethod
    def search_variables(cls, keyword: str) -> List['TemplateVariable']:
        """根据关键字搜索变量"""
        keyword = keyword.lower()
        results = []
        info = cls.get_variable_info()

        for var in cls:
            if keyword in var.value.lower() or keyword in info[var.value].lower():
                results.append(var)

        return results


# 模板变量 → 中文描述：唯一数据源（EXT-10）。
# TemplateVariable.get_variable_info() 与 manager.COMMON_VARIABLES 都从这里生成。
_VARIABLE_DESCRIPTIONS: Dict[str, str] = {
    "task_name": "任务名称",
    "target": "目标地址",
    "estimated_time": "预计时长",
    "success_count": "成功数量",
    "duration": "执行时长",
    "percentage": "完成百分比",
    "current_count": "当前数量",
    "status_code": "HTTP状态码",
    "response_time": "响应时间(ms)",
    "url": "请求URL",
    "user_agent": "用户代理",
    "proxy_used": "是否使用代理",
    "retry_count": "重试次数",
    "proxy_status": "代理状态",
    "login_status": "登录状态",
    "cookie_status": "Cookie状态",
    "session_status": "会话状态",
    "captcha_status": "验证码状态",
    "parse_success": "解析是否成功",
    "data_count": "数据条数",
    "error_type": "错误类型",
    "request_method": "请求方法",
    "error_message": "错误信息",
    "error_time": "错误时间",
    "error_detail": "错误详情",
    "stack_trace": "堆栈跟踪",
    "failed_url": "失败URL",
    "exception_type": "异常类型",
    "metric_name": "指标名称",
    "current_value": "当前值",
    "threshold": "阈值",
    "date": "日期",
    "new_count": "新增数量",
    "total_count": "总数量",
    "success_rate": "成功率",
    "period": "统计周期",
    "daily_avg": "日均数量",
    "avg_response_time": "平均响应时间",
    "max_response_time": "最大响应时间",
    "min_response_time": "最小响应时间",
    "throughput": "吞吐量",
    "config_item": "配置项",
    "old_value": "原值",
    "new_value": "新值",
    "update_time": "更新时间",
    "maintenance_time": "维护时间",
    "impact_scope": "影响范围",
    "memory_usage": "内存使用",
    "cpu_usage": "CPU使用",
    "disk_usage": "磁盘使用",
    "network_status": "网络状态",
    "db_connection": "数据库连接",
    "db_query_time": "查询时间",
    "db_error": "数据库错误",
    "table_name": "表名",
    "record_count": "记录数",
    "insert_count": "插入数",
    "update_count": "更新数",
    "delete_count": "删除数",
    "connection_pool": "连接池",
    "active_connections": "活跃连接",
    "idle_connections": "空闲连接",
    "queue_size": "队列大小",
    "resource_leak": "资源泄露",
    "file_handle": "文件句柄",
    "thread_count": "线程数",
    "process_count": "进程数",
    "security_alert": "安全告警",
    "auth_status": "认证状态",
    "permission_level": "权限级别",
    "access_denied": "访问拒绝",
    "rate_limit": "速率限制",
    "blocked_ip": "被阻止IP",
    "business_type": "业务类型",
    "data_source": "数据源",
    "data_quality": "数据质量",
    "completeness_rate": "完整率",
    "accuracy_rate": "准确率",
    "consistency_rate": "一致性",
    "freshness": "数据新鲜度",
    "last_update": "最后更新",
    "monitor_item": "监控项",
    "monitor_status": "监控状态",
    "alert_level": "告警级别",
    "recovery_time": "恢复时间",
    "downtime": "停机时间",
    "availability": "可用性",
    "sla_status": "SLA状态",
}


# 便捷的变量访问方式
class TemplateVar:
    """模板变量便捷访问类"""

    # 直接提供常用变量的便捷访问
    task_name = TemplateVariable.TASK_NAME
    target = TemplateVariable.TARGET
    estimated_time = TemplateVariable.ESTIMATED_TIME
    success_count = TemplateVariable.SUCCESS_COUNT
    duration = TemplateVariable.DURATION
    percentage = TemplateVariable.PERCENTAGE
    current_count = TemplateVariable.CURRENT_COUNT

    # 爬虫相关变量
    status_code = TemplateVariable.STATUS_CODE
    response_time = TemplateVariable.RESPONSE_TIME
    url = TemplateVariable.URL
    user_agent = TemplateVariable.USER_AGENT
    proxy_used = TemplateVariable.PROXY_USED
    retry_count = TemplateVariable.RETRY_COUNT
    proxy_status = TemplateVariable.PROXY_STATUS
    login_status = TemplateVariable.LOGIN_STATUS
    cookie_status = TemplateVariable.COOKIE_STATUS
    session_status = TemplateVariable.SESSION_STATUS
    captcha_status = TemplateVariable.CAPTCHA_STATUS
    parse_success = TemplateVariable.PARSE_SUCCESS
    data_count = TemplateVariable.DATA_COUNT
    error_type = TemplateVariable.ERROR_TYPE
    request_method = TemplateVariable.REQUEST_METHOD

    # 错误相关变量
    error_message = TemplateVariable.ERROR_MESSAGE
    error_time = TemplateVariable.ERROR_TIME
    error_detail = TemplateVariable.ERROR_DETAIL
    stack_trace = TemplateVariable.STACK_TRACE
    failed_url = TemplateVariable.FAILED_URL
    exception_type = TemplateVariable.EXCEPTION_TYPE
    metric_name = TemplateVariable.METRIC_NAME
    current_value = TemplateVariable.CURRENT_VALUE
    threshold = TemplateVariable.THRESHOLD


# 其余变量由枚举自动补齐，避免 TemplateVar 与 TemplateVariable 两处手工维护（EXT-10）。
# 上面显式写出的属性保留，用于 IDE 补全；已存在的属性不覆盖。
for _member in TemplateVariable:
    if not hasattr(TemplateVar, _member.value):
        setattr(TemplateVar, _member.value, _member)
del _member


# 预定义模板名称枚举
class TemplateName(Enum):
    """预定义模板名称枚举"""

    # 任务相关模板
    TASK_STARTUP = "task_startup"
    TASK_COMPLETION = "task_completion"
    TASK_PROGRESS = "task_progress"

    # 错误告警模板
    ERROR_ALERT = "error_alert"
    PERFORMANCE_WARNING = "performance_warning"

    # 统计报告模板
    DAILY_REPORT = "daily_report"
    WEEKLY_REPORT = "weekly_report"

    # 系统通知模板
    CONFIG_UPDATE = "config_update"
    SYSTEM_MAINTENANCE = "system_maintenance"

    # 爬虫特定模板
    HTTP_ERROR = "http_error"
    LOGIN_FAILED = "login_failed"
    PROXY_ISSUE = "proxy_issue"
    CAPTCHA_DETECTED = "captcha_detected"
    PARSE_FAILURE = "parse_failure"
    RESOURCE_MONITOR = "resource_monitor"
    DB_CONNECTION_ERROR = "db_connection_error"
    SECURITY_ALERT = "security_alert"

    @classmethod
    def get_template_descriptions(cls) -> Dict[str, str]:
        """获取模板描述信息（模板名 → 中文描述）。

        唯一数据源是模块级 ``_TEMPLATE_DESCRIPTIONS``；
        ``MessageTemplateManager.list_templates()`` 也读取它。返回副本。
        """
        return dict(_TEMPLATE_DESCRIPTIONS)


# 预定义模板名 → 中文描述：唯一数据源（EXT-10）。
_TEMPLATE_DESCRIPTIONS: Dict[str, str] = {
    "task_startup": "任务启动通知",
    "task_completion": "任务完成通知",
    "task_progress": "任务进度通知",
    "error_alert": "错误告警通知",
    "performance_warning": "性能警告通知",
    "daily_report": "日报统计",
    "weekly_report": "周报统计",
    "config_update": "配置更新通知",
    "system_maintenance": "系统维护通知",
    "http_error": "HTTP请求异常",
    "login_failed": "登录失败告警",
    "proxy_issue": "代理网络异常",
    "captcha_detected": "验证码拦截",
    "parse_failure": "数据解析失败",
    "resource_monitor": "资源监控告警",
    "db_connection_error": "数据库连接异常",
    "security_alert": "安全告警",
}


# 便捷的模板名称访问方式
class Template:
    """模板名称便捷访问类"""

    # 任务相关模板
    task_startup = TemplateName.TASK_STARTUP.value
    task_completion = TemplateName.TASK_COMPLETION.value
    task_progress = TemplateName.TASK_PROGRESS.value

    # 错误告警模板
    error_alert = TemplateName.ERROR_ALERT.value
    performance_warning = TemplateName.PERFORMANCE_WARNING.value

    # 统计报告模板
    daily_report = TemplateName.DAILY_REPORT.value
    weekly_report = TemplateName.WEEKLY_REPORT.value

    # 系统通知模板
    config_update = TemplateName.CONFIG_UPDATE.value
    system_maintenance = TemplateName.SYSTEM_MAINTENANCE.value

    # 爬虫特定模板
    http_error = TemplateName.HTTP_ERROR.value
    login_failed = TemplateName.LOGIN_FAILED.value
    proxy_issue = TemplateName.PROXY_ISSUE.value
    captcha_detected = TemplateName.CAPTCHA_DETECTED.value
    parse_failure = TemplateName.PARSE_FAILURE.value
    resource_monitor = TemplateName.RESOURCE_MONITOR.value
    db_connection_error = TemplateName.DB_CONNECTION_ERROR.value
    security_alert = TemplateName.SECURITY_ALERT.value


# 导出主要类
__all__ = ['TemplateVariable', 'TemplateVar', 'TemplateName', 'Template']
