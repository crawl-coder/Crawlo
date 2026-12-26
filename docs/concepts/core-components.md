# 核心组件详解

本章节详细介绍 Crawlo 框架中各个核心组件的功能、配置及最佳实践。

## 1. 下载器 (Downloader)

下载器负责实际的网络通信。Crawlo 推荐使用 **HybridDownloader**（混合下载器），自动在协议和浏览器下载器间智能切换。

### 下载器类型

| 类型 | 下载器 | 适用场景 |
|------|--------|---------|
| **协议**| AioHttp / HttpX / CurlCffi | 静态页面、API 接口 |
| **浏览器**| Playwright | JS 渲染页面 |
| **浏览器**| Camoufox | 中度反爬站点（Firefox 补丁） |
| **浏览器**| **CloakBrowser**| 高强度反爬站点（Chromium 补丁） |
| **浏览器**| DrissionPage | 已有 DrissionPage 脚本的迁移（独立 API，`crawlo[render]`） |

### 混合模式 (Hybrid)

混合下载器根据请求特征自动选择下载器：
- **协议下载器**（aiohttp / httpx / curl_cffi）：处理静态页面，速度最快
- **动态下载器**（Playwright / Camoufox / CloakBrowser）：处理 JS 渲染页面

路由规则（按顺序，先命中者生效）：
1. 请求标记：`request.meta['use_dynamic_loader'] = True`（或 `Request(use_dynamic_loader=True)`）→ 动态下载器；`meta['use_protocol_loader'] = True` → 协议下载器
2. URL 模式：先 `DYNAMIC_RENDER_URL_PATTERNS`（→ 动态），再 `DYNAMIC_RENDER_STATIC_PATTERNS`（→ 协议）
3. 域名：先 `DYNAMIC_RENDER_DOMAINS`（→ 动态），再 `DYNAMIC_RENDER_STATIC_DOMAINS`（→ 协议）
4. 静态资源扩展名（`.js` / `.css` / 图片 / `.pdf` / `.zip` / `.doc(x)` 等）→ 协议下载器
5. 其余 → 协议下载器

详见 [下载器选择与使用指南](../guides/downloader-guide.md)。

### 关键配置
- `DOWNLOAD_TIMEOUT`: 请求超时时间。
- `CONCURRENCY` / `DOWNLOAD_DELAY`: 并发与同域名请求间隔。新运行时由 Limiter 统一执行，协议下载器不再自带并发信号量，见[并发与限流模型](concurrency.md)。
- `HYBRID_DEFAULT_DYNAMIC_DOWNLOADER`: 默认动态下载器（`playwright` / `camoufox` / `cloakbrowser`）。

---

## 2. 调度器 (Scheduler) 与 队列

调度器管理待抓取的 URL，负责优先级排序和去重。

- **去重 (Filter)**：内置多种指纹算法，确保同一 URL 不会被重复抓取。
- **优先级 (Priority)**：支持设置请求优先级，紧急数据优先获取。用户设置 `priority` 时数值越大越优先，框架内部自动取反存储（min-heap 机制）。
- **Depth 自动传播**：框架自动为子请求传播 `depth`（`子请求.depth = 父请求.depth + 1`），无需用户手动管理。
- **调度策略**：通过 `DEPTH_PRIORITY` 配置项控制深度优先/广度优先策略。
- **存储后端**：内存、Redis ZSET、Redis Stream 三种，投递语义不同，见[队列后端与投递语义](queues.md)。

### Depth 自动传播机制

框架在 Engine 层面自动传播请求深度，无需用户在 Spider 中手动设置 `meta['depth']`：

1. `start_requests` 产生的请求：入队时 `depth` 默认为 1
2. Spider 回调产生的子请求：`depth` 自动设为 `parent_request.depth + 1`
3. Errback 产生的请求：同样自动传播 `depth`

> **设计原则**：`depth` 由处理回调输出的一处代码统一注入（新运行时为 `OutputHandler`），只在子请求 `meta` 中没有 `depth` 时设置。中间件或工具函数不应提前向 `request.meta` 注入 `depth`，否则传播会被跳过，造成子请求 depth 值错误，使 `DEPTH_PRIORITY` 调度策略失效。

### 优先级与调度策略

