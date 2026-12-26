# 性能问题

## 如何提升爬取速度？

### 1. 调整并发数

```python
# settings.py
CONCURRENCY = 32 # 增加并发数
```

**注意**：并发数不是越高越好，需要考虑：
- 目标网站承受能力
- 本地资源（CPU/内存/网络）
- 是否有代理支持

### 2. 减少下载延迟

```python
# settings.py
DOWNLOAD_DELAY = 0 # 无延迟（谨慎使用）
```

### 3. 选择合适的下载器

默认下载器是 `HybridDownloader`（协议请求默认走 aiohttp，按路由规则切换浏览器）。确定全站都不需要浏览器渲染时，
可以直接指定协议下载器，省去路由判断：

```python
# settings.py
DOWNLOADER = 'crawlo.downloader.AioHttpDownloader'  # 或 HttpXDownloader（HTTP/2）、CurlCffiDownloader（TLS 指纹）
```

> 直接替换 `DOWNLOADER` 后不再有浏览器路由；各下载器的取舍见[下载器指南](../guides/downloader-guide.md)。

### 4. 禁用不需要的中间件

```python
# settings.py
MIDDLEWARES = {
    # 与默认 MIDDLEWARES 合并，值为 None 表示禁用
    'crawlo.middleware.DynamicRenderMiddleware': None,
}
```

### 5. 优化选择器

```python
# 使用 CSS 选择器（比 XPath 快）
data = response.css('div.item::text').get()

# 避免使用正则表达式
```

### 6. 使用连接池

```python
# settings.py
# MySQL 连接池
MYSQL_POOL_MIN = 2
MYSQL_POOL_MAX = 30

# HTTP 连接池
CONNECTION_POOL_LIMIT = 100
CONNECTION_POOL_LIMIT_PER_HOST = 20
```

## 内存占用过高怎么办？

### 原因分析

1. **队列积压**：pending 请求过多
2. **数据未清理**：Item 缓存过多
3. **连接未关闭**：数据库连接泄漏
4. **浏览器未关闭**：Playwright 实例泄漏

### 解决方案

#### 1. 限制队列大小

```python
# settings.py
SCHEDULER_MAX_QUEUE_SIZE = 5000 # 限制队列大小
```

#### 2. 降低种子水位

```python
# settings.py
SEED_QUEUE_WATERMARK = 0.3 # 队列达到 上限 × 0.3 时暂停拉取种子
```

> 仍在使用旧引擎（`LEGACY_ENGINE = True`）时对应的是已弃用的 `BACKPRESSURE_*` 系列，2.0 随旧引擎删除，新项目不要再用。

详见 [背压系统](../guides/scheduling/backpressure.md)。

#### 3. 使用高效的Pipeline

```python
# settings.py
PIPELINES = {
    'crawlo.pipelines.MySQLPipeline': 300,  # MySQL批量存储
}
MYSQL_BATCH_SIZE = 100 # 每100条保存一次
```

#### 4. 关注去重指纹数量

```python
# settings.py
MEMORY_FILTER_MAX_CAPACITY = 1000000 # MemoryFilter 指纹容量上限（默认 100 万）
```

达到上限时默认只告警、不删除指纹（删除会导致重复抓取）。URL 规模远超内存时改用 Redis 去重（分布式模式）。

## 如何优化并发？

### 网络并发

```python
# settings.py
CONCURRENCY = 32 # 请求并发数
CONNECTION_POOL_LIMIT_PER_HOST = 32 # 单主机连接数，不低于并发数（连接默认复用）
```

### 数据库并发

```python
# settings.py
MYSQL_POOL_MIN = 5 # MySQL 连接池最小连接数
MYSQL_POOL_MAX = 30 # MySQL 连接池最大连接数
```

### 文件 IO

1.8.1 起 JSON Lines / CSV 管道自动把同时到达的数据合并为一次写入，小批量直接写入页缓存，无需配置；
`CSV_USE_BUFFER` / `CSV_BATCH_SIZE` 保留兼容但不再推迟写入（推迟写入会让进程崩溃时丢失已确认的数据）。

## 爬虫运行很慢怎么办？

### 诊断步骤

#### 1. 检查日志

```bash
crawlo run myspider --log-level DEBUG
```

查看：
- 请求延迟是否正常
- 是否有大量重试
- 是否有错误异常

#### 2. 检查网络

```bash
# 测试目标网站响应时间
curl -o /dev/null -s -w '%{time_total}' https://example.com
```

#### 3. 检查资源使用

```bash
# Linux/Mac
top -p $(pgrep -f crawlo)

# Windows
任务管理器 -> 详细信息 -> 查找 Python 进程
```

