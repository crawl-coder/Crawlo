# 配置指南

本页讲两件事：配置怎么生效，以及"想做某件事该改哪个配置"。每个配置项的默认值、类型、可选值与说明见
自动生成的[配置参考](../../reference/settings.md)（顶部有常用配置索引），三种运行模式的区别见[运行模式详解](run-modes.md)。

## 配置怎么生效

### 来源与优先级

同一个配置项出现在多处时，按下表从低到高覆盖（以 `crawlo/project.py` 与 `crawlo run` 的实现为准）：

| 优先级（低 → 高） | 写在哪里 | 说明 |
|---|---|---|
| 1. 框架默认值 | `crawlo/settings/default_settings.py` | 由 schema 生成，见[配置参考](../../reference/settings.md) |
| 2. 运行模式预设 | `RUN_MODE` / `crawlo run --mode` | 只决定未显式写出的 `QUEUE_TYPE` / `FILTER_CLASS` / `DEFAULT_DEDUP_PIPELINE`；预设中的其他键只在没有框架默认值时补上，所以 `RUN_MODE = 'distributed'` 不会改变 `CONCURRENCY` |
| 3. 项目 `settings.py` | `crawlo.cfg` 指定的模块 | 也可用环境变量 `CRAWLO_SETTINGS_MODULE` 指定 |
| 4. 命令行 | `crawlo run` 的 `-s KEY=VALUE`、`--concurrency`、`-L`、`--no-stats`、`--mode` | 覆盖 settings.py；`-s` 的值按 Python 字面量解析（`1.5` / `True` / `[1, 2]`），其余为字符串 |
| 5. 爬虫 `custom_settings` | Spider 类属性 | 命令行**不会**覆盖这里的同名键 |
| 6. 运行时参数 | `CrawlerProcess().crawl(Spider, settings={...})` | 最高 |

```python
# settings.py
CONCURRENCY = 10
DOWNLOAD_DELAY = 0.2

# spiders/s.py
class S(Spider):
    name = 's'
    custom_settings = {'CONCURRENCY': 16}
```

`crawlo run s --concurrency 32 -s DOWNLOAD_DELAY=1.5` 的结果是 `CONCURRENCY=16`（`custom_settings` 优先于命令行）、
`DOWNLOAD_DELAY=1.5`（命令行优先于 settings.py）；脚本中 `await CrawlerProcess().crawl(S, settings={'CONCURRENCY': 24})`
得到 24。需要从命令行调整的配置项，不要写进 `custom_settings`。

单个请求的代理、超时、是否走浏览器等通过 `Request` 的参数或 `meta` 控制，不属于配置层级。

### 环境变量

环境变量不能直接覆盖任意配置项，只有以下几个：

| 环境变量 | 作用 |
|---|---|
| `CRAWLO_MODE` / `CRAWLO_PROJECT_NAME` / `CRAWLO_CONCURRENCY` | 作为 `RUN_MODE` / `PROJECT_NAME` / `CONCURRENCY` 的**框架默认值**（优先级 1）：settings.py 写了同名键就以 settings.py 为准。配置参考"默认值"列标注"环境变量可覆盖"的即这几项 |
| `CRAWLO_SETTINGS_MODULE` | 指定 settings 模块，不再查找 `crawlo.cfg` |
| `CRAWLO_REDIS_URL` | `crawlo` 运维命令（`cluster`、`dead-letter` 等）与 `crawlo run` 启动前 Redis 检查使用的地址 |
| `CRAWLO_REDIS_HOST` / `_PORT` / `_PASSWORD` / `_DB`、`CRAWLO_LOG_LEVEL` | 只有 `CrawloConfig.from_env()` 读取（见下节） |

其他配置想从环境变量取值时，在 settings.py 中自己读取，例如 `MYSQL_PASSWORD = os.environ.get('MYSQL_PASSWORD', '')`。

### `CrawloConfig` 工厂

项目模板的 settings.py 开头用工厂生成一组按运行模式搭配好的配置，再写入模块命名空间：

```python
from crawlo.core.config import CrawloConfig

config = CrawloConfig.auto(
    project_name='myproject',
    concurrency=16,          # 其余关键字参数转为大写配置键：concurrency → CONCURRENCY
    download_delay=1.0,
    redis_host='127.0.0.1',
    redis_port=6379,
)
locals().update(config.to_dict())
# 之后写的配置会覆盖工厂给出的值
```

