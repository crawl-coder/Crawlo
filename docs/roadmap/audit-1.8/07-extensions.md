# 扩展（crawlo/extensions）审计

> 范围：`crawlo/extensions/` 全部 36 个 .py（6380 行）。所有文件均已完整阅读。
> 标记：**[已验证]** = 读过调用链或跑过脚本（脚本在 本地验证脚本（未入库）、`exp2.py`）；**[推测]** = 未复现。

## 包职责与现状概览

这个包实际上是三块互不相关的东西放在一起：

| 子块 | 文件 | 行数 | 性质 |
|---|---|---|---|
| A. 扩展框架 + 内置扩展 | `__init__.py`(ExtensionManager)、`interfaces.py`、`log_stats.py`、`log_interval.py`、`logging.py`、`request_recorder.py`、`health_check.py`、`eventloop_lag.py` | 1418 | 真正的"扩展"：由 `EXTENSIONS` 加载、订阅 `crawler.subscriber` 事件 |
| B. 监控 | `monitor/` 下的 `base.py`、`monitor_manager.py`、`memory.py`、`mysql.py`、`redis.py`、`performance_monitor.py`、`__init__.py` | 1181 | 一半是扩展（Memory/MySQL/Redis 继承 BaseMonitorExtension），`performance_monitor.py` 是独立工具库，不是扩展 |
| C. 通知 | `notifications/` 共 21 个文件 | 3781 | **独立的同步通知库**（原 `crawlo.bot`），不是扩展。没有 `create_instance`，也不在 `EXTENSIONS` 里。只有 log_interval / eventloop_lag / cluster 三处调用它的 `async_send_crawler_alert` |

**默认启用**（`crawlo/settings/default_settings.py:710-719` 列了 8 个；其中 3 个默认通过 `NotConfigured` 被跳过）[已验证，exp2]：

| 扩展 | 默认是否启用 | 订阅的事件 | 后台任务 | 每事件开销 |
|---|---|---|---|---|
| LogIntervalExtension | 是 | opened / closed | `interval_log`（每 60 秒） | 无 |
| LogStats | 是 | closed、item_successful、item_discard、response_received（空函数）、request_scheduled | 无 | 每个 item / 每个请求一个 Task |
| CustomLoggerExtension | 否（`LOG_FILE=None`） | — | — | — |
| HealthCheckExtension | 是（`HEALTH_CHECK_ENABLED=True`） | opened / closed / response_received / request_scheduled | `_monitor_loop`（60 秒）+ `_dedup_rps_loop`（**每 1 秒**） | 每个请求、每个响应各一个 Task |
| Memory / MySQL / Redis Monitor | 否 | — | — | — |
| EventloopLagProbe | 是 | opened / closed | `_sample_loop`（1 秒）+ `_publish_loop`（5 秒）+ 一个立即崩溃的 `_monitor_loop`（见 BUG-1） | 无 |

**热路径开销实测** [已验证，exp2]：默认栈下，`REQUEST_SCHEDULED` / `RESPONSE_RECEIVED` 各有 2 个订阅者，`ITEM_SUCCESSFUL` 有 1 个。一次 `notify()` 约 **50 µs**：调用方的 `create_task(notify)` 一次，`notify` 内每个订阅者再 `create_task` 一次，再加 `wait_for`。直接 `stats.inc_value` 只要 **0.04 µs**。每个请求合计约 3 个事件 × 3 个 Task，而这些订阅者做的事只是把整数加 1。

**LogStats 是承重组件** [已验证]：`item_successful_count`、`item_discard_count`、`request_scheduler_count`、`start_time` 只由 LogStats 通过事件写入（grep `crawlo/pipelines/manager.py`、`crawlo/stats/collector.py` 没有直接写入的地方）。`StatsCollector._calculate_rate_metrics`（`crawlo/stats/collector.py:190-205`）和 LogInterval 都会读这几个值。用户如果从 `EXTENSIONS` 里去掉 LogStats，"items/min" 会恒为 0，速率指标也会消失。而且计数走的是 fire-and-forget 的 Task，关闭时可能少计。

## 逐文件审计

### crawlo/extensions/__init__.py（128 行）
- 职责：ExtensionManager，以及 9 个扩展类的懒导出（`__getattr__`）。
- 结论：**重写**（ExtensionManager 内部重写，公开名保留）。
- 逐符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `ExtensionManager` | 30 | frozen | 订阅规则靠 `hasattr` 猜，只覆盖 5 个事件，`spider_opened` 不在其中（`:68-91`），所以 opened 的订阅只能由各扩展在 `create_instance` 里自己做，规则不统一；没有统一的 close/stop | 按 `CrawlerEvent` 全量反射（`for ev in CrawlerEvent: getattr(ext, ev.value, None)`），统一订阅 opened；新增 `async close()` 依次调用 `ext.close()` |
| `__init__` | 32 | frozen | 无问题 | — |
| `create_instance` | 41 | frozen | 无问题 | — |
| `_add_extensions` | 44 | internal | `except Exception` 包装后抛 `ExtensionInitError`，可以接受 | 保留 |
| `_subscribe_extensions` | 68 | internal | 对"重复实例"（BaseMonitor 返回的 `enabled=False` 副本）也会订阅它的 request/response 回调，回调进入后立刻 `return`，但每个事件仍要付 Task 成本 | 对 `enabled=False` 的实例跳过订阅；或者让 create_instance 直接抛 `NotConfigured` |
| `__getattr__` | 95 | internal | 无问题 | — |

- 调用方：`crawlo/core/factories.py:120,150,165`（组件注册 `extension_manager`），`crawlo/crawler/_crawler.py:177-188`。另外 `crawlo/core/initialization/built_in.py:247-258` 的 `ExtensionsInitializer` 也会 `load_object(path)()` **无参实例化每个扩展**。所有内置扩展的构造函数都需要 `crawler` 参数，所以这里总会抛异常，然后被记成 warning（除非 `EXTENSIONS_STRICT`）。这是第二条加载路径，而且是坏的 [已验证：读代码；`LogStats()` 少参数必然 TypeError]。

### crawlo/extensions/interfaces.py（82 行）
- 职责：`IExtension` Protocol。
- 结论：**重写**（改为准确的签名，并移到不需要上层导入的位置）。
- 逐符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `IExtension` | 22 | 未列入 api-surface（grep 无匹配，内部） | 签名与实际事件参数不符：`item_successful(item)` 实际收到 `(item, spider)`（`pipelines/manager.py:227`）；`item_discard(item, reason)` 实际收到 `(item, exc, spider)`；`spider_closed()` 实际收到 `reason=` 关键字参数。全仓没有任何地方使用它（grep `IExtension` 只命中自身）。它在 TYPE_CHECKING 下导入 `crawlo.crawler` / `crawlo.http.response`，导致两条 import-linter 豁免（`pyproject.toml:110-111`） | 按真实 payload 重写；类型注解用 `Any` 或 `crawlo.typing` 里的 Protocol，消除两条豁免 |

- 调用方：无。

### crawlo/extensions/log_stats.py（62 行）
- 职责：通过事件给 4 个计数器加 1，并记录 start/end/cost_time。
- 结论：**合并到 StatsCollector / 调用点直接 inc**（类保留为空壳，做兼容）。
- 逐符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `LogStats` | 13 | frozen | 计数走事件 Task，单次约 50 µs，而直接 inc 只要 0.04 µs；去掉它会让核心指标消失（见概览） | 在 `PipelineManager`/`Engine._schedule_request` 处直接 `stats.inc_value`；StatsCollector 在 open/close 时写 start/end/cost_time；LogStats 保留为 no-op 并弃用 |
| `__init__` | 18 | — | 在构造时写 `start_time`，与 spider_opened 的时间点不一致 | 移到 StatsCollector.open_spider |
| `create_instance` | 25 | — | 无问题 | — |
| `spider_closed` | 30 | — | `time_diff` 解析字符串时间，可以接受 | 合并 |
| `item_successful` | 39 | — | 见类 | 合并 |
| `item_discard` | 45 | — | 同上 | 合并 |
| `response_received` | 52 | — | 空函数，但仍被订阅，每个响应白付一个 Task | 删除该方法（ExtensionManager 用 hasattr 判断，删掉即不再订阅） |
| `request_scheduled` | 57 | — | 同 item_successful | 合并 |

- 调用方：`default_settings.py:712`；`tests/unit/test_extensions_health_log_phase4.py`。

