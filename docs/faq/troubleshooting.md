# 故障排查

## 爬虫不启动

### 问题 1: 找不到爬虫

**错误信息**：
```
ERROR: Spider not found: myspider
```

**解决方案**：

1. 检查爬虫名称是否正确
```bash
crawlo list # 列出所有可用爬虫
```

2. 检查爬虫文件是否在 `SPIDER_MODULES` 指定的包（默认 `<项目名>.spiders`）下

3. 检查爬虫类是否继承自 `Spider`
```python
from crawlo import Spider # 确保导入正确

class MySpider(Spider):  # 确保继承
    name = 'myspider'
```

### 问题 2: 导入错误

**错误信息**：
```
ModuleNotFoundError: No module named 'xxx'
```

**解决方案**：

1. 检查虚拟环境是否激活
```bash
# Windows
venv\Scripts\activate

# Linux/Mac
source venv/bin/activate
```

2. 重新安装依赖
```bash
pip install -r requirements.txt
```

### 问题 3: 配置错误

**错误信息**：
```
RuntimeError: Invalid configuration
```

**解决方案**：

检查 `settings.py` 是否有语法错误：
```bash
python -m py_compile settings.py
```

## 请求超时

### 问题 1: 连接超时

**错误信息**：
```
TimeoutError: Connection timed out
```

**解决方案**：

1. 检查网络连接
```bash
ping example.com
```

2. 增加超时时间
```python
# settings.py
DOWNLOAD_TIMEOUT = 30 # 30秒
```

3. 使用代理（`proxy` 是 `Request` 的构造参数；写在 `meta['proxy']` 里不会生效）
```python
yield Request(url, proxy='http://proxy:8080')
```

### 问题 2: 读取超时

**错误信息**：
```
TimeoutError: Read timed out
```

**解决方案**：

1. 目标网站响应慢
```python
# settings.py
DOWNLOAD_TIMEOUT = 60 # 增加到60秒
CONCURRENCY = 8 # 降低并发
```

2. 使用浏览器渲染
```python
yield Request(url, use_dynamic_loader=True)
```

## 数据未保存

### 问题 1: 文件为空

**现象**：运行后输出文件为空

**原因**：
- 爬虫没有提取到数据
- 选择器错误

**解决方案**：

1. 调试选择器
```python
async def parse(self, response):
    # 打印 HTML 查看结构
    print(response.text[:1000])

    # 测试选择器
    items = response.css('div.item').getall()
    print(f"找到 {len(items)} 个元素")
```

2. 检查 yield 语句
```python
# 确保有 yield
async def parse(self, response):
    yield {'title': 'test'}  # 测试是否能输出
```

### 问题 2: 数据库未写入

**现象**：数据没有保存到数据库

**解决方案**：

1. 检查数据库连接
```python
# settings.py
MYSQL_HOST = 'localhost'
MYSQL_PORT = 3306
MYSQL_USER = 'root'
MYSQL_PASSWORD = 'password'
MYSQL_DB = 'mydb'
```

2. 检查 Pipeline 是否启用
```python
# settings.py
PIPELINES = {
    'crawlo.pipelines.MySQLPipeline': 300,
}
```

3. 确认目标表已存在：`MySQLPipeline` 不会自动建表，表不存在时日志中有 `Table not found` 警告

4. 查看 Pipeline 日志
```bash
crawlo run myspider --log-level DEBUG
```

## 连接错误

### 问题 1: Redis 连接失败

**错误信息**：
```
redis.exceptions.ConnectionError: Error connecting to Redis
```

**解决方案**：

1. 检查 Redis 是否运行
```bash
redis-cli ping # 应返回 PONG
```

2. 检查连接配置
```python
# settings.py
REDIS_HOST = 'localhost'
REDIS_PORT = 6379
REDIS_PASSWORD = '' # 如果有密码
```

3. 启动 Redis
```bash
# Linux/Mac
redis-server

# Windows
redis-server.exe
```

### 问题 2: MySQL 连接失败

