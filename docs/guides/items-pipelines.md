# Item 与管道

爬虫回调产出的数据（`Item` 或 `dict`）会依次交给已启用的**管道**（Pipeline）处理：清洗、校验、去重、落盘或入库。本页介绍如何定义 Item、编写和启用管道，以及内置管道清单。

```text
回调 yield Item / dict
  → 数据项去重管道（DEFAULT_DEDUP_PIPELINE，自动插在最前，优先级 1）
  → PIPELINES 中的管道（按优先级数字从小到大）
  → 走完全部管道：item_successful_count +1
```

某个管道抛出 `DropItem` 时，这条数据不再进入后续管道，计入 `item_discard_count`；抛出其他异常时计入 `item_error_count`，同样不进入后续管道，爬虫继续运行。统计字段见 [运行统计字段说明](../reference/stats-fields.md)。

---

## 定义 Item

```python
from crawlo.items import Item, Field


class ProductItem(Item):
    title = Field(nullable=False, field_type=str, max_length=200)
    price = Field()                       # 可空、不限类型
    url = Field(nullable=False)
    currency = Field(default='CNY')       # 未赋值或赋空值时取默认值
```

`Item` / `Field` 也可以从顶层导入：`from crawlo import Item, Field`。

| `Field` 参数 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `nullable` | `True` | `False` 时赋值为 `None` 或空白字符串会抛 `ValueError` |
| `default` | `None` | 默认值；实例化时自动填入，赋空值时也回落到它。`list` / `dict` / `set` 默认值按实例深拷贝 |
| `field_type` | `None` | 指定后赋值类型不符抛 `TypeError` |
| `max_length` | `None` | 仅对字符串生效，超长抛 `ValueError` |
| `desc` | `""` | 说明文字，不参与校验 |

使用规则（以 `crawlo/items/item.py` 为准）：

```python
item = ProductItem(title='Book 1', url='http://example.com/1')   # 只接受关键字参数
item['price'] = 19.9                    # 读写都用下标
item.get('price')                       # Item 是 MutableMapping，dict 的方法都可用
item.to_dict()                          # {'currency': 'CNY', 'title': 'Book 1', 'url': ..., 'price': 19.9}
item['source'] = 'list-page'            # 未声明的字段：默认允许（只存在于本实例）

item.title                              # AttributeError：不支持属性访问
item.title = 'x'                        # AttributeError：请用 item['title'] = 'x'
```

- **校验只在赋值时发生**：没有赋值的字段不会出现在 Item 中（`'title' in item` 为 `False`），即使声明了 `nullable=False` 也不会报错。
- **禁止未声明字段**：在类上设置 `allow_dynamic = False`，写入未声明字段时抛 `KeyError`。
- **直接产出 dict**：回调 `yield {'title': ..., 'url': ...}` 也可以，框架会把它包装为普通 `Item`（不做字段校验）再交给管道。

---

## 编写管道

管道不要求继承任何基类，只需满足以下接口：

| 方法 | 是否必需 | 同步 / 异步 | 说明 |
| :--- | :--- | :--- | :--- |
| `from_crawler(cls, crawler)` | **必需**（类方法） | 均可 | 创建实例；通过 `crawler.settings` 读取配置。缺少该方法时爬虫启动失败（`PipelineInitError`） |
| `process_item(self, item, spider)` | 必需 | 均可 | 返回 item（可修改后返回）交给下一个管道；丢弃时 `raise DropItem(...)`。**返回 `None` 视为错误**（计入 `item_error_count`） |
| `open_spider(self, spider)` | 可选 | 均可 | 爬虫启动时调用一次，适合打开文件 / 连接 |
| `close_spider(self, spider)` | 可选 | 均可 | 爬虫结束时调用一次，适合刷新缓冲、关闭资源 |

框架以"返回值是否可等待"判断同步还是异步，`def` 与 `async def` 可以混用。有 I/O 的管道建议写成 `async def`，避免阻塞事件循环。

```python
# shop/pipelines.py
import json
from pathlib import Path

from crawlo.items.exceptions import DropItem


class PricePipeline:
    """同步管道：校验并转换价格；缺价格的数据项丢弃"""

    @classmethod
    def from_crawler(cls, crawler):
        return cls()

    def process_item(self, item, spider):
        if not item.get('price'):
            raise DropItem(f"missing price: {item['url']}")
        item['price'] = float(item['price'])
        return item


class SummaryPipeline:
    """异步管道：open_spider / close_spider 管理资源"""

    @classmethod
    def from_crawler(cls, crawler):
        return cls(crawler.settings.get('PROJECT_NAME'))

    def __init__(self, project):
        self.project = project

    async def open_spider(self, spider):
        self.titles = []

    async def process_item(self, item, spider):
        self.titles.append(item['title'])
        return item

    async def close_spider(self, spider):
        out = Path(f'output/{self.project}_summary.json')
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(sorted(self.titles)), encoding='utf-8')
```