### crawlo/extensions/log_interval.py（436 行）
- 职责：周期性打印 pages/min、items/min、队列大小、背压；写入 `queue/backlog`、`queue/pending_count`、`downloader/p99_response_ms`、`pipeline/item/p99_latency_ms` 等 gauge；队列积压时发钉钉告警。
- 结论：**重写/拆分**：gauge 采集归 StatsCollector（或独立的 MetricsSampler），日志行留在本扩展，背压信息改由 QueueManager 提供公开方法。
- 逐符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| 模块级 `try import notifications` | 15-19 | — | 导入 log_interval 会连带导入整个通知库 + httpx + smtplib，并在导入时创建 3 个 `httpx.Client`。实测 log_interval 导入约 71 ms，其中通知约 40 ms、httpx 约 17 ms [已验证 `-X importtime`]；`except ImportError` 永远走不到（httpx 是核心依赖） | 在告警分支里懒导入；通过 `AlertSink` 协议注入 |
| `LogIntervalExtension` | 22 | frozen | 用进程级单例 MonitorManager 保证"每进程一个"：同一进程跑多个 crawler 时，只有第一个有间隔日志 [已验证 exp1：b.enabled=False 且无订阅] | 每个 crawler 一个实例，不注册到全局 |
| `__init__` | 24 | — | 用 `settings.get('INTERVAL', 60)` 而不是 get_int，传字符串时 `%` 会出错；`INTERVAL` 这个名字太泛 | `get_float('LOG_INTERVAL', fallback INTERVAL)` |
| `create_instance` | 51 | — | 见类 | — |
| `spider_opened` | 66 | — | 无问题 | — |
| `spider_closed` | 73 | — | 正确地 cancel 并 await 了任务，是全包写得最好的关闭逻辑 | 保留这一模式 |
| `_get_queue_size` | 88 | — | 与 `_resolve_queue_manager` 重复，有 5 层 hasattr 链 | 改用 `_resolve_queue_manager` |
| `_get_pending_count` | 109 | — | 读 `qm._queue.pending_info`（私有成员） | QueueManager 暴露 `pending_count()` |
| `_get_backpressure_info` | 130 | — | 编排三套背压读取 | QueueManager 暴露 `backpressure_snapshot()` |
| `_resolve_queue_manager` | 155 | — | 经 `self.stats.crawler` 绕路（为什么不直接用 self.crawler？） | `self.crawler.engine.scheduler.queue_manager` |
| `_get_queue_metrics` | 170 | — | 逐个猜 `max_queue_size/max_size/_max_size` | 公开属性 |
| `_get_smart_backpressure` | 187 | — | 读 `qm._intelligent_backpressure_enabled`、`_metrics_collector`、`_intelligent_calculator`（私有成员）；`calculate_delay()` 在日志路径里做计算 | 同上 |
| `_get_traditional_backpressure` | 208 | — | 读 `controller._strategy`（私有成员）；又用一套自己的估算覆盖控制器结论 | 同上 |
| `_estimate_backpressure` | 245 | — | 第三套阈值表，与 `_estimate_delay_from_utilization` 重复 | 删除，由 QueueManager 给出 |
| `_estimate_delay_from_utilization` | 262 | — | 重复 | 删除 |
| `_utilization_level` | 272 | — | 阈值 0.5/0.7/0.85 与 `MEMORY_BACKPRESSURE_*`（0.4/0.7）不一致 | 用配置 |
| `interval_log` | 283 | — | 在空闲判断之前每轮写 gauge，这是有意为之，可以接受；告警硬编码 `ChannelType.DINGTALK` | 告警渠道读 `NOTIFICATION_CHANNELS` |
| `_log_interval_stats` | 345 | — | 无问题 | — |
| `_find_engine` | 390 | — | 回退到 `crawler._engine` | 删除回退 |
| `_write_p99_metrics` | 397 | — | 读 `proc._processor`、`pm._pipelines`（私有成员）；这类指标应由下载器/管道自己写入 stats | 下载器/管道在采样时自己 set_value |

- 调用方：`default_settings.py:711`；`tests/unit/test_log_interval_pending_metric.py`、`test_extensions_health_log_phase4.py`；`examples/ofweek_standalone/settings.py`（INTERVAL）。

### crawlo/extensions/logging.py（55 行）
- 职责：当设置了 `LOG_FILE` 或 `LOG_ENABLE_CUSTOM` 时，再调用一次 `configure_logging(settings)`。
- 结论：**删除（需弃用期：是）**：日志配置属于初始化流程（`LoggingInitializer`），不应作为扩展。
- 逐符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `CustomLoggerExtension` | 12 | frozen | 在 ExtensionManager 加载阶段重配日志，与 LoggingInitializer 重复；模块名 `logging.py` 遮蔽了标准库名（包内 `import logging` 实际导入的是绝对路径的标准库，目前无害，但容易让人误读） | 1.8 改为 no-op 并发 DeprecationWarning，2.0 删除；从默认 `EXTENSIONS` 移除 |
| `__init__` | 18 | — | 同上 | — |
| `create_instance` | 33 | — | 无问题 | — |
| `spider_opened` | 48 | — | 这是**同步**方法，且签名带 `spider` 参数。ExtensionManager 不订阅 opened，所以它永远不会被调用；如果被订阅，`Subscriber.subscribe` 会抛 `ReceiverTypeError`（`event.py:143`）[已验证：读代码] | 删除 |

- 调用方：`default_settings.py:713`；`settings/validation.py`（LOG_ENABLE_CUSTOM）。

### crawlo/extensions/request_recorder.py（108 行）
- 职责：把请求/响应写成 JSONL 文件。
- 结论：**重写**（修 bug，改为非阻塞写入）。
- 逐符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `RequestRecorderExtension` | 13 | frozen | — | — |
| `__init__` | 19 | — | `self.enabled` 与 create_instance 的检查重复 | 删除 `enabled` |
| `create_instance` | 36 | — | 自己订阅 3 个事件，ExtensionManager 也会再订阅一次（bound method 相等，字典去重，无害但规则混乱） | 交给 ExtensionManager 统一订阅 |
| `request_scheduled` | 49 | — | `meta` 里出现不可 JSON 序列化的对象时会报错并丢记录 [已验证 exp1]；在事件循环里同步写文件并每条 flush | `json.dumps(default=repr)`；写入改成内存队列 + 后台线程/批量 flush |
| `response_received` | 68 | — | 同上 | 同上 |
| `spider_closed` | 86 | — | **BUG-2**：签名是 `(self, spider)`，但 `SPIDER_CLOSED` 只传 `reason=` 关键字参数，结果 TypeError，文件不关闭 [已验证 exp1] | `async def spider_closed(self, reason=None, **_)` |
| `_write_record` | 93 | — | 滚动只按大小、文件名按秒，同一秒内滚动会写回同一个文件 | 加序号 |

- 调用方：不在默认 EXTENSIONS 中；`docs/guides/extension-guide.md`。

### crawlo/extensions/health_check.py（219 行）
- 职责：统计请求/响应/错误率，每 60 秒打一份报告；另外每秒采样 dedup 计数，写入 `filter/duplicate_rps`。
- 结论：**拆分**：dedup RPS 采样移到 StatsCollector/Prometheus 后端（这是一个指标，不是健康检查）；健康报告保留。
- 逐符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `HealthCheckExtension` | 16 | frozen | 默认启用，每个请求和响应各产生一个事件 Task，只为给 3 个整数加 1。这些数字 StatsCollector 已经有（`response_received_count`、`response_status_code/*`），完全重复 | 周期内直接读 stats 求差分，不订阅逐请求事件 |
| `__init__` | 30 | — | 无问题 | — |
| `_safe_log` | 50 | — | 为了绕过基类把 logger 置 None 而存在 | 基类不再置 None，此方法即可删除 |
| `_track_task` | 56 | — | 用 `get_event_loop()`（3.10+ 已弃用风格）；自己管理任务集合，等于重造 TaskGroup | 基类统一提供 `self._spawn()` |
| `_cancel_extra_tasks` | 78 | — | 只 cancel 不 await | 基类统一 `await gather(..., return_exceptions=True)` |
| `_on_spider_closed_cleanup` | 87 | — | **BUG-3**：它 spawn 一个 `_log()` 任务来打"最终报告"，但基类紧接着把 `self.logger = None`（`base.py:162`），任务执行时 `_safe_log` 直接返回，最终报告永远不会输出 [已验证：读代码时序] | 在 close 里直接 `await self._check_health()` |
| `spider_opened` | 106 | — | 无问题 | — |
| `_dedup_rps_loop` | 115 | — | 每秒唤醒一次；4 个候选 key 硬编码类名（`AioRedisFilter/filtered_count`），自定义过滤器拿不到；把"新 item 数"当成"重复 RPS"的兜底，语义错误 | 改由 filter 基类写统一 key `filter/filtered_count`，Prometheus 用 `rate()` 计算 |
| `request_scheduled` | 160 | — | 见类 | 删除订阅 |
| `response_received` | 167 | — | 见类 | 删除订阅 |
| `_monitor_loop` | 177 | — | 无问题 | — |
| `_check_health` | 188 | — | 错误率阈值 0.1/0.05 硬编码 | 配置化 |

