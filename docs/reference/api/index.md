# API 入口

本页给出最常用入口的正确写法与可运行示例。完整的公开符号清单（含状态 frozen / experimental / deprecated）
见 [API 面（api-surface.md）](../api-surface.md)，弃用项见 [DEPRECATION.md](../DEPRECATION.md)，
全部配置项见[配置参考](../settings.md)，命令行见 [CLI 参考](../cli-reference.md)，
运行统计字段含义见 [运行统计字段说明](../stats-fields.md)。

安装：

```bash
pip install crawlo                                                                 # 稳定版（PyPI，目前 1.7.x）
pip install "crawlo @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"     # 1.8 预发布
pip install "crawlo @ git+https://github.com/crawl-coder/Crawlo.git@develop"      # 开发版
```

本页示例以 1.8 为准。示例中的 `http://127.0.0.1:9100` 是仓库自带的本地 mock 站，可先运行
`python examples/simple_quickstart/demo_server.py --port 9100`。

## 1. Spider、Request、Response、Item

```python
from crawlo import Field, Item, Request, Spider


class NewsItem(Item):
    title = Field()
    url = Field()


class NewsSpider(Spider):
    name = 'news'
    start_urls = ['http://127.0.0.1:9100/CATList-2800-8100-ee-1.html']
    custom_settings = {'CONCURRENCY': 4, 'DOWNLOAD_DELAY': 0}

    def parse(self, response):
        # 选择器：xpath / css，返回的选择器列表支持 get() / getall()
        for href in response.xpath('//h3/a/@href').getall():
            # follow() 以当前页面为基准拼接相对 URL；meta / cb_kwargs 会随请求传递
            yield response.follow(href, callback=self.parse_detail, meta={'list_url': response.url})

    def parse_detail(self, response):
        yield NewsItem(
            title=response.css('h1::text').get('').strip(),
            url=response.url,
        )
```

- `Spider`：`name` 必填；默认的 `start_requests()` 遍历 `start_urls` 并按 `allowed_domains` 过滤；回调可以是普通方法、生成器或 `async def`。
- `Request(url, callback=None, errback=None, method='GET', headers=None, body=None, form_data=None, json_body=None, params=None, cb_kwargs=None, cookies=None, meta=None, priority=0, dont_filter=False, timeout=None, proxy=None, ...)`。
- `Response`：`text` / `json()` / `xpath()` / `css()` / `follow()` / `urljoin()` / `status` / `headers` / `meta` / `request`。
- `Item`：声明 `Field()` 后按字典使用（`item['title']`），也可用关键字参数构造。

## 2. 运行

