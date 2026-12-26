# 通知系统 (Notification)

> 5 渠道 × 31 个内置模板（通用 17 + 资源监控 14）× 异步投递 — 爬虫运行状态尽在掌握。

## 概述

Crawlo 内置多渠道通知系统，支持将爬虫的运行状态、异常告警、进度更新推送到企业通讯工具。

### 支持渠道

| 渠道 | 配置前缀 | 说明 |
|------|---------|------|
| 钉钉 | `DINGTALK_` | Webhook 机器人 |
| 飞书 | `FEISHU_` | 自定义机器人 |
| 企业微信 | `WECOM_` | 群机器人 |
| 邮件 | `EMAIL_` | SMTP 发送 |
| 短信 | `SMS_` | 短信网关（**尚未实现**，发送时返回错误） |

## 快速开始

```python
# settings.py
NOTIFICATION_ENABLED = True
NOTIFICATION_CHANNELS = ['dingtalk', 'feishu'] # 启用钉钉 + 飞书

# 钉钉
DINGTALK_WEBHOOK = "https://oapi.dingtalk.com/robot/send?access_token=YOUR_TOKEN"
DINGTALK_SECRET = "YOUR_SECRET"

# 飞书
FEISHU_WEBHOOK = "https://open.feishu.cn/open-apis/bot/v2/hook/YOUR_HOOK_ID"
FEISHU_SECRET = "YOUR_SECRET"
```

### 配置来源与优先级

通知配置（`NOTIFICATION_ENABLED`、`NOTIFICATION_CHANNELS`、`DINGTALK_WEBHOOK` 等）按发送时所在的上下文取值：

- **在爬虫运行中发送**（爬虫回调、管道、扩展、内置自动告警）：取**该爬虫**的 settings，即项目 settings 叠加 `custom_settings`
  与 `crawl(settings=...)`。同一进程运行多个爬虫时各用各的配置，互不影响；
- **在爬虫之外发送**（脚本中直接调用 `send_crawler_status` 等）：取项目 settings（`settings.py`）；
- 已在代码中用 `get_dingtalk_channel().set_config(...)` 等配置的渠道，优先于 settings，且只影响该渠道，其余渠道仍从 settings 加载。

```python
class NewsSpider(Spider):
    name = 'news'
    custom_settings = {
        'NOTIFICATION_ENABLED': True,
        'DINGTALK_WEBHOOK': 'https://oapi.dingtalk.com/robot/send?access_token=NEWS_TOKEN',
    }
```

> 1.8.0 及之前：`custom_settings` 中的通知配置不生效（只读项目 settings）；用代码配置了钉钉后，飞书 / 企业微信等不再从 settings 加载。1.8.1 起已修正。

## 渠道配置

### 钉钉

```python
DINGTALK_WEBHOOK = "https://oapi.dingtalk.com/robot/send?access_token=xxx"
DINGTALK_SECRET = "your_secret" # 签名密钥（可选）
DINGTALK_KEYWORDS = ["爬虫", "告警"] # 自定义关键词（可选）
DINGTALK_AT_MOBILES = ["13800138000"] # @ 指定手机号（可选）
DINGTALK_AT_USERIDS = ["user123"] # @ 指定用户 ID（可选）
DINGTALK_IS_AT_ALL = False # 是否 @所有人
```

### 飞书

```python
FEISHU_WEBHOOK = "https://open.feishu.cn/open-apis/bot/v2/hook/xxx"
FEISHU_SECRET = "your_secret" # 签名校验（可选）
FEISHU_AT_USERS = ["ou_xxx"] # @ 指定用户 ID（可选）
FEISHU_AT_MOBILE = ["13800138000"] # @ 指定手机号（可选）
FEISHU_IS_AT_ALL = False # 是否 @所有人
```

### 企业微信

```python
WECOM_WEBHOOK = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxx"
WECOM_SECRET = "" # 密钥（可选）
WECOM_AGENT_ID = "" # 企业微信应用 AgentId（可选）
WECOM_AT_USERS = ["userid1"] # @指定成员
WECOM_AT_MOBILE = ["13800138000"] # @ 指定手机号（可选）
WECOM_IS_AT_ALL = False # 是否 @所有人
```

