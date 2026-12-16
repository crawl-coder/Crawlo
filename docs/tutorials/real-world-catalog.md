# 实战教程：整站抓取 Cookbook（real_world_catalog）

> 完整可运行示例：[examples/real_world_catalog/](https://github.com/crawl-coder/Crawlo/blob/develop/examples/real_world_catalog/)
> 覆盖：列表页 → 分页 → 详情页 → 去重 → 存储（JSONL / MySQL）→ 监控告警 → 分布式。
> 本地演示站点由 `demo_server.py` 提供，无需外网即可跑通全流程。

## 1. 项目结构

```text
examples/real_world_catalog/
├── crawlo.cfg                     # 项目配置入口（settings 模块路径）
├── run.py                         # 启动入口（--distributed 切换分布式模式）
├── demo_server.py                 # 本地 mock 目录站（分页列表 + 详情页）
├── docker-compose.yml             # MySQL + Redis（可选，用于存储 / 分布式验证）
└── real_world_catalog/
    ├── settings.py                # 单机 / 分布式配置（环境变量切换）
    ├── items.py                   # CatalogItem 数据模型
    ├── pipelines.py               # JSONL 存储管道（开箱即用）
    └── spiders/catalog_spider.py  # 整站抓取 Spider
```

## 2. 快速开始（单机）

```bash
cd examples/real_world_catalog
python demo_server.py --port 9000   # 终端 1：起 mock 站
python run.py                       # 终端 2：跑爬虫
```

输出落在 `real_world_catalog/output/catalog.jsonl`（`CATALOG_OUTPUT_PATH` 可改），包含 url / title / price /
category / description / sku / in_stock 七个字段。

示例的 settings.py 单机时用 `CrawloConfig.auto(...)` 生成配置（`RUN_MODE='auto'`）：本机 Redis 可达时使用 Redis ZSET 队列与
Redis 去重，否则使用内存队列与 `MemoryFilter`；`--distributed` 时改用 `CrawloConfig.distributed(...)`（见第 7 节）。

## 3. Spider 逐节讲解

### 3.1 起始请求（运行时构建）

```python
def __init__(self, *args, **kwargs):
    super().__init__(*args, **kwargs)
    base_url = os.environ.get("CATALOG_BASE_URL", "http://127.0.0.1:9000")
    self.start_urls = [f"{base_url}/catalog?page=1"]
```

**注意**：`start_urls` 必须在 `__init__` 里构建，不要在类体里用
`os.environ` 拼——类定义在 import 时执行，此时环境变量可能还没设置。

### 3.2 列表页解析 + 分页

```python
def parse(self, response):
    for href in response.css("a.product-link::attr(href)").getall():
        yield Request(url=response.urljoin(href), callback=self.parse_detail, meta={...})

    next_href = response.css(
        "a.pagination-link.next::attr(href)",
        adaptive=True,  # 自适应选择器：网站改版自动自愈
        identifier="catalog_next_page",
    ).get()
    if next_href and page < max_pages:
        yield Request(url=response.urljoin(next_href), callback=self.parse, meta={"page": page + 1})
```

要点：
- `response.css(..., adaptive=True)`：自适应选择器会在选择器失效时用指纹 + 相似度自动重新定位，
  适合"网站随时改版"的整站抓取（见[自适应选择器](../guides/adaptive-selector.md)）；
- 分页深度用 `MAX_PAGES` 限制（`custom_settings`），防止失控深爬；
- `dont_filter=False`（默认）让下一页链接正常参与去重。
- 回调产出的子请求不受队列上限阻塞，depth 由框架自动设为父请求 + 1，见[请求生命周期](../concepts/request-lifecycle.md)。

### 3.3 详情页解析

详情页把列表页摘要（`meta` 透传）与详情字段合并成 `CatalogItem`：

```python
def parse_detail(self, response):
    summary = response.meta.get("listing_summary") or {}
    return CatalogItem(
        url=response.url,
        title=response.css("h1.product-title::text").get("").strip() or summary.get("title", ""),
        price=response.css(".product-price::text").get("").strip() or summary.get("price", ""),
        category=summary.get("category", ""),
        description=response.css(".product-description::text").get("").strip(),
        sku=response.css(".product-sku::text").get("").strip(),
        in_stock=response.css(".stock-status.in-stock").get() is not None,
    )
```

## 4. 去重

去重由框架自带，无需额外代码：

- Redis 不可达：`MemoryFilter`（进程内）；
- Redis 可达：`AioRedisFilter`（指纹存在 Redis SET `dedup:request` 中，跨运行去重，重启不重抓）；
- 列表页 / 详情页的重复请求在入队时被过滤，统计中可见 `filtered_count` 等计数。

## 5. 存储

### 5.1 JSONL（开箱即用）

`pipelines.py` 的 `JsonlCatalogPipeline` 把每个 item 写一行 JSON。
路径由 `CATALOG_OUTPUT_PATH` 控制。

### 5.2 MySQL（可选）

```bash
docker compose up -d mysql                # 起 MySQL
CRAWLO_MYSQL_ENABLED=1 python run.py      # 启用 MySQL 管道
```

启用后 `settings.py` 会把 `crawlo.pipelines.MySQLPipeline`（批量插入，
`MYSQL_BATCH_SIZE=100`）追加到管道链，写入 `catalog_items` 表。
`MySQLPipeline` **不会自动建表**（表不存在时只记录 `Table not found` 警告），首次运行前先建表：

```sql
CREATE TABLE IF NOT EXISTS catalog_items (
    id BIGINT AUTO_INCREMENT PRIMARY KEY,
    url VARCHAR(1024) NOT NULL,
    title VARCHAR(512),
    price VARCHAR(64),
    category VARCHAR(128),
    description TEXT,
    sku VARCHAR(128),
    in_stock TINYINT(1),
    UNIQUE KEY uk_url (url(255))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

## 6. 监控与告警

`settings.py` 内置：

- `HealthCheckExtension`：健康检查（`HEALTH_CHECK_INTERVAL`）；
- `LogStats`：结束时汇总统计；
- 通知系统：配置 `NOTIFICATION_ENABLED = True` + 钉钉 / 飞书 / 企业微信
  webhook 后，爬虫状态 / 告警自动推送（见[通知指南](../guides/notification-guide.md)）。

`EXTENSIONS` 与默认扩展合并，默认的 `LogIntervalExtension` 仍会每 `LOG_INTERVAL` 秒（默认 60）输出一次进度。

运行结束的统计示例（1.7.5 起键名不带 `crawlo:` 前缀）：

```text
'items_per_minute': 552.32,
'filter/duplicate_rps': ...,
'download_error/ConnectError': 0,
```

## 7. 分布式模式

```bash
docker compose up -d redis      # 起 Redis
python run.py --distributed     # 终端 1
python run.py --distributed     # 终端 2+：更多 Worker
```

`--distributed` 让 settings.py 改用 `CrawloConfig.distributed(project_name="real_world_catalog", concurrency=8,
download_delay=0.2)`，得到 `RUN_MODE='distributed'`、`QUEUE_TYPE='redis_stream'` 与 Redis 去重，启用集群组件
（`ClusterNode`：注册心跳、种子锁、ACK、故障回收、协调退出）。Redis 地址取环境变量 `REDIS_HOST` / `REDIS_PORT`
（默认 `127.0.0.1:6379`）。

`RUN_MODE='distributed'` 时：

- 只有抢到种子锁（`seed:generator`）的 worker 运行 `start_requests`，其余 worker 只消费队列，可随时加入；
- 任务通过 Redis Stream + 消费组分发，处理成功后 XACK，下载失败 NACK 重新投递，超过
  `STREAM_DELIVERY_COUNT_LIMIT`（默认 5）次进死信；
- worker 崩溃后，其未确认的消息由 leader 的 failover、其他 worker 的空闲扫描或下次启动的孤儿回收重新入队；
- leader 确认种子耗尽、队列为空、所有 worker 空闲后协调整个集群退出。

详见[分布式 Worker 生命周期](../concepts/distributed-worker-lifecycle.md)与
[分布式可靠性与故障恢复](../concepts/distributed-reliability.md)。

## 8. 真实站点适配清单

把示例改造成真实项目时，逐项替换：

| 位置 | 替换为 |
|---|---|
| `demo_server.py` | 真实目标站（或保留作测试） |
| `CATALOG_BASE_URL` | 真实站点入口 |
| 列表 / 详情 CSS 选择器 | 目标站真实选择器（用 `crawlo shell <url>` 交互调试） |
| `MAX_PAGES` | 真实页数上限或无限 |
| `JsonlCatalogPipeline` | MySQL / Mongo / ES 管道 |
| 通知配置 | 真实 webhook / 密钥 |

## 9. 验收

仓库自带集成测试 `tests/integration/test_real_world_catalog_example.py`：
自起 mock 站 → 全流程爬取 → 断言 6 条 item 字段完整、无重复写入。
