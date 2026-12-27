# 去重与队列用法

本页说明请求去重怎么工作、怎么让某个请求跳过去重、去重指纹什么时候跨运行保留，以及三种请求队列怎么选。
队列的投递语义、ACK 与回收等细节见[队列后端与投递语义](../concepts/queues.md)，Redis 中的键名见
[Redis Key 说明](../concepts/redis-keys.md)。

---

## 1. 请求去重怎么工作

每个请求在**入队前**由去重过滤器（`FILTER_CLASS`）判重，已见过的请求直接丢弃，不会下载：

- **指纹** = 请求方法 + 规范化 URL + 请求体（MD5）。规范化会排序查询参数、去掉 `#fragment`、统一主机名大小写，
  因此 `/a?b=1&a=2#top` 与 `/a?a=2&b=1` 是同一个请求。
- headers 与 `meta` 默认**不参与**指纹（随机 UA、按请求变化的 Cookie 不会让去重失效）。
- `start_urls` 生成的请求同样经过去重；`dont_filter=True` 的请求跳过判重，指纹也不会被记录。
- 被过滤的请求计入统计 `<过滤器类名>/filtered_count`（如 `MemoryFilter/filtered_count`），
  运行结束时日志打印 `Filtered N duplicate request(s) in total`。

```python
from crawlo import Request, Spider


class SiteSpider(Spider):
    name = 'site'
    start_urls = ['http://127.0.0.1:19420/']

    def parse(self, response):
        for href in response.css('a::attr(href)').getall():
            # 每个详情页都回链首页与 /page/1：重复的链接由去重过滤器拦下，不用自己判断
            yield response.follow(href, callback=self.parse_page)

    def parse_page(self, response):
        yield {'url': response.url, 'title': response.css('h1::text').get()}
        for href in response.css('a::attr(href)').getall():
            yield response.follow(href, callback=self.parse_page)
        # 需要重复抓取的请求显式加 dont_filter=True
        if response.url.endswith('/page/5'):
            yield Request(response.url, callback=self.parse_again, dont_filter=True)

    def parse_again(self, response):
        self.logger.info('re-fetched %s', response.url)
```

站点首页链接 5 个详情页，每个详情页又链接首页和 `/page/1`：这次运行共下载 7 次（首页、5 个详情页、`dont_filter`
的 `/page/5`），过滤 10 个重复请求。

!!! note "中间件改派的请求不去重"
    重定向、重试等由中间件重新调度的请求会被框架强制设为 `dont_filter=True`，不会因为与原请求同指纹而被丢弃。

### 让 header / meta 参与指纹

同一 URL 按语言、地区等返回不同内容时，把对应的 header 或 meta 键加入指纹：

```python
class LangSpider(Spider):
    name = 'lang'
    custom_settings = {'DUPEFILTER_INCLUDE_HEADERS': ['Accept-Language']}

    def start_requests(self):
        url = 'http://127.0.0.1:19420/page/2'
        for lang in ('zh-CN', 'en', 'en'):
            yield Request(url, headers={'Accept-Language': lang}, callback=self.parse)

    def parse(self, response):
        yield {'lang': response.request.headers.get('Accept-Language')}
```

三个请求中 `zh-CN` 与第一个 `en` 被下载，第二个 `en` 被过滤。按 meta 区分用 `DUPEFILTER_INCLUDE_META`
（meta 键名列表）。header 名不区分大小写。

---

## 2. 内置过滤器

| `FILTER_CLASS` | 指纹存放 | 跨运行 | 适用 |
|---|---|---|---|
| `crawlo.filters.MemoryFilter`（默认） | 进程内存 | 否（启用检查点时可随检查点恢复，见第 4 节） | 单进程 |
| `crawlo.filters.MemoryFileFilter` | 内存 + `REQUEST_DIR` 下的 `request_fingerprints.txt` | 是 | 单进程、不想依赖 Redis 的增量抓取 |
| `crawlo.filters.AioRedisFilter` | Redis SET `crawlo:{project}:{spider}:dedup:request` | 是 | 多进程 / 分布式共享去重、增量抓取 |

