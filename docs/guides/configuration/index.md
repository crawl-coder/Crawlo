# 参数配置详解

Crawlo 所有的全局配置都在项目的 `settings.py` 中进行管理。

---

## 1. 部署模式与并发配置

Crawlo 支持根据业务场景灵活选择部署模式，从单机开发测试到分布式大规模生产环境。

### 1.1 场景化配置推荐

| 场景 | 部署模式 | 爬虫数量 | CONCURRENCY | 特点 |
| :--- | :--- | :--- | :--- | :--- |
| **开发测试**| 单机模式（`standalone`，默认） | 1 个 | 8 | 简单快速，无需 Redis |
| **小规模生产**| 单机模式，或多进程共享队列（`auto`，Redis 可达时） | 3-5 个 | 16 | 单机资源充分利用 |
| **大规模生产**| 分布式（`distributed`） | 10+ 个 | 32 | 需要 Redis，水平扩展 |

各模式的详细区别见 [运行模式](run-modes.md)。

### 1.2 配置示例

#### 开发测试配置（单机，等同默认模式）
```python
from crawlo.core.config import CrawloConfig

config = CrawloConfig.standalone(
    project_name='myproject',
    concurrency=8,  # 单个爬虫并发请求数
    download_delay=1.0,  # 下载延迟（秒）
    max_running_spiders=1  # 最大同时运行爬虫数
)
```

#### 小规模生产配置
```python
# auto：Redis 可达时多进程共享 Redis 队列，否则回退到内存队列
config = CrawloConfig.auto(
    project_name='myproject',
    concurrency=16,  # 提高单个爬虫并发
    download_delay=0.5,  # 适当降低延迟
    max_running_spiders=5  # 允许同时运行5个爬虫
)
```

#### 大规模生产配置（分布式）
```python
config = CrawloConfig.distributed(
    redis_host='127.0.0.1',  # Redis主机地址
    redis_port=6379,  # Redis端口
    project_name='myproject',
    concurrency=32,  # 高并发
    download_delay=0.1,  # 低延迟
    max_running_spiders=20  # 大量爬虫并发
)
```

### 1.3 核心参数说明

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `PROJECT_NAME` | `"crawlo"` | 项目唯一标识。用于生成日志文件前缀和 Redis Key。 |
| `RUN_MODE` | `"standalone"` | 运行模式。`standalone`（单机，内存队列）、`auto`（多进程共享队列：Redis 可达时用 Redis，否则回退内存）、`distributed`（分布式，必须有 Redis）。 |
| `CONCURRENCY` | `8` | 单个爬虫的并发请求数。控制同时抓取的网页数量。 |
| `MAX_RUNNING_SPIDERS` | `3` | 同时运行的最大爬虫数量。直接使用 `CrawloConfig.distributed()` 时预设为 10；在 settings.py 写 `RUN_MODE = 'distributed'` 不会改变该值。 |
| `DOWNLOAD_DELAY` | `0.5` | 每个请求之间的间隔延迟（秒）。根据目标网站反爬强度调整。 |

> **关于 `CRAWLO_MODE`**：它是环境变量，不是配置键，写在 settings.py 中无效。`CRAWLO_MODE` / `CRAWLO_PROJECT_NAME` / `CRAWLO_CONCURRENCY`
> 仅作为 `RUN_MODE` / `PROJECT_NAME` / `CONCURRENCY` 的框架默认值来源，会被 settings.py 中的显式值覆盖；
> 其余 `CRAWLO_*` 环境变量只有 `CrawloConfig.from_env()` 读取。部署时推荐用命令行
> `crawlo run <spider> --mode distributed --concurrency 16 -s KEY=VALUE`，或在 settings.py 中使用 `CrawloConfig.from_env()`。

---

## 2. 下载与频率控制

