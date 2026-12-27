# Spider 编写指南

本文说明如何编写一个 Crawlo 爬虫：类属性、起始请求、回调、跟进链接、错误回调、生命周期钩子与爬虫参数。
行为以 1.8 默认的新运行时（`LEGACY_ENGINE = False`）为准；调用时机的完整细节见[爬虫生命周期](../concepts/spider-lifecycle.md)
与[请求生命周期](../concepts/request-lifecycle.md)。

> 示例中的 `https://shop.example.com` 是占位站点，换成你的目标站点即可。项目与爬虫文件用
> `crawlo startproject` / `crawlo genspider` 生成，见[第一个爬虫](../getting-started/first-spider.md)。

---

## 1. 最小爬虫

```python
from crawlo import Spider


class ShopSpider(Spider):
    name = 'shop'
    allowed_domains = ['shop.example.com']
    start_urls = ['https://shop.example.com/']
    custom_settings = {
        'CONCURRENCY': 4,
        'DOWNLOAD_DELAY': 0.5,
    }

    def parse(self, response):
        for href in response.css('ul li a::attr(href)').getall():
            yield response.follow(href, callback=self.parse_item, cb_kwargs={'source': 'list'})

        next_page = response.css('a.next::attr(href)').get()
        if next_page:
            yield response.follow(next_page)  # 不传 callback：沿用当前请求的 callback（parse）

    async def parse_item(self, response, source):
        yield {
            'title': response.css('h1::text').get(),
            'price': float(response.css('.price::text').get()),
            'source': source,
            'depth': response.meta.get('depth'),
        }
```

```bash
crawlo run shop
```

数据项交给管道处理（默认只做数据项去重，不落盘）；保存到文件 / 数据库见 [Item 与管道](items-pipelines.md)。

---

## 2. 类属性