**错误信息**：
```
asyncmy.errors.OperationalError: (2003, "Can't connect to MySQL server on 'localhost'")
```

**解决方案**：

1. 检查 MySQL 是否运行
```bash
mysql -u root -p # 尝试登录
```

2. 检查连接配置
```python
# settings.py
MYSQL_HOST = 'localhost'
MYSQL_PORT = 3306
MYSQL_USER = 'root'
MYSQL_PASSWORD = 'password'
MYSQL_DB = 'mydb'
```

3. 创建数据库
```sql
CREATE DATABASE mydb CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
```

4. 报 `(2061, 'Public key retrieval is not allowed ...')`：MySQL 8 默认的 `caching_sha2_password`
   在未启用 TLS 的连接上无法完成认证，`MySQLPipeline` 目前也没有传 `ssl` 等连接参数的配置项。
   为爬虫建一个 `mysql_native_password` 用户：
```sql
CREATE USER 'crawler'@'%' IDENTIFIED WITH mysql_native_password BY '<密码>';
GRANT ALL ON mydb.* TO 'crawler'@'%';
-- 已有用户：ALTER USER 'crawler'@'%' IDENTIFIED WITH mysql_native_password BY '<密码>';
```
   MySQL 8.4 起该插件默认不加载，需在服务端配置 `mysql_native_password=ON`（9.0 起已移除）。

### 问题 3: MongoDB 连接失败

**错误信息**：
```
pymongo.errors.ServerSelectionTimeoutError
```

**解决方案**：

1. 检查 MongoDB 是否运行
```bash
mongosh # 尝试连接
```

2. 检查连接配置
```python
# settings.py
MONGO_URI = 'mongodb://localhost:27017'
MONGO_DATABASE = 'mydb'
```

## 403 Forbidden

### 问题：被目标网站拒绝

**错误信息**：
```
HTTP 403 Forbidden
```

**解决方案**：

1. 设置 User-Agent
```python
# settings.py
USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) ...'
```

2. 使用代理
```python
# settings.py
MIDDLEWARES = {
    'crawlo.middleware.ProxyMiddleware': 500,
}
PROXY_LIST = ['http://proxy1:8080']
```

3. 使用浏览器渲染
```python
yield Request(url, use_dynamic_loader=True)
```

4. Cloudflare 防护：在 `MIDDLEWARES` 中启用 `CloudflareBypassMiddleware`（1.8 起默认不启用），并可调整绕过使用的浏览器链（见 [Cloudflare 绕过指南](../guides/cloudflare-bypass.md)）
```python
# settings.py
CLOUDFLARE_BYPASS_DOWNLOADER_CHAIN = ['camoufox', 'cloakbrowser']
```

## 500 Internal Server Error

### 问题：目标服务器错误

**解决方案**：

1. 调整重试（`RetryMiddleware` 默认启用，500/502/503/504/408/429 会重试）
```python
# settings.py
MAX_RETRY_TIMES = 3
```

2. 添加延迟
```python
# settings.py
DOWNLOAD_DELAY = 2.0
```

3. 降低并发
```python
# settings.py
CONCURRENCY = 4
```

## 内存溢出 (OOM)

### 问题：进程被系统杀死

**解决方案**：

1. 限制队列大小
```python
# settings.py
SCHEDULER_MAX_QUEUE_SIZE = 5000
```

2. 降低种子水位（`start_requests` 在队列达到 上限 × 水位 时暂停，见 [背压系统](../guides/scheduling/backpressure.md)）
```python
# settings.py
SEED_QUEUE_WATERMARK = 0.3 # 1.8 默认运行时（LEGACY_ENGINE = False）
```

> 旧引擎（`LEGACY_ENGINE = True`）对应的是已弃用的 `BACKPRESSURE_*` 系列，2.0 随旧引擎删除，新项目不要再用。

3. start_requests 分批产出
```python
# settings.py
SPIDER_BATCH_SIZE = 500
```

## 爬虫卡住不动

### 诊断步骤

1. 查看日志
```bash
crawlo run myspider --log-level DEBUG
```

