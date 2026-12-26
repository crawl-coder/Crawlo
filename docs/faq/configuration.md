# 配置问题

## 如何选择部署模式？

Crawlo 提供三种部署模式：

### 内存模式

对应配置：`RUN_MODE='standalone'`（默认；预设 `QUEUE_TYPE='memory'`）

**适用场景**：
- 本地开发调试
- 小规模数据采集（< 10万条）
- 不需要外部依赖

**配置**：
```python
# settings.py
RUN_MODE = 'standalone'
CONCURRENCY = 8
```

### 多节点协作模式

对应配置：`RUN_MODE='auto'`（预设 `QUEUE_TYPE='auto'`：Redis 可达时用 Redis ZSET 队列与 Redis 去重，否则退回内存）

**适用场景**：
- 多机并发爬取
- 能接受任务丢失
- 已有 Redis 环境

**配置**：
```python
# settings.py
RUN_MODE = 'auto'
REDIS_HOST = '127.0.0.1'
REDIS_PORT = 6379
CONCURRENCY = 16
```

### 分布式系统模式 

对应配置：`RUN_MODE='distributed'`（预设 `QUEUE_TYPE='redis_stream'`）

**适用场景**：
- 生产环境部署
- 任务可靠性要求高
- 需要 ACK 确认、故障转移、自动协调退出

**配置**：
```python
# settings.py
RUN_MODE = 'distributed'
CONCURRENCY = 16
```

> `QUEUE_TYPE` / `FILTER_CLASS` / `DEFAULT_DEDUP_PIPELINE` 由 `RUN_MODE` 预设填补，一般不要显式写出：
> 1.8 起显式写出的值会保留，切换模式时容易留下与新模式不匹配的组件（见[迁移指南](../migration/1.7-to-1.8.md)）。

查看 [三种部署模式详解](../guides/configuration/run-modes.md) 了解更多。

## Redis 是必需的吗？

**不是！**取决于部署模式：

| 模式 | Redis 要求 |
|------|-----------|
| 内存模式 | ❌ 不需要 |
| 多节点协作 | ✅ 必需 |
| 分布式系统 | ✅ 必需 |

**建议**：
- 开发测试：使用内存模式，无需 Redis
- 多机并发：使用多节点协作或分布式系统模式

## 如何配置代理？

> 前置条件：代理由 `ProxyMiddleware` 提供，该中间件**不在默认装配中**，
> 必须在 `MIDDLEWARES` 注册后以下配置才生效。

### 静态代理

```python
# settings.py
MIDDLEWARES = {
    'crawlo.middleware.ProxyMiddleware': 500,
}
PROXY_LIST = [
    'http://proxy1.example.com:8080',
    'http://proxy2.example.com:8080',
]
```

### 动态代理

```python
# settings.py
MIDDLEWARES = {
    'crawlo.middleware.ProxyMiddleware': 500,
}
PROXY_API_URL = 'https://proxy-api.example.com/get'
PROXY_EXTRACTOR = 'proxy' # 从 JSON 响应的 proxy 字段提取
```

### 在请求中使用代理

```python
yield Request(
    url='https://example.com',
    proxy='http://proxy:8080' # 构造参数（非 meta）
)
```