| 工厂 | `RUN_MODE` / `QUEUE_TYPE` | 去重组件 | 专有参数 |
|---|---|---|---|
| `standalone(project_name, **kw)` | `standalone` / `memory` | `MemoryFilter` + `MemoryDedupPipeline` | — |
| `auto(project_name, **kw)` | `auto` / `auto` | 加载配置时探测 Redis：可达则 `AioRedisFilter` + `RedisDedupPipeline` 并生成 `REDIS_URL`，否则内存组件 | `redis_host` / `redis_port` / `redis_password` / `redis_db` / `redis_username` |
| `distributed(project_name, **kw)` | `distributed` / `redis_stream` | `AioRedisFilter` + `RedisDedupPipeline`；另预设 `CONCURRENCY=16`、`MAX_RUNNING_SPIDERS=10` | 同上，外加 `sentinel_urls` / `sentinel_service`；总是生成 `REDIS_URL` |
| `from_env(default_mode)` | 按 `CRAWLO_MODE` 选择上面三者之一 | 同所选模式 | 读取上节表中的 `CRAWLO_*` |

- 结果都包含一组基础值（`CONCURRENCY=8`、`DOWNLOAD_DELAY=0.5`、`LOG_LEVEL='INFO'` 等，与框架默认值相同）。
- 创建时即校验，非法值直接抛 `ValueError`（如 `concurrency=0` → "CONCURRENCY 必须是正整数"）。
- 工厂生成了 `REDIS_URL` 时框架连接 Redis 以它为准，在 `locals().update()` 之后再改 `REDIS_HOST` 不会生效，
  请改工厂参数或直接设置 `REDIS_URL`。

### 配置校验

爬虫启动时框架校验最终生效的配置，由 `SETTINGS_VALIDATION` 控制：`'warn'`（默认，记录警告）、
`'strict'`（发现问题即抛 `ConfigValidationError`，建议在 CI 中使用）、`'off'`。检查内容：

- **类型与取值范围**：如 `CONCURRENCY = 'abc'`、`CONCURRENCY = 0`、`LOG_LEVEL` 不在可选值中。框架本就支持的写法不算错误：
  整数写成 `"16"`、列表写成逗号分隔字符串、布尔写成 `"true"`。
- **疑似拼写错误**：与已知配置名高度相似的未知键，如 `CONCURENCY` → "是否想写 CONCURRENCY？"。<!-- doc-keys: ignore -->
  你自己定义、与框架配置名不相似的业务键不会被报告。