- 调用方：`default_settings.py:714`；`HEALTH_CHECK_*` 出现在 4 个项目模板和 `crawlo/constants.py`；`tests/unit/test_extensions_health_log_phase4.py`。

### crawlo/extensions/eventloop_lag.py（248 行）
- 职责：用 `call_later(0)` 测量事件循环延迟，写 P50/P95/P99 gauge，超阈值时告警。
- 结论：**保留**（修 BUG-1，与 log_interval 共用采样器）。思路本身正确、轻量。
- 逐符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| 模块级 `try import notifications` | 33-37 | — | 同 log_interval，导入期连带加载 httpx | 懒导入 |
| `EventloopLagProbe` | 40 | frozen | 继承 BaseMonitorExtension，但不实现 `_monitor_loop`，而是自己起了两个循环 | 实现 `_monitor_loop` 合并成一个循环（采样 1 秒，每 5 次发布一次） |
| `__init__` | 54 | — | 重复设置 `self.logger`（基类已设置） | 删除 |
| `from_crawler` | 87 | — | 全仓唯一的扩展 `from_crawler`，ExtensionManager 不会调用它 | 删除（或者全包统一用 from_crawler） |
| `spider_opened` | 90 | — | **BUG-1**：先起两个循环，然后 `super().spider_opened()` 又 `create_task(self._monitor_loop())`，基类实现直接 `raise NotImplementedError`，于是每次运行都会多出一个以异常结束的任务 [已验证 exp1：`Task finished ... exception=NotImplementedError`] | 实现 `_monitor_loop`，或者不调用 super |
| `spider_closed` | 107 | — | 正确 cancel + await，可以接受 | — |
| `_sample_loop` | 123 | — | `wait_for(fut, 5s)`：事件循环阻塞时 call_later 也会晚到，超时分支基本不会触发，可以接受 | — |
| `_publish_loop` | 170 | — | 告警硬编码 DINGTALK；`await async_send_crawler_alert` 最长会阻塞发布循环 10 秒（httpx timeout） | 用 `AlertSink`，fire-and-forget |

- 调用方：`default_settings.py:718`；`tests/unit/test_eventloop_lag.py`；`docs/guides/prometheus-integration.md`。

### crawlo/extensions/monitor/__init__.py（23 行）
- 职责：懒导出 3 个监控类。结论：**保留**。`__getattr__` 无问题。调用方：外部按短路径导入。

### crawlo/extensions/monitor/base.py（200 行）
- 职责：BaseMonitorExtension，负责配置开关、MonitorManager 单实例、订阅、WeakBound 弱引用。
- 结论：**重写**。核心问题是"进程级单例"模型与"每个 crawler 一份扩展"的语义冲突。
- 逐符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `BaseMonitorExtension` | 17 | 未列入 api-surface（内部） | 见下 | 新基类 `PeriodicExtension`：每个 crawler 一个实例，`interval` + `async tick()`，基类负责起停 |
| `__init__` | 57 | — | 无问题 | — |
| `crawler` property/setter | 66-75 | — | WeakBound 是为"MonitorManager 长期持有实例"打的补丁；不再全局持有就不需要它 | 普通属性 |
| `settings` property/setter | 77-88 | — | setter 只处理 None，其他值被静默忽略 | 删除 |
| `create_instance` | 95 | — | 已有注册实例时返回 `enabled=False` 的副本，这个副本仍会被 ExtensionManager 订阅 | 每个 crawler 独立实例 |
| `_subscribe_events` | 121 | — | 与 ExtensionManager 重复订阅 | 交给 ExtensionManager |
| `spider_opened` | 133 | — | 无问题 | — |
| `spider_closed` | 140 | — | **BUG-4**：调度器模式（`_INTERNAL_SCHEDULER_TASK=True`，由 `commands/job_executor.py:94` 设置）下，实例保持注册，但同时 `_bound=None`、`logger=None`。下一个 job 的 create_instance 发现已有注册实例，于是返回禁用副本，而旧实例的 spider_opened 并没有订阅到新 crawler。结果是 HealthCheck / EventloopLag / Memory / MySQL / Redis 监控**在第二个及以后的 job 里全部不运行** [已验证 exp1：job2 `h2.enabled=False, h2.task=None`；旧实例 `crawler=None, logger=None`]。另外 `logger=None` 是 BUG-3 的根因 | 去掉"调度器模式保持注册"；不再置 None |
| `_cancel_task` | 164 | — | 只 cancel 不 await（注释说"不能 await"，但 spider_closed 本身就是 async，可以 await） | `await` |
| `_on_spider_closed_cleanup` | 171 | — | 无问题（钩子） | 改成 async `close()` |
| `_monitor_loop` | 181 | — | 以抛异常的方式充当"抽象方法"，抛在后台任务里，所以没人看得到（BUG-1） | `abc.abstractmethod` |
| `is_scheduler_mode` | 191 | — | 见 BUG-4 | 删除 |
| `_unregister_on_spider_closed` | 197 | — | 同上 | 删除 |

- 调用方：health_check、eventloop_lag、memory、mysql、redis；`tests/unit/test_extensions_health_log_phase4.py`。import-linter 豁免 `monitor.base -> core.resource_scope`（`pyproject.toml:112`）。

### crawlo/extensions/monitor/monitor_manager.py（147 行）
- 职责：进程级"每种监控只允许一个实例"的注册表（threading.Lock + DI 容器 + RuntimeContext）。
- 结论：**删除（需弃用期：是）**。它正是 BUG-4 和多 crawler 只第一个生效问题的根源；公开名 `monitor_manager` 只有 `commands/cleanup.py:83` 在用。
- 逐符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `MonitorManager` | 11 | 未列入 api-surface | 用 `__new__` 实现单例，又同时放进 DI 容器和 RuntimeContext，三重单例；asyncio 单线程场景下 threading.Lock 没有必要 | 删除；1.8 保留空壳并发 DeprecationWarning |
| `__new__`/`__init__` | 20/28 | — | 同上 | — |
| `register_monitor`/`unregister_monitor`/`get_monitor` | 36/53/69 | — | 无问题（本身逻辑） | — |
| `stop_all_monitors` | 84 | — | 调用 `monitor.stop()`，但没有任何监控类实现 `stop`；全仓无调用方（grep 为 0） | 删除 |
| `cleanup` | 97 | — | 只 cancel `task`，漏掉 health 的 `_extra_tasks` 和 lag probe 的两个循环 | 由 ExtensionManager.close 负责 |
| `_resolve_runtime_context` | 110 | — | 与 performance_monitor.py:273 以及 notifications 下 9 份副本完全相同（共 11 份） | 删除 |
| `get_monitor_manager` | 123 | — | 三重查找 | 删除 |
| `__getattr__('monitor_manager')` | 144 | — | 兼容别名 | 保留到 2.0 |

- 调用方：`crawlo/core/application.py:50,154,257`；`crawlo/commands/cleanup.py:83`；log_interval、base。

### crawlo/extensions/monitor/memory.py（233 行）
- 职责：用 psutil 采集 RSS / 线程数，做趋势回归，检测"泄漏"。
- 结论：**保留**（迁移到新基类；回归逻辑与 mysql/redis 合并）。
- 逐符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `MemoryMonitorExtension` | 17 | frozen | — | — |
| `__init__` | 27 | — | `MEMORY_MIN_TREND_POINTS`、`MEMORY_LEAK_THRESHOLD_MB`、`MEMORY_STABLE_THRESHOLD_PCT` 没有默认值（default_settings 只有 4 个 MEMORY_* 键） | 补默认值或改成类常量 |
| `_on_spider_closed_cleanup` | 53 | — | 无问题 | — |
| `_monitor_loop` | 62 | — | 每轮新建 `psutil.Process()`；psutil 调用是同步的，但很快，可以接受；`memory_history.pop(0)` 是 O(n) | 缓存 Process；用 `deque(maxlen)` |
| `_establish_baseline` | 121 | — | 无问题 | — |
| `_calculate_memory_trend` | 134 | — | 与 mysql/redis 的 `_calculate_pool_trend` 是同一个线性回归，写了 3 份；`abs(slope_mb) < stable_threshold_pct` 把 MB 和百分比直接比较，单位不一致 | 抽出 `utils.stats.linear_slope()` |
| `_detect_issues` | 164 | — | 文案写 "MB/s"，实际单位是 MB/interval | 修正文案 |
| `_log_memory_status` | 193 | — | 无问题 | — |
| `create_memory_monitor` | 229 | 未列入 | 全仓 0 处调用（grep crawlo/tests/examples/docs） | 删除（内部，无需弃用期） |