一般不需要手动设置 `FILTER_CLASS`：运行模式会按实际使用的队列选择过滤器（见第 5 节）。手动设置时写完整的类路径。

**MemoryFilter**

- 容量上限 `MEMORY_FILTER_MAX_CAPACITY`（默认 1000000）：达到上限后只告警一次，不再删除指纹
  （`LEGACY_MEMORY_FILTER_EVICT = True` 恢复 1.7 的随机淘汰，会导致重复抓取）。指纹量更大时改用 Redis 过滤器。

**MemoryFileFilter**

- 必须同时设置 `REQUEST_DIR`（指纹文件目录），否则只在内存中去重、不落盘。启动时读入已有指纹。
- 落盘策略 `FILTER_FSYNC`：`'interval'`（默认，至多每秒 fsync 一次，崩溃最多丢约 1 秒内的新指纹）、
  `'always'`（每条指纹 fsync）、`'close'`（只在关闭时 fsync）。

```bash
crawlo run site --mode standalone \
    -s FILTER_CLASS=crawlo.filters.MemoryFileFilter -s REQUEST_DIR=data/fingerprints
```

第二次执行同一命令时首页即被过滤，不再下载。删除 `data/fingerprints/request_fingerprints.txt` 即可从头抓。

**AioRedisFilter**

- 连接信息与队列共用（`REDIS_URL`，或 `REDIS_HOST` / `REDIS_PORT` 等分项）。
- `REDIS_TTL`（秒，默认 0 = 永不过期）：大于 0 时每次写入新指纹都把整个指纹集合的过期时间重置为该值，
  即"连续 N 秒没有新请求后整体过期"，不是逐条过期。
- **先占位、入队成功后再登记**（1.8.1）：调度器先检查指纹并占位（指纹未登记时写一个短期占位键，worker 之间互斥），
  请求写入队列成功后才登记指纹（SADD）并删除占位。并发产出的同一请求——无论是否在同一个 worker——仍只入队一次。
  worker 在入队前被 kill -9 时不会留下"指纹已登记、请求却不在队列中"的记录（此前父请求被回收重抓、或种子被接手重跑时，
  这类请求会被当作重复过滤而永久漏抓）：占位在租期后自动失效，之后重放的同一请求照常入队；入队与登记之间被杀时，
  同一请求之后会再入队一次（至少一次）。
  租期取心跳超时（`CLUSTER_WORKER_TIMEOUT` − `CLUSTER_HEARTBEAT_INTERVAL`）与 `DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE`
  中较短者的一半，限制在 1～15 秒（默认 15 秒），保证在父请求被回收、种子被接手之前失效；非分布式模式下被杀后
  在租期内重启，被杀时正在入队的请求仍会被过滤。入队等待超过租期（种子等队列容量、等 Redis 恢复）时，
  其他 worker 产出的同一请求可能再入队一次。每个新请求的去重为 2 次 Redis 往返（占位 + 登记，1.8.0 为 1 次）。
  1.8.2 起种子（`start_requests`）在 Redis 去重 + Redis 队列下按批（最多 64 个）处理：一批占位、写入、登记各合并为
  一次 pipeline 往返，顺序与语义同上（未启用检查点时；启用检查点时仍逐个入队）。回调产出的子请求仍逐个处理。
- **Redis 不可用时放行**：检查出错的请求按新请求处理（宁可重复，不丢请求），计入 `AioRedisFilter/dedup_bypassed_count`；
  入队后登记失败只记 WARNING（请求已在队列中，之后可能再入队一次）。
- **入队失败不留指纹**：请求通过检查后入队失败时指纹本就没有登记（占位随即删除），之后再产出的同一请求仍可入队；
  Redis 队列不可达时请求先等待 Redis 恢复再入队，见[运行统计字段](../reference/stats-fields.md)中的 `queue/put_failed`。

`FILTER_DEBUG = True` 时逐条输出被过滤的请求（DEBUG 级别）。

### 自定义指纹

需要改变"什么算同一个请求"时，继承内置过滤器并重写 `_get_fingerprint(request)`（返回字符串），
判重、计数与存储仍由父类完成。下例忽略 `utm_*` 跟踪参数：