#### 4. 检查队列状态

进度日志（`LogIntervalExtension`，每 `LOG_INTERVAL` 秒一行）已包含抓取速率；需要在爬虫里临时查看队列长度时：

```python
# 在爬虫中打印队列状态（调试用：engine 属于框架内部对象，不是稳定 API）
async def parse(self, response):
    queue_size = await self.crawler.engine.scheduler.async_size()
    self.logger.info(f"队列大小: {queue_size}")
```

### 常见原因和解决方案

| 问题 | 原因 | 解决方案 |
|------|------|---------|
| **请求慢**| 目标网站响应慢 | 增加超时时间、使用代理 |
| **大量重试**| 网站反爬 | 降低并发、使用浏览器渲染 |
| **队列积压**| 生产慢于消费 | 增加数据库连接池、调低 `SEED_QUEUE_WATERMARK` |
| **CPU 高**| 选择器复杂 | 优化选择器、使用 CSS 代替 XPath |
| **内存高**| 队列过大 | 调小 `SCHEDULER_MAX_QUEUE_SIZE` / `SEED_QUEUE_WATERMARK` |

## 如何监控爬虫性能？

### 1. 启用统计

```python
# settings.py
LOG_INTERVAL = 60 # LogIntervalExtension 每 60 秒打印一次进度（默认 60）
STATS_DUMP = True # 爬虫结束时输出完整统计（默认 True）
```

### 2. 查看统计信息

日志中每 `LOG_INTERVAL` 秒输出一行进度，形如：
```
INFO: Crawled 1234 pages (at 123 pages/min), ...
```

爬虫结束时 `LogStats` 输出完整统计（`items_per_minute`、`pages_per_minute`、`download_error/*` 等）。

### 3. 使用扩展监控

```python
# settings.py
EXTENSIONS = [
    'crawlo.extensions.LogIntervalExtension',  # 定时进度日志（默认启用）
    'crawlo.extensions.MemoryMonitorExtension',  # 列入即启用（默认不启用；需 psutil，见 monitoring extra）
    'crawlo.extensions.EventloopLagProbe',  # 事件循环延迟探针（默认启用）
]
```

## 如何提高成功率？

### 1. 调整重试

```python
# settings.py
MAX_RETRY_TIMES = 5 # 默认 3，RetryMiddleware 默认启用
```

### 2. 使用代理

```python
# settings.py
MIDDLEWARES = {
    'crawlo.middleware.ProxyMiddleware': 500,
}
PROXY_LIST = ['http://proxy1:8080', 'http://proxy2:8080']
```

### 3. 设置合理的 User-Agent

固定一个真实浏览器 UA：

```python
# settings.py
USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) ...'
```

或随机轮换内置 UA 列表——必须同时把 `USER_AGENT` 设为 `None`（`USER_AGENT` 有非空默认值，只要它存在就不会轮换）：

```python
# settings.py
USER_AGENT = None
USER_AGENT_ROTATION = True
USER_AGENT_TYPE = 'desktop'
```

详见[中间件参考](../concepts/middleware-reference.md)。

### 4. 添加随机延迟

```python
# settings.py
DOWNLOAD_DELAY = 1.0
RANDOMNESS = True
```

### 5. 使用浏览器渲染

```python
# settings.py
DYNAMIC_RENDER_DOMAINS = ['www.example.com'] # 这些域名的请求走浏览器下载器
```

## 大规模爬取的最佳实践？

### 1. 分批次爬取

```python
# 将 URL 列表分成多批
batches = [urls[i:i+1000] for i in range(0, len(urls), 1000)]

for batch in batches:
    # 创建爬虫处理这一批
    pass
```

### 2. 使用分布式模式

```python
from crawlo.core.config import CrawloConfig

config = CrawloConfig.distributed(
    project_name='myproject',
    redis_host='redis.example.com',
    concurrency=32,
)
locals().update(config.to_dict())
```

### 3. 监控和告警

```python
# settings.py
NOTIFICATION_ENABLED = True
NOTIFICATION_CHANNELS = ['feishu', 'email']
```

通知需在代码中主动发送（如在 errback 中调用 `async_send_crawler_alert`），见 [通知指南](../guides/notification-guide.md)。

### 4. 断点续爬

```python
# settings.py
CHECKPOINT_ENABLED = True
CHECKPOINT_SAVE_ON_SIGNAL = True # Ctrl+C / SIGTERM 关闭时保存，下次启动自动恢复
```

---

**还有其他性能问题？**查看 [调度指南](../guides/scheduling/scheduler.md) 或提交 [GitHub Issue](https://github.com/crawl-coder/Crawlo/issues)。
