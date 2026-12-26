# 扩展系统 (Extensions)

> Crawlo 内置日志、监控、健康检查和请求录制等扩展。

## 概述

扩展（Extension）是 Crawlo 的插件机制，类似中间件但作用于爬虫生命周期而非单个请求/响应。扩展通过事件订阅实现对爬虫行为的增强。

### 与中间件的区别

| | Extension | Middleware |
|---|---|---|
| 作用域 | 爬虫生命周期 | 请求/响应级别 |
| 事件驱动 | 是（subscribe/notify） | 否（链式调用） |
| 典型场景 | 统计、监控、心跳上报 | 重试、代理、Header 注入 |

## 使用方式

**是否启用扩展只由 `EXTENSIONS` 决定**：列入即启用，项目中的 `EXTENSIONS` 与默认列表合并。
默认列表为 `LogIntervalExtension`、`LogStats`、`CustomLoggerExtension`、`HealthCheckExtension`、
`EventloopLagProbe`；内存 / MySQL / Redis 监控默认不启用，需要时加入：

```python
# settings.py
EXTENSIONS = [
    'crawlo.extensions.MemoryMonitorExtension',
    'crawlo.extensions.RedisMonitorExtension',
]
```

> 1.8 起（SET-09）监控扩展不再另设 `*_ENABLED` 开关。旧开关 `MEMORY_MONITOR_ENABLED` 等仍兼容：
> 显式设为 True 时把扩展加入列表、设为 False 时从列表移除，并给出 DeprecationWarning，计划 2.0 删除。
> 关闭默认扩展：在 `EXTENSIONS` 字典中把它的优先级设为 `None`，如 `{'crawlo.extensions.HealthCheckExtension': None}`。

## 内置扩展

### 1. LogIntervalExtension — 定期日志输出

定时输出爬取进度，显示：已抓取页面数及速率、Item 数及速率、队列 pending 数、背压（BP）状态；分布式 Stream 有未 ACK 消息时追加 `Pending: N`。

```python
LOG_INTERVAL = 60 # 输出间隔（秒，默认 60）
```

输出示例：
```
Crawled 239 pages (at 239 pages/min), Got 179 items (at 179 items/min), Queue: 0 pending, BP: off (0%)
```

### 2. LogStats — 统计收集

自动收集、汇总爬虫运行期间的各项统计指标：

```python
# 自动激活，无需额外配置
# 统计项包括：
# - request_scheduler_count
# - response_received_count
# - item_successful_count
# - item_discard_count
```

运行结束时输出完整统计摘要。

### 3. HealthCheckExtension — 健康检查

定期汇总请求 / 响应数、每秒速率与错误响应率：

```python
HEALTH_CHECK_INTERVAL = 60 # 检查间隔（秒）；默认启用（在默认 EXTENSIONS 中）
```

报告日志级别随错误率变化：错误率 > 10% 输出 WARNING，> 5% 输出 INFO，否则为 DEBUG。

报告字段取自运行统计：`total_requests` 是发出的请求数 = `request_scheduler_count`（入队的请求，不含重试副本）+ `retry_count`（重试次数）；
`total_responses` 是 `response_received_count`（含每次重试收到的响应；重定向在下载器内跟随，一个请求只计一个响应）；
`error_responses` 是状态码 ≥ 400 的响应数。1.8.0 中 `total_requests` 不含重试，有重试时会出现响应数大于请求数，1.8.1 起已修正。
分布式模式下各 worker 只统计自己入队的请求，处理了其他 worker 入队的请求时两者仍可能不一致。

### 4. MemoryMonitorExtension — 内存监控

监控进程内存使用与增长趋势（需安装 psutil）：

```python
EXTENSIONS = ['crawlo.extensions.MemoryMonitorExtension'] # 默认不启用，加入即启用
MEMORY_MONITOR_INTERVAL = 60 # 检查间隔（秒）
MEMORY_WARNING_THRESHOLD = 80.0 # 内存使用率警告阈值（百分比）
MEMORY_CRITICAL_THRESHOLD = 90.0 # 内存使用率严重阈值（百分比）
```