- 调用方：默认 EXTENSIONS（默认关闭）；`examples/ofweek_standalone/.../of_week_with_notifications.py`。

### crawlo/extensions/monitor/mysql.py（163 行）
- 职责：读 `mysql/*` stats key 判断连接池泄漏，读 `MySQLConnectionPoolManager.get_pool_stats()`。
- 结论：**重写**（大部分是死代码）。
- 逐符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `MySQLMonitorExtension` | 14 | frozen | `_monitor_loop` 读的 `mysql/pool_usage_percent`、`mysql/connection_acquire_time`、`mysql/insert_success` 等 13 个 key，在 crawlo/ 中**没有任何写入方**（grep 只有本文件），所以趋势恒为 0，各项"失败率"检查永远不会触发 [已验证 grep] | 只保留 `_check_detailed_pool_status`（真实数据源），其余删除 |
| `__init__`/`_on_spider_closed_cleanup` | 24/37 | — | 无问题 | — |
| `_monitor_loop` | 43 | — | 同上 | — |
| `_calculate_pool_trend` | 68 | — | 3 份重复之一 | 公共函数 |
| `_collect_performance_metrics` | 85 | — | 读的全是不存在的 key | 删除 |
| `_check_detailed_pool_status` | 129 | — | 有效 | 保留 |
| `create_mysql_monitor` | 159 | — | 0 处调用 | 删除 |

- 顶层 `from crawlo.utils.db.mysql_connection_pool import ...`：该模块只依赖 asyncio/logging，导入安全 [已验证]。

### crawlo/extensions/monitor/redis.py（91 行）
- 职责：读 `redis/connections_used`、`redis/pool_size` 判断泄漏。
- 结论：**删除（需弃用期：是）或重写**：两个 key 都没有写入方（grep 为 0），扩展启用后什么也不做 [已验证]。如果要保留，应读 `GlobalRedisManager` 连接池的真实状态。
- 逐符号：`RedisMonitorExtension`(13, frozen) 整体失效；`_monitor_loop`(42) 用默认值 `pool_size=10`，usage 恒为 0；`_calculate_pool_trend`(69) 重复；`create_redis_monitor`(87) 0 处调用，删除。

### crawlo/extensions/monitor/performance_monitor.py（324 行）
- 职责：psutil 系统指标、计时器、装饰器。**不是扩展**。
- 结论：**合并到 MemoryMonitor / 删除（需弃用期：是）**。它与 memory.py 采集的是同一批 psutil 数据，`PerformanceTimer` 与 `utils` 里的计时工具重复。
- 逐符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `PerformanceMonitor` | 22 | 未列入 api-surface；`docs/guides/extension-guide.md:115` 有文档 | — | 弃用 |
| `__init__` | 25 | — | `metrics` 字典从未被写入 | — |
| `get_system_metrics` | 39 | — | **`psutil.cpu_percent(interval=1)` 会阻塞调用线程 1 秒**；在 `start_monitoring` 的协程里同步调用，等于每个周期**卡住事件循环 1 秒** [已验证：读代码 `:51`，`:165` 在 async loop 内直接调用] | `interval=None`，或用 `to_thread` |
| `log_system_metrics` | 112 | — | 同上 | — |
| `start_monitoring` | 154 | — | 任务存在 `self.monitor_task`，属性只在这里动态创建 | — |
| `stop_monitoring` | 176 | — | 无问题 | — |
| `PerformanceTimer` + 方法 | 187-233 | — | 每次实例化都建 logger 和 ErrorHandler，开销偏重 | 弃用 |
| `performance_monitor_decorator` | 236 | — | `get_logger(timer_name)` 返回值被丢弃；sync_wrapper 里那段 `iscoroutinefunction` 判断是死分支 | 弃用 |
| `_resolve_runtime_context`/`_get_performance_monitor` | 273/286 | — | 第 11 份 context 解析副本 | 删除 |
| `monitor_performance`/`get_current_metrics` | 306/317 | — | 后者与 `BackpressureMetricsCollector.get_current_metrics` 同名，容易混淆 | 弃用 |

- 调用方：`crawlo/core/application.py:51,251`；`tests/unit/test_performance_monitor.py`、`tests/integration/test_logging_final.py:32`。crawlo/ 内部无运行时调用。

### crawlo/extensions/notifications/__init__.py（145 行）
- 职责：重新导出约 50 个名字。结论：**保留**（frozen，api-surface §11.1）。
- 问题：急切导入全部子包，导入时创建 3 个 httpx.Client 并加载 smtplib，`import crawlo.extensions.notifications` 约 40 ms [已验证]。改成 `__getattr__` 懒导出。

### notifications/core/__init__.py（58 行）
- 重新导出。结论：**保留**。docstring 仍写着 "Bot 核心模块"（crawlo.bot 遗留）。

### notifications/core/models.py（122 行）
- 结论：**保留**。
- 逐符号：`NotificationType`(16)、`ChannelType`(25)、`NotificationMessage`(35)、`NotificationResponse`(64) 及其 `success_response`/`error_response`：无问题。`ChannelResponse`(97)：全仓除导出外没有使用方（grep 只命中 api-surface / `__init__`），而且 classmethod `success` 与 dataclass 字段 `success` 同名（`:112` 与 `:115`，有 noqa 标注）。由于 dataclass 字段默认值会把 classmethod 覆盖（字段默认 `True` 写回类属性），`ChannelResponse.success` 实际上是 `True` 而不是工厂方法 [推测，按 dataclass 语义]。frozen，只能保留，标记弃用。

### notifications/core/notifier.py（186 行）
- 结论：**重写**（改为原生异步）。
- 逐符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `NotificationDispatcher` | 22 | frozen | docstring 声称负责"处理发送失败和重试、管理优先级"，实际都没实现 | 修 docstring |
| `register_channel`/`unregister_channel`/`get_channel` | 43/58/75 | — | 无问题 | — |
| `send_notification` | 87 | — | 同步；吞掉异常 | 保留作为兼容 |
| `async_send_notification` | 111 | — | 用 `run_in_executor(None, …)` 包同步 httpx，占用默认线程池（与 Response.xpath 等共用） | channel 提供 `async asend()`，内部用 `httpx.AsyncClient` |
| `_resolve_notification_context` | 128 | — | 9 份副本之一 | 一个模块级 `_registry` |
| `get_notifier` | 141 | frozen | DI 容器 + NotificationContext + DCL 三重 | 简单的模块级惰性单例 |
| `reset_notifier` | 181 | 未导出 | 无问题 | — |

### notifications/core/handlers.py（433 行）
- 结论：**重写**（读配置方式错误，便捷函数大量重复）。
- 逐符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `CrawlerNotificationHandler` | 23 | frozen | — | — |
| `__init__` | 30 | — | 构造时读一次配置，之后整个进程缓存 | 支持显式传入 settings |
| `_load_config` | 35 | — | 通过 `crawlo.project.get_settings()` → `initialize_framework()` 读**全局**设置，而不是当前 crawler 的 settings。spider 的 `custom_settings` 里写的 `NOTIFICATION_ENABLED`/webhook 不会生效 [已验证：读 `project.py:428-446`]；在扩展里调用可能触发一次框架初始化；`NOTIFICATION_CHANNELS=[]` 时默认启用全部 5 个渠道，与 default_settings 注释"启用的渠道列表"语义相反 | `configure(settings)` 由 ExtensionManager / crawler 显式注入 |
| `_should_skip_duplicate` | 62 | — | 在实际发送**之前**就登记去重；发送失败后，同一条消息 5 分钟内的重试会被吞掉 | 发送成功后再登记 |
| `_send_if_enabled`/`_async_send_if_enabled` | 76/91 | — | 两份逻辑重复 | sync 版本调用 `asyncio.run`，或共用前置检查 |
| `send_status/alert/progress/data_notification` | 106-232 | frozen | 4 个方法只有 NotificationType 和 priority 不同 | 内部改为 `_send(type, …)` |
| `send_template_notification` | 234 | — | 一律按 STATUS 类型发送 | 允许传 type |
| `list_templates`/`add_custom_template` | 258/268 | — | 无问题 | — |
| `_resolve_notification_context`/`get_notification_handler` | 282/295 | — | 副本 | 同上 |
| 6 个同步便捷函数 | 321-407 | frozen | 渠道默认 DINGTALK；不能传 recipients，所以 SMS/Email 无法指定收件人 | 增加 `recipients=None` 参数（向后兼容的新增） |
| 3 个异步便捷函数 | 412-434 | frozen | 直接调用私有方法 `_async_send_if_enabled`；`async_send_crawler_progress` 缺失（与同步版不对称） | 补齐 |