### 2.1 简单配置（推荐小型项目）

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `DOWNLOAD_DELAY` | `0.5` | 每个请求之间的间隔延迟（秒）。 |
| `RANDOMNESS` | `True` | 是否开启随机延迟/智能调节。 |
| `RANDOM_RANGE` | `[0.5, 1.5]` | 随机延迟倍数范围：`RANDOMNESS=True` 时实际延迟在 `DOWNLOAD_DELAY × [下限, 上限]` 之间均匀取值。 |

**示例**：
```python
# 固定延迟 2 秒
DOWNLOAD_DELAY = 2.0
RANDOMNESS = False

# 或随机延迟 1-3 秒
DOWNLOAD_DELAY = 2.0
RANDOMNESS = True
RANDOM_RANGE = [0.5, 1.5]
```

### 2.2 域名级配置（可选）

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `DOWNLOAD_DELAY_OVERRIDES` | `{}` | 域名级延迟，格式 `{域名: 秒}`，支持 `*.example.com` 通配。 |

> **注意**：早期版本的 `THROTTLE_*` 参数已移除，统一使用 `DOWNLOAD_DELAY` 相关参数。

**示例**：
```python
# 全局默认
DOWNLOAD_DELAY = 1.0

# 域名级控制
DOWNLOAD_DELAY_OVERRIDES = {
    'example.com': 2.0,       # 慢速网站
    'api.example.com': 0.1,   # API 快速
    '*.cdn.example.com': 0,   # 通配子域名
}
```