在项目目录（含 `crawlo.cfg`）中用 `crawlo run <spider>` 运行，见 [CLI 参考](../cli-reference.md#crawlo-run)。
在脚本中运行：

```python
import asyncio

from crawlo import CrawlerProcess


async def main():
    process = CrawlerProcess()          # 不传 settings：使用框架全局配置的独立副本
    crawler = await process.crawl(NewsSpider, settings={'LOG_LEVEL': 'WARNING'})
    print(crawler.close_reason)                             # 'finished' / 'shutdown' / 'error'
    print(crawler.final_stats.get('item_successful_count'))


if __name__ == '__main__':
    asyncio.run(main())
```

- `CrawlerProcess.crawl()` 是协程：传一个爬虫类（或爬虫名）返回 `Crawler`；传列表时返回 `Crawler` 或异常组成的列表。
- `settings` 参数是本次运行的覆盖配置（优先级高于项目 settings 与 `Spider.custom_settings`）。
- `crawler.close_reason` 为 `'error'` 表示运行失败（关键错误、种子生成失败、爬取异常）；`crawler.final_stats` 为最终统计。
- 便捷函数 `run_spider(spider_cls_or_name, settings=None)` / `run_spiders([...])` 也是协程。

## 3. 错误回调（errback）

```python
from crawlo import Request, Spider
from crawlo.http.exceptions import HttpError


class ErrbackSpider(Spider):
    name = 'errback_demo'
    # 1.8 默认（LEGACY_RESPONSE_PASSTHROUGH=True）非 2xx 响应仍交给 callback；设为 False 后交给 errback
    custom_settings = {'LEGACY_RESPONSE_PASSTHROUGH': False, 'DOWNLOAD_DELAY': 0}

    def start_requests(self):
        yield Request('http://127.0.0.1:9100/missing', callback=self.parse, errback=self.on_error)

    def parse(self, response):
        yield {'url': response.url}

    def on_error(self, failure):
        # failure：crawlo.Failure，属性 value（异常）/ type / request；check(*types) 判断异常类型
        if failure.check(HttpError):
            self.logger.warning('HTTP %s: %s', failure.value.status, failure.request.url)
        else:
            self.logger.warning('请求失败: %r', failure.value)
```

需要在 callback 中处理某些状态码时，在 Spider 上设置 `handle_httpstatus_list = [404]`，或使用
`meta['handle_httpstatus_list']` / `meta['handle_httpstatus_all']`。各类错误的路由见[请求生命周期](../../concepts/request-lifecycle.md)
与[错误处理](../../concepts/error-handling.md)。

## 4. 管道（Pipeline）

```python
from crawlo.pipelines import BasePipeline


class TitlePipeline(BasePipeline):
    def __init__(self, crawler):
        self.crawler = crawler
        self.titles = []

    @classmethod
    def from_crawler(cls, crawler):     # PipelineManager 只调用 from_crawler
        return cls(crawler)

    def open_spider(self, spider):      # 可选；也可写成 async def
        spider.logger.info('pipeline opened')

    async def process_item(self, item, spider):
        if not item.get('title'):
            from crawlo.items.exceptions import ItemDiscard
            raise ItemDiscard('empty title')   # 丢弃，计入 item_discard_count
        self.titles.append(item['title'])
        return item                            # 返回 item 交给下一个管道

    def close_spider(self, spider):     # 可选；关闭时调用一次
        spider.logger.info('collected %d titles', len(self.titles))
```

启用：`PIPELINES = {'myproject.pipelines.TitlePipeline': 300}`（数值越小越先执行）。
内置管道（Console / CSV / JSON / MySQL / PostgreSQL / SQLite / ClickHouse / MongoDB / Elasticsearch / HBase / 去重）见
[核心组件](../../concepts/core-components.md)与 [API 面 §7](../api-surface.md)。

## 5. 中间件（Middleware）

```python
from crawlo.middleware import BaseMiddleware


class ApiKeyMiddleware(BaseMiddleware):
    def __init__(self, api_key):
        self.api_key = api_key

    @classmethod
    def create_instance(cls, crawler):
        return cls(crawler.settings.get('MY_API_KEY', 'demo-key'))

    def process_request(self, request, spider):
        request.headers['X-Api-Key'] = self.api_key
        return None        # None = 继续传递；返回 Request = 改为调度该请求；返回 Response = 跳过下载

    def process_response(self, request, response, spider):
        return response    # 必须返回 Response（或 Request 以重新调度）

    def process_exception(self, request, exc, spider):
        return None        # None = 交给后续中间件 / errback
```

- 钩子签名都带 `spider` 参数，可以是普通方法或 `async def`。
- 默认 `BaseMiddleware.create_instance(crawler)` 返回 `cls()`；构造函数需要参数时按上例覆盖 `create_instance`。
- 启用：`MIDDLEWARES = {'myproject.middlewares.ApiKeyMiddleware': 500}`，会与默认中间件合并。请求阶段按数值**从大到小**执行，响应阶段从小到大；内置中间件的优先级与插入位置见[中间件链](../../concepts/middleware-chain.md)。
- `MY_API_KEY` 这类项目自定义的配置键可以直接写在 settings 中；配置校验只对与已知配置名高度相似的键提示疑似拼写错误。

## 6. 扩展（Extension）

```python
class ItemCounterExtension:
    def __init__(self, crawler):
        self.crawler = crawler
        self.count = 0

    @classmethod
    def create_instance(cls, crawler):   # 或 from_crawler；抛 NotConfigured 表示不启用
        return cls(crawler)

    # 钩子按方法名订阅为事件处理器，必须是 async def，可以只声明需要的参数
    async def spider_opened(self):
        self.crawler.spider.logger.info('extension ready')

    async def item_successful(self, item, spider):
        self.count += 1

    async def spider_closed(self, reason):
        self.crawler.spider.logger.info('items: %d, reason: %s', self.count, reason)
```

可订阅的方法名与事件参数：`spider_opened()`（无参数）、`spider_closed(reason=...)`、`item_successful(item, spider)`、
`item_discard(item, exc, spider)`、`response_received(response, spider)`、`request_scheduled(request, spider)`；
钩子只需声明用得到的参数（多余的参数会被裁掉）。
启用：`EXTENSIONS = [..., 'myproject.extensions.ItemCounterExtension']`（列表，会与默认扩展合并）。
周期性任务可继承 `crawlo.extensions.base.PeriodicExtension` 并实现 `tick()` / `final_tick()`。

## 7. 配置

```python
from crawlo.core.config import CrawloConfig
from crawlo.settings.setting_manager import SettingManager

# 项目 settings.py 中的常用写法：用 CrawloConfig 工厂生成一组配置
config = CrawloConfig.standalone(project_name='my_project', concurrency=8)
settings_dict = config.to_dict()

# 读取配置：SettingManager 提供类型安全的读取方法
s = SettingManager()
s.set('CONCURRENCY', 16)
assert s.get_int('CONCURRENCY') == 16
assert s.get_bool('LEGACY_ENGINE') is False
```

`CrawloConfig` 另有 `distributed(...)` 与 `auto(...)`。配置项、默认值与取值范围以[配置参考](../settings.md)为准（由
`crawlo/settings/schema.py` 生成）。

## 8. 更多

- 公开符号清单（引擎、调度、队列、过滤器、统计、集群、通知、工具库等）：[api-surface.md](../api-surface.md)
- 架构与组件：[架构](../../concepts/architecture.md)、[核心组件](../../concepts/core-components.md)
- 从 1.7 升级：[迁移指南](../../migration/1.7-to-1.8.md)