| 属性 | 必需 | 说明 |
|---|---|---|
| `name` | 是 | 字符串，项目内唯一。缺失或不是字符串时**定义类时**就抛 `AttributeError`；重名时后定义的覆盖先定义的并发出 `SpiderNameConflictWarning`，按名称运行时抛 `AmbiguousSpiderError` |
| `start_urls` | 否 | 起始 URL 列表，由默认的 `start_requests()` 使用 |
| `allowed_domains` | 否 | 允许的域名（含子域名，比较主机名、忽略端口）。默认 `start_requests()` 跳过域外 URL 并记 WARNING；其余请求由 `OffsiteMiddleware` 丢弃并交给 errback；重定向跳到域外时同样拦截（目标站不会被请求，1.8.1）。为空时不限制（也可用全局 `ALLOWED_DOMAINS`） |
| `custom_settings` | 否 | 本爬虫的配置，优先级高于 settings.py 与命令行 `-s`。可用的键见[配置参考](../reference/settings.md) |
| `handle_httpstatus_list` | 否 | 要交给 callback 自行处理的非 2xx 状态码，见[第 7 节](#7-errback-与非-2xx-响应) |

爬虫实例上还有 `self.logger`（以爬虫名命名的 logger）、`self.crawler`（运行时的 Crawler，
`self.crawler.settings` 读取最终配置）与 `self.stats`。

---

## 3. 起始请求：`start_requests`

不重写时，基类为 `start_urls` 中每个 URL 生成 `Request(url, callback=self.parse)`。需要自定义参数、
POST、从数据库读种子时重写它，**同步生成器**与**异步生成器**都可以（也接受返回列表）：

```python
from crawlo import Request, Spider
from crawlo.http.request import RequestPriority


class ApiSpider(Spider):
    name = 'api'
    base = 'https://shop.example.com'

    def start_requests(self):
        for page in range(1, 4):
            yield Request(
                f'{self.base}/api',
                params={'page': page},            # 拼到 URL：/api?page=1
                callback=self.parse_api,
                meta={'page': page},
                priority=RequestPriority.HIGH if page == 1 else RequestPriority.NORMAL,
            )

    def parse_api(self, response):
        data = response.json()
        for row in data['items']:
            yield {'id': row['id'], 'page': response.meta['page']}


class AsyncApiSpider(Spider):
    name = 'api_async'
    base = 'https://shop.example.com'

    async def start_requests(self):
        pages = await self.load_pages()  # 例如从数据库 / 接口读取种子
        for page in pages:
            yield Request(f'{self.base}/api?page={page}', callback=self.parse_api)

    async def load_pages(self):
        return [7, 8]

    def parse_api(self, response):
        return [{'id': row['id']} for row in response.json()['items']]
```

- 种子按需拉取（队列低于水位时才取下一个），生成器可以产出大量 URL 而不会一次性占满内存；
- 迭代中抛异常会停止生成种子，已入队的请求照常处理，关闭原因记为 `error`；
- 检查点续爬成功、或分布式下没抢到种子锁的 worker **不会**调用 `start_requests`。

`Request` 的全部参数（`headers`、`cookies`、`json_body`、`form_data`、`timeout`、`proxy` 等）与工厂方法
`Request.get()` / `Request.post()` 见 [Request & Response](request-response-usage.md)。

---

## 4. 回调

回调签名为 `callback(response, **request.cb_kwargs)`；请求没有指定 callback 时用 `parse`。
同步函数、`async def`、生成器、异步生成器都可以。可以产出 / 返回：

| 输出 | 处理 |
|---|---|
| `Request` | 作为子请求入队（经过去重），`meta['depth']` 自动设为父请求 depth + 1（种子为 1） |
| `Item` 或 `dict` | dict 自动包装为 Item，依次经过管道 |
| `list` / `tuple` | 逐个处理其中的 Request / Item / dict，其他元素忽略 |
| `None` | 什么都不做 |

```python
class ListReturnSpider(Spider):
    name = 'list_return'
    start_urls = ['https://shop.example.com/item/1']

    async def parse(self, response):
        # async def 里用 return 返回列表也可以；需要边解析边产出时用 yield
        return [
            {'title': response.css('h1::text').get()},
            response.follow('/item/2', callback=self.parse),
        ]
```

- 生成器里产出 Request / Item / dict 以外的对象（例如误把字符串 `yield` 出去）会抛 `OutputError`，
  按回调异常处理；之前已产出的数据不会撤回；
- 回调抛出的异常记 ERROR 日志、计入 `spider_exceptions/<类型>`，然后调用该请求的 errback（如有）。

### 跟进链接：`response.follow`

`response.follow(url, callback=None, **kwargs)` 用 `response.urljoin()` 把相对地址拼成绝对地址并创建 `Request`：

- `callback` 省略时沿用**当前请求的 callback**（不是 `parse`）；
- 其余关键字参数原样传给 `Request`（`meta`、`cb_kwargs`、`errback`、`dont_filter`、`priority` 等）；
- 父请求的 `meta` **不会**自动带到新请求，需要的字段显式传入。

### 向回调传数据：`cb_kwargs` 与 `meta`

| | `cb_kwargs` | `meta` |
|---|---|---|
| 读取方式 | 作为回调的关键字参数 | `response.meta`（即 `response.request.meta`） |
| 中间件可见 | 否 | 是（中间件通过它读写控制参数） |
| 适合 | 传给回调的业务数据 | 控制参数与跨中间件的数据 |

`meta` 中由框架读取的常用键：`depth`（框架写入，不要手动设置）、`download_timeout`、`dont_retry`、
`handle_httpstatus_list` / `handle_httpstatus_all`；代理、动态渲染等更多键见对应指南与[中间件参考](../concepts/middleware-reference.md)。

使用 Redis 队列（分布式）或检查点时请求要序列化：callback / errback 必须是**爬虫实例的方法**
（lambda、普通函数会丢失，callback 退回 `parse`），`meta` 与 `cb_kwargs` 的值必须可序列化，
见[请求生命周期 · 跨进程传递](../concepts/request-lifecycle.md#6-跨进程传递)。

---

## 5. 去重与 `dont_filter`

所有请求（包括种子）入队前都经过请求去重过滤器（`FILTER_CLASS`）。同一请求再次出现时被丢弃，
需要重复抓取时设置 `dont_filter=True`：

```python
from crawlo import Request, Spider


class DedupSpider(Spider):
    name = 'dedup_demo'
    base = 'https://shop.example.com'

    def start_requests(self):
        yield Request(f'{self.base}/item/1', callback=self.parse_item)
        yield Request(f'{self.base}/item/1', callback=self.parse_item)  # 被去重
        yield Request(f'{self.base}/item/1', callback=self.parse_item, dont_filter=True)

    def parse_item(self, response):
        yield {'title': response.css('h1::text').get(), 'dont_filter': response.request.dont_filter}
```

上例下载两次（日志 `Filtered 1 duplicate request(s) in total`）。注意数据项也有去重：默认的
`DEFAULT_DEDUP_PIPELINE`（内存数据项去重管道）会丢弃内容完全相同的 Item，所以示例在 Item 中加了区分字段。
内存 / Redis 去重、跨运行去重与 `--fresh` 的关系见[去重与队列](dedup-queue.md)。

---

## 6. 优先级

`priority` 数值越大越先出队，常用值见 `RequestPriority`（`URGENT=200`、`HIGH=100`、`NORMAL=0`、
`LOW=-100`、`BACKGROUND=-200`），也可以传任意整数。入队时还会按深度调整（`DEPTH_PRIORITY`，默认越深越先出队）。
优先级只影响**已在队列中**的请求之间的顺序；Redis Stream 只区分高优 / 普通两档。
规则见 [Request & Response · 优先级](request-response-usage.md#优先级与调度策略)。

---

## 7. errback 与非 2xx 响应

`errback` 在下载失败、请求被中间件丢弃（如域外请求）、回调抛异常时调用，唯一参数是
`Failure`（`crawlo.errors.Failure`）：

| 成员 | 说明 |
|---|---|
| `failure.value` / `failure.type` | 原异常及其类型 |
| `failure.request` | 失败的请求 |
| `failure.check(*types)` | 异常是否属于给定类型 |
| `failure.getErrorMessage()` / `failure.getTraceback()` | 错误消息 / 格式化堆栈 |

errback 可以是同步或异步函数、生成器，它的输出与回调一样处理（可以产出兜底数据或重新发起请求）：

```python
from crawlo import Request, Spider
from crawlo.http.exceptions import HttpError, IgnoreRequestError


class ErrbackSpider(Spider):
    name = 'errback_demo'
    allowed_domains = ['shop.example.com']
    custom_settings = {
        'LEGACY_RESPONSE_PASSTHROUGH': False,  # 非 2xx 交给 errback（2.0 的默认行为）
    }

    def start_requests(self):
        for url in (
            'https://shop.example.com/missing',   # 404
            'https://shop.example.com:9/',        # 连接失败
            'https://shop.example.com/item/1',    # 回调里抛异常
            'https://other.example.org/',         # 不在 allowed_domains：被 OffsiteMiddleware 丢弃
        ):
            yield Request(url, callback=self.parse, errback=self.on_error)

    def parse(self, response):
        raise ValueError('parse failed')

    def on_error(self, failure):
        request = failure.request
        if failure.check(HttpError):
            kind = f'http {failure.value.response.status}'
        elif failure.check(IgnoreRequestError):
            kind = 'ignored'
        else:
            kind = failure.type.__name__   # 例如 DownloadError、ValueError
        yield {'url': request.url, 'kind': kind, 'error': failure.getErrorMessage()}
```

**非 2xx 响应的去向**：1.8 默认 `LEGACY_RESPONSE_PASSTHROUGH = True`，404 等响应**仍交给 callback**
（每个状态码记一次 WARNING，提示 2.0 将改走 errback），回调里要自己检查 `response.status`；
设为 False 后交给 errback（`HttpError`，`failure.value.response` 为原响应）。
无论哪种设置，想让某些状态码进入 callback，就显式声明：

```python
class StatusSpider(Spider):
    name = 'status_demo'
    handle_httpstatus_list = [404]  # 也可以按请求设置 meta['handle_httpstatus_list'] / meta['handle_httpstatus_all']

    def start_requests(self):
        yield Request('https://shop.example.com/missing', callback=self.parse)

    def parse(self, response):
        if response.status == 404:
            yield {'url': response.url, 'missing': True}
```

全局放行 / 拒绝用 `ALLOWED_RESPONSE_CODES` / `DENIED_RESPONSE_CODES`。可重试的状态码与异常先由重试中间件
处理，重试耗尽后才到 callback / errback。完整路由表见[请求生命周期 · 路由规则](../concepts/request-lifecycle.md#4-callback--errback-路由规则)
与[错误处理机制](../concepts/error-handling.md)。

---

## 8. 生命周期钩子

| 钩子 | 时机 | 规则 |
|---|---|---|
| `spider_opened(self)` | 组件打开、种子准备好之后，开始抓取之前 | 同步或 `async def` 均可；抛出的异常只记 WARNING，不阻止爬取 |
| `spider_closed(self)` | 在途请求结束之后、管道等组件关闭之前 | 同步或 `async def` 均可，**无参数**；异常只记 WARNING |

```python
class HookSpider(Spider):
    name = 'hook_demo'
    start_urls = ['https://shop.example.com/item/1']

    def spider_opened(self):  # 同步写法
        self.seen = 0
        self.logger.info('opened')

    async def spider_closed(self):  # 异步写法，无参数
        self.logger.info('closed, seen=%s', self.seen)

    def parse(self, response):
        self.seen += 1
        yield {'url': response.url}
```

需要关闭原因（`finished` / `shutdown` / `error`）时订阅 `SPIDER_CLOSED` 事件，见
[爬虫生命周期](../concepts/spider-lifecycle.md#1-爬虫上的钩子)。

重写 `__init__` 时先调用 `super().__init__(name, **kwargs)`，否则 `start_urls`、`logger` 等基础属性不会初始化：

```python
class InitSpider(Spider):
    name = 'init_demo'
    start_urls = ['https://shop.example.com/item/1']

    def __init__(self, name=None, **kwargs):
        super().__init__(name, **kwargs)
        self.counter = 0

    async def parse(self, response):
        self.counter += 1
        yield {'n': self.counter}
```

---

## 9. 爬虫参数 `-a`

`crawlo run <爬虫> -a KEY=VALUE` 在运行前把参数设置为爬虫**类属性**，可重复。值**始终是字符串**，需要时自行转换：

```python
from crawlo import Request, Spider


class SearchSpider(Spider):
    name = 'search'
    base = 'https://shop.example.com'
    max_pages = 2          # 默认值；crawlo run search -a max_pages=3 覆盖

    def start_requests(self):
        for page in range(1, int(self.max_pages) + 1):   # -a 传入的值是字符串
            yield Request(f'{self.base}/api?page={page}', callback=self.parse)

    def parse(self, response):
        for row in response.json()['items']:
            yield {'id': row['id']}
```

```bash
crawlo run search                  # 2 页
crawlo run search -a max_pages=3   # 3 页
```

- `-a name=...` 被拒绝（不能覆盖爬虫名）；`crawlo run all` 时 `-a` 被忽略并提示；
- 不要用 `-a` 传 `start_urls`（会得到字符串而不是列表），传单个值后在 `start_requests` 里构造；
- 覆盖配置用 `-s KEY=VALUE`（但 `custom_settings` 中的同名键优先），见[命令行参考](../reference/cli-reference.md#crawlo-run)。

---

## 10. 不建项目直接运行

调试单个文件时可以用 `CrawlerProcess` 直接运行爬虫类（配置取默认值加 `custom_settings`）：

```python
import asyncio

from crawlo import CrawlerProcess

if __name__ == '__main__':
    asyncio.run(CrawlerProcess().crawl(ShopSpider))
```

---

## 11. 常见错误

| 现象 | 原因与处理 |
|---|---|
| 导入爬虫模块时 `AttributeError: 爬虫类 ... 必须定义字符串类型的 'name' 属性` | 漏写 `name` 或不是字符串 |
| `SpiderNameConflictWarning`，随后 `AmbiguousSpiderError` | 两个爬虫同名，改成唯一的 `name` |
| `NotImplementedError: 爬虫 ... 必须实现 parse() 方法` | 用了 `start_urls` / 未指定 callback，但没有定义 `parse` |
| `OutputError: ... must return Request or Item` | 回调 `yield` 了字符串等其他类型（常见于直接 `yield response.css(...).get()`），改为产出 dict |
| 起始 URL 被跳过，日志 `跳过不允许的域名` | URL 的主机名不在 `allowed_domains` 中（写域名，不要写 `https://` 或路径） |
| 请求没有被抓取，callback 与 errback 都没调用 | 被请求去重丢弃（需要重复抓取时 `dont_filter=True`）；或续爬时已完成的请求不再重放（`crawlo run <爬虫> --fresh` 从头开始） |
| 数据项比预期少 | 内容完全相同的 Item 被默认的数据项去重管道丢弃，见[去重与队列](dedup-queue.md) |
| 404 页面进入了 callback | 1.8 默认 `LEGACY_RESPONSE_PASSTHROUGH = True`，见[第 7 节](#7-errback-与非-2xx-响应) |
| `range(self.max_pages)` 报 `TypeError` | `-a` 传入的是字符串，先 `int()` |
| 分布式下回调变成了 `parse` | callback 用了 lambda / 普通函数，跨进程只保留爬虫实例方法名 |

## 相关文档

- [Request & Response](request-response-usage.md)
- [Item 与管道](items-pipelines.md)
- [去重与队列](dedup-queue.md)
- [爬虫生命周期](../concepts/spider-lifecycle.md) · [请求生命周期](../concepts/request-lifecycle.md)
- [命令行参考](../reference/cli-reference.md) · [配置参考](../reference/settings.md)
