# 监控与告警指南

> 把 Crawlo 爬虫接入生产可观测性：Prometheus 指标 → Grafana 面板 →
> 告警规则 → 钉钉/飞书/企微通知。本文把分散在各指南的能力整合为
> 一份"生产运维视图"。

## 1. 指标接入（Prometheus）

### 1.1 配置

前置条件：安装 `prometheus-client`（`pip install "crawlo[monitoring]"`；1.8 预发布版写成
`pip install "crawlo[monitoring] @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"`）。

```python
# settings.py
STATS_BACKEND = 'prometheus'  # 启用 Prometheus 统计后端
PROMETHEUS_METRICS_PORT = 9100  # 指标暴露端口（多 Worker 同机用 0 自动分配）
# 后端自动附加 spider（取 PROJECT_NAME，不是爬虫名）与 worker_id 两个标签；
# 这里的标签追加在其后（同名键会覆盖内置标签）
PROMETHEUS_LABELS = {'env': 'production', 'team': 'crawler'}

# 扩展：用户写的 EXTENSIONS 与默认列表合并。LogIntervalExtension（队列/吞吐指标）、LogStats、
# HealthCheckExtension、EventloopLagProbe（事件循环延迟 P50/P95/P99）默认已启用，无需重复列出
EXTENSIONS = [
    'crawlo.extensions.MemoryMonitorExtension',  # 内存/线程指标（memory_rss_mb 等；默认不启用，依赖 psutil）
]
```

完整配置与指标名见 [Prometheus 集成](../guides/prometheus-integration.md)。

### 1.2 核心指标清单

| 类别 | 指标（Prometheus 名） | 含义 | 生产关注 |
|---|---|---|---|
| **吞吐**| `crawlo_item_successful_count_total` | 成功产出 Item 累计数（用 `rate(...[5m]) * 60` 得到每分钟产出） | 趋势：骤降 = 站点改版/被封 |
| | `crawlo_response_received_count_total` | 收到响应累计数（用 `rate(...[5m]) * 60` 得到每分钟页数） | 同上 |
| **质量**| `crawlo_item_discard_count_total` | 丢弃 Item 数 | 异常增高 = 解析规则失效 |
| | `crawlo_retry_count_total` | 重试次数 | 突增 = 网络/反爬 |
| **错误**| `crawlo_downloader_exception_count_total` | 下载异常 | 突增 = 站点变化/代理故障 |
| | `crawlo_response_status_code_5xx_total` | 5xx 计数 | 站点异常 |
| **代理** | `crawlo_proxy_direct_downgrade_total` | 代理不可用降级直连次数（ProxyMiddleware） | **真实 IP 暴露风险：>0 即应告警并检查代理池** |
| **资源**| `crawlo_memory_rss_mb` | 进程 RSS | 泄漏检测（配合长跑压测） |
| | `crawlo_queue_size` | 队列深度（`LogIntervalExtension` 每周期写入；分布式下为全局积压，各 Worker 上报同一值） | 背压是否生效 |
| | `crawlo_queue_pending_count` | Stream 已读未 ACK 消息数（分布式，全局值；同样来自 `LogIntervalExtension`） | **消费积压：持续 >0 说明有 Worker 崩溃或回收未触发** |
| | `crawlo_resource_eventloop_lag_ms_p99` | 事件循环延迟 P99 | > 阈值 = 阻塞/死锁风险 |

## 2. Grafana 面板

### 2.1 数据源

```yaml
# prometheus.yml
scrape_configs:
  - job_name: crawlo
    static_configs:
      - targets: ["crawler:9100"]
  # 可选：Redis 存活告警（CrawloRedisDown）需要另外部署 redis_exporter
  - job_name: redis
    static_configs:
      - targets: ["redis-exporter:9121"]
```

> `crawlo_items_per_minute` / `crawlo_pages_per_minute` 只在爬虫收尾时计算一次，随后 `/metrics` 服务随统计后端关闭，
> 运行期间采集不到，不要用来做面板或告警；吞吐请对计数器求 `rate()`。

### 2.2 建议面板

| 面板 | 查询 | 类型 |
|---|---|---|
| 吞吐趋势 | `rate(crawlo_item_successful_count_total[5m]) * 60`（Item/分钟）、`rate(crawlo_response_received_count_total[5m]) * 60`（页/分钟） | 时间序列 |
| 错误率 | `rate(crawlo_downloader_exception_count_total[5m])` | 时间序列 |
| 状态码分布 | `{__name__=~"crawlo_response_status_code_[0-9]+_total"}`（状态码写在指标名中，每个状态码一条序列；没有 `code` 标签，PromQL 指标名也不支持 `*` 通配） | 柱状 |
| 资源使用 | `crawlo_memory_rss_mb` / `crawlo_queue_size` | Gauge |
| 事件循环健康 | `crawlo_resource_eventloop_lag_ms_p99` | Gauge + 阈值线 |