| 配置值 | 策略 | 效果 | 适用场景 |
|--------|------|------|---------|
| `DEPTH_PRIORITY = 1`（默认） | 深度优先 | 详情页优先出队，列表页解析后立即处理详情 | 列表→详情型爬虫，避免"先列后详" |
| `DEPTH_PRIORITY = -1` | 广度优先 | 列表页优先出队，同层级请求先处理完 | 逐层抓取，确保层级完整 |
| `DEPTH_PRIORITY = 0` | 不调整 | 不按深度调整优先级，纯按用户设置的 priority 排序 | 自定义优先级策略 |

> **优先级计算公式**：`内部 priority = -用户priority - depth × DEPTH_PRIORITY`
>
> 用户传入 `priority=100` → 内部存储 `-100`；再经 depth 调整后，深度越深优先级变化越大。

---

## 3. 中间件 (Middleware)

中间件采用**洋葱模型**设计，具有明确的优先级执行顺序。

### 执行顺序
- **请求阶段**（`process_request`）：按优先级数值从大到小执行。
- **响应阶段**（`process_response`）：按优先级数值从小到大执行。
- **异常阶段**（`process_exception`）：与请求阶段相同，从大到小。

各钩子返回值的语义与 callback / errback 路由规则见[请求生命周期](request-lifecycle.md#2-中间件链)。

### 内置中间件
- `RetryMiddleware`: 自动错误重试。
- `ProxyMiddleware`: 动态代理切换（默认不启用，需加入 `MIDDLEWARES`）。
- `DefaultHeaderMiddleware`: 默认请求头与 User-Agent。
- `CloudflareBypassMiddleware`: 检测并绕过 Cloudflare 挑战（1.8 起默认不启用，需加入 `MIDDLEWARES`）。

---

## 4. 管道 (Pipeline)

管道用于处理爬虫提取出的 Item。

### 数据存储
Crawlo 内置了多种持久化管道，按类型分为以下几类：

**SQL 存储管道：**- **MySQL**: 异步连接池支持（`asyncmy`），配置前缀 `MYSQL_`
- **SQLite**: 单连接复用（`aiosqlite`），配置前缀 `SQLITE_`
- **PostgreSQL**: asyncpg 连接池，配置前缀 `PG_`
- **ClickHouse**: clickhouse-connect 客户端，批量优先，配置前缀 `CLICKHOUSE_`

**文档型存储管道：**- **MongoDB**: motor 异步驱动，支持 upsert/insert 双模式，配置前缀 `MONGO_`
- **Elasticsearch**: 异步客户端，MD5 指纹 ID，配置前缀 `ELASTICSEARCH_`

**文件型输出管道：**- **CSV**: 同步写入，支持批量缓冲，配置前缀 `CSV_`
- **CSV Dict**: 支持字段映射的 `DictWriter`，配置前缀 `CSV_DICT_`
- **JSON Lines**: 紧凑格式逐行写入，可选元数据，配置前缀 `JSON_`
- **JSON Array**: 所有 Item 组成 JSON 数组，异步 I/O，配置前缀 `JSON_ARRAY_`

**宽列式存储管道：**- **HBase**: happybase 同步客户端（通过 `run_in_executor` 异步化）

### 去重管道
支持在存储层执行 Item 去重，防止数据库出现重复记录：

- **MemoryDedupPipeline**: 内存集合去重，轻量级
- **RedisDedupPipeline**: Redis 分布式去重
- **BloomDedupPipeline**: Bloom Filter 概率性去重，内存效率高
- **MySQLDedupPipeline**: MySQL 持久化去重

### 依赖安装

各管道对应可选依赖：

```bash
pip install crawlo[sqlite] # SQLite
pip install crawlo[postgresql] # PostgreSQL
pip install crawlo[clickhouse] # ClickHouse
pip install crawlo[elasticsearch] # Elasticsearch
pip install crawlo[hbase] # HBase
pip install crawlo[db-all] # 全部数据库管道
```

---

## 5. 爬虫 (Spider)

爬虫是编写业务逻辑的核心。

### 生命周期
- `start_requests()`: 生成初始请求。
- `parse(response)`: 默认回调函数，解析网页并提取数据。
- `spider_opened()` / `spider_closed()`: 爬虫开启 / 关闭时的钩子（无参数；需要关闭原因时订阅 `SPIDER_CLOSED` 事件），见[爬虫生命周期](spider-lifecycle.md)。