### 邮件

```python
EMAIL_HOST = "smtp.example.com"
EMAIL_PORT = 587
EMAIL_USERNAME = "crawler@example.com"
EMAIL_PASSWORD = "your_password"
EMAIL_FROM = "crawler@example.com" # 发件人（缺省取 EMAIL_USERNAME）
EMAIL_TO = ["admin@example.com"]
EMAIL_USE_TLS = True
```

### 短信

> ⚠ 短信渠道**尚未实现**：配置会被读取，但发送时直接返回“短信发送未实现”错误，消息不会发出。

```python
SMS_PROVIDER = "aliyun"
SMS_ACCESS_KEY_ID = "your_key_id"
SMS_ACCESS_KEY_SECRET = "your_key_secret"
SMS_SIGN_NAME = "爬虫监控"
SMS_TEMPLATE_CODE = "SMS_000000"
SMS_PHONE_NUMBERS = ["+8613800138000"]
```

## 消息模板

Crawlo 内置 31 个消息模板：通用模板 17 个（`MessageTemplateManager.DEFAULT_TEMPLATES`）+ 资源监控模板 14 个（`ResourceMonitorTemplateManager.RESOURCE_TEMPLATES`）。

> **模板不会被框架自动发送。** 框架生命周期里不会调用这些模板，需要在爬虫 / 管道 / 扩展代码中自行调用 `send_template_notification` / `async_send_template_notification` 发送（见下方[发送模板消息](#发送模板消息)）。框架自动发出的告警只有 3 种，见[内置自动告警](#内置自动告警)。

`list_available_templates()` 只列出 17 个通用模板；资源监控模板按名字直接传给 `send_template_notification` / `render_message` 即可使用（找不到通用模板时会回落到资源监控模板渲染）。用 `get_template_parameters(name)` 可查看通用模板需要的变量（对资源监控模板返回 `None`，变量见 `crawlo/extensions/notifications/monitoring/templates.py`）。

### 通用模板（17 个）

| 分类 | 模板 | 模板变量 |
|------|------|---------|
| 任务 | `task_startup` | task_name、target、estimated_time |
| 任务 | `task_completion` | task_name、success_count、duration |
| 任务 | `task_progress` | task_name、percentage、current_count |
| 异常 | `error_alert` | task_name、error_message、error_time |
| 异常 | `performance_warning` | metric_name、current_value、threshold |
| 报告 | `daily_report` | date、new_count、total_count、success_rate |
| 报告 | `weekly_report` | period、total_count、daily_avg、success_rate |
| 系统 | `config_update` | config_item、old_value、new_value、update_time |
| 系统 | `system_maintenance` | maintenance_time、impact_scope |
| 爬虫 | `http_error` | status_code、url、response_time、retry_count |
| 爬虫 | `login_failed` | login_status、cookie_status、session_status、error_time |
| 爬虫 | `proxy_issue` | proxy_used、proxy_status、auth_status、retry_count |
| 爬虫 | `captcha_detected` | captcha_status、url、user_agent |
| 爬虫 | `parse_failure` | parse_success、data_count、error_type、url |
| 爬虫 | `resource_monitor` | memory_usage、cpu_usage、disk_usage、active_connections |
| 爬虫 | `db_connection_error` | db_connection、db_query_time、db_error、table_name |
| 爬虫 | `security_alert` | security_alert、auth_status、access_denied、error_time |

### 资源监控模板（14 个）

| 分类 | 模板 | 说明 |
|------|------|------|
| MySQL | `mysql_connection_pool_monitor` | 连接池状态（活跃 / 空闲 / 最大 / 等待连接数） |
| MySQL | `mysql_resource_leak_alert` | 资源泄露告警 |
| MySQL | `mysql_slow_query_alert` | 慢查询告警 |
| MySQL | `mysql_deadlock_alert` | 死锁告警 |
| Redis | `redis_memory_monitor` | 内存使用、碎片率、命中率 |
| Redis | `redis_connection_monitor` | 客户端连接数、流量 |
| Redis | `redis_resource_leak_alert` | 资源泄露告警 |
| Redis | `redis_key_ttl_monitor` | Key 过期（TTL）监控 |
| MongoDB | `mongodb_connection_monitor` | 连接池状态 |
| MongoDB | `mongodb_resource_leak_alert` | 资源泄露告警 |
| MongoDB | `mongodb_slow_operation_alert` | 慢操作告警 |
| MongoDB | `mongodb_index_miss_alert` | 索引缺失告警 |
| 通用 | `general_resource_monitor` | 通用资源监控（当前值 / 阈值 / 使用率） |
| 通用 | `general_resource_leak_alert` | 通用资源泄露告警 |

### 发送模板消息

```python
from crawlo.extensions.notifications import (
    ChannelType, async_send_template_notification, get_template_parameters,
)


async def notify_finished(spider_name, count, duration):
    print(get_template_parameters('task_completion'))  # ['task_name', 'success_count', 'duration']
    await async_send_template_notification(
        'task_completion', ChannelType.DINGTALK,
        task_name=spider_name, success_count=count, duration=duration,
    )
```

同步代码中使用 `send_template_notification(template_name, channel, **kwargs)`，参数相同。

## 内置自动告警

框架只在以下 3 处自动发送告警（经 `crawlo.utils.alerting.send_alert`，不使用上面的模板）：

| 告警 | 触发条件 | 来源 |
|------|---------|------|
| Worker 心跳丢失 | 分布式模式下故障转移检测到死亡 Worker | `ClusterNode` |
| 队列积压 | 队列积压 > 80% `SCHEDULER_MAX_QUEUE_SIZE`（默认 50000 → 40000），每次运行只发一次 | 默认启用的 `LogIntervalExtension` |
| 事件循环延迟 | P99 Lag ≥ `EVENTLOOP_LAG_WARN_THRESHOLD_MS`（默认 200ms）连续 `EVENTLOOP_LAG_WARN_CONSECUTIVE`（默认 3）个周期，恢复前只发一次 | 默认启用的 `EventloopLagProbe` |

这些告警发往 `NOTIFICATION_ALERT_CHANNELS` 列出的渠道（默认 `['dingtalk']`，可选 dingtalk / feishu / wecom / email / sms）；是否真正发出仍取决于 `NOTIFICATION_ENABLED` 与对应渠道的配置。

```python
# settings.py
NOTIFICATION_ENABLED = True
NOTIFICATION_ALERT_CHANNELS = ['feishu', 'wecom'] # 内置告警改发飞书 + 企业微信
```

## 自定义模板

没有对应的配置项，需在代码中注册模板后发送：

```python
from crawlo.extensions.notifications import (
    ChannelType, get_template_manager, async_send_template_notification,
)

get_template_manager().add_template(
    'price_alert',
    title='价格异常告警',
    content='商品 {product_name} 价格从 {old_price} 变为 {new_price}',
)


async def notify_price_change():
    await async_send_template_notification(
        'price_alert', ChannelType.FEISHU,
        product_name='iPhone 15', old_price='¥6999', new_price='¥5999',
    )
```

## 配置总览

```python
# settings.py
NOTIFICATION_ENABLED = True
NOTIFICATION_CHANNELS = ['dingtalk', 'feishu', 'wecom', 'email'] # 留空 = 全部渠道
NOTIFICATION_ALERT_CHANNELS = ['dingtalk'] # 内置自动告警发送渠道（默认仅钉钉）

# 钉钉
DINGTALK_WEBHOOK = "https://oapi.dingtalk.com/robot/send?access_token=xxx"
DINGTALK_SECRET = "your_secret"

# 飞书
FEISHU_WEBHOOK = "https://open.feishu.cn/open-apis/bot/v2/hook/xxx"

# 企业微信
WECOM_WEBHOOK = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxx"

# 邮件
EMAIL_HOST = "smtp.example.com"
EMAIL_PORT = 587
EMAIL_USERNAME = "user@example.com"
EMAIL_PASSWORD = "your_password"
EMAIL_TO = ["admin@example.com"]
```