```python
# myproject/filters.py
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from crawlo.filters import AioRedisFilter, MemoryFilter
from crawlo.utils.request.fingerprint import generate_request_fingerprint


def fingerprint_without_utm(request):
    parts = urlsplit(request.url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if not k.startswith('utm_')]
    url = urlunsplit(parts._replace(query=urlencode(query)))
    return generate_request_fingerprint(request.method, url, request.body or b'')


class IgnoreUtmFilter(MemoryFilter):
    """单进程：/a?utm_source=x 与 /a 视为同一请求"""

    def _get_fingerprint(self, request):
        return fingerprint_without_utm(request)


class RedisIgnoreUtmFilter(AioRedisFilter):
    """同上，指纹存 Redis（多进程 / 分布式共享）"""

    def _get_fingerprint(self, request):
        return fingerprint_without_utm(request)
```

```python
class UtmSpider(Spider):
    name = 'utm'
    start_urls = [
        'http://127.0.0.1:19420/page/1',
        'http://127.0.0.1:19420/page/1?utm_source=a',
        'http://127.0.0.1:19420/page/1?utm_source=b',
    ]
    custom_settings = {'FILTER_CLASS': 'myproject.filters.IgnoreUtmFilter'}

    def parse(self, response):
        yield {'url': response.url}
```

只下载 1 次，过滤 2 个。在 `custom_settings` 或 settings.py 中显式写出的 `FILTER_CLASS` 不会被运行模式替换；
多 worker 运行时要选 Redis 版本，否则每个进程各自去重。

---

## 3. 请求去重与数据项去重

二者是两套独立的机制：

| | 请求去重 | 数据项去重 |
|---|---|---|
| 组件 | 调度器中的过滤器（`FILTER_CLASS`） | 管道（`DEFAULT_DEDUP_PIPELINE`，自动排在所有管道最前） |
| 时机 | 请求入队前 | 数据项进入管道时（重复的数据项被 `DropItem` 丢弃） |
| 内存 / Redis 实现 | `MemoryFilter` / `AioRedisFilter` | `MemoryDedupPipeline` / `RedisDedupPipeline` |
| Redis 键 | `{ns}:dedup:request` | `{ns}:dedup:item` |

运行模式同时切换两者。`REDIS_DEDUP_CLEANUP = True` 时 `RedisDedupPipeline` 在关闭时删除 `dedup:item`
（不影响 `dedup:request`）。数据项去重与管道的写法见 [Item 与管道](items-pipelines.md)。

---

## 4. 跨运行去重：什么时候会"抓到 0 条"

**使用 Redis 去重时（`RUN_MODE='auto'` 且 Redis 可达，或 `'distributed'`），指纹在运行结束后保留**。
同一爬虫再次运行时，上次抓过的请求——包括 `start_urls`——都会被过滤，可能一个页面都不下载就结束：

```text
第一次运行：AioRedisFilter/filtered_count: 10, response_received_count: 7
第二次运行：AioRedisFilter/filtered_count: 1（首页被过滤），没有任何响应
```

这正是增量抓取需要的行为（只抓新链接）。`crawlo startproject` 生成的 settings.py 使用 `CrawloConfig.auto()`，
本机 Redis 可达时默认就是这种行为。

需要从头抓取时，按目的选择：

| 做法 | 效果 |
|---|---|
| `crawlo run <spider> --mode standalone` | 本次改用内存队列 + 内存去重，Redis 中的指纹不读也不改；下次不加该参数时仍按原指纹去重 |
| `redis-cli DEL crawlo:<project>:<spider>:dedup:request` | 清空请求指纹，之后的运行都从头开始（数据项指纹在 `...:dedup:item`，按需一起删除） |
| `REDIS_TTL = 86400` | 指纹集合在一天没有新请求后自动过期，适合每天全量抓取一次的任务 |
| 对必须每次都抓的请求设 `dont_filter=True` | 只让这些请求跳过去重（如列表首页），详情页仍增量 |