- `DropItem` 是 `ItemDiscard` 的别名，两者都在 `crawlo.items.exceptions` 中，用哪个都可以。
- 需要连接池等长期资源、希望关闭时自动清理的管道，可继承 `crawlo.pipelines.ResourceManagedPipeline`（实现 `_initialize_resources` / `_cleanup_resources`），内置的数据库管道都基于它。
- 把管道打包给别人用、在配置里写短名称：见 [插件开发](plugin-development.md)。

---

## 启用管道：`PIPELINES`

```python
# settings.py
PIPELINES = {
    'shop.pipelines.PricePipeline': 100,              # 数字越小越先执行
    'shop.pipelines.SummaryPipeline': 200,
    'crawlo.pipelines.JsonLinesPipeline': 300,
}
```

- 值为非负数字，按从小到大执行；优先级相同只会告警，按配置顺序执行。也可以写成列表（按列表顺序执行）。
- 1.8 起默认不启用任何输出管道（包括 `ConsolePipeline`），没有配置时数据只经过去重管道。
- **合并而非覆盖**：`settings.py` 中的 `PIPELINES` 与框架默认值合并；爬虫 `custom_settings` 中的 `PIPELINES` 再与项目配置合并。要在某个爬虫里关掉项目启用的管道，把它的值设为 `None`（或 `0`）：

```python
from crawlo import Spider


class NotesSpider(Spider):
    name = 'notes'
    custom_settings = {
        'PIPELINES': {
            'shop.pipelines.PricePipeline': None,     # 本爬虫不启用
        },
        'JSON_FILE': 'output/notes.jsonl',
    }
```

启动日志中的 `enabled pipelines:` 会打印最终生效的管道及优先级，可据此核对。

---

## 数据项去重（默认启用）

`DEFAULT_DEDUP_PIPELINE` 指定的去重管道会被自动插到管道链最前面（优先级 1），对**整条数据内容**计算指纹，内容完全相同的数据项抛 `DropItem` 丢弃（计入 `dedup/dropped_count` 与 `item_discard_count`）。它与请求去重（`FILTER_CLASS`）相互独立：URL 不同的两个请求产出了相同内容的数据，仍会被这里丢掉。

**指纹何时登记**（1.8.1 起）：去重管道先只检查指纹，数据通过整条管道链（后面的管道都成功返回）后才登记。数据被后面的管道丢弃（`DropItem`）、写入出错或处理中进程退出时不登记，之后再来的同内容数据仍会被处理，不会因为"上次没写成"而被当作重复。同一进程内同时到达的同内容数据只放行一条；分布式下两个 worker 几乎同时处理同内容数据时两条都可能写入（至少一次），写库请做幂等。1.8.0 及以前在检查时即登记，worker 被 kill -9 后回收重抓的数据会被误丢。直接调用去重管道的 `process_item`（不经管道链）仍立即登记；只改写了 `_add_if_absent` 的自定义去重管道也保持立即登记。

| 场景 | 实际生效的去重管道 |
| :--- | :--- |
| 默认（内存队列） | `crawlo.pipelines.MemoryDedupPipeline`：进程内集合，进程结束即清空 |
| Redis 队列（`QUEUE_TYPE` 为 `redis` / `redis_stream`，或 `auto` 探测到 Redis） | `crawlo.pipelines.RedisDedupPipeline`：指纹存在 Redis（Key `{ns}:dedup:item`），多个 worker 共享、**跨运行保留** |
| 显式设置 `DEFAULT_DEDUP_PIPELINE` | 以显式值为准 |

```python
# settings.py：单机运行也用 Redis 记录数据指纹（重跑时已入库的数据不再重复写入）
DEFAULT_DEDUP_PIPELINE = 'crawlo.pipelines.RedisDedupPipeline'
REDIS_URL = 'redis://127.0.0.1:6379/0'
```

**关闭数据项去重**：设 `DEFAULT_DEDUP_PIPELINE = None`，内置去重管道（`MemoryDedupPipeline` / `RedisDedupPipeline`）随之从 `PIPELINES` 中移除（启动日志 `enabled pipelines:` 可确认）。`settings.py` 与爬虫 `custom_settings` 中写法相同：