- **不生效 / 已弃用的配置**：给出替代项，如 `DOWNLOAD_RETRY_TIMES` → "请改用 MAX_RETRY_TIMES"；弃用键另发 `DeprecationWarning`。
  完整清单见[配置参考 · 附录](../../reference/settings.md#附录已弃用与不生效的配置)。

```text
WARNING: [配置校验] 未知配置项 CONCURENCY，是否想写 CONCURRENCY？
WARNING: [配置校验] DOWNLOAD_RETRY_TIMES 当前不会被框架读取，设置无效，请改用 MAX_RETRY_TIMES
```

### 查看最终生效的配置

没有单独的"打印配置"命令，可用以下方式确认：

```python
# 爬虫中：包含命令行、custom_settings 与运行时参数在内的最终值
class S(Spider):
    def start_requests(self):
        self.logger.info('CONCURRENCY=%s', self.crawler.settings.get('CONCURRENCY'))
        ...
```

```bash
# 项目目录下：settings.py + 运行模式预设（不含命令行与 custom_settings）
python -c "from crawlo.project import get_settings; s = get_settings(); print(s.get('QUEUE_TYPE'), s.get('FILTER_CLASS'))"
```

## 按需求速查

只列要改的配置与常见取值，细节见右列链接。"参考"指[配置参考](../../reference/settings.md)中对应的行。

| 需求 | 要改的配置（常见取值） | 详见 |
|---|---|---|
| 抓得更快 | `CONCURRENCY`（16–32）、`DOWNLOAD_DELAY`（调小，如 `0.1`） | [参考](../../reference/settings.md#concurrency)、[并发模型](../../concepts/concurrency.md) |
| 对目标站更礼貌 | `DOWNLOAD_DELAY`（如 `2.0`）、`RANDOMNESS` / `RANDOM_RANGE`（随机抖动）、调小 `CONCURRENCY` | [参考](../../reference/settings.md#download_delay) |
| 每个域名不同延迟 | `DOWNLOAD_DELAY_OVERRIDES = {'example.com': 2.0, '*.cdn.example.com': 0}` | [参考](../../reference/settings.md#download_delay_overrides)、[并发模型](../../concepts/concurrency.md) |
| 超时与重试 | `DOWNLOAD_TIMEOUT`（秒）、`MAX_RETRY_TIMES`、`RETRY_HTTP_CODES` | [参考 · 重试配置](../../reference/settings.md#32-重试配置)、[错误处理](../../concepts/error-handling.md) |
| 换下载器 | `DOWNLOADER`（默认混合下载器；可填 `'aiohttp'` / `'httpx'` / `'curl_cffi'` 等短名或类路径），或只换混合下载器内的 `HYBRID_DEFAULT_PROTOCOL_DOWNLOADER` | [下载器指南](../downloader-guide.md)、[参考](../../reference/settings.md#downloader) |
| 用浏览器渲染 | `DYNAMIC_RENDER_DOMAINS` / `DYNAMIC_RENDER_URL_PATTERNS`；`HYBRID_DEFAULT_DYNAMIC_DOWNLOADER`（`'playwright'` / `'cloakbrowser'` / `'camoufox'` / `'drissionpage'`）；`BROWSER_HEADLESS` | [下载器指南 · 混合下载器](../downloader-guide.md#混合下载器-hybriddownloader)、[CloakBrowser](../cloakbrowser-guide.md) |
| HTTP/2 | `DOWNLOAD_HTTP2 = True` | [下载器指南](../downloader-guide.md#下载器能力表与-http2) |
| 绕过 Cloudflare | `MIDDLEWARES` 加入 `'crawlo.middleware.CloudflareBypassMiddleware': 355` | [Cloudflare 绕过](../cloudflare-bypass.md) |
| 用代理 | `MIDDLEWARES` 加入 `'crawlo.middleware.ProxyMiddleware': 500`，再设 `PROXY_LIST` 或 `PROXY_API_URL` | [代理指南](../proxy-guide.md) |
| 改 UA / 请求头 | `USER_AGENT`、`DEFAULT_REQUEST_HEADERS`、`USER_AGENT_ROTATION = True` | [参考 · 请求头](../../reference/settings.md#71-请求头)、[中间件参考](../../concepts/middleware-reference.md) |
| 跨运行去重 / 每次重新抓 | Redis 去重（`auto` 下 Redis 可达、`distributed`）的指纹跨运行保留；每次重新抓：`crawlo run <spider> --mode standalone`（内存去重），或用 `REDIS_TTL` 让指纹按时过期 | [去重与队列](../dedup-queue.md#4-跨运行去重什么时候会抓到-0-条) |
| 关闭数据项去重 | `DEFAULT_DEDUP_PIPELINE = None` | [Item 与管道](../items-pipelines.md#数据项去重默认启用) |
| 中断后续爬 | `CHECKPOINT_ENABLED = True`（Ctrl+C 时也保存：`CHECKPOINT_SAVE_ON_SIGNAL = True`）；从头开始：`crawlo run <spider> --fresh` | [检查点](../../concepts/checkpoint-guide.md) |
| 深度 / 广度优先 | `DEPTH_PRIORITY`（`1` 详情页优先，`-1` 列表页优先，`0` 不调整） | [参考](../../reference/settings.md#depth_priority)、[FAQ](../../faq/configuration.md#如何实现深度优先广度优先) |
| 分布式多 worker | `RUN_MODE = 'distributed'` 或 `CrawloConfig.distributed(...)`，配置 `REDIS_URL` / `REDIS_HOST` | [运行模式](run-modes.md)、[分布式部署](../distributed-deployment.md) |
| 存 JSON Lines / CSV | `PIPELINES = {'crawlo.pipelines.JsonLinesPipeline': 300}` + `JSON_FILE`；CSV 用 `crawlo.pipelines.CsvPipeline` | [Item 与管道 · 内置管道](../items-pipelines.md#内置管道) |
| 存 MySQL 等数据库 | `PIPELINES` 加入 `'crawlo.pipelines.MySQLPipeline'` 等，填写 `MYSQL_*` 连接配置 | [Item 与管道 · 数据库](../items-pipelines.md#数据库)、[参考 · MySQL](../../reference/settings.md#62-mysql) |
| 调整日志 | `LOG_LEVEL`（命令行 `-L DEBUG`）、`LOG_FILE`、`LOG_LEVELS`（按模块）、`LOG_INTERVAL`（统计日志间隔） | [参考 · 日志](../../reference/settings.md#92-日志) |
| 运行中统计给部署平台 / 监控 | `STATS_BACKEND = 'redis'`（运行中按 `STATS_REDIS_FLUSH_INTERVAL` 写入 `STATS_REDIS_KEY`）或 `'prometheus'`（`PROMETHEUS_METRICS_PORT`）；结束时的统计记录：`STATS_RECORD_DIR`（`crawlo run` 默认写到项目 `logs/stats`，`crawlo stats` 查看） | [Prometheus 集成](../prometheus-integration.md)、[统计字段](../../reference/stats-fields.md) |
| 完成 / 出错时通知 | `NOTIFICATION_ENABLED = True`、`NOTIFICATION_CHANNELS` | [通知指南](../notification-guide.md) |
| 定时运行 | `CRON_ENABLED = True`、`CRON_JOBS` | [定时任务](../scheduling/scheduler.md) |
| 自适应选择器 | `ADAPTIVE_STORAGE_BACKEND`、`ADAPTIVE_SIMILARITY_THRESHOLD` | [自适应选择器](../adaptive-selector.md) |