### notifications/channels/__init__.py（38 行）
- 重新导出 + `ALL_CHANNELS`。结论：**保留**。

### notifications/channels/base.py（84 行）
- `NotificationChannel`(16, frozen)：ABC，只有同步 `send`。`format_message`(57) 没有任何子类调用；`verify_config`(76) 没有任何调用方。结论：**保留并扩展**：新增 `async asend()`，默认实现为 `to_thread(self.send)`，httpx 系渠道覆盖为原生异步。

### notifications/channels/dingtalk.py（227 行）/ feishu.py（244 行）/ wecom.py（216 行）
- 结论：**合并为 `WebhookChannel` 基类 + 3 个约 30 行的子类**。三者约 70% 相同：`__init__`、`set_config`、`send` 的 HTTP/JSON 判断、`_resolve_notification_context`、`get_xxx_channel`。
- 共同问题：
  - 每个模块导入时各自创建 `httpx.Client(timeout=10)`，共 3 个连接池，从不关闭（`dingtalk.py:25`、`feishu.py:23`、`wecom.py:23`）[已验证：3 个不同实例]。
  - `message.notification_type.value.title()` 结果被丢弃（`dingtalk.py:164`、`feishu.py:176`、`wecom.py:164`），死代码。
  - `logger.error` 之后又 `logger.exception(e)`，同一个异常打两次。
  - 告警文本未做 markdown 转义。
- 逐符号（差异部分）：

| 符号 | 文件:行 | 问题 | 更好的方案 |
|---|---|---|---|
| `DingTalkChannel._get_signed_url` | dingtalk:77 | 签名算法正确；`&` 拼接假定 URL 已带 `?access_token`，可以接受 | 保留 |
| `DingTalkChannel.send` | dingtalk:96 | 成功时不打日志，而 feishu/wecom 打 info，不一致 | 统一 |
| `FeishuChannel._get_signature`/`send` | feishu:71/94 | **BUG-6 [推测，未联网验证]**：飞书自定义机器人的签名校验要求 `timestamp`、`sign` 放在 **JSON body** 里，这里却放在 query params（`:114-128`），开启签名后很可能被拒；未开启签名时仍发送 `?timestamp=&sign=` 空参数 | 放进 body |
| `WeComChannel._get_signature` | wecom:75 | 企业微信群机器人没有签名机制，此方法从未被调用；`agent_id` 也未使用 | 删除（frozen 类的私有方法，可以删） |
| `WeComChannel._build_wework_message` | wecom:142 | 企业微信 markdown 消息不支持 `@all`/`<@mobile>`（只有 text 消息的 `mentioned_list` 支持）[推测] | 用 `mentioned_list`/`mentioned_mobile_list` |
| `get_*_channel` + `_resolve_notification_context` | 各文件尾 | 5 份副本 | 统一放进注册表 |

### notifications/channels/email.py（147 行）
- 结论：**重写**。
- 逐符号：

| 符号 | 行 | 问题 | 更好的方案 |
|---|---|---|---|
| `EmailChannel` | 23 | docstring 写的配置键是 `SMTP_HOST/SMTP_USER/SENDER_EMAIL`，config_loader 读的是 `EMAIL_HOST/EMAIL_USERNAME/EMAIL_FROM`，`docs/guides/notification-guide.md:62-67` 写的又是 `EMAIL_USER/EMAIL_RECIPIENTS`，三处不一致 [已验证 grep] | 统一为 config_loader 的键，并补进 default_settings |
| `set_config` | 49 | 不接收 to/tls 参数 | 增加 `to_addrs`、`use_tls` |
| `send` | 67 | **BUG-5**：config_loader 把 `EMAIL_TO` 写进 `email_channel._to_addrs`（`config_loader.py:128`），但 `send` 从不读取它，收件人取 `message.recipients or ['default@example.com']`（`:84`）。所有便捷函数都传 `recipients=[]`，所以**配置了 EMAIL_TO 的告警邮件实际发往 default@example.com** [已验证：读代码链]。`EMAIL_USE_TLS` 同样被忽略，始终 `starttls()`，465 端口（SMTPS）无法使用。`smtplib.SMTP` 没有设置 timeout，在 executor 线程里可能无限阻塞 | 使用 `_to_addrs`，支持 SSL/TLS 开关，设置 `timeout` |

### notifications/channels/sms.py（130 行）
- 结论：**删除（需弃用期：是）**，或者改成"未实现"时显式报错。
- `SmsChannel.send`(54)：**BUG-7**：这是一个**假实现**，只打日志就返回 `success_response`（`:85-92`），调用方会以为短信已发出。同时 `_template_code`、`_phone_numbers`（config_loader 写入）没有被读取；便捷函数 recipients 总是空，所以实际总是返回"未指定短信接收号码"错误 [已验证：读代码]。在 1.8 中应改为返回 `error_response("SMS provider not implemented")` 并发 DeprecationWarning。

### notifications/monitoring/__init__.py（48 行）、enums.py（188 行）、templates.py（247 行）
- 职责：14 个 MySQL/Redis/MongoDB 资源监控消息模板及其枚举。
- 结论：**保留（frozen），但冻结不再扩展；建议 2.0 删除**。框架内**没有任何代码**使用这些模板（grep crawlo/：只有 `core/application.py` 的类型注册；examples 里有 1 处）。MySQLMonitor/RedisMonitor 并不会用它们发告警。
- 逐符号：`ResourceTemplate`/`ResourceMonitorVariable`/`ResourceMonitorCategory`：纯枚举，无问题；`get_*_resource_templates` 4 个函数与 `templates.py` 的 `get_*_monitor_templates` 4 个函数功能重复（一组返回枚举，一组返回描述字典，api-surface 称之为"别名"，并不准确）。`ResourceMonitorTemplateManager.__init__`(89)：**副作用**：把 14 个模板写进**全局** MessageTemplateManager，并打 14 条 INFO 日志（`manager.py:222`）；`get_template`(95) 调用的是 `render_template`，没传变量，名不副实；`list_resource_templates`(103) 的描述字典与 RESOURCE_TEMPLATES 重复维护。

### notifications/templates/__init__.py（38 行）/ enums.py（411 行）/ manager.py（446 行）
- 结论：**保留（frozen），内部精简**。
- 问题：
  - 同一份"变量 → 中文描述"表维护了 **3 份**：`TemplateVariable.get_variable_info`（`enums.py:126`）、`COMMON_VARIABLES`（`manager.py:325`）、`TemplateVar` 的部分属性；模板描述也有 2 份（`TemplateName.get_template_descriptions` 与 `MessageTemplateManager.list_templates`）。应由一个数据源生成其余。
  - `MessageTemplateManager.__init__`：`DEFAULT_TEMPLATES.copy()` 是浅拷贝，内部 dict 共享；`add_template` 只替换整个条目，所以目前无害。
  - `_render_string`(153)：正则 `\{(\w+)\}|\{\{(\w+)\}\}` 中第一分支先匹配，`{{x}}` 实际渲染成 `{值}`（外层花括号保留）[推测，按正则语义]；`get_template_parameters`(241) 用的是另一个正则 `\{([^}]+)\}`，两者不一致。
  - `add_template` 每次打 INFO 日志。
  - `get_template_manager(custom_templates)`：只有第一次调用时 custom_templates 生效，之后被静默忽略。
- 调用方：handlers、monitoring/templates；`docs/reference/api-surface.md`。

### notifications/utils/__init__.py（28 行）
- 重新导出。保留。

### notifications/utils/deduplicator.py（197 行）
- 结论：**保留，简化**。
- 逐符号：`MessageDeduplicator`(18)：`is_duplicate` 每次调用都 O(n) 扫描清理过期记录（`:77`）；`_emergency_cleanup` 需要排序。改用 `OrderedDict` 按插入顺序从头部淘汰即可，代码量减半。threading.Lock 在 executor 路径下是必要的，可以接受。`add_message`/`clear_history`：无问题。`get_deduplicator(time_window)`：time_window 只有第一次生效。`reset_deduplicator`：无问题。

