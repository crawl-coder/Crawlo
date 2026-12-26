# 5分钟快速上手

欢迎使用 Crawlo！本教程将带你从零开始，在5分钟内完成第一个爬虫的开发和运行。

## 学习时长

**预计时间**：5分钟 
**前置要求**：Python 3.10+

---

## 第1步：安装 Crawlo（1分钟）

打开终端，运行以下命令：

```bash
pip install crawlo
```

> 本教程基于 Crawlo 1.8（需要 Python 3.10+）。更多安装方式详见[安装指南](installation.md)。

> **提示**：如果需要浏览器渲染支持（处理动态网页），可以安装 `render` extra：
>
> ```bash
> pip install "crawlo[render]"
> playwright install # 安装浏览器内核
> ```

**验证安装**：

```bash
crawlo --version
```

如果看到版本号，说明安装成功！

---

## 第2步：创建第一个项目（1分钟）

使用 Crawlo CLI 工具快速创建项目：

```bash
# 创建项目
crawlo startproject myproject

# 进入项目目录
cd myproject
```

**项目结构**：

```
myproject/
├── crawlo.cfg # 项目标识文件（crawlo 命令据此定位项目）
├── run.py # 运行入口（python run.py <爬虫名>）
├── logs/ # 日志目录（默认日志文件 logs/myproject.log）
├── output/ # 输出目录（导出文件等）
└── myproject/
    ├── __init__.py
    ├── items.py # 数据模型
    ├── middlewares.py # 中间件
    ├── pipelines.py # 数据管道
    ├── settings.py # 项目设置
    └── spiders/ # 爬虫代码目录
        └── __init__.py
```

---

## 第3步：生成爬虫模板（30秒）

使用 CLI 生成爬虫代码：

```bash
crawlo genspider quotes quotes.toscrape.com
```

这会在 `myproject/myproject/spiders/` 目录下生成 `quotes.py` 文件。

---

## 第4步：编写爬虫代码（2分钟）

打开 `myproject/myproject/spiders/quotes.py`，修改为以下代码：

```python
from crawlo import Spider


class QuotesSpider(Spider):
    """名言爬虫"""

    name = 'quotes'  # 爬虫名称
    start_urls = ['https://quotes.toscrape.com/']  # 起始URL

    async def parse(self, response):
        """解析页面数据"""

        # 提取所有名言
        for quote in response.css('div.quote'):
            yield {
                'text': quote.css('span.text::text').get(),
                'author': quote.css('small.author::text').get(),
                'tags': quote.css('div.tags a.tag::text').getall(),
            }

        # 跟进下一页
        next_page = response.css('li.next a::attr(href)').get()
        if next_page:
            yield response.follow(next_page, callback=self.parse)
```

**代码说明**：

- `name`: 爬虫唯一标识
- `start_urls`: 起始URL列表
- `parse()`: 解析响应的方法
- `response.css()`: CSS选择器提取数据
- `yield`: 返回数据或新请求

---

## 第5步：运行爬虫（30秒）

在项目根目录运行：

```bash
crawlo run quotes
```

**你会看到**：启动日志（启用的中间件 / 管道 / 扩展）、每 `LOG_INTERVAL` 秒（默认 60）一行的
`Crawled N pages (at X pages/min), ...` 进度，以及结束时的统计汇总（`response_received_count`、`item_successful_count` 等）。
只有爬虫的关闭原因为 `error`（关键错误、`start_requests` 抛异常、组件加载失败等）或关闭时检查点保存失败时，`crawlo run` 以退出码 1 结束（Ctrl+C 中断退出码仍为 0，`--json` 的 `success` 为 `false`）；
回调（`parse`）抛异常、下载失败不改变关闭原因，爬虫仍以 `finished` 结束、退出码为 0，请查看日志与统计中的
`spider_exceptions/count`、`downloader/failed_urls_count`。

---

## 第6步：保存数据（30秒）

Crawlo 使用 **Pipeline**来处理和保存数据。管道必须继承 `BasePipeline`（或提供 `from_crawler` 类方法），
否则加载时报 `PipelineInitError`。在 `myproject/myproject/pipelines.py` 中添加：

```python
import json

from crawlo.pipelines import BasePipeline


class QuotesJsonPipeline(BasePipeline):
    """JSON文件导出管道"""

    def __init__(self, crawler):
        self.crawler = crawler
        self.items = []

    @classmethod
    def from_crawler(cls, crawler):
        return cls(crawler)

    async def open_spider(self, spider):
        """爬虫启动时调用"""
        self.items = []

    async def process_item(self, item, spider, **kwargs):
        """处理每个item"""
        self.items.append(dict(item))
        return item

    async def close_spider(self, spider):
        """爬虫关闭时保存文件"""
        with open('quotes.json', 'w', encoding='utf-8') as f:
            json.dump(self.items, f, ensure_ascii=False, indent=2)
        spider.logger.info(f"已保存 {len(self.items)} 条数据到 quotes.json")
```

在 `settings.py` 中启用 Pipeline：

```python
PIPELINES = {
    'myproject.pipelines.QuotesJsonPipeline': 300,
}
```

> 只需导出文件时也可以直接用内置管道：`'crawlo.pipelines.JsonLinesPipeline'`（JSON Lines，路径由 `JSON_FILE` 指定）
> 或 `'crawlo.pipelines.CsvPipeline'`。

然后运行爬虫：

```bash
crawlo run quotes
```

爬虫完成后，数据会自动保存到 `quotes.json` 文件中！

---

## 恭喜！

你已经完成了第一个 Crawlo 爬虫！

**你学会了**：
- ✅ 安装 Crawlo
- ✅ 创建项目
- ✅ 生成爬虫
- ✅ 编写代码
- ✅ 运行爬虫
- ✅ 保存数据

---

## 下一步

### 继续学习

1. **[安装指南](installation.md)**- 了解不同安装方式
2. **[创建第一个爬虫](first-spider.md)**- 深入学习爬虫开发
3. **[运行和调试](../guides/shell-guide.md)**- 交互式调试与运行

### 进阶教程

- ✍️ [Spider 编写指南](../guides/spider-guide.md) - 爬虫的完整写法
- 💡 [实战案例](../examples/index.md) - 从基础到生产（含整站抓取教程）
- 🎯 [使用指南](../guides/index.md) - 解决具体问题
- 💡 [实战案例](../examples/index.md) - 学习真实项目

### 常用配置

**调整并发数**（在 `settings.py` 中）：

```python
CONCURRENCY = 16 # 同时请求数
```

**添加下载延迟**：

```python
DOWNLOAD_DELAY = 1.0 # 每个请求间隔1秒
RANDOMNESS = True # 随机抖动
```

**使用代理**：

```python
# 启用代理中间件
MIDDLEWARES = {
    'crawlo.middleware.ProxyMiddleware': 500,
}

# 配置代理列表
PROXY_LIST = [
    'http://proxy1:8080',
    'http://proxy2:8080',
]
```

---

## 常见问题

**Q: 爬虫没有数据输出？**A: 检查 CSS 选择器是否正确，可以使用 `response.css('selector').getall()` 调试。

**Q: 如何查看详细信息？**A: 添加 `--log-level DEBUG` 参数：
```bash
crawlo run quotes --log-level DEBUG
```

**Q: 网站有反爬怎么办？**A: 查看 [Cloudflare 绕过指南](../guides/cloudflare-bypass.md)，或在 `MIDDLEWARES` 中启用 `CloudflareBypassMiddleware`（默认不启用）。

---

**遇到问题？**查看 [常见问题 FAQ](../faq/index.md) 获取帮助。
