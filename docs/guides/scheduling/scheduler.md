# 定时任务调度器

> 内置 Cron + Interval 双触发模式，支持守护进程运行、自动重试、并发控制和资源监控。

## 概述

Crawlo 内置定时任务调度器，支持周期性执行爬虫任务。调度器以守护进程方式运行，按计划自动触发爬虫执行。

### 架构

```
┌──────────────────────────────────────────────┐
│ SchedulerDaemon │
│ │
│ ┌──────────┐ ┌──────────┐ ┌──────────┐ │
│ │ TimeTrigger│ │ JobRegistry│ │ JobExecutor│ │
│ │ ─ Cron │ │ ─ 注册 │ │ ─ 信号量 │ │
│ │ ─ Interval│ │ ─ 查询 │ │ ─ 超时 │ │
│ │ ─ 下次时间│ │ ─ 排序 │ │ ─ 重试 │ │
│ └──────────┘ └──────────┘ └──────────┘ │
│ │ │ │ │
│ ▼ ▼ ▼ │
│ ┌──────────────────────────────────────────┐ │
│ │ Resource Manager │ │
│ │ 资源监控（内存 / CPU 日志）+ 连接池管理 │ │
│ └──────────────────────────────────────────┘ │
└──────────────────────────────────────────────┘
```

## 快速开始

### 1. 启用调度器

```python
# settings.py
CRON_ENABLED = True
```

### 2. 配置定时任务

**Cron 表达式（精确到秒）：**

```python
CRON_JOBS = [
    {
        'spider': 'news_spider',
        'cron': '0 0 * * * *',  # 每小时整点
        'enabled': True,
        'priority': 10,
        'timeout': 3600,  # 单次超时（秒）
        'max_retries': 3,
        'retry_delay': 60,
        # 本次运行的 settings 覆盖（不是爬虫参数）
        'args': {'CONCURRENCY': 4, 'DOWNLOAD_DELAY': 1},
    },
]
```

`args` 是本次运行的 **settings 覆盖**：以 `process.crawl(spider, settings=args)` 传入，
优先级高于项目配置与爬虫的 `custom_settings`，键为配置名。它不是爬虫参数（不会设置为爬虫属性，
也不读取 `kwargs` 字段）；需要给爬虫传自定义值时，放一个自定义配置键，在爬虫里用
`self.crawler.settings.get('MY_KEYWORD')` 读取：

```python
{'spider': 'news_spider', 'cron': '0 0 * * * *', 'args': {'MY_KEYWORD': 'AI'}}
```

**时间间隔（更直观）：**

```python
CRON_JOBS = [
    {'spider': 'heartbeat', 'interval': {'seconds': 30}},  # 每 30 秒
    {'spider': 'checker', 'interval': {'minutes': 15}},  # 每 15 分钟
    {'spider': 'monitor', 'interval': {'hours': 1}},  # 每 1 小时
    {'spider': 'crawler', 'interval': {'days': 1}},  # 每 24 小时
    {'spider': 'report', 'interval': {'hours': 1, 'minutes': 30}},  # 每 1.5 小时（组合）
]
```

### 3. 启动

```bash
crawlo schedule
# 或
crawlo run schedule      # 需要在含 crawlo.cfg 的项目目录（或其子目录）中运行
# 或
python run.py --schedule
```

未启用（`CRON_ENABLED` 不为 `True`）时打印提示并以退出码 1 结束。

## Cron 表达式

### 格式

Crawlo 支持标准的 5 位和 6 位 Cron 表达式：

```
秒 分 时 日 月 星期 （6位，完整）
 分 时 日 月 星期 （5位，秒字段默认为 0）
```

### 字段语法

| 字段 | 范围 | 特殊字符 |
|------|------|---------|
| 秒 (可选) | 0-59 | `*` `*/N` `N` `N-M` `N/S` `N-M/S` `,` |
| 分钟 | 0-59 | `*` `*/N` `N` `N-M` `N/S` `N-M/S` `,` |
| 小时 | 0-23 | `*` `*/N` `N` `N-M` `N/S` `N-M/S` `,` |
| 日 | 1-31 | `*` `*/N` `N` `N-M` `N/S` `N-M/S` `,` |
| 月 | 1-12 | `*` `*/N` `N` `N-M` `N/S` `N-M/S` `,` |
| 星期 | 0-7（0 和 7 都表示周日） | `*` `*/N` `N` `N-M` `N/S` `N-M/S` `,` |

时间按守护进程所在机器的**本地时区**计算（`datetime.fromtimestamp`），不支持指定时区；
需要按 UTC 等其他时区触发时，请设置进程的 `TZ` 环境变量或换算成本地时间。

### 常用示例

| 表达式 | 含义 |
|--------|------|
| `0 0 * * * *` | 每小时整点 |
| `0 30 9 * * *` | 每天 9:30 |
| `0 0 0 * * 1` | 每周一凌晨 0:00 |
| `0 */15 * * * *` | 每 15 分钟 |
| `0 0 9,18 * * *` | 每天 9:00 和 18:00 |
| `0 0 */6 * * *` | 每 6 小时 |