### notifications/utils/config_loader.py（228 行）
- 结论：**重写**。
- 逐符号：

| 符号 | 行 | 问题 | 更好的方案 |
|---|---|---|---|
| `_resolve_notification_context` | 22 | 副本 | — |
| `ensure_config_loaded` | 35 | 只要钉钉已经有 webhook（例如用户手动 `set_config`）就标记"已加载"并返回，于是**飞书/企微/邮件的 settings 配置永远不会被加载** [已验证：读代码 `:46-50`] | 删除这条捷径 |
| `load_notification_config` | 59 | 未导出，但被测试引用。回退路径用 `CrawloConfig.from_env()`，这是第三套配置系统；通过给私有属性 `_to_addrs`/`_use_tls`/`_template_code`/`_phone_numbers` 赋值来"扩展"渠道，而渠道从不读取（BUG-5/7） | `channel.configure(settings)`，每个渠道自己读自己的键 |
| `_get_settings_module_from_cfg` | 149 | 基于 `os.getcwd()` 读 crawlo.cfg，与 `crawlo.project` 的逻辑重复 | 删除 |
| `apply_settings_config` | 169 | 把全局 SettingManager 的所有大写属性复制成 dict；`dir(settings)` 对 SettingManager 拿到的是**类属性/方法名**，而不是配置键（配置存在内部字典里）。所以 `settings_dict` 很可能只有少量甚至没有配置键 [推测，需要核对 SettingManager 是否把键暴露为属性]；最后兜底 `import 'settings'`，会导入 cwd 下任意叫 settings 的模块 | 显式 `configure(settings)`，由 crawler 传入 |

- import-linter 豁免 3 条（`pyproject.toml:124-126`）。

## 跨文件问题

1. **"扩展"生命周期契约不统一** [已验证]
   - `create_instance`：BaseMonitor 系、LogInterval、RequestRecorder 在其中自己订阅事件；LogStats、CustomLogger 不订阅；EventloopLag 另有一个 `from_crawler`（`eventloop_lag.py:87`），从未被调用。
   - `spider_opened`：ExtensionManager **不订阅**（`__init__.py:68-91`），所以每个扩展只能自己订阅；CustomLogger 的 opened 是同步的，永远不会被调用。
   - `spider_closed` 签名有 4 种：`(reason='finished')`、`(**kwargs)`、`(spider=None, reason='')`、`(spider)`。最后一种（RequestRecorder）与事件 payload（`reason=`，见 `_crawler.py:325`）不兼容，导致 BUG-2。
   - 关闭：LogInterval / EventloopLag 会 cancel 并 await；BaseMonitor 只 cancel；Health 的额外任务也只 cancel；没有 `ExtensionManager.close()`。`MonitorManager.cleanup()` 是唯一的全局清理入口，但漏掉 3 类任务。实测正常关闭后任务都已结束（exp2 `after close: []`），但这依赖每个扩展各自写对。
2. **进程级单例与每个 crawler 一份的冲突**：MonitorManager 让 LogInterval 和全部 BaseMonitor 扩展每进程只运行一个，导致多 crawler 时只有第一个生效、调度器模式下第二个 job 起失效（BUG-4）[已验证]。WeakBound、`logger=None`、`_safe_log`、`_track_task` 这四个机制都是为这个设计打的补丁。
3. **指标重复采集**：
   - 响应计数：`middleware_manager.py:292` 写 `response_received_count`；HealthCheck 自己再计一份 total_responses / error_responses；LogStats.response_received 是空函数。
   - 请求计数：LogStats 写 `request_scheduler_count`；HealthCheck 写 total_requests。
   - start/end 时间：LogStats 写 start/end/cost_time；StatsCollector 写 `end_time` 并计算速率（`collector.py:101,190`）。
   - psutil：MemoryMonitor 与 PerformanceMonitor 采集同一批数据。
   - 周期任务：默认启用时有 5 个后台循环（`interval_log` 60 秒、health 60 秒、dedup_rps 1 秒、lag sample 1 秒、lag publish 5 秒）加一个立即崩溃的任务，可以合并成 1 个 1 秒的采样循环。
   - 背压阈值：log_interval 里有 3 套，与 `MEMORY_BACKPRESSURE_*` 也不一致。
4. **读私有成员**：log_interval 读 `qm._queue`、`_intelligent_backpressure_enabled`、`_metrics_collector`、`_intelligent_calculator`、`_backpressure_controller._strategy`、`_backpressure_threshold`、`engine._processor`、`pm._pipelines`、`crawler._engine`。
5. **`_resolve_notification_context` / `_resolve_runtime_context` 共 11 份完全相同的副本**：notifications 下 9 份，monitor_manager 和 performance_monitor 各 1 份。这 11 份也是 `extensions → core.application` 共 13 条 import-linter 豁免的来源（`pyproject.toml:113-127`）。
6. **分层违规**：
   - extensions（L4）向上导入 core（L3），共 15 条豁免，加上 interfaces 的 2 条。
   - cluster（L5）向上导入 extensions.notifications（`cluster/coordinator_messaging.py:14`，豁免 `pyproject.toml:100`）。
   - core.application（L3）在类型层面导入了 11 个 notifications/monitor 类，并在 `_bind_to_container` 里注册它们（`application.py:40-51,219-306`）。core 认识通知渠道的具体类，这是反向知识。
7. **通知库在导入期就有开销**：任何导入 log_interval 或 eventloop_lag（默认扩展）的进程都会加载 httpx、smtplib、整个通知包，并创建 3 个 Client（约 40 ms）[已验证]。`import crawlo` 本身不会触发（已验证 httpx 未加载），但第一次创建 crawler 时就会。
8. **配置键缺口**：
   - EMAIL_*（7 个）、SMS_*（6 个）在 `settings/validation.py:41-50` 中登记为已知键，但 default_settings 里没有默认值，api-surface §11.1 也只列了 `DINGTALK_/FEISHU_/WECOM_`。
   - 文档 `notification-guide.md:62-76` 用的键名（`EMAIL_USER`、`EMAIL_RECIPIENTS`、`SMS_API_URL`、`SMS_API_KEY`、`SMS_RECIPIENTS`、`SMS_SIGNATURE`）**代码一个都不读**。
   - `MEMORY_MIN_TREND_POINTS`/`LEAK_THRESHOLD_MB`/`STABLE_THRESHOLD_PCT`、`REQUEST_RECORDER_*`、`LOG_ENABLE_CUSTOM` 没有默认值。
   - `MYSQL_MONITOR_INTERVAL`、`REDIS_MONITOR_INTERVAL` 的默认值是 300，代码里的 fallback 是 60，不一致（`default_settings.py:686,693` 对比 `mysql.py:27`、`redis.py:26`）。
9. **告警渠道硬编码 DINGTALK**：log_interval:319、eventloop_lag:221、cluster coordinator_messaging。用户只配置飞书时，告警会被 `_channels` 检查放行，然后因为"钉钉 Webhook URL 未配置"而失败。
10. **crawlo.bot 遗留**：包已在 1.7.4 删除（`docs/reference/DEPRECATION.md:38,55`；`docs/releases/v1.7.4.md:40`）。遗留只剩名字：`core/__init__.py` 的 docstring "Bot 核心模块"、`NotificationContext.bot_config_loaded` 字段（`config_loader.py:41`）、测试文件名 `tests/unit/test_bot_notification.py`、`test_extreme_bot*.py`。examples 中两处注释已经改成新路径，没有残留导入。
11. **死代码汇总**（已 grep crawlo/tests/examples/docs）：`IExtension`（0 处使用）；`create_memory_monitor`/`create_mysql_monitor`/`create_redis_monitor`（0）；`MonitorManager.stop_all_monitors`（0）；`EventloopLagProbe.from_crawler`；`CustomLoggerExtension.spider_opened`；`WeComChannel._get_signature`；`NotificationChannel.format_message`/`verify_config`；`ChannelResponse`（仅导出）；mysql 的 `_collect_performance_metrics` 与 redis 的 `_monitor_loop` 读的是不存在的 key；`ExtensionsInitializer._initialize_extensions` 无参实例化扩展，必然失败（`built_in.py:254`）。

## 目标设计

