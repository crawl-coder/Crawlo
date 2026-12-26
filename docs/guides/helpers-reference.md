# Helpers 工具集参考

> Crawlo 内置工具类，覆盖时间格式化、文本清洗、文件下载和数据库去重检查。

## 概述

工具类分散于 `crawlo.utils.*` 各子模块中，可在爬虫、Pipeline 或脚本中直接引入使用。

## TimeUtils — 时间格式化

```python
from crawlo.utils.time_utils import TimeUtils

# 格式化时间戳（from_timestamp 按本地时区解释）
dt = TimeUtils.from_timestamp(1718000000)
TimeUtils.format(dt) # '2024-06-10 14:13:20'
TimeUtils.format(dt, fmt='%Y-%m-%d') # '2024-06-10'

# 解析时间字符串（自动识别格式，失败返回 default）
TimeUtils.parse('2024-06-10 14:13:20') # datetime(2024,6,10,14,13,20)
TimeUtils.parse('June 10, 2024') # datetime(2024,6,10,0,0)

# 时间差
TimeUtils.time_diff('2024-06-10', '2024-06-13', unit='days') # 3
```

## TextCleaner — 文本清洗

```python
from crawlo.utils.text.cleaner import TextCleaner

text = " 商品名称：\n\tiPhone 15 Pro （深空黑色） \r\n "

# 综合清洗（去标签、解码实体、Unicode 标准化、合并空白）
TextCleaner.clean_text(text) # '商品名称: iPhone 15 Pro (深空黑色)'

# 空白符处理：合并连续空白为单个空格并去首尾空白
TextCleaner.remove_extra_whitespace(text) # '商品名称： iPhone 15 Pro （深空黑色）'

# HTML 清洗
html = "<div>价格：<span>¥<em>6999</em></span></div>"
TextCleaner.remove_html_tags(html) # '价格：¥6999'
TextCleaner.decode_html_entities('a&amp;b') # 'a&b'

# 提取
TextCleaner.extract_numbers('价格 6999 元，折扣 8.5') # ['6999', '8.5']
```

## FileDownloader — 文件下载

独立的异步附件下载器（基于 aiohttp，不经过框架的下载器与中间件）；所有下载方法都是异步的。

```python
from crawlo.utils.file_downloader import FileDownloader

downloader = FileDownloader(download_dir='./downloads')

# 下载，返回结果 dict（包含 success 等字段）
result = await downloader.download('https://example.com/file.pdf')

# 自定义文件名
result = await downloader.download(
    'https://example.com/report.pdf',
    filename='report_2024.pdf'
)

# 带进度回调（构造参数）
def on_progress(downloaded, total, filename):
    print(f"{filename}: {downloaded}/{total} bytes")

downloader = FileDownloader(download_dir='./downloads', progress_callback=on_progress)

# 批量下载
results = await downloader.download_batch(urls, concurrency=5)
```

> 不支持断点续传：失败重试（`max_retries`）会从头重新下载。

## MySQLExistsChecker — 数据库去重检查

在爬虫中快速检查数据是否已存在，避免重复抓取/写入（异步，复用 MySQL 单例连接池）：

```python
from crawlo.utils.db.mysql_exists_checker import MySQLExistsChecker

# 从 settings 创建（读取 MYSQL_HOST/MYSQL_PORT/MYSQL_USER/MYSQL_PASSWORD/MYSQL_DB）
checker = MySQLExistsChecker.from_settings(settings)

# 检查是否存在（传入 SQL 与参数）
if await checker.exists(
    "SELECT 1 FROM products WHERE url = %s LIMIT 1",
    ('https://example.com/product/123',),
):
    print('已存在，跳过')

# 批量检查，返回与参数一一对应的 bool 列表
flags = await checker.batch_exists(
    "SELECT 1 FROM products WHERE url = %s LIMIT 1",
    [('url1',), ('url2',), ('url3',)],
)

# 关闭
await checker.close()
```

在 Pipeline 中使用（PipelineManager 只通过 `from_crawler(crawler)` 创建管道，必须提供该类方法或继承 `BasePipeline`）：

```python
from crawlo.items.exceptions import ItemDiscard
from crawlo.utils.db.mysql_exists_checker import MySQLExistsChecker


class DedupPipeline:
    def __init__(self, settings):
        self.checker = MySQLExistsChecker.from_settings(settings)

    @classmethod
    def from_crawler(cls, crawler):
        return cls(crawler.settings)

    async def process_item(self, item, spider):
        if await self.checker.exists(
            "SELECT 1 FROM products WHERE url = %s LIMIT 1", (item['url'],)
        ):
            raise ItemDiscard(f"Duplicate: {item['url']}")
        return item

    async def close_spider(self, spider):
        await self.checker.close()
```