**`--fresh` 不清除去重指纹。** `crawlo run --fresh`（及 `--no-resume`、`--clean-checkpoint`）只删除
[检查点](../concepts/checkpoint-guide.md)文件。检查点需要 `CHECKPOINT_ENABLED = True` 且
`CHECKPOINT_SAVE_ON_SIGNAL = True`：收到 Ctrl+C / SIGTERM 时保存待处理请求与内存类过滤器的指纹，下次启动时恢复（续爬）；
`--fresh` 让本次放弃续爬、从头开始。它对 Redis 中的 `dedup:*` 键没有作用（Redis 过滤器的指纹也不进检查点）。

!!! tip "`-s QUEUE_TYPE=memory` 不等于 `--mode standalone`"
    模板 settings.py 中 `CrawloConfig.auto()` 在 Redis 可达时会把 `FILTER_CLASS` 写成 `AioRedisFilter`，
    这属于"显式设置"，只改 `QUEUE_TYPE` 时会得到"内存队列 + Redis 去重"（仍然跨运行去重）。
    想完全不碰 Redis，用 `--mode standalone`。

---

## 5. 队列类型怎么选

队列由运行模式决定，去重组件随队列一起切换：

| 场景 | 配置 | 队列 | 请求去重 |
|---|---|---|---|
| 单进程，抓完即止 | `RUN_MODE = 'standalone'`（默认）或 `--mode standalone` | 内存 | `MemoryFilter` |
| 单进程增量抓取；或几个进程临时共用一个队列 | `RUN_MODE = 'auto'`（Redis 不可达时回退为内存） | Redis ZSET（至多一次，无 ACK） | `AioRedisFilter` |
| 多 worker 长期运行，需要失败重投与故障回收 | `RUN_MODE = 'distributed'`（Redis 不可用时启动失败） | Redis Stream（至少一次） | `AioRedisFilter` |

- `QUEUE_TYPE` 可取 `memory`、`redis`、`redis_stream`、`auto`。在 settings.py 中显式写出时运行模式的预设不会覆盖它，
  去重组件按它推导：例如 `RUN_MODE = 'standalone'` + `QUEUE_TYPE = 'redis'` 得到 Redis ZSET 队列 + Redis 去重。
  命令行 `crawlo run <spider> --mode standalone -s QUEUE_TYPE=redis` 得到相同的组件（1.8.0 得到内存去重）。
- 非分布式模式下 `QUEUE_TYPE` 为 `redis` / `auto` 而启动时 Redis 不可用、回退为内存队列时，Redis 去重组件
  （`AioRedisFilter` / `RedisDedupPipeline`）随之换成内存组件并记一条 WARNING；其余组合按配置保留（例如显式写出的
  "内存队列 + Redis 去重"）。
- `distributed` 模式下 `QUEUE_TYPE = 'redis'` 会自动升级为 Stream。Stream 的 ACK、重投与回收只在
  `RUN_MODE = 'distributed'` 下启用，其他模式显式设 `redis_stream` 得不到这些能力。
- 内存队列在进程退出时清空；需要中断后续爬时启用检查点。Redis ZSET 队列中尚未取出的请求保留在 Redis，
  但已取出、未完成的请求在进程崩溃时丢失——需要可靠投递时用 `distributed`。
- 队列上限 `SCHEDULER_MAX_QUEUE_SIZE` 只约束种子，见[队列后端与投递语义](../concepts/queues.md#4-容量控制队列上限与种子水位)。

启动日志会打印实际生效的组合，排查时先看这几行：

```text
[crawlo.framework] - INFO: Run mode: auto, Queue type: auto-detect
[QueueManager] - INFO: Queue type: redis (auto-detected, Redis available, ZSET queue)
[QueueManager] - INFO: Dedup filter:  crawlo.filters.AioRedisFilter   (persistence=ON (Redis-backed, cross-run dedup))
```

多 worker 的启动、集群控制与死信处理见[分布式部署指南](distributed-deployment.md)；运行模式的完整说明见
[运行模式详解](configuration/run-modes.md)。

---

## 相关文档

- [Spider 编写指南](spider-guide.md)：`dont_filter`、`response.follow`、请求优先级
- [队列后端与投递语义](../concepts/queues.md)
- [Redis Key 说明](../concepts/redis-keys.md)
- [检查点系统](../concepts/checkpoint-guide.md)
- [配置参考](../reference/settings.md)