超阈值或检测到持续增长（疑似泄漏）时记录告警日志，并把 `memory_rss_mb`、`memory_percent` 写入统计。

### 5. MySQLMonitorExtension — MySQL 连接池监控

监控 MySQLPipeline 的连接池状态：

```python
EXTENSIONS = ['crawlo.extensions.MySQLMonitorExtension'] # 默认不启用，加入即启用
MYSQL_MONITOR_INTERVAL = 300 # 监控间隔（秒，默认 300）
```

监控指标：活跃连接数、空闲连接数、等待队列长度、执行耗时分布。

### 6. RedisMonitorExtension — Redis 状态监控

监控 Redis 连接状态和去重集合大小：

```python
EXTENSIONS = ['crawlo.extensions.RedisMonitorExtension'] # 默认不启用，加入即启用
REDIS_MONITOR_INTERVAL = 300 # 监控间隔（秒，默认 300）
```

监控指标：去重集合大小、内存使用、命中率、连接数。

### 7. RequestRecorderExtension — 请求录制

记录所有发出的请求，便于事后分析：

```python
EXTENSIONS = [
    # ……保留默认扩展……
    'crawlo.extensions.RequestRecorderExtension', # 不在默认 EXTENSIONS 中，需手动加入
]
REQUEST_RECORDER_ENABLED = True # 启用录制（默认 False）
REQUEST_RECORDER_OUTPUT_DIR = 'requests_log' # 存储目录（默认 requests_log）
REQUEST_RECORDER_MAX_FILE_SIZE = 10 * 1024 * 1024 # 单文件上限（字节，默认 10 MB）
```

请求与响应以 JSON Lines 格式写入 `requests_<时间戳>.jsonl`，超过单文件上限后滚动到新文件。

### 8. EventloopLagProbe — 事件循环延迟探针

默认启用，采样事件循环延迟，P99 持续超阈值时输出 WARNING：

```python
EVENTLOOP_LAG_WARN_THRESHOLD_MS = 200 # P99 延迟阈值（毫秒）
```

## ExtensionManager 架构

```python
from crawlo.extensions import ExtensionManager

# 内部流程：
# 1. ExtensionManager 从 settings 加载 EXTENSIONS 列表
# 2. 实例化每个扩展：调用 create_instance(crawler) 或 from_crawler(crawler)（二者必须有一个，不会直接调用 __init__）
# 3. 根据扩展实现的方法自动订阅对应事件
# 4. 事件发生时按优先级通知所有订阅者
```

### 事件订阅映射

| 扩展实现的方法 | 自动订阅的事件 |
|--------------|-------------|
| `spider_opened` | `SPIDER_OPENED` |
| `spider_closed` | `SPIDER_CLOSED` |
| `request_scheduled` | `REQUEST_SCHEDULED` |
| `response_received` | `RESPONSE_RECEIVED` |
| `item_successful` | `ITEM_SUCCESSFUL` |
| `item_discard` | `ITEM_DISCARD` |

## 自定义扩展

扩展采用鸭子类型设计（无需继承特定基类），实现对应事件方法即可。扩展类必须提供 `create_instance(crawler)` 或 `from_crawler(crawler)` 类方法（框架不会直接调用 `__init__`），在其中把 crawler 传给 `__init__`。事件钩子必须是 `async def`；`spider_opened` 不带参数，`spider_closed` 只收到关键字参数 `reason`，需要 spider 时从 `self.crawler.spider` 取：

```python
# myextensions.py
import time
from crawlo.logging import get_logger


class CustomExtension:
    def __init__(self, crawler):
        self.crawler = crawler
        self.logger = get_logger(__name__)
        self.start_time = None

    @classmethod
    def create_instance(cls, crawler):
        return cls(crawler)

    async def spider_opened(self):
        self.start_time = time.time()
        self.logger.info(f"爬虫 {self.crawler.spider.name} 启动")

    async def spider_closed(self, reason=None):
        elapsed = time.time() - self.start_time
        self.logger.info(f"爬虫 {self.crawler.spider.name} 结束（{reason}），耗时 {elapsed:.0f}s")
```

```python
# settings.py
EXTENSIONS = ['myproject.myextensions.CustomExtension']
```