查看 [代理中间件源码](https://github.com/crawl-coder/Crawlo/blob/develop/crawlo/middleware/proxy.py) 了解更多。

## 如何调整并发数？

```python
# settings.py
CONCURRENCY = 16 # 同时请求数
```

**建议值**：
- 小规模爬取：4-8
- 中等规模：8-16
- 大规模：16-32
- 有代理支持：32-64

**注意**：并发数过高可能导致：
- 目标网站拒绝服务
- 本地资源耗尽
- IP 被封禁

## 如何设置下载延迟？

```python
# settings.py
DOWNLOAD_DELAY = 1.0 # 基础延迟（秒）
RANDOMNESS = True # 启用随机抖动
```

**实际延迟**：`DOWNLOAD_DELAY * (0.5 ~ 1.5)`

例如 `DOWNLOAD_DELAY = 1.0` 时，实际延迟为 0.5~1.5 秒。

## 如何启用浏览器渲染？

### 方式1: 在请求中指定

```python
yield Request(
    url='https://example.com',
    use_dynamic_loader=True,  # 也可写 meta={'use_dynamic_loader': True}
)
```

### 方式2: 全局配置

```python
# settings.py
DYNAMIC_RENDER_DEFAULT_DYNAMIC = True # 未命中任何路由规则的请求默认走浏览器
```

### 方式3: 按域名 / URL 模式配置

```python
# settings.py
DYNAMIC_RENDER_DOMAINS = ['www.example.com'] # 这些域名使用浏览器（与 URL 的主机名精确匹配）
DYNAMIC_RENDER_URL_PATTERNS = [
    r'/spa/',  # 正则，search 匹配 URL
]
```

## 如何配置数据存储？

### 保存到文件

`crawlo run` 没有 `-o` 选项，文件输出由内置管道完成：

```python
# settings.py
PIPELINES = {
    'crawlo.pipelines.JsonLinesPipeline': 300,  # JSON Lines；CSV 用 crawlo.pipelines.CsvPipeline
}
JSON_FILE = 'output/items.jsonl'  # 不设置时默认 output/{爬虫名}_json_data_{时间戳}.jsonl
```

### 保存到 MySQL

```python
# settings.py
MYSQL_HOST = 'localhost'
MYSQL_PORT = 3306
MYSQL_USER = 'root'
MYSQL_PASSWORD = 'password'
MYSQL_DB = 'mydb'

# 方式1：短路径（推荐，需 v1.6.0+）
PIPELINES = {
    'crawlo.pipelines.MySQLPipeline': 300,
}

# 方式2：完整路径（实现模块，与短路径是同一个类）
# PIPELINES = {
#     'crawlo.pipelines.sql.mysql.MySQLPipeline': 300,
# }
```

### 保存到 MongoDB

```python
# settings.py
MONGO_URI = 'mongodb://localhost:27017'
MONGO_DATABASE = 'mydb'

# 方式1：短路径（推荐）
PIPELINES = {
    'crawlo.pipelines.MongoPipeline': 300,
}

# 方式2：完整路径
# PIPELINES = {
#     'crawlo.pipelines.doc.mongo.MongoPipeline': 300,
# }
```

## 如何配置日志？

```python
# settings.py
LOG_LEVEL = 'INFO' # DEBUG/INFO/WARNING/ERROR
LOG_FILE = 'spider.log' # 日志文件
LOG_FORMAT = '%(asctime)s - [%(name)s] - %(levelname)s: %(message)s'
```

**日志级别**：
- `DEBUG`: 详细信息（开发调试）
- `INFO`: 一般信息（生产推荐）
- `WARNING`: 警告信息
- `ERROR`: 错误信息

## 如何配置重试？

```python
# settings.py
MAX_RETRY_TIMES = 3 # 最大重试次数
RETRY_HTTP_CODES = [500, 502, 503, 504, 408, 429]
```

重试由默认启用的 `RetryMiddleware` 完成；单个请求不重试用 `meta={'dont_retry': True}`，全局关闭则在 `MIDDLEWARES` 中把 `'crawlo.middleware.RetryMiddleware'` 设为 `None`。

## 如何配置去重？

```python
# settings.py
# 内存去重（内存模式）
DEFAULT_DEDUP_PIPELINE = 'crawlo.pipelines.MemoryDedupPipeline'

# Redis 去重（分布式系统模式）
DEFAULT_DEDUP_PIPELINE = 'crawlo.pipelines.RedisDedupPipeline'
```

## 配置文件优先级？

Crawlo 配置有多个层级，优先级从低到高：

1. **默认配置**（框架内置）
2. **`RUN_MODE` 预设**（只填补未显式设置的值）
3. **项目配置**（settings.py）
4. **命令行参数**（`crawlo run -s KEY=VALUE` / `--concurrency` / `-L` 等，覆盖项目配置）
5. **爬虫配置**（Spider 的 `custom_settings`）
6. **运行时参数**（`CrawlerProcess.crawl(..., settings={...})`，最高）

> 命令行参数作用于项目配置层，**不会**覆盖爬虫 `custom_settings` 中的同名键：`custom_settings = {'CONCURRENCY': 16}` 时 `crawlo run myspider --concurrency 32` 仍按 16 运行。需要从命令行调整的配置项不要写进 `custom_settings`。

单个请求的行为（代理、超时、是否走浏览器等）通过 `Request` 的构造参数或 `meta` 控制，不属于配置层级。

**示例**：
```python
# settings.py（优先级低）
CONCURRENCY = 8

# 爬虫代码中（优先级高）
class MySpider(Spider):
    custom_settings = {
        'CONCURRENCY': 16,  # 覆盖 settings.py
    }
```

## 如何实现深度优先/广度优先？

通过 `DEPTH_PRIORITY` 配置项控制。框架自动传播请求深度（`depth`），配合此配置实现不同调度策略：

### 深度优先（详情页优先出队）

```python
# settings.py
DEPTH_PRIORITY = 1 # 默认值
```

**效果**：列表页解析后，详情页立即被消费，不会等所有列表页处理完。

**原理**：
```
列表页 (depth=1) → 内部 priority = -1
详情页 (depth=2) → 内部 priority = -2
-2 < -1 → 详情页先出队
```

### 广度优先（列表页优先出队）

```python
# settings.py
DEPTH_PRIORITY = -1
```

**效果**：同层级的请求先处理完，再处理下一层级。

**原理**：
```
列表页 (depth=1) → 内部 priority = 1
详情页 (depth=2) → 内部 priority = 2
1 < 2 → 列表页先出队
```

### 不按深度调整

```python
# settings.py
DEPTH_PRIORITY = 0 # 仅按用户设置的 priority 排序
```

> **注意**：`depth` 由框架自动传播（Engine 层面），无需在 Spider 中手动设置。`start_requests` 的 depth 默认为 1，Spider 回调产生的子请求 depth 自动为 `parent.depth + 1`。

---

**还有其他配置问题？**查看 [配置指南](../guides/configuration/index.md) 或提交 [GitHub Issue](https://github.com/crawl-coder/Crawlo/issues)。