## 完整配置参考

### 任务配置（CRON_JOBS 每个条目）

| 字段 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `spider` | `str` | — | 爬虫名称（必需） |
| `cron` | `str` | `None` | Cron 表达式，与 `interval` 二选一 |
| `interval` | `dict` | `None` | 时间间隔字典，与 `cron` 二选一；键只能是 `seconds` / `minutes` / `hours` / `days`，值为非负数且合计大于 0 |
| `args` | `dict` | `{}` | 本次运行的 settings 覆盖（键为配置名，如 `{'CONCURRENCY': 4}`），不是爬虫参数 |
| `enabled` | `bool` | `True` | 启用状态 |
| `priority` | `int` | `0` | 任务优先级（越小越优先） |
| `timeout` | `int` | `None` | 单次运行超时秒数（不设则用全局 `CRON_JOB_TIMEOUT`；每次重试单独计时） |
| `max_retries` | `int` | `0` | 失败后重试次数 |
| `retry_delay` | `int` | `60` | 重试间隔（秒） |

### 调度器全局配置

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `CRON_ENABLED` | `False` | 启用调度器 |
| `CRON_JOB_TIMEOUT` | `7200` | 全局任务超时（秒），任务级 `timeout` 优先级更高 |
| `CRON_CHECK_INTERVAL` | `1` | 调度检查间隔（秒） |
| `CRON_MAX_CONCURRENT` | `3` | 最大并发任务数 |
| `SCHEDULER_GRACEFUL_SHUTDOWN_TIMEOUT` | `60` | 守护进程停止时等待运行中任务完成的时长（秒），见[停止与信号](#停止与信号) |
| `CRON_RESOURCE_MONITOR_ENABLED` | `True` | 启用资源监控（需 psutil） |
| `CRON_RESOURCE_CHECK_INTERVAL` | `300` | 资源监控检查间隔（秒） |
| `CRON_RESOURCE_LEAK_THRESHOLD` | `3600` | 资源泄露检测阈值（秒）；当前守护进程的资源管理器中没有登记资源，泄露检测不会报告任何内容，见[资源监控](#资源监控) |

启动时每个任务都会校验：缺少 `spider`、cron 表达式非法、`interval` 含未知键（如把 `seconds`
写成 `second`）或不是正的时长、既没有 `cron` 也没有 `interval`、cron 表达式永远匹配不到（如
`0 0 30 2 *`，2 月没有 30 日）的任务会记录 `加载定时任务失败: ...` 并跳过，其余任务照常运行。

## 调度机制

### 主循环

调度器使用基于最近任务时间的智能 Sleep，避免忙轮询：

```python
# crawlo/commands/scheduler.py（示意）
while self.running:
    min_next = min(job.next_execution_time for job in jobs)
    sleep_sec = min(min_next - now, check_interval)
    await asyncio.sleep(sleep_sec)
    await self._check_and_execute_jobs()
```

### 并发控制

通过 `asyncio.Semaphore` 限制同时运行的任务数，默认最大 3 个并发：

```python
# crawlo/commands/job_executor.py
async def execute_with_semaphore(self, job):
    async with self._semaphore:  # Semaphore(CRON_MAX_CONCURRENT)，默认 3
        await self.execute_job(job)
```

### 任务重叠

同一个任务不会并发执行（`is_executing` 标志位互斥）：

```python
# crawlo/commands/job.py
def should_execute(self, current_time):
    if current_time >= self.next_execution_time and not self.is_executing:
        return True
    return False
```

下次执行时间在任务**开始时**就已算好（见下文）。任务运行时间超过触发间隔时，到点的那次不会并发启动，
而是在本次结束后的下一个检查周期（≤ `CRON_CHECK_INTERVAL` 秒）立即补跑一次；错过的多次触发不会排队累积。

### 同一爬虫的多个任务

同一个爬虫可以配置多个任务（例如不同的触发时间、不同的 `args`），每个任务独立计算下次执行时间、
独立重试：

```python
CRON_JOBS = [
    {'spider': 'news', 'interval': {'minutes': 10}},                         # 增量
    {'spider': 'news', 'cron': '0 0 3 * * *', 'args': {'CONCURRENCY': 2}},   # 每天 3 点全量
]
```

同一爬虫的任务**不会同时运行**（它们共用同一套队列 / 去重键）：到点时如果该爬虫的另一个任务仍在
运行，则等它结束后再启动。启动日志会提示 `爬虫 news 配置了 2 个定时任务，它们不会同时运行`。
执行统计（`get_stats()['job_stats']`）按爬虫名汇总。

### 任务超时

每次运行（首次运行与每次重试各自计时）超过任务的 `timeout`（未设置时为 `CRON_JOB_TIMEOUT`）后：

```
t=0          任务开始，is_executing=True
t=timeout    爬虫以 shutdown 结束：停止派发，取消在途请求（等待并发槽 / 下载中 / 下载重试中的请求），
             执行正常关闭流程（spider_closed、管道与下载器关闭；启用检查点且
             CHECKPOINT_SAVE_ON_SIGNAL = True 时保存检查点）；收尾超过 15 秒仍未结束则取消任务
             → 日志 "定时任务超时"，计为一次失败
             → 还有重试次数时，等待 retry_delay 秒后重试（重试同样受 timeout 约束）
             → 不再重试时 is_executing=False
之后         到点（或已过点则在下一个检查周期）正常触发下一次
```

被取消的在途请求按未完成处理，与 `crawlo run` 收到 Ctrl+C 时相同：分布式模式下不确认完成（不 XACK），
启用检查点并保存时写回检查点，下次运行从检查点恢复。

### 时间漂移防止

下次执行时间在任务开始时、基于**原定调度时间**（而非实际开始 / 结束时间）计算，
长时间任务不会让 cron 的触发时刻漂移：

```
cron '0 0 */6 * * *'（每 6 小时），0:00 的那次在 0:00 开始，耗时 2 小时：
  开始时算好下次 = get_next_time(0:00) → 6:00；2:00 结束，6:00 正常触发（对齐）

同一任务 0:00 开始、耗时 8 小时（超过间隔）：
  开始时算好下次 = 6:00；6:00 到点时任务仍在运行，不并发启动；
  8:00 结束后立即补跑一次（此时算好的下次 = get_next_time(6:00) → 12:00，下一次仍在 12:00 对齐）
```

interval 任务同理：下次时间 = 原定时间 + 间隔；补跑时已错过的时间点从当前时间重新计算。

### 停止与信号

守护进程处理 `SIGINT`（Ctrl+C）与 `SIGTERM`（`kill`、`docker stop`、systemd 停止）：

1. **第一次信号**：不再调度新任务（排队等待并发槽、等待重试的任务不再启动），等待运行中的任务完成，
   最多 `SCHEDULER_GRACEFUL_SHUTDOWN_TIMEOUT` 秒（默认 60）；超过后让这些任务的爬虫以 shutdown 结束
   （取消在途请求、执行正常关闭流程，启用检查点且 `CHECKPOINT_SAVE_ON_SIGNAL = True` 时保存检查点，
   日志 `定时任务被中断（调度器停止）`），随后清理 MySQL / Redis / MongoDB 连接池，以退出码 0 退出；
2. **第二次信号**：立即强制退出（退出码 1），不再等待任务收尾、不保存检查点。

定时任务触发的爬虫不会安装自己的信号处理器，信号始终由守护进程统一处理（`crawlo run` 单独运行爬虫时
的信号行为不变）。容器中运行时，请让停止宽限期（如 `docker stop -t`、Kubernetes
`terminationGracePeriodSeconds`）大于 `SCHEDULER_GRACEFUL_SHUTDOWN_TIMEOUT` 加上爬虫关闭所需时间，
否则进程会在收尾前被 SIGKILL。

## Cron vs Interval 对比

| 维度 | Cron | Interval |
|------|------|----------|
| 精度 | 秒级 | 秒/分/时/天 |
| 场景 | "每周一三五早上 8 点" | "每 2 小时" |
| 易读性 | 需要查表 | 直观 |
| 灵活度 | 高（可组合） | 低（固定间隔） |

**建议**：简单间隔用 `interval`，复杂时间规则用 `cron`。

## 监控与运维

### 查看执行统计

任务注册表属于 `SchedulerDaemon` 实例（不再使用全局 `get_job_registry()`，该函数已弃用），
需要通过 daemon 对象读取：

```python
from crawlo.commands.scheduler import SchedulerDaemon

daemon = SchedulerDaemon(settings)   # settings：项目配置（SettingManager）
for job in daemon.jobs:              # 已加载的任务，按 priority 排序
    print(f"{job.spider_name}: next at {job.get_next_execution_time()}")

stats = daemon.get_stats()           # 执行统计（启动后随任务执行更新）
print(stats['total_executions'], stats['job_stats'])
```

`crawlo schedule` 启动时也会在日志中列出已加载的任务及下次执行时间。

### 日志

```python
LOG_FILE = 'logs/scheduler.log'
LOG_LEVEL = 'INFO'
```

守护进程与它运行的爬虫使用项目的日志配置（`LOG_LEVEL`、`LOG_FILE` 等）；任务的 `args` 中的日志配置
（如 `'LOG_LEVEL': 'DEBUG'`）只对该任务的运行生效。项目未设置 `LOG_FILE` 时任务日志写入 `logs/crawlo.log`。

### 资源监控

`CRON_RESOURCE_MONITOR_ENABLED = True`（默认）且安装了 `psutil` 时，守护进程每
`CRON_RESOURCE_CHECK_INTERVAL` 秒以 **DEBUG** 级别记录自身的内存（RSS）、CPU 使用率，并执行一次垃圾回收：

```bash
pip install psutil
```

注意：资源泄露检测（`CRON_RESOURCE_LEAK_THRESHOLD`）检查的是守护进程自己的资源管理器，其中目前没有
登记任何资源（爬虫的资源由各次运行自行释放），因此**不会报告泄露**，也不能用来发现爬虫的内存泄漏。
需要监控内存时请以 DEBUG 级别查看上述日志，或使用外部进程监控。