```
crawlo/extensions/
  __init__.py          ExtensionManager（公开）+ 懒导出（不变）
  base.py              Extension 基类（新增，可选继承）+ PeriodicExtension
  log_stats.py         LogStats（1.8 改为 no-op + DeprecationWarning；计数下沉）
  log_interval.py      LogIntervalExtension(PeriodicExtension)：只负责打印
  health_check.py      HealthCheckExtension(PeriodicExtension)：读 stats 差分，不订阅逐请求事件
  eventloop_lag.py     EventloopLagProbe(PeriodicExtension)
  request_recorder.py  修签名；后台线程写入
  logging.py           CustomLoggerExtension：no-op 兼容壳
  monitor/             memory.py（保留）、mysql.py（只看真实池状态）、redis.py（弃用或接入真实池）、
                       base.py → BaseMonitorExtension = PeriodicExtension 的别名
                       monitor_manager.py（兼容壳，2.0 删除）、performance_monitor.py（弃用壳）
  notifications/       保持导入路径不变（frozen），内部重写；在 extra `crawlo[notify]` 下（httpx 已是核心依赖，故不新增依赖）
```

**1. ExtensionManager 契约（唯一的订阅点）**
- 加载：`cls.create_instance(crawler)`，抛 `NotConfigured` 表示跳过（不变）；同时接受 `from_crawler`（与 pipelines 统一）。
- 订阅：遍历 `CrawlerEvent`，若扩展有同名 **async** 方法就订阅，包括 `spider_opened`。非 async 的同名方法在加载时直接报错（而不是像现在这样静默不调用）。
- 扩展不再自己订阅（为兼容，ExtensionManager 订阅本身是幂等的，因为字典去重）。
- 统一签名约定（写入文档和 `IExtension`）：`spider_opened()`、`spider_closed(reason)`、`request_scheduled(request, spider)`、`response_received(response, spider)`、`item_successful(item, spider)`、`item_discard(item, exc, spider)`。
- 新增 `async close()`：在 SPIDER_CLOSED 之后由 Crawler 调用，依次 `await ext.close()`（如果有）。

**2. PeriodicExtension（替代 BaseMonitorExtension + MonitorManager + WeakBound）**
- 每个 crawler 一个实例，持有普通的 crawler 强引用（crawler 结束时 ExtensionManager 被释放，引用链自然断开）。
- `interval`、`async tick()`；基类在 opened 时 `create_task(self._run())`，在 close 时 cancel 并 await，并在 close 内同步跑一次 `final_tick()`（修 BUG-3）。
- 不再区分调度器模式（修 BUG-4），不再有进程级去重（修多 crawler 问题）。

**3. 热路径**：默认栈中不再有逐请求/逐 item 的事件订阅者。
- `item_successful_count`、`item_discard_count` 在 `PipelineManager`（`pipelines/manager.py:220-227` 旁）直接 `stats.inc_value`；`request_scheduler_count` 在 `Engine._schedule_request` 直接 inc。
- HealthCheck 改为在 tick 中读取 `response_received_count`、`response_status_code/*` 的差分。
- 这样 `notify()` 遇到空订阅者时零 Task 返回（`event.py:222`），每个请求省掉约 6 个 Task。
- 兼容开关：`EXTENSION_LEGACY_EVENT_COUNTERS=False`；设为 True 时 LogStats 恢复为事件计数（此时调用点不再 inc，避免重复计数）。

**4. 采样合并**：默认 3 个周期扩展各自一个 task（LogInterval 60 秒、Health 60 秒、Lag 1 秒）。`filter/duplicate_rps` 从 HealthCheck 移除，由 filter 写统一的 `filter/filtered_count`，速率交给 Prometheus `rate()`（1.8 中保留旧 gauge 的写入，但改到 LogInterval 的 tick 中，频率与 INTERVAL 一致；需要每秒精度时用 `DUPLICATE_RPS_SAMPLE_INTERVAL` 开关恢复 1 秒）。

**5. 背压与队列信息**：QueueManager 提供公开方法 `snapshot() -> QueueSnapshot(size, max_size, pending, bp_active, bp_delay, bp_level, bp_score)`，log_interval 删掉约 200 行的 hasattr 探测代码。p99 指标由下载器/管道自己写入 stats。

**6. 通知（库，不是扩展）**
- 一个 `_registry.py`：模块级惰性单例（notifier、handler、template_manager、deduplicator、channels），替代 11 份 `_resolve_*_context`，删除 notifications/monitor 对 `core.application` 的 15 条豁免。`NotificationContext` 在 1.8 保留，作为 registry 的只读视图（兼容）。
- `NotificationChannel` 新增 `async asend()` 和 `configure(settings)`；新增 `WebhookChannel` 基类（共享一个**懒创建**的 `httpx.AsyncClient`，加 close 钩子），DingTalk/Feishu/WeCom 继承它，每个子类只实现 `build_payload` 和 `sign`。同步 `send()` 保留（内部用懒创建的同步 Client）。
- 配置注入：新增 `configure_notifications(settings)`，由 Crawler 启动时用 **crawler.settings** 调用一次（修复 custom_settings 不生效）。`ensure_config_loaded`/`apply_settings_config` 保留为兼容入口，内部改为调用 `configure_notifications(get_settings())`。
- `async_send_*` 改走 `asend`，不再占用默认线程池。
- 告警出口：新增 `crawlo.alerting.AlertSink` 协议（放在 utils 层，例如 `crawlo/utils/alerting.py`：`async def alert(title, content, level)`）。log_interval、eventloop_lag、cluster 只依赖这个协议；通知包提供实现并在 configure 时注册；渠道列表取 `NOTIFICATION_ALERT_CHANNELS`（默认取 `NOTIFICATION_CHANNELS`）。这样 cluster 到 extensions 的豁免也能删除。
- EMAIL_*/SMS_* 写进 default_settings，并补进 api-surface 的设置键清单；修正 notification-guide 的键名。SMS 改为显式"未实现"错误，并发 DeprecationWarning。
- 依赖：httpx 目前是核心依赖（`setup.cfg` install_requires），通知不需要新增 extra。如果"更少依赖"的目标包括把 httpx 移出核心（HybridDownloader 默认已经走 aiohttp），可以让 WebhookChannel 改用 aiohttp，这样通知包无需 httpx。这是一个依赖层面的决策，与下载器切片联动。

**7. core.application 解耦**：`_bind_to_container` 中关于 notifications/monitor 的 11 个类型注册删除（registry 自己管理）；TYPE_CHECKING 导入同步删除。

**保持公开的**：api-surface §11、§11.1 的全部名字、导入路径、函数签名（只做向后兼容的新增，例如 `recipients=None`）。需要的兼容壳：`MonitorManager`/`monitor_manager`/`get_monitor_manager`（空实现 + 警告）、`BaseMonitorExtension`（PeriodicExtension 别名 + 兼容 `monitor_id`/`config_key` 类属性）、`PerformanceMonitor`、`CustomLoggerExtension`、`LogStats`。

## 工作项

