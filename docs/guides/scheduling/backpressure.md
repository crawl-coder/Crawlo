# 背压系统

背压（Backpressure）用于防止请求队列无限增长、耗尽内存：当消费（下载 + 解析）跟不上生产（`start_requests` 与回调产出的请求）时，让生产方停下来等。

---

## 什么是背压？

```
请求生成 (快) ──────> 队列 ──────> 请求处理 (慢)
 ↑
 队列满了怎么办？
 背压系统介入！
```

没有背压时，`start_requests` 可能一次性把几十万个请求塞进队列，内存持续上涨直至 OOM。

---

## 1.8 的背压模型

1.8 起（QUE-04 / CORE-05）容量控制只保留两层，不再在"队列远未满"时逐个 sleep：

| 层 | 作用对象 | 控制项 |
|----|---------|--------|
| **种子水位** | `start_requests` 产出的种子请求 | 队列长度达到 `队列上限 × 水位` 时暂停拉取下一个种子 |
| **硬上限** | 入队（种子与 `enqueue_request`） | 队列长度达到上限时按 `ENQUEUE_FULL_POLICY` 等待 / 丢弃 / 抛错 |

回调中 `yield` 的子请求不受队列上限阻塞，直接入队（否则回调等队列、队列等回调会死锁）；队列长度超过上限 2 倍时打印一次 WARNING，此时应改用 Redis 队列或调小水位。

### 1. 队列上限

```python
# settings.py
SCHEDULER_MAX_QUEUE_SIZE = 50000          # 内存 / Redis 队列共用（默认 50000）
```

1.8 起（SET-09）队列容量只由 `SCHEDULER_MAX_QUEUE_SIZE` 与种子水位决定。旧名
`MEMORY_SCHEDULER_MAX_QUEUE_SIZE` / `REDIS_SCHEDULER_MAX_QUEUE_SIZE` 作为别名继续生效（值转交给
`SCHEDULER_MAX_QUEUE_SIZE`，设置时 DeprecationWarning，计划 2.0 删除）。注意 Redis 队列此前默认上限为 100000，
升级后为 50000，需要更大队列时显式设置 `SCHEDULER_MAX_QUEUE_SIZE`。

### 2. 种子水位

种子生成的节奏由水位决定，实现取决于引擎：

- **新运行时**（`LEGACY_ENGINE = False`）：队列长度 < `队列上限 × SEED_QUEUE_WATERMARK` 时才从 `start_requests` 拉取下一个种子。

  ```python
  SEED_QUEUE_WATERMARK = 0.5  # 默认 0.5，取值 0~1
  ```

  `BACKPRESSURE_STRATEGY`、`ENABLE_CONTROLLED_REQUEST_GENERATION`、`REQUEST_GENERATION_BATCH_SIZE`、`REQUEST_GENERATION_INTERVAL` 在新运行时下不生效（设置了会给出 DeprecationWarning）。

- **现有引擎**（`LEGACY_ENGINE = True`）：内存队列长度达到 `队列上限 × BACKPRESSURE_RATIO` 时暂停生成，`BACKPRESSURE_ENABLED = False` 可关闭这一暂停。
  这两个键已弃用（SET-09），只在现有引擎下读取，2.0 随现有引擎删除：

  ```python
  BACKPRESSURE_ENABLED = True   # 默认 True（已弃用）
  BACKPRESSURE_RATIO = 0.75     # 默认 0.75（已弃用）
  ```

### 3. 队列满时的入队策略

```python
# settings.py
ENQUEUE_FULL_POLICY = 'drop_with_counter'  # block | drop_with_counter（默认）| raise
ENQUEUE_DROP_TIMEOUT = 50.0                # drop_with_counter / raise 的最长等待（秒）
ENQUEUE_BLOCK_TIMEOUT = None               # block 的最长等待（秒），None = 无限
ENQUEUE_BLOCK_STALL_ALERT_SECONDS = 120    # block 模式下既无入队也无出队时的停滞告警阈值（秒）
```

| 策略 | 队列满时的行为 |
|------|---------------|
| `block` | 等待直到有空位（受 `ENQUEUE_BLOCK_TIMEOUT` 约束，超时按丢弃处理） |
| `drop_with_counter` | 等待至多 `ENQUEUE_DROP_TIMEOUT` 秒，仍满则丢弃该请求，记 ERROR 日志并递增统计 `scheduler/enqueue_dropped_count` |
| `raise` | 等待至多 `ENQUEUE_DROP_TIMEOUT` 秒，仍满则抛 `QueueFullTimeout` 给调用方 |