### 2.3 其他下载配置

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `DOWNLOAD_TIMEOUT` | `15` | 网络请求的超时时间（秒，可为小数），见[下载器指南 · 协议下载器的共同行为](../downloader-guide.md#协议下载器的共同行为)。 |
| `MAX_RETRY_TIMES` | `3` | 请求层：一个请求下载失败后的最大重试次数（RetryMiddleware）。 |

重试次数分属不同层级，互不叠加：

| 层级 | 配置项 | 含义 |
| :--- | :--- | :--- |
| 请求 | `MAX_RETRY_TIMES` | RetryMiddleware 对一个请求的下载重试次数 |
| 反爬 | `CLOUDFLARE_BYPASS_MAX_RETRIES` | 检测到 Cloudflare 挑战后换隐身浏览器重新请求的次数 |
| 队列 | `STREAM_DELIVERY_COUNT_LIMIT` | Redis Stream 消息最大投递次数，超过进死信 |
| 存储 | `MYSQL_EXECUTE_MAX_RETRIES` 等 | 管道写入失败的重试次数 |

`DOWNLOAD_RETRY_TIMES` 从未生效，请改用 `MAX_RETRY_TIMES`。

---

## 3. 混合下载器 (Hybrid) 配置

这是 Crawlo 的杀手级功能，根据 URL 或域名自动选择是使用 HTTP 库还是浏览器渲染。

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `DOWNLOADER` | `"crawlo.downloader.HybridDownloader"` | 默认启用混合下载器（也可写短名 `"hybrid"`）。 |
| `HYBRID_DEFAULT_PROTOCOL_DOWNLOADER` | `"aiohttp"` | 默认使用的协议库 (`aiohttp`, `httpx`, `curl_cffi`)。1.7.5 起默认 aiohttp（吞吐约为 httpx 的 3 倍）；需要 HTTP/2 时设为 `httpx`。 |
| `HYBRID_DEFAULT_DYNAMIC_DOWNLOADER` | `"playwright"` | 需要浏览器渲染时使用的动态下载器（`playwright`, `camoufox`, `cloakbrowser`, `drissionpage`）。 |
| `DYNAMIC_RENDER_DOMAINS` | `[]` | 配置后，列表中的域名将自动使用浏览器渲染。 |
| `DYNAMIC_RENDER_URL_PATTERNS` | `[]` | 配置后，匹配这些正则表达式的 URL 将使用浏览器渲染。 |

---

## 4. 浏览器渲染 (Playwright) 配置

当触发动态下载器时生效。

浏览器下载器（Playwright / Camoufox / CloakBrowser / DrissionPage）的通用参数使用 `BROWSER_*` 键；
各下载器可用自身前缀覆盖，读取顺序为 `{PREFIX}_{KEY}` → `BROWSER_{KEY}` → 内置默认值
（如 `PLAYWRIGHT_HEADLESS` 覆盖 `BROWSER_HEADLESS`）。

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `BROWSER_HEADLESS`（可用 `PLAYWRIGHT_HEADLESS` 覆盖） | `True` | 是否开启无头模式（不显示浏览器窗口）。 |
| `PLAYWRIGHT_SINGLE_BROWSER_MODE` | `True` | 是否复用浏览器实例（大幅减少内存消耗，强烈建议开启）。 |
| `BROWSER_MAX_PAGES`（可用 `PLAYWRIGHT_MAX_PAGES` 覆盖） | `10` | 一个浏览器实例内最多开启的标签页数量。 |
| `BROWSER_BLOCK_RESOURCES`（可用 `PLAYWRIGHT_BLOCK_RESOURCES` 覆盖） | `["image", "font", "media"]` | 屏蔽无关资源以加速加载。 |
| `BROWSER_STEALTH_LEVEL`（可用 `PLAYWRIGHT_STEALTH_LEVEL` 覆盖） | `"basic"` | 反检测级别：`none`, `basic`, `advanced`（全指纹伪造）。 |

---

## 5. CloakBrowser（隐身浏览器）配置

CloakBrowser 是源码级修补的 Chromium，用于高强度反爬站点。安装：`pip install "crawlo[stealth]"`

### 场景化配置

**基础使用**：
```python
DOWNLOADER = 'crawlo.downloader.cloakbrowser_downloader.CloakBrowserDownloader'
CLOAKBROWSER_HEADLESS = True
CLOAKBROWSER_BLOCK_RESOURCES = ['image', 'font', 'media']
```

**高对抗站点**（Cloudflare / reCAPTCHA）：
```python
CLOAKBROWSER_HEADLESS = False # 有头模式
CLOAKBROWSER_HUMANIZE = True # 类人行为
CLOAKBROWSER_GEOIP = True # 时区自动匹配
CLOAKBROWSER_PROXY = 'socks5://user:pass@proxy:1080'
```

### 核心参数

标注“回退 `BROWSER_*`”的键未设置时读取同名 `BROWSER_*` 通用配置（见第 4 节）。

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `CLOAKBROWSER_HEADLESS` | `True`（回退 `BROWSER_HEADLESS`） | 无头模式。高强度站点建议 `False` |
| `CLOAKBROWSER_HUMANIZE` | `False`（回退 `BROWSER_HUMANIZE`） | 类人行为模拟（鼠标/键盘/滚动） |
| `CLOAKBROWSER_HUMAN_PRESET` | `"default"` | 预设：`"default"` / `"fast"` / `"slow"` |
| `CLOAKBROWSER_GEOIP` | `False` | 从代理 IP 自动检测时区和语言 |
| `CLOAKBROWSER_STEALTH_ARGS` | `True` | 启用默认隐身参数 |
| `CLOAKBROWSER_FINGERPRINT` | `None` | 固定指纹种子（int/str），用于会话持久化 |
| `CLOAKBROWSER_PROXY` | `None`（回退 `BROWSER_PROXY`） | 代理地址，支持 HTTP/SOCKS5。只作用于 CloakBrowser；Playwright 用 `PLAYWRIGHT_PROXY`，Camoufox 用 `CAMOUFOX_PROXY` <!-- doc-keys: ignore --> |
| `CLOAKBROWSER_TIMEOUT` | `30000`（回退 `BROWSER_TIMEOUT`） | 总超时（毫秒） |
| `CLOAKBROWSER_MAX_PAGES` | `10`（回退 `BROWSER_MAX_PAGES`） | 最大标签页数 |
| `CLOAKBROWSER_BLOCK_RESOURCES` | `["image","font","media"]`（回退 `BROWSER_BLOCK_RESOURCES`） | 屏蔽的资源类型 |
| `CLOAKBROWSER_AUTO_SCROLL` | `False`（回退 `BROWSER_AUTO_SCROLL`） | 自动滚动 |
| `CLOAKBROWSER_WAIT_STRATEGY` | `"auto"`（回退 `BROWSER_WAIT_STRATEGY`） | 等待策略：`auto` / `networkidle` / `domcontentloaded` |
| `CLOAKBROWSER_PERSISTENT_CONTEXT` | `False` | 使用持久化浏览器上下文 |
| `CLOAKBROWSER_USER_DATA_DIR` | `None` | 持久化数据目录 |

> 完整配置项和示例详见 [CloakBrowser 使用指南](../cloakbrowser-guide.md)。

---

## 6. 数据存储 (Pipeline) 配置

> 管道的写法、执行顺序、`DropItem` 与全部内置管道清单见 [Item 与管道](../items-pipelines.md)。

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `PIPELINES` | `{}` | 启用的管道列表。键为管道类路径，值为优先级数字（小的先执行，`None` 表示禁用）。 |

**MySQL 配置（MySQLPipeline，依赖 `pip install crawlo[database]`）：**

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `MYSQL_HOST` | `"localhost"` | 数据库地址。 |
| `MYSQL_PORT` | `3306` | 端口。 |
| `MYSQL_DB` | `"crawlo_db"` | 数据库名。 |
| `MYSQL_TABLE` | `"{spider_name}_items"` | 表名。 |
| `MYSQL_BATCH_SIZE` | `500` | 批量插入数据量。 |

> **MySQL 8 认证方式**：MySQL 8 默认的 `caching_sha2_password` 在**未启用 TLS** 的连接上需要取服务器公钥，
> asyncmy 默认不允许，会报 `(2061, 'Public key retrieval is not allowed over an insecure connection ...')`。
> `MySQLPipeline` 目前没有传递 `ssl` 等额外连接参数的配置项，请为爬虫单独建一个使用 `mysql_native_password` 的用户：
>
> ```sql
> CREATE USER 'crawler'@'%' IDENTIFIED WITH mysql_native_password BY '<密码>';
> GRANT ALL ON crawlo_db.* TO 'crawler'@'%';
> -- 已有用户：ALTER USER 'crawler'@'%' IDENTIFIED WITH mysql_native_password BY '<密码>';
> ```
>
> MySQL 8.4 起 `mysql_native_password` 插件默认不加载，需要在服务端配置 `mysql_native_password=ON`（9.0 起已移除该插件）。

**SQLite 配置（SQLitePipeline，依赖 `pip install crawlo[sqlite]`）：**

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `SQLITE_PATH` | `"data"` | 数据库文件目录。 |
| `SQLITE_DB` | `"crawlo"` | 数据库文件名（不含 .db）。 |
| `SQLITE_AUTO_UPDATE` | `False` | 启用 `INSERT OR REPLACE`（默认 `INSERT OR IGNORE`）。 |

**PostgreSQL 配置（PostgreSQLPipeline，依赖 `pip install crawlo[postgresql]`）：**

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `PG_HOST` | `"127.0.0.1"` | 数据库地址。 |
| `PG_PORT` | `5432` | 端口。 |
| `PG_DB` | `"crawlo"` | 数据库名。 |
| `PG_TABLE` | `"{spider_name}_items"` | 表名。 |
| `PG_CONFLICT_COLUMNS` | — | **必需**：ON CONFLICT 的冲突列（如 `('id',)`）。 |

**ClickHouse 配置（ClickHousePipeline，依赖 `pip install crawlo[clickhouse]`）：**

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `CLICKHOUSE_HOST` | `"127.0.0.1"` | 地址。 |
| `CLICKHOUSE_PORT` | `8123` | HTTP 端口。 |
| `CLICKHOUSE_DB` | `"crawlo"` | 数据库名。 |
| `CLICKHOUSE_TABLE` | `"{spider_name}_items"` | 表名。 |
| `CLICKHOUSE_USE_BATCH` | `True` | 默认启用批量模式。 |
| `CLICKHOUSE_BATCH_SIZE` | `10000` | 批量大小。 |

**MongoDB 配置（MongoPipeline，依赖 `pip install crawlo[database]`）：**

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `MONGO_URI` | `"mongodb://127.0.0.1:27017"` | 连接字符串。 |
| `MONGO_DB` | `"crawlo_db"` | 数据库名。 |
| `MONGO_COLLECTION` | `"{spider_name}"` | 集合名。 |
| `MONGO_DEDUPLICATE_MODE` | `"upsert"` | `"upsert"`（覆盖）或 `"insert"`（跳过重复）。 |

**Elasticsearch 配置（ElasticsearchPipeline，依赖 `pip install crawlo[elasticsearch]`）：**

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `ELASTICSEARCH_HOSTS` | `['http://127.0.0.1:9200']` | ES 节点列表。 |
| `ELASTICSEARCH_INDEX` | `"{spider_name}"` | 索引名。 |
| `ELASTICSEARCH_USE_BATCH` | `True` | 默认启用批量模式。 |
| `ELASTICSEARCH_BATCH_SIZE` | `500` | 批量大小。 |

**HBase 配置（HBasePipeline，依赖 `pip install crawlo[hbase]`）：**

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `HBASE_HOST` | `"127.0.0.1"` | Thrift 服务地址。 |
| `HBASE_PORT` | `9090` | Thrift 端口。 |
| `HBASE_TABLE` | `"{spider_name}_data"` | 表名。 |
| `HBASE_COLUMN_FAMILY` | `"cf"` | 列族名。 |

**通用冲突策略（SQL 类型 Pipeline 共享）：**

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `{PREFIX}_UPDATE_COLUMNS` | `()` | UPSERT 时指定更新字段。 |
| `{PREFIX}_AUTO_UPDATE` | `False` | 是否覆盖整行（REPLACE INTO）。 |
| `{PREFIX}_INSERT_IGNORE` | MySQL / SQLite：`True`；PostgreSQL：`False` | 是否忽略重复（INSERT IGNORE / ON CONFLICT DO NOTHING）。 |

---

## 7. 通知系统配置

开启后可在抓取完成或出错时发送通知。

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `NOTIFICATION_ENABLED` | `False` | 是否全局开启通知系统。 |
| `NOTIFICATION_CHANNELS` | `[]` | 启用的渠道列表：`feishu`, `dingtalk`, `email`, `wecom`, `sms`。 |

---

## 8. 定时任务配置

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `CRON_ENABLED` | `False` | 是否开启内置定时任务调度器。 |
| `CRON_JOBS` | 示例任务 | 任务列表。支持 Cron 表达式。 |

1.8 起定时任务配置使用 `CRON_` 前缀（与请求调度器的 `SCHEDULER_*` 区分）；旧名 `SCHEDULER_ENABLED`、
`SCHEDULER_JOBS` 等作为别名继续生效并告警，计划 2.0 删除。

---

## 9. 调度策略配置

调度策略控制请求的出队顺序，影响爬虫是"先详后列"还是"先列后详"。

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `DEPTH_PRIORITY` | `1` | 深度优先级调整系数，控制优先级如何随请求深度变化。 |

**配置值含义**：

| 配置值 | 策略 | 效果 | 适用场景 |
|--------|------|------|---------|
| `1`（默认） | 深度优先 | 深度越深优先级越高 → 详情页先出队 | 列表→详情型爬虫，解决"先列后详"问题 |
| `-1` | 广度优先 | 深度越深优先级越低 → 列表页先出队 | 逐层抓取，确保层级完整 |
| `0` | 不调整 | 不按深度调整优先级 | 完全自定义优先级 |

**示例**：

```python
# settings.py

# 深度优先（详情页优先出队，解决"先列后详"问题）—— 默认值
DEPTH_PRIORITY = 1

# 广度优先（列表页优先出队，同层级先处理完）
DEPTH_PRIORITY = -1

# 不按深度调整优先级
DEPTH_PRIORITY = 0
```

**原理说明**：

Crawlo 使用优先级队列（min-heap），内部 priority 值越小越先出队。用户设置 `priority` 时数值越大越优先，框架自动取反存储。

```
优先级计算公式：内部 priority = -用户priority - depth × DEPTH_PRIORITY

示例（DEPTH_PRIORITY = 1，用户 priority = 0）：
 列表页 (depth=1) → 内部 priority = 0 - 1×1 = -1
 详情页 (depth=2) → 内部 priority = 0 - 2×1 = -2
 -2 < -1 → 详情页先出队（深度优先）
```

> **注意**：`depth` 由框架自动传播，无需在 Spider 中手动设置。`start_requests` 的 depth 默认为 1，Spider 回调产生的子请求 depth 自动为 `parent.depth + 1`。

---

## 10. 监控与日志配置

### 10.1 间隔日志监控（LogIntervalExtension）

Crawlo 默认启用间隔日志监控，每 60 秒输出一次爬虫运行状态，包括抓取页数、Item 数量、队列大小和背压状态。

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `LOG_INTERVAL` | `60` | 间隔日志的输出频率（秒）。生产环境建议 60 秒，调试时可设置为 10 秒。 |

**示例**：
```python
# 生产环境（默认）
LOG_INTERVAL = 60 # 每分钟输出一次监控日志

# 调试环境
LOG_INTERVAL = 10 # 每 10 秒输出一次监控日志
```

**日志输出示例**：
```
2026-04-18 22:39:11 - Crawled 82 pages (at 82 pages/10s), Got 31 items (at 31 items/10s), Queue: 166 pending, BP: off (6%)
2026-04-18 22:39:21 - Crawled 152 pages (at 70 pages/10s), Got 66 items (at 35 items/10s), Queue: 131 pending, BP: off (4%)
```

**智能检测**：
- ✅ 爬虫运行时：按 LOG_INTERVAL 间隔正常输出监控日志
- ✅ 爬虫空闲时：自动跳过，不输出无意义的日志
- ✅ 定时任务模式：正常工作，不受 `CRON_ENABLED` 影响

---

## 11. 自适应选择器配置

| 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `ADAPTIVE_STORAGE_BACKEND` | `"sqlite"` | 元素指纹存储后端。`sqlite` 或 `redis`。 |
| `ADAPTIVE_SIMILARITY_THRESHOLD` | `30.0` | 相似度阈值（0-100）。低于该分数的匹配将不予采纳。 |

---

## 小贴士
- **优先加载顺序**：项目中的 `settings.py` 会覆盖框架默认配置。
- **命令行覆盖**：可以使用 `crawlo run myspider -s CONCURRENCY=20` 这种方式临时修改配置。
- **配置优先级**（低 → 高）：框架默认配置 < 项目 `settings.py` < 命令行（`-s` / `--concurrency` 等） < 爬虫类的 `custom_settings` < 运行时 `crawl(settings=...)`。命令行不会覆盖 `custom_settings` 中的同名键。

## 配置校验（1.7.5+）

启动爬虫时框架会检查最终生效的配置：

- **类型**：按默认值推断期望类型，例如 `CONCURRENCY = "abc"` 会被报告。框架本就支持的写法不算错误：
  整数写成字符串 `"16"`（环境变量注入）、列表写成逗号分隔字符串、布尔写成 `"true"` / `1`。
- **疑似拼写错误**：与已知配置名高度相似的未知键会提示，如 `CONCURENCY` → `CONCURRENCY`。
  你自己定义的业务配置键（与框架配置名不相似）不会被报告。
- **无效配置**：设置了框架从不读取的配置项会提示，并在有替代项时给出替代项（如 `DOWNLOAD_RETRY_TIMES` → `MAX_RETRY_TIMES`）。

```python
# settings.py
SETTINGS_VALIDATION = 'warn'    # 默认：只记录警告
# SETTINGS_VALIDATION = 'strict'  # 发现问题即抛出 ConfigValidationError，建议在 CI 中使用
# SETTINGS_VALIDATION = 'off'     # 关闭
```