| ID | 内容 | 文件 | 风险 | 工作量 | 兼容策略 | 验证 |
|---|---|---|---|---|---|---|
| E1 | 修 BUG-1：EventloopLagProbe 实现 `_monitor_loop`（合并两个循环），不再触发基类 NotImplementedError | eventloop_lag.py | 低 | S | 无行为变化 | exp1 中不再出现异常任务；test_eventloop_lag |
| E2 | 修 BUG-2：RequestRecorder.spider_closed 签名改为 `(reason=None, **_)`；`json.dumps(default=repr)` | request_recorder.py | 低 | S | — | exp1 中无错误、文件已关闭 |
| E3 | 修 BUG-5：EmailChannel 使用 `_to_addrs`、`EMAIL_USE_TLS`、SMTP timeout；去掉 `default@example.com` | channels/email.py、config_loader.py | 低 | S | 收件人以 EMAIL_TO 为准；显式传 recipients 时优先 | 用 smtpd 桩写单测 |
| E4 | 修 BUG-7：SmsChannel 返回 error 并发 DeprecationWarning | channels/sms.py | 低 | S | 2.0 删除 | 单测 |
| E5 | 修 ensure_config_loaded 的钉钉捷径；告警渠道从配置读取，不再硬编码 DINGTALK | config_loader.py、log_interval.py、eventloop_lag.py、cluster/coordinator_messaging.py | 低 | S | 默认值仍为 DINGTALK | 单测：只配飞书时能收到告警 |
| E6 | 确认/修复 BUG-6：飞书签名放进 body；企微 @ 改用 mentioned_list | feishu.py、wecom.py | 中（需真实 webhook 验证） | S | — | 对真实机器人手工验证 |
| E7 | ExtensionManager：统一订阅（含 opened）、同名非 async 方法报错、跳过 `enabled=False` 实例、新增 `close()`；Crawler 关闭时调用 | extensions/__init__.py、crawler/_crawler.py | 中 | M | 订阅是幂等的，旧扩展自订阅不受影响 | 新增契约测试：每个内置扩展都能通过 opened/closed(reason=…) |
| E8 | PeriodicExtension 替代 BaseMonitorExtension 内核；去掉调度器模式保持注册、WeakBound、logger=None；修 BUG-3、BUG-4；MonitorManager 改为兼容壳 | monitor/base.py、monitor_manager.py、health_check.py、memory/mysql/redis、log_interval.py、commands/cleanup.py | 中 | M | BaseMonitorExtension 保留为别名，`monitor_id`/`config_key` 继续生效；MonitorManager 发 DeprecationWarning | exp1 调度器场景中 job2 正常运行；两个并发 crawler 都有间隔日志；内存泄漏测试（weakref 断言 crawler 被回收） |
| E9 | 计数下沉：item/request 计数在调用点直接 inc；LogStats 改 no-op；HealthCheck 改读 stats 差分；删除 LogStats.response_received | pipelines/manager.py、core/engine.py、log_stats.py、health_check.py | 中（指标口径） | M | `EXTENSION_LEGACY_EVENT_COUNTERS` 开关 | 端到端跑 examples，比对 stats 键值；用 exp2 基准确认默认栈逐请求 Task 数为 0 |
| E10 | QueueManager.snapshot() 公开方法，log_interval 删掉私有成员探测；p99 指标由下载器/管道自己写入 | queue/queue_manager.py、log_interval.py、downloader、pipelines | 中 | M | gauge 键名不变 | test_log_interval_pending_metric、prometheus 测试 |
| E11 | dedup RPS：filter 写统一键，HealthCheck 不再每秒循环 | filters/__init__.py、health_check.py | 低 | S | 旧 gauge 继续写（低频），并提供开关恢复每秒采样 | prometheus 文档示例 |
| E12 | 通知 `_registry.py` 替代 11 份 context 解析；删除 15 条 import-linter 豁免；core.application 不再注册通知/监控类型 | notifications/**、monitor/*、core/application.py、pyproject.toml | 中 | M | NotificationContext 字段保留为 registry 视图 | `lint-imports` 通过；test_phase8_step83_registry_group_migration 需要调整（该测试检查 DI 注册） |
| E13 | WebhookChannel 基类 + `asend` + 懒创建 AsyncClient；三个渠道合并；async_send_* 不再走 executor；通知包改为懒导出 | channels/*、core/notifier.py、handlers.py、notifications/__init__.py | 中 | M | 同步 API 不变 | 用 httpx MockTransport 写单测；`-X importtime` 确认 log_interval 不再加载 httpx |
| E14 | `configure_notifications(crawler.settings)` 显式注入；`apply_settings_config` 改为兼容入口 | config_loader.py、handlers.py、crawler/_crawler.py | 中 | M | 旧函数保留 | 测试：spider custom_settings 中的 webhook 生效 |
| E15 | `AlertSink` 协议放在 utils 层；cluster、log_interval、eventloop_lag 改为依赖协议 | utils/alerting.py（新增）、上述 3 个文件 | 低 | S | — | 删除 `cluster -> extensions.notifications` 豁免 |
| E16 | 配置键补齐：EMAIL_*/SMS_*/MEMORY_* 默认值；MYSQL/REDIS interval fallback 与默认值一致；修正 notification-guide；api-surface 补充设置键 | default_settings.py、docs | 低 | S | — | 设置校验测试 |
| E17 | 弃用：CustomLoggerExtension（no-op）、PerformanceMonitor、RedisMonitor（或重写）、create_*_monitor（内部，直接删）、IExtension 重写；ExtensionsInitializer 不再无参实例化扩展（改为只校验 `load_object` 能否成功） | logging.py、performance_monitor.py、redis.py、memory/mysql、interfaces.py、core/initialization/built_in.py | 低 | S | DeprecationWarning，2.0 删除；从默认 EXTENSIONS 移除 CustomLogger | 测试中 `pytest -W error::DeprecationWarning` 时需为旧路径加豁免 |
| E18 | 模板描述表单一数据源（3 份变量表、2 份模板描述合一）；Deduplicator 改为 OrderedDict；ResourceMonitorTemplateManager 不再在构造时写入全局并打日志 | templates/*、monitoring/*、utils/deduplicator.py | 低 | S | 公开名不变 | 现有模板测试 |

建议顺序：先做 E1-E6（修 bug，可以进 1.7.x 补丁），再做 E7、E8（契约），然后 E9-E11（热路径），最后 E12-E15（通知与分层）和 E16-E18（收尾）。

## 发现的 bug

| ID | 位置 | 场景 | 是否复现 |
|---|---|---|---|
| BUG-1 | `eventloop_lag.py:105` + `monitor/base.py:137,181` | 默认启用。每次 spider 启动，`super().spider_opened()` 都会创建一个 `_monitor_loop` 任务，该任务立即以 `NotImplementedError` 结束（异常无人读取） | **已复现**（exp1：`Task finished … exception=NotImplementedError`） |
| BUG-2 | `request_recorder.py:86` | 启用 `REQUEST_RECORDER_ENABLED` 后，SPIDER_CLOSED 以 `reason=` 关键字参数调用 `spider_closed(self, spider)`，抛 TypeError，JSONL 文件句柄不关闭（最后一段可能未落盘，句柄泄漏）。另外 `meta` 中有不可序列化对象时，该条记录被丢弃 | **已复现**（exp1） |
| BUG-3 | `health_check.py:87-102` + `monitor/base.py:161-162` | 关闭时安排的"最终健康报告"任务，在 `self.logger=None` 之后才执行，`_safe_log` 静默返回，最终报告从不输出 | 读代码确认时序（未单独打印验证） |
| BUG-4 | `monitor/base.py:150-162,102-118` | 调度器模式（`crawlo` 定时任务，`job_executor.py:94`）下，第一个 job 结束后监控实例保持注册，但 crawler 和 logger 已被置空；第二个 job 起 HealthCheck / EventloopLag / Memory / MySQL / Redis 监控全部返回禁用副本，**不再运行**。同类问题：同一进程中多个 crawler 并发时，LogInterval 和全部 BaseMonitor 扩展只对第一个 crawler 生效 | **已复现**（exp1：job2 `h2.enabled=False, h2.task=None`；log_interval `b.enabled=False`） |
| BUG-5 | `channels/email.py:84` + `utils/config_loader.py:128-129` | 配置 `EMAIL_TO=[...]` 后发送告警邮件：`_to_addrs` 从不被读取，收件人回退为 `['default@example.com']`；`EMAIL_USE_TLS=False` 被忽略，465 端口无法使用；SMTP 无超时 | 读代码确认（未连 SMTP） |
| BUG-6 | `channels/feishu.py:114-128` | 开启飞书签名（`FEISHU_SECRET`）后，timestamp/sign 放在 query 中，而飞书要求放在 body，消息可能被拒（签名校验失败） | **推测**（未联网验证） |
| BUG-7 | `channels/sms.py:74-92` | SMS 渠道不调用任何服务商，直接返回"发送成功"；而便捷函数 recipients 总为空，实际总是返回"未指定号码"；`SMS_PHONE_NUMBERS` 被忽略 | 读代码确认 |
| BUG-8 | `utils/config_loader.py:46-50` | 用户手动 `get_dingtalk_channel().set_config(...)` 之后，settings 中的飞书/企微/邮件配置永远不会被加载 | 读代码确认 |
| BUG-9 | `core/handlers.py:35-60` + `config_loader.py:184-193` | 通知开关和 webhook 从全局 `get_settings()` 读取，spider `custom_settings` 中的通知配置不生效；`dir(SettingManager)` 未必能列出配置键（推测） | 前半读代码确认；后半推测 |
| BUG-10 | `monitor/performance_monitor.py:51,165` | `start_monitoring`/`monitor_performance()` 每个周期在事件循环线程内调用 `psutil.cpu_percent(interval=1)`，**阻塞事件循环 1 秒** | 读代码确认（默认未启用，只在用户显式调用时触发） |
| BUG-11 | `core/initialization/built_in.py:254` | `ExtensionsInitializer` 无参实例化每个扩展，所有内置扩展都需要 crawler 参数，于是每次初始化都产生 N 条 warning（`EXTENSIONS_STRICT=True` 时直接失败） | 读代码确认（不在本切片，但直接影响扩展加载） |
| BUG-12 | `monitor/mysql.py:43-127`、`monitor/redis.py:42-67` | 启用 MySQL/Redis 监控后，读取的 stats 键全仓无人写入，趋势和失败率检查永远不触发；Redis 监控完全无效 | grep 确认 |