2. 检查队列状态
```python
# 在爬虫中
async def parse(self, response):
 queue_size = await self.crawler.engine.scheduler.async_size()
 self.logger.info(f"队列: {queue_size}")
```

3. 缩短进度日志间隔，观察请求数是否还在变化
```python
# settings.py
LOG_INTERVAL = 10 # LogIntervalExtension 输出间隔（秒，默认 60）
```

### 常见原因

| 原因 | 症状 | 解决方案 |
|------|------|---------|
| **队列空了**| 无错误，爬虫退出 | 检查 start_urls |
| **所有请求失败**| 大量错误日志 | 检查代理、UA |
| **死锁**| 卡住不动 | 降低并发、增加超时 |
| **等待响应**| 日志停止更新 | 检查网络、增加超时 |

## 深度优先调度不生效

### 问题：设置了 DEPTH_PRIORITY=1 但详情页没有优先处理

**现象**：
- 列表页和详情页的 priority 值相同
- 首个 Item 产出时间极慢（需要等所有列表页处理完才处理详情页）
- 子请求的 `response.meta['depth']` 与父请求相同（如都是 depth=1）

**原因分析**：

`depth` 由框架在处理回调输出时统一注入（1.8 默认运行时为 `crawlo/core/runtime/outputs.py`：子请求 `depth = 父请求 depth + 1`，
**已设置则不改**；旧引擎 `LEGACY_ENGINE = True` 时为 `Engine._handle_spider_output`，规则相同）。如果爬虫、中间件或工具函数
提前向 `request.meta` 写入了 `depth`（例如复制了父请求的 meta），框架会保留这个值，导致子请求 depth 错误。

**诊断步骤**：

在回调中打印父子请求的 depth：

```python
async def parse(self, response):
    self.logger.debug(f"depth={response.meta.get('depth')} priority={response.request.priority} url={response.url}")
```

正确情况下，子请求的 depth 比父请求大 1；`DEPTH_PRIORITY = 1` 时 depth 更大的请求先出队。

**解决方案**：

检查是否有代码提前设置了 `request.meta['depth']`，确保 `depth` 仅由框架传播：

```python
# 错误：不应手动注入 depth（包括整体复制父请求的 meta）
yield Request(url, meta={'depth': response.meta.get('depth', 0)})       # 会导致 depth 传播失效
yield Request(url, meta=dict(response.meta))                            # 同上，meta 中带着父请求的 depth

# 正确：只传自己的字段，让框架自动传播 depth
yield Request(url, meta={'page': 2})
```

> 提示：depth 由框架统一管理，爬虫、中间件或工具函数都不应提前注入 depth。

## Ctrl+C 无法停止爬虫

### 问题：按 Ctrl+C 后爬虫继续运行

**解决方案**：

Crawlo 默认处理 SIGINT / SIGTERM，无需配置：

- 第 1 次 Ctrl+C：优雅关闭，等待在途请求与管道收尾（浏览器下载器关闭较慢，最长等待 `DOWNLOADER_CLOSE_TIMEOUT` 秒）
- 第 2 次 Ctrl+C：`sys.exit(1)` 强制退出
- 第 3 次及以上：立即终止进程，不做任何清理

需要中断时保存进度，可开启 `CHECKPOINT_ENABLED = True` 与 `CHECKPOINT_SAVE_ON_SIGNAL = True`。

查看 [爬虫生命周期](../concepts/spider-lifecycle.md) 了解关闭机制。

## 日志不输出

### 问题：运行时看不到日志

**解决方案**：

1. 检查日志级别
```python
# settings.py
LOG_LEVEL = 'DEBUG' # 最详细
```

2. 检查日志输出
```python
# settings.py
LOG_FILE = 'spider.log' # 输出到文件
LOG_CONSOLE_ENABLED = True # 同时输出到控制台（默认 True）
```

---

**还有其他问题？**查看 [使用指南](../guides/index.md) 或提交 [GitHub Issue](https://github.com/crawl-coder/Crawlo/issues)。