```python
DEFAULT_DEDUP_PIPELINE = None
PIPELINES = {
    'crawlo.pipelines.JsonLinesPipeline': 300,
}
```

1.8.0 只设 `DEFAULT_DEDUP_PIPELINE = None` 时 `MemoryDedupPipeline` 会以优先级 400 留在管道链中，需要再在 `PIPELINES` 中把它设为 `None`；这种写法在 1.8.1 起仍然有效。

`RedisDedupPipeline` 的指纹默认一直保留（`REDIS_DEDUP_CLEANUP = True` 时爬虫关闭后删除）。需要全部重新入库时，删除对应的 Redis Key（见 [Redis Key 说明](../concepts/redis-keys.md)）。请求去重与队列的选择见 [去重与队列用法](dedup-queue.md)。

另有两个需要**手动**写进 `PIPELINES` 的去重管道（不会被自动插入或移除）：`BloomDedupPipeline`（布隆过滤器，有误判率，可能误丢未见过的数据）和 `MySQLDedupPipeline`（指纹存 MySQL 表）。

---

## 内置管道

所有内置管道都可以用 `crawlo.pipelines.<类名>` 引用。配置键的完整默认值见 [配置参考 · 数据存储配置](../reference/settings.md#6-数据存储配置)，按需求查找配置见 [配置指南 · 按需求速查](configuration/index.md#按需求速查)。

### 文件与控制台（无额外依赖）

| 管道 | 输出 | 主要配置 |
| :--- | :--- | :--- |
| `JsonLinesPipeline`（别名 `JsonPipeline`） | 每行一个 JSON 对象（`.jsonl`） | `JSON_FILE`、`JSON_ADD_METADATA` |
| `JsonArrayPipeline` | 整个文件是一个 JSON 数组，流式写 `.part` 后原子替换 | `JSON_ARRAY_FILE`、`JSON_ARRAY_MAX_ITEMS` |
| `CsvPipeline` | CSV，列顺序以第一条数据的键为准（缺失列写空，多出的键忽略） | `CSV_FILE`、`CSV_DELIMITER`、`CSV_QUOTECHAR`、`CSV_INCLUDE_HEADERS`、`CSV_USE_BUFFER`、`CSV_BATCH_SIZE` |
| `CsvDictPipeline` | CSV（`csv.DictWriter`），可固定表头 | `CSV_DICT_FILE`、`CSV_FIELDNAMES`、`CSV_EXTRASACTION`，及上面的通用 CSV 配置 |
| `ConsolePipeline` | 每条数据以 INFO 日志打印，适合调试 | — |

文件路径的取值顺序：配置键（如 `JSON_FILE`）→ 爬虫的同名小写属性（如 `json_file = 'output/a.jsonl'`）→ 默认 `output/<爬虫名>_<类型>_<时间戳>.<扩展名>`。目录不存在会自动创建。

JSON Lines 与 CSV 管道在每条数据写入文件（flush 到操作系统）后才把它交给下一个管道，同时到达的数据合并为一次写入；进程被 kill -9 时，已经过管道的数据不会留在内存缓冲里丢失。1.8.1 起 `CSV_USE_BUFFER` / `CSV_BATCH_SIZE` 不再推迟写入（保留兼容，设置不报错）。`JsonArrayPipeline` 的文件在爬虫关闭时才完整（关闭前写在 `.part` 临时文件中），不适合需要承受进程崩溃的场景。

### 数据库

| 管道 | 安装 | 必需 / 主要配置 |
| :--- | :--- | :--- |
| `MySQLPipeline` | `pip install "crawlo[database]"`（asyncmy） | `MYSQL_HOST`、`MYSQL_PORT`、`MYSQL_USER`、`MYSQL_PASSWORD`、`MYSQL_DB`、`MYSQL_TABLE` |
| `PostgreSQLPipeline` | `pip install "crawlo[postgresql]"`（asyncpg） | `PG_HOST`、`PG_PORT`、`PG_USER`、`PG_PASSWORD`、`PG_DB`、`PG_TABLE`；**必须**设置 `PG_CONFLICT_COLUMNS`（或 `PG_INSERT_IGNORE = True`），否则启动报 `PipelineInitError` |
| `SQLitePipeline` | `pip install "crawlo[sqlite]"`（aiosqlite） | `SQLITE_PATH`（目录）、`SQLITE_DB`（文件名，不含 `.db`）、`SQLITE_TABLE` |
| `ClickHousePipeline` | `pip install "crawlo[clickhouse]"` | `CLICKHOUSE_HOST`、`CLICKHOUSE_PORT`（HTTP）、`CLICKHOUSE_USER`、`CLICKHOUSE_PASSWORD`、`CLICKHOUSE_DB`、`CLICKHOUSE_TABLE` |
| `MongoPipeline` | `pip install "crawlo[database]"`（motor / pymongo） | `MONGO_URI`、`MONGO_DB`、`MONGO_COLLECTION`、`MONGO_DEDUPLICATE_MODE` |
| `ElasticsearchPipeline` | `pip install "crawlo[elasticsearch]"` | `ELASTICSEARCH_HOSTS`、`ELASTICSEARCH_INDEX` |
| `HBasePipeline` | `pip install "crawlo[hbase]"`（happybase，经 Thrift） | `HBASE_HOST`、`HBASE_PORT`、`HBASE_TABLE`、`HBASE_COLUMN_FAMILY` |

`pip install "crawlo[db-all]"` 一次装齐全部数据库驱动。缺少驱动时，管道在爬虫启动初始化时报 `ImportError` 并给出安装命令。

SQL 类管道（MySQL / PostgreSQL / SQLite / ClickHouse）的共同点：

- **表需要预先建好**，列名与 Item 字段名一致。框架只检查表是否存在（不存在时打 WARNING），不会自动建表。
- 表名取值顺序：爬虫 `custom_settings` 中的 `MYSQL_TABLE` 等 → 爬虫属性 `mysql_table` 等 → `settings.py` → 默认 `<爬虫名>_items`。
- 写入失败（如表不存在、列不匹配、连接断开）时记 ERROR（含表名与异常，不含数据内容；同一种错误首次及每 100 次记一条），失败的数据项计入 `<前缀>/failed`（如 `sqlite/failed`）。逐条写入（未开启 `*_USE_BATCH`）时可重试的错误先重试，最终失败的数据项被丢弃并同时计入 `item_discard_count`；批量写入时数据项先进缓冲区（此时已计入 `item_successful_count`），整批失败后改为逐条写入，只丢弃写不进去的行，连续失败达到 `*_FALLBACK_THRESHOLD`（默认 10）批后整批丢弃，同样计入 `<前缀>/failed`。数据库里没数据时先看 ERROR 日志与 `<前缀>/failed`。（1.8.1 起；此前逐条写入失败只记 DEBUG、批量整批丢弃不计数。）
- 冲突处理（`*_INSERT_IGNORE` / `*_AUTO_UPDATE` / `*_UPDATE_COLUMNS`）的默认值因管道而异：`*_INSERT_IGNORE` 默认 MySQL / SQLite 为 `True`、PostgreSQL 为 `False`；MySQL 三者同时设置时按 `MYSQL_UPDATE_COLUMNS` > `MYSQL_AUTO_UPDATE` > `MYSQL_INSERT_IGNORE` 生效。批量写入由 `*_USE_BATCH` / `*_BATCH_SIZE` 控制。各键默认值见 [配置参考 · 数据存储配置](../reference/settings.md#6-数据存储配置)。

MySQL 8 默认认证方式 `caching_sha2_password` 在非 TLS 连接上会报 `(2061, 'Public key retrieval is not allowed ...')`，处理方法见 [故障排查 · MySQL 连接失败](../faq/troubleshooting.md#问题-2-mysql-连接失败)。

### 去重

| 管道 | 安装 | 配置 |
| :--- | :--- | :--- |
| `MemoryDedupPipeline` | — | 默认的 `DEFAULT_DEDUP_PIPELINE` |
| `RedisDedupPipeline` | —（redis 为核心依赖） | `REDIS_URL`（优先）或 `REDIS_HOST` / `REDIS_PORT` / `REDIS_DB` / `REDIS_PASSWORD`；`REDIS_DEDUP_CLEANUP` |
| `BloomDedupPipeline` | `pip install "crawlo[bloom]"`（未安装时退化为内存集合） | `BLOOM_FILTER_CAPACITY`、`BLOOM_FILTER_ERROR_RATE` |
| `MySQLDedupPipeline` | `pip install "crawlo[database]"` | 连接复用 `MYSQL_*`；指纹表 `MYSQL_DEDUP_TABLE` |

---

## 完整示例

下面的项目抓取列表页上的商品，经价格校验后写入 JSON Lines、CSV 和 SQLite。

??? example "本地测试站点（4 个列表链接，其中一个是重复商品，Book 3 没有价格）"

    ```text
    site/index.html
      <ul>
        <li class="product"><a href="/item/1.html">Book 1</a></li>
        <li class="product"><a href="/item/2.html">Book 2</a></li>
        <li class="product"><a href="/item/3.html">Book 3</a></li>
        <li class="product"><a href="/item/1.html?ref=dup">Book 1 again</a></li>
      </ul>
    site/item/1.html   <h1>Book 1</h1><span class="price">19.90</span>
    site/item/2.html   <h1>Book 2</h1><span class="price">29.90</span>
    site/item/3.html   <h1>Book 3</h1><span class="price"></span>
    ```

    启动：`python -m http.server 8000 --bind 127.0.0.1 --directory site`

项目结构：`crawlo.cfg`（`[settings]` 下 `default = shop.settings`）、`shop/items.py`（即上文的 `ProductItem`）、`shop/pipelines.py`（即上文的两个管道）以及：

```python
# shop/spiders/products.py
from crawlo import Spider

from shop.items import ProductItem


class ProductsSpider(Spider):
    name = 'products'
    start_urls = ['http://127.0.0.1:8000/index.html']

    def parse(self, response):
        for href in response.css('li.product a::attr(href)').getall():
            yield response.follow(href, callback=self.parse_detail)

    def parse_detail(self, response):
        yield ProductItem(
            title=response.css('h1::text').get(),
            price=response.css('span.price::text').get(),
            url=response.url.split('?')[0],
        )
```

```python
# shop/settings.py
PROJECT_NAME = 'shop'
SPIDER_MODULES = ['shop.spiders']

PIPELINES = {
    'shop.pipelines.PricePipeline': 100,
    'shop.pipelines.SummaryPipeline': 200,
    'crawlo.pipelines.JsonLinesPipeline': 300,
    'crawlo.pipelines.CsvPipeline': 310,
    'crawlo.pipelines.SQLitePipeline': 400,           # 需要 pip install "crawlo[sqlite]"
}

JSON_FILE = 'output/products.jsonl'
CSV_FILE = 'output/products.csv'
SQLITE_PATH = 'output'
SQLITE_DB = 'shop'
SQLITE_TABLE = 'products'
```

先建表，再运行：

```bash
mkdir -p output
sqlite3 output/shop.db "CREATE TABLE products (url TEXT PRIMARY KEY, title TEXT, price REAL, currency TEXT)"
crawlo run products
```

结果：

```text
# 统计（节选）
'dedup/dropped_count': 1,        # Book 1 again 与 Book 1 内容相同，被去重管道丢弃
'item_discard_count': 2,         # 上面 1 条 + Book 3 缺价格被 PricePipeline 丢弃
'item_successful_count': 2,
'sqlite/success': 2,

# output/products.jsonl
{"currency":"CNY","title":"Book 1","price":19.9,"url":"http://127.0.0.1:8000/item/1.html"}
{"currency":"CNY","title":"Book 2","price":29.9,"url":"http://127.0.0.1:8000/item/2.html"}
```

`output/products.csv` 有表头和同样的两行，`output/shop_summary.json` 为 `["Book 1", "Book 2"]`，SQLite 表 `products` 中有两行。

---

## 常见问题

| 现象 | 原因与处理 |
| :--- | :--- |
| `AttributeError: Use item['title'] to access field values` | Item 不支持属性访问，改用 `item['title']` |
| 日志 `... process_item return None is not supported.` | `process_item` 忘了 `return item`；要丢弃请 `raise DropItem(...)` |
| 启动报 `Pipeline init failed, must inherit from BasePipeline or have a from_crawler method` | 管道类缺少 `from_crawler` 类方法 |
| 数据比预期少、`dedup/dropped_count` 不为 0 | 内容完全相同的数据项被数据项去重丢弃；确实需要保留时按上文[关闭数据项去重](#数据项去重默认启用) |
| 用 Redis 去重后，重跑一条数据都没写入 | `RedisDedupPipeline` 的指纹跨运行保留，删除 `{ns}:dedup:item` 后重跑 |
| 数据库里没有数据 | 看 ERROR 日志中的 `Insert failed` / `Fallback insert failed` 与统计 `<前缀>/failed`：通常是表不存在或列名与字段不一致（框架不自动建表） |
| 爬虫里写了 `custom_settings['PIPELINES']`，项目的管道仍然生效 | `PIPELINES` 是合并的；要关闭某个管道把它设为 `None` |

相关页面：[Spider 编写指南](spider-guide.md) · [去重与队列用法](dedup-queue.md) · [错误处理机制](../concepts/error-handling.md) · [配置参考](../reference/settings.md#5-管道配置)