不能接受丢请求的任务（如全量采集）建议使用 `block`。

---

## 旧版队列背压延迟（LEGACY_QUEUE_BACKPRESSURE）

1.8 之前，队列在使用率超过阈值后会对**每次入队**sleep 一段延迟，与硬上限叠加，使入队在远未满时就被拖慢。1.8 默认关闭，需要恢复旧行为时：

```python
# settings.py
LEGACY_QUEUE_BACKPRESSURE = True  # 计划 2.0 删除
```

开启后以下配置才会参与入队延迟计算（未开启时它们不影响入队）。这些键均已弃用（SET-09，不再出现在
`default_settings.py` 中，未设置时取下面的默认值），2.0 随旧路径删除：

```python
BACKPRESSURE_STRATEGY = 'queue_size'   # queue_size（默认）| adaptive（实验性）| composite
BACKPRESSURE_CHECK_INTERVAL = 0.1      # 背压检查间隔（秒）

# 内存队列
MEMORY_BACKPRESSURE_RATIO = 0.5        # 使用率达到该值开始延迟
MEMORY_BACKPRESSURE_DELAY_BASE = 0.5   # 基础延迟（秒）
MEMORY_BACKPRESSURE_DELAY_MAX = 5.0    # 最大延迟（秒）
MEMORY_BACKPRESSURE_WARNING_THRESHOLD = 0.4
MEMORY_BACKPRESSURE_CRITICAL_THRESHOLD = 0.7

# Redis 队列
REDIS_BACKPRESSURE_RATIO = 0.6
REDIS_BACKPRESSURE_DELAY_BASE = 0.5
REDIS_BACKPRESSURE_DELAY_MAX = 5.0
REDIS_BACKPRESSURE_WARNING_THRESHOLD = 0.5
REDIS_BACKPRESSURE_CRITICAL_THRESHOLD = 0.8
```

队列类型专属键（`MEMORY_` / `REDIS_` 前缀）未设置时回退到无前缀的 `BACKPRESSURE_RATIO`、`BACKPRESSURE_DELAY_BASE`、`BACKPRESSURE_DELAY_MAX`、`BACKPRESSURE_WARNING_THRESHOLD`、`BACKPRESSURE_CRITICAL_THRESHOLD`。旧路径下背压首次激活时会打印一条 INFO 日志：

```
Backpressure activated: queue=2955/8000 (utilization: 37%, delay: 0.50s, level: ...)
```

---

## 监控

- 统计项 `scheduler/enqueue_dropped_count`：因队列满被丢弃的请求数，非 0 说明上限偏小或消费过慢。
- 在爬虫中查看队列长度：

  ```python
  class MySpider(Spider):
      name = 'my_spider'

      async def parse(self, response):
          queue_size = await self.crawler.engine.scheduler.async_size()
          self.logger.info(f"队列大小: {queue_size}")
  ```

- 默认启用的 `LogIntervalExtension` 每 `LOG_INTERVAL` 秒输出一次抓取速率，可据此判断消费是否跟得上。

---

## 故障排查

### 问题 1: 日志出现 "Queue full timeout ... dropping request"

**原因**：队列长时间处于上限，`drop_with_counter` 策略在 `ENQUEUE_DROP_TIMEOUT` 后丢弃了请求。

**解决方案**：

1. 增大队列上限（`SCHEDULER_MAX_QUEUE_SIZE`）
2. 不允许丢请求时改用 `ENQUEUE_FULL_POLICY = 'block'`
3. 检查消费速度：数据库写入、选择器、网络是否成为瓶颈

### 问题 2: 队列长度超过上限 2 倍的 WARNING

**原因**：回调产出的子请求不受上限阻塞，单个页面产出大量链接时队列会超过上限。

**解决方案**：调小 `SEED_QUEUE_WATERMARK`，让种子更晚进入队列；数据量大时改用 Redis 队列。

### 问题 3: 升级到 1.8 后入队行为变化

1.8 默认不再有逐次入队延迟。依赖旧行为（例如用背压延迟间接限速）时，可临时设置 `LEGACY_QUEUE_BACKPRESSURE = True`；限速应改用 `DOWNLOAD_DELAY` / `CONCURRENCY`。

---

## 相关文档

- [使用指南概览](../index.md)
- [配置指南](../configuration/index.md)
- [核心概念](../../concepts/index.md)
- [分布式限流](../configuration/run-modes.md)
- [性能优化 FAQ](../../faq/performance.md)

---

**需要更多帮助？**查看 [常见问题](../../faq/index.md) 或提交 [GitHub Issue](https://github.com/crawl-coder/Crawlo/issues)。