## 3. 告警规则

```yaml
# prometheus-alerts.yml
groups:
  - name: crawlo
    rules:
      # 吞吐骤降：每分钟成功产出 Item 低于 50（阈值按业务调整；站点改版 / 被封）
      - alert: CrawloThroughputDrop
        expr: rate(crawlo_item_successful_count_total[5m]) * 60 < 50
        for: 5m
        labels: { severity: critical }
        annotations:
          summary: "爬虫吞吐骤降"

      # 下载异常突增
      - alert: CrawloDownloadErrors
        expr: rate(crawlo_downloader_exception_count_total[5m]) > 10
        for: 3m
        labels: { severity: warning }

      # 5xx 比例过高
      - alert: CrawloHigh5xx
        expr: |
          rate(crawlo_response_status_code_5xx_total[5m])
            / clamp_min(rate(crawlo_response_received_count_total[5m]), 1) > 0.1
        for: 5m
        labels: { severity: warning }

      # 事件循环延迟过高（可能阻塞）
      - alert: CrawloEventLoopLag
        expr: crawlo_resource_eventloop_lag_ms_p99 > 200
        for: 3m
        labels: { severity: warning }

      # 内存持续增长（泄漏嫌疑；需启用 MemoryMonitorExtension）
      - alert: CrawloMemoryLeak
        expr: delta(crawlo_memory_rss_mb[30m]) > 100
        for: 30m
        labels: { severity: warning }

      # Redis 断连（分布式模式；需部署 redis_exporter 并配置上面的 redis job）
      - alert: CrawloRedisDown
        expr: up{job="redis"} == 0
        for: 1m
        labels: { severity: critical }
```

## 4. 通知（钉钉/飞书/企微/邮件/短信）

Prometheus Alertmanager 负责触发，Crawlo 通知系统负责主动推送任务状态：

```python
# settings.py
NOTIFICATION_ENABLED = True
NOTIFICATION_CHANNELS = ["dingtalk"] # dingtalk | feishu | wecom | email | sms
DINGTALK_WEBHOOK = "https://oapi.dingtalk.com/robot/send?access_token=xxx"
NOTIFICATION_ALERT_CHANNELS = ["dingtalk"]  # 框架内置告警（心跳丢失 / 队列积压 / 事件循环延迟）发往的渠道
```

代码内主动告警：

```python
from crawlo.extensions.notifications import ChannelType, send_crawler_alert

send_crawler_alert(
    title="【告警】解析规则疑似失效",
    content=f"列表页无产物持续 10 分钟: {spider.name}",
    channel=ChannelType.DINGTALK,
)
```

可用函数：`send_crawler_status` / `send_crawler_alert` / `send_crawler_progress`
（各渠道配置见 [通知指南](../guides/notification-guide.md)）。

> **职责分工**：Prometheus + Alertmanager 负责"指标异常"自动告警；
> Crawlo 通知系统负责"任务生命周期/业务事件"主动推送。两者互补，
> 不重复。

## 5. 运维检查清单

- [ ] `STATS_BACKEND='prometheus'` 且 `/metrics` 可被 Prometheus 拉取
- [ ] Grafana 有吞吐/错误/资源 3 类面板
- [ ] 告警规则已部署（吞吐骤降 / 异常突增 / 5xx / 事件循环 / 内存 / Redis；Redis 告警需 redis_exporter）
- [ ] 通知渠道已配置且测试消息可到达
- [ ] 长跑压测（`scripts/stress_run.py`）基线已归档，作为泄漏判断依据

## 6. 排障速查

| 现象 | 查什么 | 常见原因 |
|---|---|---|
| 吞吐骤降 | `crawlo_response_status_code_4xx_total` / 站点 DOM | 被反爬 / 改版 |
| 重试突增 | `crawlo_retry_count_total` / 代理日志 | 代理失效 / 网络抖动 |
| 事件循环延迟高 | `crawlo_resource_eventloop_lag_ms_p99` / 堆栈 | 同步阻塞 / 连接池耗尽 |
| 内存持续涨 | `crawlo_memory_rss_mb` 曲线 | 对象泄漏（用 ResourceScope 定位） |
| 分布式无产出 | `crawlo_queue_size` / Redis 连接 | 队列积压 / Worker 失联 |
