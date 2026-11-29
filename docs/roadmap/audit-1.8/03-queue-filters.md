# 队列与去重（crawlo/queue + crawlo/filters）审计

> 审计范围：`crawlo/queue/**`（27 个文件，7,748 行）与 `crawlo/filters/**`（4 个文件，1,144 行），合计 8,933 行（`wc -l`）。
> 每个文件均已完整阅读。标注 **[已验证]** 的结论来自阅读完整代码路径或运行脚本（脚本在 本地验证脚本（未入库）、`v2.py`，用 fakeredis 2.41 + redis-py 8.2，`.venv/bin/python -I` 运行）；标注 **[推测]** 的未复现。
> 公开 API 依据 `docs/reference/api-surface.md` §8/§9（行 222–260）。

---

## 包职责与现状概览

### 数据流（实际生效路径）

```
Scheduler.enqueue_request (core/scheduling/task_scheduler.py:356)
  ├─ dupe_filter.requested_async(request)   或  common_call(dupe_filter.requested)   (:369-372)
  ├─ set_request(request, DEPTH_PRIORITY)   (utils/request/request.py:152, 内部 priority -= depth*DEPTH_PRIORITY)
  └─ QueueManager.put(request, priority=request.priority, timeout)          (queue_manager.py:221)
        ├─ PriorityCalculator.calculate_priority + update_stats              (:252-256)  ← 非 Stream 时
        ├─ self.size() → 满则 Condition 等待 → QueueFullTimeout              (:259-286)
        ├─ BackpressureController.should_apply/calculate_delay → sleep       (:289-314)
        ├─ asyncio.Semaphore(max_queue_size)（仅内存）                         (:317-321)
        └─ isinstance 分派到后端 put                                          (:326-336)

Engine 派发 → Scheduler.next_request → QueueManager.get(timeout=0.01) → backend.get     (:400)
分布式 → Scheduler.next_request_blocking → QueueManager.get_blocking → backend.get_blocking (:453)
ACK/NACK → Scheduler.ack_request/nack_request → 直接访问 queue_manager._queue.ack/nack (task_scheduler.py:526-563)
```

### 组成

| 子模块 | 行数 | 角色 | 框架是否实际使用 |
|---|---|---|---|
| `queue_manager.py` + `queue_status.py` + `queue_backpressure.py` | 902+127+160 | 门面 + 两个 Mixin | 是（唯一入口） |
| `config.py` | 204 | QueueConfig.from_settings | 是 |
| `backends/memory.py` | 718 | `SpiderPriorityQueue`（实际用）+ `MemoryQueue`/`DomainAwareQueue`（框架不用） | 部分 |
| `backends/redis_priority.py` | 842 | ZSET + HASH 队列 | 是（AUTO 且 Redis 可用时默认！） |
| `backends/redis_stream.py` | 1216 | Stream + Consumer Group，ACK/重试/死信 | 是（distributed） |
| `backends/disk.py` | 634 | SQLite 队列 | 否（`QueueType.DISK` 未接入 `_create_queue`） |
| `interfaces.py` | 404 | `IQueue` ABC + `BackpressureableQueueMixin` + `IRequestQueue` Protocol | 仅 MemoryQueue/DiskQueue 继承；框架实际后端都不实现 |
| `backpressure/`（6 个文件） | 1,649 | Controller + 3 策略 + 「智能」采集器/计算器/监控 | Controller+QueueSizeStrategy 用；智能三件套在框架里是**死代码**（见下） |
| `priority_calculator.py` | 199 | 「智能优先级」 | 是（且语义反了，见 bug） |
| `task_tracker.py` | 163 | TaskResult + 错误分类 | 是（cluster） |
| `legacy_pickle.py` | 136 | 旧 pickle 数据识别/隔离/迁移 | 是 |
| `queue_types.py` / `exceptions.py` / `queue_helper.py` | 176/74/147 | 枚举/统计/异常/配置助手 | 部分；`queue_helper.py` 全包零引用 |
| `filters/__init__.py` | 185 | `BaseFilter` + FILTER_MAP | 是 |
| `filters/memory_filter.py` | 391 | MemoryFilter / MemoryFileFilter | 是 |
| `filters/aioredis_filter.py` | 476 | Redis SET 去重 | 是 |
| `filters/interfaces.py` | 92 | `IFilter` Protocol | 否（零引用） |

### 关键现状结论

1. **没有统一的队列接口**。实际在用的三个后端（`SpiderPriorityQueue`、`RedisPriorityQueue`、`RedisStreamQueue`）都**不继承** `IQueue`，签名各不相同：内存 `put(item, priority)` 返回 None、`get(timeout)` 返回 item；Redis 返回 bool；Stream 的 `get(consumer_name, timeout)`。`QueueManager` 靠 `isinstance` / `hasattr` / `_queue_type` 分支抹平（`queue_manager.py:326-336, 426-446, 458, 475-490, 518-536, 856`），调用方还要绕过门面直接摸 `_queue`（见“跨文件问题 1”）。
2. **`QueueManager.size()` 对两个 Redis 后端恒为 0** [已验证]：它只认 `qsize` 属性（`:475`），而 Redis 后端只有 `size()`。后果：Redis 队列的硬上限、背压、生成侧背压（`engine_generation.py:61-71`）全部失效；ZSET 队列的 `async_empty()` 恒为 True（`:534-536`）。
3. **put 外面包了 4 层容量控制**：`size()` 硬上限 + Condition、`BackpressureController` 延迟、内存专用 `Semaphore(max_queue_size)`、`SpiderPriorityQueue` 自己的 maxsize（=0 未用）；另有 `MemoryQueue`/`DiskQueue` 内置的 `BackpressureableQueueMixin`（框架不走）。真正需要的只有一层。
4. **优先级模型三处互相打架**：`Request` 内部取反存储（数值小先出）；`set_request` 再减 `depth*DEPTH_PRIORITY`；`PriorityCalculator` 把 `request.priority` **再加一遍**并且「降低优先级」用的是减法（实际是**提高**）[已验证]；Stream 后端按 `priority<0` 分流到高优流，而默认 `DEPTH_PRIORITY=1` 使几乎所有请求 `priority<=-1` → 全部进高优流 [已验证]。
5. **ZSET 后端不是可靠队列**：key = `hash(url) & 0x7FFFFFFF`（`redis_priority.py:760`），同 URL 不同 method/body 被合并、31 位哈希碰撞覆盖、进程间 `PYTHONHASHSEED` 不同；出队后 data HASH 永不删除（Redis 内存泄漏）[已验证]；`ack` 空实现，出队即丢（at-most-once），`fail()` 全包无调用者。
6. **Stream 后端整体设计合理**（Lua 原子 ACK/重试/死信、XAUTOCLAIM 回退、孤儿回收），但有：`empty()` 用字符串比较消息 ID → 漏判 [已验证]；每次出队 2 次 XREADGROUP，各阻塞 10ms [已验证]；`MAXLEN ~` 会裁掉未投递/未 ACK 的消息（违背 at-least-once）。
7. **去重**：`BaseFilter` 同时有同步 `requested` 与（子类自加的）`requested_async`，接口不统一；`MemoryFileFilter` 没有 `requested_async`，走 `BaseFilter.requested → add_fingerprint` 每个新请求触发 DeprecationWarning（测试里 `error::DeprecationWarning` 下直接抛）且每条指纹 `fsync` 阻塞事件循环 [已验证]；`AioRedisFilter` 是 SISMEMBER→SADD 非原子两步（分布式下竞态重复），一次连接失败后永久关闭去重。
8. **背压「智能」三件套（MetricsCollector/IntelligentCalculator/Monitor，856 行）在框架里不生效**：只有未被框架使用的 `MemoryQueue` 会启动它们；`QueueManager` 在 `MEMORY_MONITOR_ENABLED=True` 时构造的 `IntelligentBackpressureCalculator(base_delay=0.5)` 没有 metrics_collector，`calculate_delay()` 恒返回 0（`intelligent_calculator.py:101-102`）。

---

## 逐文件审计

### crawlo/queue/__init__.py (24 行)
- 职责：再导出 QueueManager、register/unregister、QueueConfig、QueueType、4 个后端、TaskTracker/TaskResult。
- 结论：**保留**。注意：顶层直接 import `redis_priority`/`redis_stream`，而它们 `import msgpack`、`from crawlo import Request`；`queue_manager.py:31-40` 的 `try/except ImportError` 形同虚设（`__init__` 已无条件导入）。`redis`、`msgpack` 本就是硬依赖（`requirements.txt:12,17`），所以 `REDIS_AVAILABLE` 恒为 True —— 可删掉这层伪可选。
- 符号：仅 `__all__`，无问题。
- 调用方：`tests/` 41 个文件 import `crawlo.queue`/`crawlo.filters`；`core/scheduling/task_scheduler.py:17-21`。

### crawlo/queue/backends/__init__.py (14 行)
- 职责：再导出 4 个后端。结论：**保留**。无问题。

### crawlo/queue/queue_manager.py (902 行)
- 职责：选择后端（AUTO 探测 Redis）、创建后端、统一 put/get/size/empty、背压与满队列阻塞、健康检查与回退、打印去重配置。
- 结论：**重写**（保留公开签名）。它承担了“后端选择 + 后端构造（含 Stream 13 个配置项读取）+ 容量控制 + 背压 + 优先级计算 + 健康回退 + 去重日志”7 件事，且因后端没有统一接口而充满 isinstance 分支。目标：后端实现统一 `QueueBackend` 协议后，QueueManager 只剩“选后端 + 一层容量控制”，约 200 行。
- 逐个符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `_QUEUE_BUILDERS` | 50 | 否 | 键为 `QueueType`，无法注册新类型 | 键改为字符串 |
| `register_queue_backend` | 53 | 是(frozen) | ① 字符串必须已是 `QueueType` 成员（`:62-67`），第三方**无法新增**类型，只能覆盖内置；② api-surface 写的是 `(name, backend_cls)`，实际是 `(queue_type, async builder(qm))`，文档与实现不符；③ 注册的后端在 put/get 里被当作内存队列处理（put 传 `(priority, request)` 元组，`:335`），契约未文档化 | 接受任意字符串名；builder 返回实现 `QueueBackend` 协议的对象；文档改正 |
| `unregister_queue_backend` | 74 | 是(frozen) | 无问题 | 同上随键类型调整 |
| `QueueManager` | 87 | 是(frozen) | 继承 2 个 Mixin，Mixin 用 `# type: ignore` 访问宿主属性（`queue_status.py` 每行都是） | Mixin 合回类或改为组合 |
| `__init__` | 90 | 是 | 策略工厂代码与 `queue_backpressure.py:121-145`、`core/engine_helpers.py` 三处重复；读 `MEMORY_MONITOR_ENABLED` 构造的智能计算器无 collector，恒 0（死代码） | 一个 `build_backpressure(config)` 函数 |
| `logger` / `error_handler` | 165/171 | 否(属性) | 注释“延迟初始化避免循环依赖”；`error_handler` 全文件无使用 | 删 `error_handler`；logger 直接模块级 |
| `initialize` | 176 | 是 | 返回值语义“是否切换了队列类型”是给 Scheduler 用的隐式协议；吞掉所有非 distributed 异常返回 False，导致后续 put 抛 `RuntimeError("队列未初始化")` | 返回枚举/抛异常；回退逻辑集中在 `_determine_queue_type` |
| `put` | 221 | 是 | ① 优先级二次叠加（见 bug B4）；② `hasattr(self,'config')`、`hasattr(self,'_backpressure_controller')` 冗余防御；③ 内存与 Redis 两套容量机制叠加（size+Condition 与 Semaphore）；④ 对 Redis，`size()` 恒 0 → 硬上限与背压不生效（bug B1）；⑤ 背压分支每次入队调用 `size()` 2–6 次（should_apply/calculate_delay/get_metrics 各一次）；⑥ `except Exception` 吞所有错误返回 False | 一层容量控制：后端提供 `size()`，put 内只做“满则等/超时抛”；背压延迟移到生成侧（引擎已有一层） |
| `_wait_for_space` | 362 | 否 | 对 Redis 永不触发（size=0）；Condition 唤醒只在本进程 get 后，跨进程消费者无法唤醒，只能等到 timeout（`wait_for` 超时后重查，有界） | 保留，但 Redis 下需要轮询唤醒（每 N ms 重查 size） |
| `_notify_space_available` | 392 | 否 | 每次 get 成功都 `async with Condition` + notify_all，即使无人等待 | 先判断 `_pending_enqueue_count>0` |
| `get` | 400 | 是 | timeout 硬编码 0.01 → Redis ZSET 后端在空队列时每次调用 ~10 次 ZPOPMIN + 1 PING；Stream 2 次 XREADGROUP 各阻塞 10ms；元组解包、`hasattr(url)` 检查只因后端返回值不统一 | 后端统一返回 `Request | None` |
| `get_blocking` | 453 | 是 | 对 ZSET 用 BZPOPMIN（但 distributed 必升级为 Stream，故 ZSET 的 get_blocking 实际无调用者）；内存 fallback 到 0.01s 的 get，不是阻塞 | 内存后端直接 `asyncio.wait_for(queue.get(), timeout)` |
| `size` | 469 | 是 | **只认 `qsize`**，Redis 后端恒返回 0 [已验证 v1.py#1]；`inspect.iscoroutinefunction` + `int(str(result))` 奇怪防御 | 统一 `await backend.size()` |
| `max_size` | 497 | 是 | 无问题 | — |
| `pending_enqueue_count` | 502 | 否(未列入api-surface) | 无问题 | — |
| `async_empty` | 510 | 是 | ZSET 后端无 `empty()` → 走 `size()==0` → **恒 True** [已验证]；Stream 用后端 empty（有 bug B6）；异常时内存返回 True（可能误判退出），Stream 返回 False，不一致 | 统一 `await backend.empty()`；异常一律保守返回 False |
| `close` | 542 | 是 | 无问题 | — |
| `_log_dedup_config` | 556 | 否 | 队列层打印过滤器/管道配置，职责错位；用字符串包含 `'redis'` 判断持久化 | 移到 Scheduler |
| `_test_redis_connection` | 594 | 否 | 每次 initialize 新建一个连接 ping 再关；`except Exception` 吞掉认证错误，认证失败被当成“Redis 不可用”静默降级到内存 | 区分 AuthenticationError 并报错 |
| `_determine_queue_type` | 605 | 否 | 100 行，4 个分支重复“REDIS_AVAILABLE/redis_url/ping”三段检查与错误文案；`QueueType.DISK` 落入 `else: raise ValueError`，但 DISK 是公开枚举 | 表驱动：`(type, run_mode) → (需要redis?, 可降级?)` |
| `_create_queue` | 707 | 否 | Stream 分支 13 次 `safe_get_config(self.config.settings if hasattr(...) else None, ...)` 样板；ZSET 与 Stream 两段相同的 `RedisKeyManager` 解析；内存分支 `hasattr(queue,'_bp_delegate')` 对 `SpiderPriorityQueue` 恒 False（死代码）；ZSET 不传 cluster/sentinel 配置（Stream 传），两个 Redis 后端支持的拓扑不一致 | 每个后端 `from_config(QueueConfig)` 类方法；QueueConfig 承载所有键 |
| `_health_check` | 850 | 否 | ZSET 的 connect 在这里做（lazy），Stream 在 `_create_queue` 做，不对称；回退时重建 Semaphore 但未重建背压（`_apply_memory_backpressure_config` 已处理） | 健康检查合并进 `_determine_queue_type` |

- 调用方：`core/scheduling/task_scheduler.py:150`（唯一构造点）；`core/engine_helpers.py:44-49`、`core/engine_distributed.py:217-224`、`cluster/coordinator_lifecycle.py:73-76`、`extensions/log_interval.py:120-124` 读取 `queue_manager._queue`；tests 多处。

### crawlo/queue/queue_status.py (127 行)
- 职责：`QueueStatusMixin.get_status / get_queue_stats / _get_queue_info`。
- 结论：**合并到 QueueManager**（并修 bug）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `QueueStatusMixin` | 13 | 否（方法经 QueueManager 公开） | 每行 `# type: ignore` | 并入 QueueManager |
| `get_status` | 16 | 是 | 无问题 | — |
| `get_queue_stats` | 33 | 是(frozen) | **必抛 AttributeError**：访问 `BackpressureController.backpressure_ratio/concurrency_limit/current_concurrency`（`:88-90`），这些属性不存在 [已验证 v1.py#4]；`current_queue_size` 永远是字符串 `'async_required'`；`priority_calculator_stats_detail` 把整个统计字典复制出来（最多 1 万 URL） | 改为 async 或返回已缓存 size；只返回计数 |
| `_get_queue_info` | 113 | 否 | 无问题 | — |
- 调用方：`get_status` 被 `task_scheduler.py:284` 调用；`get_queue_stats` 只在 `tests/arch/api_signatures_baseline.json` 签名基线中出现（说明从未被真正调用，才没人发现它必崩）。

### crawlo/queue/queue_backpressure.py (160 行)
- 职责：AUTO 模式确定后端后，按 REDIS_/MEMORY_ 前缀重写 `config` 中容量与背压参数并重建 Controller。
- 结论：**合并到 config.py**（前缀解析应在 `QueueConfig.from_settings(settings, resolved_type)` 一次完成）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `QueueBackpressureMixin` | 12 | 否 | 第 3 套背压默认值（memory ratio 0.8/base 0.1/max 1.0；redis 0.6/0.5/5.0），与 default_settings（memory 0.5/0.5/5.0，`default_settings.py:79-81`）、`QueueConfig.from_settings`（memory 0.8/0.2/2.0）、`QueueConfig.__init__`（0.8/0.5/5.0）共 4 套不同默认值 | 默认值只放 default_settings |
| `_apply_redis_backpressure_config` | 15 | 否 | 改写 `self.config.max_queue_size` 等——但对 Redis 而言 size 恒 0，这些参数实际无效 | 同上 |
| `_apply_memory_backpressure_config` | 61 | 否 | 同上 | 同上 |
| `_recreate_backpressure_controller` | 107 | 否 | **硬编码 `enabled=True`、丢弃 intelligent_calc** → AUTO 模式（默认）下 `BACKPRESSURE_ENABLED=False` 被忽略 [已验证 v1.py#7]；策略工厂与 `__init__` 重复；INFO 日志每次启动打印 | 复用一个工厂并传入 enabled |
- 调用方：仅 `queue_manager.py:616,620,624,895`。

### crawlo/queue/config.py (204 行)
- 职责：`QueueConfig` 数据 + `from_settings`。
- 结论：**重写**为 dataclass（字段不变，保持 `QueueConfig(...)`/`from_settings` 签名）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `QueueConfig` | 15 | 是(frozen) | `**kwargs` 塞进 `extra_config`；`from_settings` 又显式传 `extra_config=...`，结果变成 `self.extra_config = {'extra_config': {...}}`（`:71` + `:167`）→ `queue_backpressure.py:40` 写入的是外层字典，嵌套的阈值读不到 [已验证阅读]；没有字段承载 STREAM_* 等，导致 QueueManager 再去读 settings | `@dataclass`，显式字段含 stream 配置；extra_config 不再嵌套 |
| `__init__` | 18 | 是 | redis_url 拼接未做 URL 转义（密码含 `@`/`:` 会出错）；与 `utils/redis RedisConfig.to_url()`（`aioredis_filter.py:99-106` 使用）重复 | 用 `RedisConfig.to_url()` |
| `from_settings` | 74 | 是 | `SCHEDULER_QUEUE_NAME`/`queue_name` 对 ZSET/Stream 都无效（ZSET 显式传 `queue_name=None`，`queue_manager.py:828`）；三套前缀默认值是第 4 套默认值 | 读一次、按最终类型解析前缀 |
| `_get_backpressure_config` | 175 | 否 | `defaults.get(base_key.split('_')[-1].lower())` 对 `DELAY_BASE`→`'base'`、`DELAY_MAX`→`'max'`、`*_THRESHOLD`→`'threshold'`、`SCHEDULER_MAX_QUEUE_SIZE`→`'size'` 都查不到 → settings 缺键时得到 **None** [已验证 v1.py#6：`from_settings({'QUEUE_TYPE':'memory'})` 得到 `max_queue_size=None, delay_base=None, delay_max=None`]；后续 `QueueSizeStrategy.calculate_delay` 做 `None*4` 会 TypeError | 键名一一映射 |
| `get_with_prefix`（内部函数） | 188 | 否 | 同上 | 同上 |
- 调用方：`task_scheduler.py:149`；tests。

### crawlo/queue/interfaces.py (404 行)
- 职责：`IQueue` ABC、`BackpressureableQueueMixin`、`IRequestQueue` Protocol。
- 结论：**重写**：只保留一个 `QueueBackend` Protocol（框架真实需要的最小集合）；`IQueue`、`BackpressureableQueueMixin` 弃用（2.0 删除）；`IRequestQueue` 弃用。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `IQueue` | 28 | 未列入 api-surface（但在 `__all__`） | 框架实际在用的后端没有一个实现它；只有 `MemoryQueue`/`DiskQueue` 继承；tests 1 处 | 弃用；以 `QueueBackend` Protocol 替代 |
| `IQueue.__init__` | 49 | — | 无问题 | — |
| `max_size`/`name`/`stats`/`is_closed` | 63/68/73/78 | — | 无问题 | — |
| `put` / `get` / `size` / `empty`（抽象） | 83/99/114/123 | — | `get(timeout=None)` 文档说“无限等待”，`DiskQueue` 实现为立即返回，契约无人遵守 | 新协议明确语义 |
| `close` | 131 | — | 无问题 | — |
| `clear` | 141 | — | 用 get 循环清空，O(n) 且对 Redis 极慢 | 后端实现 |
| `wait_until_empty` / `wait_until_full` | 150/167 | — | 0.1s 轮询；零调用者 | 删除（随 IQueue 弃用） |
| `__len__` | 187 | — | 默认返回 0，误导 | 删除 |
| `__aiter__`/`__anext__` | 191/195 | — | 零调用者 | 删除 |
| `BackpressureableQueueMixin` | 206 | 否（docs 1 处提及） | 第 4 层背压；`_bp_delegate` 注入机制只对 MemoryQueue 有意义，框架用的 SpiderPriorityQueue 没有它 | 弃用 |
| `__init__` | 215 | — | 覆盖 `IQueue` 的 `_max_size` | — |
| `max_size` / `backpressure_*` 属性与 setter | 229–255 | — | 无问题（但整体多余） | — |
| `should_apply_backpressure` | 259 | — | 与 `QueueSizeStrategy` 重复的阈值逻辑 | 删除 |
| `_on_backpressure_state_change` | 296 | — | 无问题 | — |
| `calculate_backpressure_delay` | 306 | — | 第 3 份分段延迟公式（0.95/0.90 阈值硬编码） | 删除 |
| `IRequestQueue` | 357 | 否（原 `crawlo.interfaces.IQueue`） | 零实现、零引用；签名 `put(request)->None` 与所有后端不符 | 弃用 |
- 调用方：`backends/memory.py:17`、`backends/disk.py:21`、`backpressure/interfaces.py:13`（TYPE_CHECKING）。

### crawlo/queue/backends/memory.py (718 行)
- 职责：`SpiderPriorityQueue`（框架实际使用，48 行）+ `MemoryQueue`/`DomainAwareQueue`（完整 IQueue 实现，框架未使用）。
- 结论：**拆分**：`SpiderPriorityQueue` 重写为实现 `QueueBackend` 的 `MemoryBackend`（保留旧名 alias）；`MemoryQueue`/`DomainAwareQueue`/`QueueItem` 弃用（未列入 api-surface，tests 仅 2 个文件用 MemoryQueue；DomainAwareQueue 全仓零引用）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `INTELLIGENT_BP_AVAILABLE` try-import | 22-29 | 否 | 同包模块，不可能 ImportError | 删除 |
| `QueueItem` | 32 | 否 | 设计正确（priority+sequence 保证 FIFO），但框架实际用的 SpiderPriorityQueue 没用它 | 新 MemoryBackend 用 `(priority, seq, request)` 元组 |
| `QueueItem.__init__`/`__lt__`/`__repr__` | 42/56/66 | — | 无问题 | — |
| `MemoryQueue` | 71 | 否 | 框架不用；内含第 5 层背压（自带智能三件套，启动 2 个后台 task） | 弃用 |
| `MemoryQueue.__init__` | 88 | — | `_metadata` 从未使用 | — |
| `_init_intelligent_backpressure` | 135 | — | `queue_size_func=lambda: len(self)` 正确 | — |
| `open` | 177 | — | 使用前必须 open（put/get 会自动 open） | — |
| `put` | 197 | — | 满时**拒绝返回 False**，与 QueueManager 的阻塞语义不同；`_sequence_lock` 在单线程 asyncio 中多余 | — |
| `get` | 274 | — | 超时记为“响应超时”喂给 metrics（`:311-315`），把队列空当成性能差 → 智能背压在队列空时反而升高延迟 | — |
| `get_batch` / `put_batch` | 323/344 | — | 逐个调用，无批量收益；零调用者 | — |
| `size`/`empty`/`clear`/`__len__` | 363/378/424/499 | — | 无问题 | — |
| `close` | 393 | — | 关闭时清空并丢弃剩余元素（无日志提示数量） | — |
| `get_extended_stats` | 435 | — | 无问题 | — |
| `calculate_backpressure_delay` | 463 | — | 智能计算器存在时忽略阈值判断 | — |
| `_on_backpressure_state_change` | 484 | — | 无问题 | — |
| `DomainAwareQueue` | 509 | 否 | 全仓零引用；`_global_semaphore`/`_domain_semaphores` 创建但从不 acquire；入队时按域名 sleep 是限速放错层（应在下载调度） | 删除（无需长弃用期，非公开；仍走一版 DeprecationWarning） |
| `DomainAwareQueue.__init__`/`open`/`_extract_domain`/`_get_domain_semaphore`/`put`/`get`/`get_domain_stats` | 522–647 | — | 同上 | — |
| `SpiderPriorityQueue` | 664 | 是(frozen) | 见下 | 重写，保留类名 |
| `SpiderPriorityQueue.__init__` | 667 | — | 无问题 | — |
| `SpiderPriorityQueue.put` | 671 | — | 签名 `put(item, priority=0)` 但 QueueManager 传 `put((p, req))` → 实际存 `(0, (p, req))`，**双层包装**；同优先级比较落到 `Request.__lt__`，堆不稳定 → **同优先级不保证 FIFO** [已验证 v1.py#8：入队 0..7，出队 0,2,6,5,7,4,1,3] | 存 `(priority, seq, request)` |
| `SpiderPriorityQueue.get` | 682 | — | 用 `wait_for` 包每次 get，0.01s 超时 → 空队列时引擎每 10ms 创建/取消一个 future | 提供阻塞 get + 由引擎事件驱动 |
| `SpiderPriorityQueue.size` | 701 | — | 有 `size()` 但 QueueManager 用的是 `qsize` | 统一 |
| `SpiderPriorityQueue.close` | 710 | — | 空实现 | — |
- 调用方：`queue_manager.py:22,839`；`core/engine_helpers.py:48-49` 直接调用 `inner.qsize()`。

### crawlo/queue/backends/redis_priority.py (842 行)
- 职责：ZSET（成员=key，score=priority）+ HASH（key→序列化请求）的 Redis 优先级队列。AUTO 模式下只要本地 Redis 能 ping 通就会被选中（`queue_manager.py:611-617`），因此并非小众路径。
- 结论：**重写**（数据格式需要迁移，见工作项 W7）。
- Redis 往返（默认配置，[已验证阅读]）：
  - 入队：PING + pipeline(ZADD,HSET) = **2 RTT**（QueueManager 的 size 因 bug B1 不产生往返）；
  - 出队成功：PING + ZPOPMIN + HGET = **3 RTT**；空队列：PING + ~5–10 次 ZPOPMIN（0.001s 轮询直到 0.01s 超时，`:521-526`）；
  - ACK：0（空操作）；size：PING + ZCARD。
  - 可降为：入队 1 RTT（Lua: ZADD+HSET 或直接把 payload 放 ZSET member）、出队 1 RTT（Lua: ZPOPMIN+HGET+HDEL 原子），或阻塞出队 BZPOPMIN + HGET/HDEL pipeline = 2 RTT。去掉每次 PING（redis-py 已有 `health_check_interval=30`、`retry_on_timeout`，`:181-185`）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `REDIS_CLUSTER_AVAILABLE` try-import | 8-13 | 否 | redis>=4.6 必有 cluster | 删 |
| `_QueueErrorHandlerTag` / `get_module_error_handler` | 30/34 | 否 | 队列层反向依赖 `crawlo.core.application`（importlinter 豁免 `pyproject.toml:141`）；无全局 context 时返回 None，`size()` 异常分支 `None.handle_error` 会再抛 AttributeError [推测，阅读 `:785`] | 直接 `logger.warning`，删除整个函数 → 消除一条豁免 |
| `RedisPriorityQueue` | 61 | 是(frozen) | `_stats` 用 `hasattr` 懒建（`:343-356`） | `__init__` 初始化 |
| `__init__` | 68 | 是 | `is_cluster`/`cluster_nodes` 从不被 QueueManager 传入；`timeout` 参数未使用；pickle 静默改 msgpack（合理，但应告警一次） | — |
| `_serialize`/`_deserialize` | 140/146 | 否 | 与 `redis_stream.py:860-869,966-969`、`legacy_pickle.py:124-127` 三处重复的 json/msgpack 编解码 | 抽 `queue/codec.py` |
| `connect` | 152 | 是 | 已连接也 PING；`get_redis_pool(... shared=...)` | — |
| `_ensure_connection` | 210 | 否 | **每个操作都 PING**（已知，确认） | 删除；依赖连接池健康检查 + 失败时重连一次 |
| `_validate_serialization_format` | 222 | 否 | 连接时构造测试 Request 做一次往返编解码，价值低 | 删除 |
| `_is_cluster_mode` | 245 | 否 | 每个操作都 isinstance 检查 | 构造时确定 |
| `_execute_with_cluster_support` | 258 | 否 | 零调用者（与 `aioredis_filter.py:202` 复制粘贴） | 删除 |
| `put` | 280 | 是 | ① key=`hash(url)`：**同 URL 不同 method/body 合并为一个**（后者覆盖前者数据）[已验证 v1.py#3]；② 31 位哈希碰撞 → 不同 URL 覆盖，100 万 URL 期望约 116 对碰撞（n²/2³²）[推算]；③ `hash()` 受 `PYTHONHASHSEED` 影响，多进程/重启后同 URL key 不同；④ `dont_filter=True` 的重复请求被 ZADD 静默去掉；⑤ 集群 hash tag 固定 `{queue}`，所有项目所有爬虫同一个 slot（热点） | key 用请求指纹 + 序号（或 `uuid`），或直接把 payload 作为 member 并加唯一前缀；集群 tag 用 `{project:spider}` |
| `put_batch` | 369 | 未单列（类公开） | 框架零调用者（tests 1 处）；同样的 key 问题 | 保留，修 key |
| `get` | 476 | 是 | ① ZPOPMIN 与 HGET 非原子：两者之间崩溃 → 请求丢失；② **成功出队后从不 HDEL**，数据 HASH 无限增长 [已验证 v1.py#2：get 后 zcard=1 但 hlen=2]；③ 0.001s 忙轮询；④ 脏数据清理时传未加 tag 的 queue_name | Lua 原子 pop+hget+hdel；阻塞版本用 BZPOPMIN |
| `_legacy_queue_key` / `_quarantine_legacy` | 539/544 | 否 | 设计合理；`_legacy_count` 用 getattr 懒建 | — |
| `_deserialize_request` | 555 | 否 | 同时承担“脏数据清理”和“反序列化”；`isinstance(data, Request)` 分支不可能成立（msgpack/json 不会产出 Request） | 拆开 |
| `get_blocking` | 624 | 是 | BZPOPMIN timeout 用 `max(1,int(timeout))`（1s 精度，Redis 6+ 支持小数）；ZSET 在 distributed 下会被升级为 Stream，故实际无调用者；Redis<5 的“fallback 到轮询”只是返回 None | 保留，作为 ZSET 的阻塞出队 |
| `ack` | 688 | 是 | 空操作 → **at-most-once**：出队后 worker 崩溃即丢请求；文档未说明 | 文档明确；若要可靠请用 Stream |
| `fail` | 698 | 是 | 全包零调用者；`put(priority=request.priority+1)` 用内部取反值，语义正确但隐晦；INCR+EXPIRE 2 RTT | 保留，标注未接入 |
| `_get_request_key` | 749 | 否 | 见 put ① ② ③ | 见上 |
| `size` | 762 | 是 | 每次 PING + ZCARD；QueueManager 不调用它（bug B1） | — |
| `close` | 792 | 是 | `wait_closed` 兼容 aioredis 1.x 的残留 | 删 |
| `get_stats` | 831 | 是 | 返回内部 `_stats` 字典本身并原地写入 | 返回副本 |
- 调用方：`queue_manager.py:33,826,856`；`commands/migrate_queue.py`（迁移）；tests。

### crawlo/queue/backends/redis_stream.py (1216 行)
- 职责：Stream + Consumer Group 队列：put=XADD，get=XREADGROUP，ack=Lua(XACK+XDEL)，nack 重试/死信=Lua，XAUTOCLAIM/XPENDING+XCLAIM 回收，启动孤儿回收，旧 pickle 隔离，Sentinel/Cluster 支持。
- 结论：**保留**（核心设计正确），**重构**：抽出 codec、删兼容别名、修 4 个 bug、减少往返。
- Redis 往返 [已验证阅读 + v2.py#C]：
  - 入队：XADD = **1 RTT**（QueueManager 的 size 恒 0 不产生往返；若修复 B1 则 +2 XINFO）；
  - 出队：`_read` 先读高优流（`block=10`）再读普通流（`block=timeout`）= **2 RTT**，`get(timeout=0.01)` 时每次空轮询最多阻塞 ~20ms；高优流为空时每次出队固定 +1 RTT。可改为**一次 XREADGROUP 同时读两个流** `{high:'>', normal:'>'}`（Redis 按参数顺序返回，高优在前即可实现优先），1 RTT；`count>1` 批量取并在本地缓冲进一步摊薄。
  - ACK：1 RTT（EVAL）；可用 `EVALSHA`/`register_script` 省掉每次上传脚本文本；批量 ACK 可合并。
  - NACK 重试：1 RTT；死信：EVAL + XADD = 2 RTT（死信 XADD 可并入同一 Lua）。
  - `empty()`：每流 XINFO STREAM + XINFO GROUPS = 4 RTT。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `RedisStreamQueue` | 40 | 是(frozen) | `_version_logged` 类级可变集合 | — |
| `__init__` | 65 | 是 | `_low_stream` 兼容别名无引用；`_message_stream` 映射只在本进程有效 | — |
| `group_name`…`delivery_count_limit` 7 个属性 | 154–184 | 是 | 无问题 | — |
| `connect` | 192 | 是 | INFO server 被调用 2 次（`detect_redis_version` + `supports_xautoclaim` 内部再调一次，`stream_utils.py:32`）；Sentinel `db=0` 硬编码、忽略 URL 中的 db/密码 | 一次 INFO；从 URL 解析 db/password |
| `_create_cluster_client` / `_parse_cluster_nodes_from_url` | 279/301 | 否 | 集群下 `XREADGROUP BLOCK` 并非不支持（单 key 命令可阻塞），注释与 `stream_utils.py:148` 的轮询回退基于错误前提 [推测，需在真实集群验证]；另外两条流 key 无 hash tag，Lua 只操作单 key，无跨槽问题 | 验证后去掉轮询回退 |
| `_ensure_consumer_groups` | 320 | 否 | `xgroup_create id="0"`：新建组会从头消费流中已有历史（这里 ack 后 XDEL，可接受） | — |
| `close` | 330 | 是 | 不关闭 Sentinel 连接 | — |
| `_get_message_stream` | 338 | 否 | 映射缺失时默认普通流：跨进程/重启后对高优流消息 ACK 会打到错误的流 → XACK 返回 0 → 消息留在 PEL 被重投（重复处理）[推测] | receipt 里编码流名（`stream|id`），不靠进程内映射 |
| `_recover_orphan_pending` | 342 | 否 | “是否有活跃消费者”判断依赖 idle<30s，合理 | — |
| `_reenqueue_claimed_message` | 380 | 否 | Lua 正确；死信 XADD 在 Lua 外，崩溃窗口内消息已 XDEL 但未进死信 → 丢失 | 死信 XADD 并入 Lua |
| `_recover_stream_orphans` | 450 | 否 | 每条消息 1 次 EVAL（100 条 = 100 RTT）；claim 时已反序列化 request 但不用（浪费 CPU） | Lua 批处理；claim 不解码 |
| `put` | 491 | 是 | ① `XADD MAXLEN ~ max_length` 会裁剪**尚未投递或仍在 PEL** 的旧消息，生产快于消费时静默丢任务，违背 at-least-once [已验证阅读，Redis 语义]；② `priority<0` 进高优流，但 `set_request` 使默认 `DEPTH_PRIORITY=1` 下所有请求 priority≤-1 → **全部进高优流**，普通流闲置 [已验证 v2.py#A]；③ 无去重（与 ZSET 不同） | 默认不裁剪（或只按 `MINID` 裁剪已 ACK 部分），超长时报警/背压；优先级分流阈值显式配置（如 `STREAM_HIGH_PRIORITY_THRESHOLD`）并基于用户语义 |
| `get` | 531 | 是 | 签名首参是 `consumer_name`，与其他后端 `get(timeout)` 不一致；反序列化失败返回 None 但消息留在 PEL 直到被回收 | 统一签名；失败直接进死信 |
| `get_blocking` | 553 | 是 | 返回的 Request 带 `meta['__stream_message_id']`，ACK 依赖调用方从 meta 取 id | 统一用 receipt |
| `get_with_receipt` | 575 | 是 | 与 get_blocking 90% 重复 | 合并 |
| `ack` | 605 | 是 | 每次传完整 Lua 文本（EVAL） | `register_script` |
| `nack` | 623 | 是 | 无问题 | — |
| `claim_pending` | 653 | 是 | 只转移所有权不重新入队，调用方需自己处理；返回已解码 request | — |
| `claim_stale_pending` | 682 | 是 | 通过 `_resolve_stats` 找 stats，但 `_queue_manager_ref` 从未被设置 → 恒 None（死代码），engine_distributed 已另行计数 | 删 `_resolve_stats` |
| `_resolve_stats` | 738 | 否 | 见上，恒返回 None [已验证 grep：`_queue_manager_ref` 全仓无赋值] | 删除 |
| `pending_info` | 758 | 是 | 只统计普通流，忽略高优流（而默认几乎所有消息在高优流）→ 监控 pending 恒为 0 [已验证阅读 + v2.py#A] | 两流求和 |
| `size` | 773 | 是 | 注释说“历史消息数”，但因 ack 时 XDEL，长度实际 = 未投递 + 未 ACK，可用作队列深度 | 修注释 |
| `empty` | 794 | 是 | **用字符串比较消息 ID**（`str(last_delivered) < str(last_gen)`，`:818`）：`'5-9' < '5-10'` 为 False → 有未投递消息时误判为空 [已验证 v2.py#B]；standalone+redis_stream 时可导致提前退出 | 解析为 `(ms, seq)` 整数元组比较，或直接用 XINFO GROUPS 的 `lag`（Redis 7+）/`entries-read` |
| `_ensure_connected` | 831 | 否 | 无问题 | — |
| `_generate_consumer_name` | 836 | 否 | 无问题 | — |
| `_serialize_request` | 849 | 否 | 每次构造新 `RequestSerializer`；compact 时 `prepare_for_serialization` 被调用两次的可能（fallback）；与 redis_priority 编码重复 | codec 共享 |
| `_compact_request_dict` | 870 | 否 | **丢弃 headers 与 cookies**（`:903-908`），理由是“由中间件在出队时注入”——但用户在 Request 上显式设置的 headers/cookies（如 Authorization、Referer）在分布式模式下会丢失 [已验证阅读；默认 `STREAM_COMPACT=True`] | 只跳过与默认值相同的字段，保留显式 headers/cookies |
| `legacy_stream` | 926 | 是 | 无问题 | — |
| `_quarantine_if_legacy` | 930 | 否 | XADD 与 EVAL 分两步（注释已说明可重复不丢），可接受 | — |
| `_deserialize_request` | 963 | 否 | 与 redis_priority 重复 | codec |
| `_expand_compact_dict` | 981 | 否 | 只做 `setdefault('method')`，几乎无用 | 删除 |
| `_read` | 990 | 否 | 2 次 XREADGROUP（见上） | 一次多流读取 |
| `_read_with_priority` | 1017 | 否 | “兼容旧接口”，零调用者 | 删除 |
| `_parse_message` / `_parse_message_with_id` | 1023/1048 | 否 | 重复；`_parse_message` 只在 raw_data 存在时记映射 | 合并 |
| `_retry_message` | 1076 | 否 | Lua 正确；异常时 fallback 为 `ack()` → 重试失败直接确认 = 丢任务 | 失败时保留在 PEL（交给回收） |
| `_escalate_to_dead_letter` | 1121 | 否 | 先 XDEL 后在 Python 里 XADD 死信，中间崩溃丢失 | 并入 Lua |
| `_claim_with_xautoclaim` | 1170 | 否 | 只取一页（忽略 cursor），大量 pending 时 `_recover_stream_orphans` 的 while 依赖重复调用，OK；解码浪费 | — |
| `_claim_manual` | 1194 | 否 | 同上 | — |
- 调用方：`queue_manager.py:34,757`；`cluster/coordinator_lifecycle.py:71-95`（直接 `queue._redis`）；`cluster/monitor.py:61,125`；`extensions/log_interval.py:120`；`core/engine_distributed.py:217-224`。

### crawlo/queue/backends/disk.py (634 行)
- 职责：SQLite 磁盘队列。
- 结论：**保留（冻结 API）+ 修安全默认值**；框架不接入（`QueueType.DISK` 无构造分支，`queue_types.py:19-20` 注释还写错模块路径 `crawlo.queue.disk_queue`）。
- pickle 问题：默认 `serialization="pickle"`（`:54`），默认路径 `tempfile.gettempdir()/crawlo_disk_queue`（`:77`）。在多用户 Linux 上 `/tmp` 可被其他用户预先创建目录/文件 → 植入恶意 pickle → `pickle.loads` 代码执行 [推测，安全分析]。仓库文档中未见说明（grep `docs/` 中 DiskQueue 3 处，均无 pickle 安全提示）。**不可接受为默认**：1.8 应把默认改为 msgpack/json（`Request` 有 `to_dict`），pickle 需显式 `serialization="pickle"` 并发出警告；默认目录改为用户私有目录（`platformdirs` 或项目目录）并检查属主。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `QueueItem`(dataclass) | 28 | 否 | 零使用；与 memory.QueueItem 重名 | 删 |
| `DiskQueueConfig` | 37 | 是（随 DiskQueue） | `max_connections`/`batch_size`/`compress` 未使用；`WAL_mode` 命名不规范 | dataclass；compress 实现或删除 |
| `get_db_path` | 94 | — | 无问题 | — |
| `DiskQueue` | 99 | 是(frozen) | 所有 SQLite 调用同步执行，阻塞事件循环 | `asyncio.to_thread` 或单写线程 |
| `__init__` | 121 | — | 无问题 | — |
| `open` | 142 | — | 必须先 open，否则 put 报 “no such table” 并返回 False | put/get 自动 open |
| `_init_connection_pool` | 167 | — | “池”只有一个连接且**从不被使用**：所有操作走 `_get_connection()` 每次新建连接，PRAGMA cache_size/synchronous 因此不生效；`execute("")` 在 WAL 关闭时执行空语句 | 持有一个长连接 |
| `_create_connection` / `_get_connection` | 176/187 | — | 每次操作 connect/close | 同上 |
| `_create_table` | 196 | — | 索引 `priority DESC` 与查询 `ORDER BY priority ASC` 方向相反（SQLite 可反向扫描，影响小） | 统一 |
| `_serialize` / `_deserialize` | 224/236 | — | pickle 默认（见上）；反序列化失败返回 None 但行已标记 processed → 静默丢失 | — |
| `put` | 247 | — | 每次 put 两次 `COUNT(*) WHERE processed=0` 全表扫描 | 维护计数器 |
| `put_batch` | 309 | — | 不检查 max_size；逐条 `record_enqueue` | — |
| `get` | 358 | — | `timeout=None` 立即返回（违反 IQueue 文档）；`processed=1` 行在 `ttl=0`（默认）时**永不删除**，库无限增长；`async with`/sleep 期间持有连接 | 出队即 DELETE（或 ack 后 DELETE） |
| `get_batch` | 421 | — | 逐条 | — |
| `size` / `total_size` / `empty` | 446/469/487 | — | 全表 COUNT | — |
| `close` | 496 | — | 无问题 | — |
| `clear` | 525 | — | 无问题 | — |
| `_cleanup_loop` / `_cleanup_expired` | 536/549 | — | VACUUM 在事件循环线程执行，可能阻塞数秒 | — |
| `get_extended_stats` | 588 | — | 无问题 | — |
| `__del__` | 622 | — | 无问题 | — |
- 调用方：`crawlo/queue/__init__.py:7`、`backends/__init__.py:5`；tests 3 个文件；examples/docs 3 处。

### crawlo/queue/backpressure/__init__.py (226 行)
- 职责：`BackpressureController` + 再导出。
- 结论：**保留 Controller 并精简**；智能三件套弃用。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `BackpressureController` | 34 | 是(frozen) | 被 QueueManager 与 `core/engine_helpers.py:24`（生成侧）两处各自实例化，即“5 层并发控制”中的 2 层 | 1.8 只保留生成侧一处（或只保留队列侧一处） |
| `__init__` | 50 | — | 无问题 | — |
| `enabled`/`active`/`strategy` 属性与 setter | 75–95 | — | 无问题 | — |
| `should_apply` | 99 | — | `_last_apply_time` 写入但从不读取 | 删字段 |
| `calculate_delay` | 122 | — | 智能计算器无 collector 时恒 0，“max”合并无效 | — |
| `wait_for_capacity` | 148 | — | 被 `engine_generation.py:243` 使用；每轮重复调用 size 2 次 | — |
| `get_metrics` | 176 | — | get_metrics 内部再调 size 3 次 | 一次取 size 传下去 |
| `get_stats` | 188 | — | `avg_delay = total_delay / apply_count`，apply_count 计的是“激活次数”不是“延迟次数”，指标含义错误 | 单独计数 |
| `reset` | 204 | — | 无问题 | — |
- 调用方：`queue_manager.py:108`、`queue_backpressure.py:114`、`core/engine_helpers.py:22-24`、`core/engine_generation.py`。

### crawlo/queue/backpressure/interfaces.py (166 行)
- 结论：**保留**（公开、frozen），可简化。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `PressureLevel` | 16 | 是 | 与 metrics_collector 的字符串级别 `normal/warning/danger/critical` 两套级别命名不一致 | 统一 |
| `BackpressureMetrics` | 29 | 是 | 无问题 | — |
| `utilization_percent` / `is_critical` | 44/49 | 是 | 无问题 | — |
| `IBackpressureStrategy` | 54 | 是 | `get_level`/`get_metrics` 必须实现但主路径只用 should_apply/calculate_delay | 可提供默认实现 |
| `name`/`should_apply`/`calculate_delay`/`get_level`/`get_metrics`/`reset` | 63–115 | 是 | 无问题 | — |
| `BackpressureStrategyConfig` | 119 | 是 | 应为 dataclass；QueueManager 构造时不传 warning/critical 阈值（取默认 0.7/0.9），settings 里的 `*_WARNING_THRESHOLD` 无效 | 传入 |
| `__init__` / `to_dict` | 126/150 | 是 | 同上 | — |

### crawlo/queue/backpressure/strategies.py (401 行)
- 结论：**保留 QueueSizeStrategy**；`AdaptiveStrategy` 保留但修；`CompositeStrategy` 保留（公开），但 QueueManager 里 `'composite'` 只包了一个 QueueSizeStrategy，等价于 queue_size，应删除该分支或文档化。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| 常量 4 个 | 22-25 | 否 | 与 interfaces.BackpressureableQueueMixin、AdaptiveStrategy 硬编码 0.95/0.90 重复 | 共用 |
| `QueueSizeStrategy` | 28 | 是 | `_last_check_time`/`_current_level` 从不使用 | 删字段 |
| `__init__`/`name` | 35/47 | — | 无问题 | — |
| `should_apply` / `calculate_delay` / `get_level` | 50/55/77 | — | 每个方法各自 `await queue.size()`，一次决策 2–3 次 size（Redis 修好 B1 后 = 2–3 RTT） | 先取 utilization 再算 |
| `get_metrics` | 90 | — | size 被取 3 次 | 同上 |
| `_get_utilization` / `reset` | 108/116 | — | 无问题 | — |
| `AdaptiveStrategy` | 121 | 是 | `_utilization_history` 从不 append | — |
| `__init__`/`name`/`should_apply`/`calculate_delay`/`get_level`/`get_metrics`/`_get_utilization` | 128–219 | — | 同上重复 size；`calculate_delay` 与 QueueSizeStrategy 公式复制粘贴 | 继承 QueueSizeStrategy |
| `_update_dynamic_threshold` | 227 | — | `max(threshold*(1+rate), threshold*0.8)` 无上限，阈值可无限升高 >1 → 永不触发背压 | 加上限 `min(..., config.threshold)` 或 1.0 |
| `_adjust_delay_based_on_history` | 261 | — | base_delay=0 时 `avg/base_delay` 除零：仅当 avg>0 且 base=0；base=0 时分支 `avg_recent_delay > 0` 成立 → **ZeroDivisionError** [推测，阅读 `:271-272`；calculate_delay 在利用率<阈值时 base_delay=0.0 后仍调用该函数] | 先判断 base_delay<=0 返回 0 |
| `record_delay` / `reset` | 277/283 | — | 无问题 | — |
| `CompositeStrategy` 及其方法 | 290–390 | 是 | `get_metrics` 中 queue_size 取 max 是错误合并（应相同）；其余无问题 | — |

### crawlo/queue/backpressure/metrics_collector.py (309 行)
- 结论：**弃用（2.0 删除）**——框架内只有 `MemoryQueue` 启动它，而 MemoryQueue 框架不用 [已验证 grep：`BackpressureMetricsCollector` 在 crawlo/ 其他目录 0 引用，tests 0]。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `QueueMetrics` | 23 | 是(frozen) | 文档串提到不存在的 `interfaces.QueueMetrics` | — |
| `BackpressureMetricsCollector` | 50 | 是 | 后台每秒采集一次的 task；`perf_score=(1-timeout)*50+success*50` → 性能越**好**分越高 → 综合分越高 → 背压越重（评分方向反了）[已验证阅读 `:189-195`] | 弃用 |
| `__init__`/`start`/`stop`/`_collect_loop`/`_collect_metrics`/`_calculate_growth_rate`/`_get_queue_size`/`_get_queue_max_size`/`record_enqueue`/`record_dequeue`/`record_response`/`get_current_metrics`/`get_score`/`get_level`/`get_history` | 58–307 | 是 | `_success_count/_timeout_count/_total_count` 累计不重置；其余无独立问题 | 弃用 |

### crawlo/queue/backpressure/intelligent_calculator.py (258 行)
- 结论：**弃用**。在 QueueManager 中被构造时没有 collector → 恒返回 0（`:101-102`）[已验证阅读]。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `IntelligentBackpressureCalculator` | 17 | 是(frozen) | 见上 | 弃用 |
| `__init__`/`_default_levels_config`/`calculate_delay`/`_calculate_base_delay`/`_calculate_adjustment`/`_calculate_prediction`/`_smooth_delay`/`get_delay_history`/`reset_history` | 28–256 | 是 | `levels_config` 中 `actions`（reduce_concurrency/pause_enqueuing）没有任何代码执行；`_calculate_prediction` 再取一次 metrics | 弃用 |

### crawlo/queue/backpressure/monitor.py (289 行)
- 结论：**弃用**（同上，只被 MemoryQueue 使用）。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `BackpressureAlert` | 25 | 否（未单列） | 无问题 | — |
| `BackpressureMonitor` 及 `__init__/start/stop/_monitor_loop/_check_and_alert/_create_alert/_generate_message/get_alert_summary/get_alert_history/get_current_status/clear_history` | 35–281 | 是(frozen) | 与 collector 的 INFO 日志重复告警；建议动作仅字符串 | 弃用；需要告警时用 stats + 已有监控扩展 |

### crawlo/queue/priority_calculator.py (199 行)
- 职责：“智能优先级”。
- 结论：**删除（需弃用期：否——非公开 API，未列入 api-surface）**；1.8 默认关闭（`QUEUE_SMART_PRIORITY=False` 开关可回到旧行为），2.0 删除。理由：语义错误且与 `DEPTH_PRIORITY` 冲突，并在热路径上每请求 2 次 `urlparse` + 字典维护。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `PriorityCalculator` | 18 | 否 | — | 删除 |
| `__init__` | 30 | — | `last_request_time`/`content_type_preferences` 只写不读 | — |
| `calculate_priority` | 39 | — | ① 起点是 `request.priority`，QueueManager 又加上 `priority`（= request.priority）→ **用户优先级被计两次**；② 所有“降低优先级”用减法，而队列是“小值先出”→ 实际**提高**：深度越大越先出、5 秒内刚访问过的域名越先出、重复 URL 越先出 [已验证 v1.py#5：depth=3 → -3；同域名刚访问后 → -5]；③ `-depth` 与 `set_request` 的 `-depth*DEPTH_PRIORITY` 叠加，用户设置 `DEPTH_PRIORITY=-1`（广度优先）也会被抵消 | 删除；优先级只由 Request.priority + DEPTH_PRIORITY 决定 |
| `update_stats` | 102 | — | 每次 put 调用 `urlparse` | — |
| `_evict_oldest_domain` | 127 | — | O(n) min 扫描 | — |
| `_evict_oldest_urls` | 142 | — | 无问题 | — |
| `update_response_time` / `update_error_count` | 157/167 | — | 全仓零调用者 → `response_times`/`error_counts` 恒空 | — |
| `update_crawl_frequency` | 178 | — | Scheduler 直接访问 `queue_manager._priority_calculator`（`task_scheduler.py:393-394`） | — |
| `_extract_domain` | 192 | — | 无问题 | — |
- 调用方：`queue_manager.py:25,99,252,256`；`task_scheduler.py:393-394`；`queue_status.py:66-109`。

### crawlo/queue/task_tracker.py (163 行)
- 结论：**保留**（frozen），小修。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `TaskResult` | 13 | 是 | 无问题 | — |
| `TaskTracker` | 20 | 是 | 无问题 | — |
| `__init__` | 39 | — | 无问题 | — |
| `on_dispatched` | 51 | — | `__import__("time")` 写法 | 顶部 import |
| `on_completed` / `on_timeout` | 70/95 | — | 无问题 | — |
| `on_failed` | 75 | — | `task_info.get("request")` 无效语句（`:85`） | 删 |
| `classify_error` | 101 | — | 基于异常类名/消息字符串匹配；`"connection"` 关键字会把很多非网络错误判为 RETRY；`"404"` 子串可能误匹配 URL 中数字 | 基于异常类型（`crawlo.http.exceptions`）与 HTTP 状态码 |
| `processing_count`/`stats`/`get_processing_tasks` | 139/144/148 | — | 无问题 | — |
- 调用方：`cluster/coordinator.py:45`、`cluster/coordinator_lifecycle.py:19`、`task_scheduler.py:20`。

### crawlo/queue/queue_types.py (176 行)
- 结论：**保留** `QueueType`；`QueuePriority` 弃用（与 `RequestPriority` 冲突且零框架引用，tests 2 处）；`QueueStats` 随 IQueue 弃用。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `QueueType` | 10 | 是 | 注释的模块路径错误；`DISK` 是成员却不能被 QueueManager 选择（会抛 ValueError） | 修注释；DISK 要么接入要么在 `_determine_queue_type` 给出明确错误 |
| `from_string` | 29 | 是(随类) | 与 `QueueType(value)` 重复 | — |
| `supports_distributed` / `requires_external_service` | 45/54 | — | 两者实现相同 | — |
| `QueuePriority` | 64 | 否 | 数值语义（大=高）与队列语义（小=先出）相反，容易误用 | 弃用，指向 `RequestPriority` |
| `QueueStats` 及 13 个方法 | 77–163 | 否 | 只被 IQueue 实现使用；无独立问题 | 随 IQueue 弃用 |

### crawlo/queue/priority 相关小结
见“跨文件问题 3”。

### crawlo/queue/queue_helper.py (147 行)
- 结论：**删除（需弃用期：是，一个小版本即可）**。全仓 crawlo/tests/examples/docs 零引用 [已验证 grep]；未列入 api-surface。`use_redis_queue` 写入的 `SCHEDULER_QUEUE_NAME`、`QUEUE_TIMEOUT` 对后端无效；`QueuePresets` 在 import 时求值；`HIGH_PERFORMANCE` 预设的“集群”实际是单节点 URL。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `QueueHelper` / `use_memory_queue` / `use_redis_queue` / `auto_queue` | 12/16/32/74 | 否 | 见上；`redis_fallback` 参数未使用 | 删除 |
| `QueuePresets` | 105 | 否 | 见上 | 删除 |
| `apply_queue_config` | 139 | 否 | 等于 `dict.update` | 删除 |

### crawlo/queue/legacy_pickle.py (136 行)
- 结论：**保留**。设计正确：运行时只识别、隔离、不解析；迁移由运维显式执行。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `LegacyPickleError` | 32 | 否 | 无问题 | — |
| `is_legacy_pickle` | 36 | 否 | 无问题（启发式已覆盖 msgpack 空 map 情况） | — |
| `_SAFE_GLOBALS` | 53 | 否 | 无问题 | — |
| `RestrictedUnpickler` / `find_class` | 74/83 | 否 | 放行 **crawlo 包内任意类**：REDUCE 可以用任意参数调用任意 crawlo 类的构造函数（例如带文件/网络副作用的类）。只在运维迁移时使用，风险低 [推测] | 白名单收紧到 `Request`、`Item` 子类、`Headers` 等数据类 |
| `_restricted_loads` / `_to_plain` / `convert_legacy_payload` / `legacy_queue_hint` | 93/102/115/130 | 否 | `convert_legacy_payload` 里第 3 份 json/msgpack 编码 | 用 codec |
- 调用方：两个 Redis 后端、`commands/migrate_queue.py:30`。

### crawlo/queue/exceptions.py (74 行)
- 结论：**保留**。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `QueueFullError` / `__init__` | 14/17 | 未单列 | 框架零 raise（docs 2 处提及） | 保留 |
| `QueueFullTimeout` / `__init__` | 24/37 | 是（经 Scheduler 行为） | 无问题 | — |
| `QueueEmptyError` / `__init__` | 55/58 | 未单列 | 零 raise | 保留 |
| `QueueClosedError` | 64 | 未单列 | 零 raise，IQueue 文档声称会抛但实现返回 False | 保留 |

### crawlo/filters/__init__.py (185 行)
- 职责：`BaseFilter`（指纹 + 统计）+ 动态导入实现 + `FILTER_MAP`/`get_filter_class`。
- 结论：**重写 BaseFilter 接口**（保留同步方法作为兼容层）：唯一主接口应是 `async def request_seen(request) -> bool`（或沿用已有名字 `requested_async`），基类提供默认实现 `fp = fingerprint(request); return not await self._add(fp)`，子类只需实现**原子的** `_add(fp) -> bool(新增)`。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `BaseFilter` | 22 | 是(frozen) | 公开接口只有同步 `requested`；三个子类各自添加 `requested_async`，Scheduler 用 `hasattr` 探测（`task_scheduler.py:369`） | 基类定义 `requested_async`，默认实现基于 `_add` |
| `__init__` | 30 | 是 | 无问题 | — |
| `create_instance` | 45 | 是 | `MemoryFilter(crawler)` 与 `AioRedisFilter(redis_key, ...)` 构造签名不同，`create_instance(crawler)` 是唯一统一入口但基类版本是 `cls(*args)` | 文档写明工厂契约 `create_instance(crawler)` |
| `_get_fingerprint` | 48 | 否 | 每次 `dict(request.headers)` 拷贝，即使 include_headers 为空；**无指纹缓存**——同一个请求在 filter、dedup pipeline、checkpoint 等处会重复算 canonicalize_url+MD5 | 只在需要时拷贝 headers；在 Request 上缓存指纹（`request._fingerprint`，在 url/method/body 变更时失效） |
| `requested` | 80 | 是 | 调用 `log_stats` 后 Scheduler 再调一次 `log_stats`（`task_scheduler.py:374`）→ 走同步路径的过滤器 `filtered_count` **重复计数** [已验证阅读] | 统计只在一处 |
| `add_fingerprint` / `__contains__` | 99/108 | 是 | `__contains__` 无法异步，对 Redis 无意义（AioRedisFilter 恒 False） | 保留兼容；新代码不用 |
| `log_stats` | 117 | 是 | stats 为 None 时 `None.inc_value` AttributeError（MemoryFilter 允许 crawler 无 stats） | 判空 |
| `get_stats` / `reset_stats` | 127/140 | 是 | MemoryFilter 另有 `_dupe_count/_unique_count` 第二套计数，两套不一致 | 统一 |
| `close` / `__str__` | 145/149 | 是 | Scheduler 关闭时调用的是 `closed()`（`task_scheduler.py:486`）不是 `close()`，`BaseFilter` 和 `AioRedisFilter` 都没有 `closed` → AioRedisFilter 永不关闭 [已验证 v2.py#E] | Scheduler 调 `close`/`aclose`，基类统一 |
| try-import 两段 | 157-168 | 否 | 同包实现，不会 ImportError；`MemoryFilter=None` 降级会让 `FILTER_MAP` 静默缺项 | 直接导入 |
| `FILTER_MAP` | 171 | 是(frozen) | 无问题 | — |
| `get_filter_class` | 181 | 是(frozen) | 框架自身不用（Scheduler 用 `load_object(FILTER_CLASS)`），只能用短名查询，`FILTER_CLASS='memory'` 不被支持 | Scheduler 解析 FILTER_CLASS 时先查 FILTER_MAP |
- 调用方：`task_scheduler.py:25-26,124-133,205-206,369-374,486-487`；`project.py:268-282`、`core/config/*`、`default_settings.py:549`（字符串引用）。

### crawlo/filters/interfaces.py (92 行)
- 结论：**合并到 filters/__init__.py 的新协议**或删除（需弃用期：否，零引用、未列入 api-surface）。`IFilter` 只有同步方法，与实际用法（async）不符。

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `IFilter` 及 `requested/add_fingerprint/__contains__/close/create_instance` | 21–83 | 否 | Protocol 上用 `@abstractmethod`；零引用 | 由 `DupeFilter` Protocol（async）替代 |

### crawlo/filters/memory_filter.py (391 行)
- 结论：**重写**（保留类名与构造签名）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `MemoryFilter` | 24 | 是(frozen) | `_temp_weak_refs` WeakSet 从不使用；`AsyncRLock` 在单线程 asyncio 中多余（check+add 之间无 await，本身就是原子的）；锁内计算指纹，串行化 CPU 工作 | 去锁；指纹在锁外计算 |
| `__init__` | 40 | 是 | 先判 `crawler and crawler.settings`，随后 `:65` 又无条件用 `crawler.settings`（crawler=None 时崩） | — |
| `add_fingerprint` | 79 | 是 | 每次调用 DeprecationWarning，但 `BaseFilter.requested` 内部会调用它 | 去掉警告（同步路径对内存过滤器本来就是正确的） |
| `add_fingerprint_async` | 107 | 否 | 与 add_fingerprint 重复 | — |
| `_cleanup_old_fingerprints` | 129 | 否 | 达到容量（默认 100 万）时**随机删除 20% 指纹** → 这些 URL 之后会被重复抓取，只记 INFO 日志；`list(set)` + `random.sample` 每次 O(n) | 达上限时报警/计数，默认不删；需要有界时用 Bloom 或 LRU（OrderedDict）并文档化 |
| `requested` | 140 | 是 | DeprecationWarning（同步 API 在 1.x 是 frozen 公开接口，却发出弃用警告，与 DEPRECATION 政策相悖）；不计入 `_request_count`（BaseFilter 统计失真） | — |
| `requested_async` | 162 | 否（事实接口） | 见上 | 基类实现 |
| `__contains__` / `contains_async` | 183/193 | 是/否 | 无问题 | — |
| `stats_summary` | 204 | 否 | `_estimate_memory` 每次遍历全部指纹 O(n) | 用 `len*常数` |
| `_estimate_memory` | 218 | 否 | 同上 | — |
| `clear` / `clear_async` | 233/243 | 是/否 | 重复 | — |
| `close` | 254 | 是 | 无问题 | — |
| `closed` | 259 | 否 | 兼容别名，Scheduler 实际调用的是它 | 统一为 close |
| `MemoryFileFilter` | 264 | 是(frozen) | 没有 `requested_async` → Scheduler 走 `common_call(requested)` → `BaseFilter.requested` → `add_fingerprint` → **每个新请求一次 DeprecationWarning**；在 tests 的 `error::DeprecationWarning` 下直接抛错 [已验证 v2.py#D]；无容量控制 | 基类 async 实现后自然解决 |
| `__init__` | 267 | 是 | 使用 `crawler.settings.get_bool`，与 MemoryFilter 用 safe_get_config 不一致；未读 `DUPEFILTER_INCLUDE_*` → 两个内存过滤器指纹规则不同 | 统一 |
| `_init_file_store` | 285 | 否 | 同步读整个文件（启动可接受） | — |
| `add_fingerprint` / `add_fingerprint_async` | 307/322 | 是/否 | 见上 | — |
| `_persist_fp` | 332 | 否 | **每条指纹 write+flush+fsync**，在事件循环线程同步执行（每次 fsync 毫秒级）→ 每个新请求阻塞事件循环 [已验证阅读] | 缓冲写 + 定期/关闭时 fsync（可配置） |
| `__contains__` / `contains_async` | 342/350 | 是/否 | 无问题 | — |
| `close` / `close_async` / `_close_file` | 359/369/374 | 是/否 | 三份重复的关闭代码；`_close_file` 是 async 但无 await | 一份 |
| `__del__` | 384 | 否 | `__init__` 在 `_init_file_store` 前失败时 `self._file` 存在（已先赋值），OK | — |
| `closed` | 389 | 否 | 兼容别名 | — |
- 调用方：`default_settings.py:549`（默认 FILTER_CLASS）、`task_scheduler.py`、tests。

### crawlo/filters/aioredis_filter.py (476 行)
- 结论：**重写**（保留类名与 `create_instance(crawler)`）。
- Redis 往返：新 URL = SISMEMBER + SADD（+ EXPIRE，仅 `REDIS_TTL>0`；默认 `REDIS_TTL=0`，`default_settings.py:382`）= **2 RTT**，重复 URL 1 RTT。v1.8 草案“3 次往返”只在设置 TTL 时成立。目标 1 RTT：`SADD` 返回值即判断（1=新，0=重复）；TTL 需要时用 pipeline(SADD, EXPIRE) 仍 1 RTT，或 Lua。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `AioRedisFilter` | 25 | optional | importlinter 豁免 `crawlo.filters.aioredis_filter -> crawlo.crawler`（`pyproject.toml:128`），仅为 TYPE_CHECKING 注解 | 用字符串注解/Protocol 去掉 import → 消除豁免 |
| `__init__` | 37 | 是 | `log_level` 参数未使用；`stats` 标注为 Dict 实为 StatsCollector | — |
| `create_instance` | 75 | 是 | 不读 Sentinel/Cluster 配置（Stream 队列读），分布式拓扑不一致；`REDIS_USERNAME` 与 QueueConfig 的 `REDIS_USER` 两个不同键名 | 共享 `RedisConfig.from_settings` |
| `_get_redis_client` | 164 | 否 | **一次获取连接失败后 `_connection_failed=True` 永久生效**，之后整个运行期间不去重（只在首次打 ERROR）；`if hasattr(connection,'ping')` 两分支相同 | 带退避的重试；失败计数进 stats |
| `_is_cluster_mode` | 189 | 否 | 每次 isinstance | 构造时确定 |
| `_execute_with_cluster_support` | 202 | 否 | 闭包 + cluster_mode 参数的间接层，仅为在 key 后拼 `{filter}`；集群下 key 与单机不同（切换拓扑后历史指纹失效） | key 在构造时一次确定 |
| `requested` | 224 | 是 | 同步接口**抛 RuntimeError**，违反 BaseFilter（frozen）契约 | 基类 async 化后保留抛错或返回 False+警告 |
| `requested_async` | 242 | 否（事实接口） | **SISMEMBER→SADD 非原子**：两个 worker 同时处理同一新 URL 都看到“不存在” → 都入队（分布式重复抓取）；另一方面 SADD 的返回值被忽略。异常时放行（“宁可重复”）合理，但应计数 | 单次 `SADD`，以返回值判定 |
| `_check_fingerprint_operation`（内部） | 265 | 否 | 同上 | 删除 |
| `add_fingerprint` | 295 | 是 | 空实现（静默不做事） | 至少 warn |
| `_add_fingerprint_async` | 308 | 否 | 先创建 sadd、expire 两个协程，再先 await expire 后 await sadd（顺序颠倒，key 不存在时 EXPIRE 无效 → 首次添加的 key 没有 TTL 直到下一次）[已验证阅读 `:340-362`] | pipeline(SADD, EXPIRE) |
| `_add_fingerprint_operation`（内部） | 329 | 否 | 同上 | 删除 |
| `__contains__` | 378 | 是 | 恒返回 False | 文档说明 |
| `contains_async` | 402 | 否 | 无问题 | — |
| `_check_contains_operation`（内部） | 423 | 否 | — | 删除 |
| `close` | 443 | 是 | 关闭共享连接池拿到的客户端（`get_redis_pool` 默认 shared）可能影响同池其他用户 [推测]；且 Scheduler 从不调用它（见 BaseFilter.close 行） | 由池管理生命周期 |
- 调用方：`task_scheduler.py:26`（默认 Redis 过滤器）、`project.py:268`、`core/config/base.py:44`、`factories.py:120`。

---

## 跨文件问题

1. **门面被绕过 / 后端特判**（focus Q1）[已验证 grep]：
   - `task_scheduler.py:95-106`（读 `_queue_type`）、`:393-394`（`_priority_calculator`）、`:505-563`（`_queue.get_with_receipt/ack/nack`）；
   - `core/engine_helpers.py:44-49`（`_is_memory_queue()` + `_queue.qsize()`）；
   - `core/engine_distributed.py:217-224`（`_queue.claim_stale_pending`）；
   - `cluster/coordinator_lifecycle.py:73-77`（`isinstance(q, RedisStreamQueue)` + `queue._redis`）；
   - `extensions/log_interval.py:120-124`（`_queue.pending_info`）；
   - `queue_manager.py:326-336,426-446,458,518-536,856`（isinstance/hasattr/`_queue_type` 分支）。
   根因：后端没有统一协议。修复后 QueueManager 应公开 `ack(receipt)`、`nack(receipt, ...)`、`get_with_receipt(timeout)`、`recover_stale(...)`、`pending_count()`、`qsize_nowait()`（内存可同步），调用方不再碰 `_queue`。这同时消除 importlinter 豁免 `crawlo.cluster.coordinator_lifecycle -> crawlo.queue.backends.redis_stream`（同层但被列入，`pyproject.toml:98`）。

2. **put 的层数**（focus Q2）[已验证阅读]：Scheduler.enqueue_request → QueueManager.put → {PriorityCalculator、size()+Condition 硬上限、BackpressureController(strategy→size×2–3)、Semaphore(仅内存)} → backend.put（SpiderPriorityQueue 又包一层元组）。可去掉：PriorityCalculator（错误）、Semaphore（与 size 上限重复）、队列侧 BackpressureController 延迟（生成侧 `EngineBackpressureAdapter` 已有同样的控制；保留一处即可，建议保留生成侧，因为它同时看 task_manager 并发）。保留：硬上限 + Condition/轮询等待 + `QueueFullTimeout`。get 路径：Scheduler.next_request → QueueManager.get → backend.get（+ `restore_after_deserialization`），层数可接受，问题在 0.01s 轮询。

3. **优先级模型**（focus：priority model）[已验证 v1/v2]：
   - 约定：`Request.priority` 内部存 `-用户值`，小值先出（`http/request.py:154-156`）；
   - `set_request` 内部值再 `-= depth*DEPTH_PRIORITY`（默认 1 → 深度优先）；
   - `QueueManager.put`：`final = priority + calculate_priority(request)`，后者从 `request.priority` 起算 → 用户值 ×2，再叠加错误方向的调整；
   - ZSET：score=final（一致）；内存：一致但同优先级不 FIFO；Stream：只看 `<0` 二分，FIFO，且默认全部进高优流，等于单流——却多付 1 RTT/出队；
   - `QueuePriority` 枚举（大=高）与上述相反；
   - 结论：1.8 统一为“内部值小先出，同值 FIFO”，PriorityCalculator 默认关闭；Stream 的分流阈值改为基于用户语义（如用户 priority ≥ HIGH 才进高优流）且可配置。

4. **序列化重复**（focus：serialization）：json/msgpack 编码 4 份——`redis_priority.py:140-150`、`redis_stream.py:860-869,966-969`、`legacy_pickle.py:124-127`、`disk.py:224-245`（pickle/json）；Request→dict 2 种（`RequestSerializer.prepare_for_serialization` 与 Stream 的 compact 版本）；两个 Redis 后端默认格式不同（ZSET 用 `QUEUE_SERIALIZATION_FORMAT=msgpack`，Stream 用 `STREAM_SERIALIZATION_FORMAT=json`，`default_settings.py:126,134`）。建议 `crawlo/queue/codec.py`：`encode_request(req, fmt, compact) -> bytes` / `decode_request(raw, fmt) -> Request`，所有后端共用；compact 规则修正为不丢 headers/cookies。

5. **默认值 4 套**：背压/容量默认值分别在 `default_settings.py:64-97`、`config.py:98-133`、`queue_backpressure.py:22-37,68-83`、`config.py:18-40`（`__init__`）。最终生效的取决于 QUEUE_TYPE 与是否 AUTO。只保留 default_settings。

6. **轮询循环与间隔**（focus：polling）：
   - `QueueManager.get` timeout=0.01（`queue_manager.py:407`）→ 引擎 standalone 派发循环每 10ms 一次；
   - `RedisPriorityQueue.get` 内 `sleep(0.001)` 忙轮询（`redis_priority.py:526`）；
   - `stream_utils.stream_read` cluster 回退 `sleep(0.05)`（`stream_utils.py:167`）；
   - `RedisStreamQueue._read` 高优流 `block=10ms`（`redis_stream.py:1003`）；
   - `DiskQueue.get` `sleep(0.1)`（`disk.py:397`）；
   - `IQueue.wait_until_*` `sleep(0.1)`；`BackpressureController.wait_for_capacity` 指数 0.01→1.0；
   - `engine_generation.py:69-70` `sleep(0.1)` 等低水位（对 Redis 因 size=0 不触发）；
   - 背景 task：MetricsCollector 1s、Monitor 10s（仅 MemoryQueue）、DiskQueue 清理 300s。
   建议：内存后端用 `asyncio.Queue.get()` 真阻塞 + 事件通知；ZSET 用 BZPOPMIN（standalone 也可用，timeout 0.1s 级）；Stream 一次多流 XREADGROUP BLOCK。

7. **at-least-once / 重试 / 死信正确性**（focus）：
   - ZSET：at-most-once（ack 空，pop 与 hget 非原子），`fail()` 未接入 → 无重试/死信；
   - Stream：ACK/重试/回收 Lua 原子，正确；漏洞：`MAXLEN ~` 裁剪未投递/PEL 消息、死信 XADD 在 Lua 外（`_reenqueue_claimed_message:440`、`_escalate_to_dead_letter:1158`）、`_retry_message` 异常时 fallback 为 ACK（`:1119`）、`_get_message_stream` 映射跨进程失效；
   - 下载层重试（RetryMiddleware）与 Stream NACK 重试是两套独立计数（`STREAM_DELIVERY_COUNT_LIMIT=5` × 下载重试次数），最坏放大 [推测]。

8. **层次违规**：`redis_priority.py:42-53 → crawlo.core.application`（豁免 `pyproject.toml:141`）、`queue_manager.py → crawlo`（`from crawlo import Request` 仅 TYPE_CHECKING；豁免 `:142`）、`redis_priority.py:19 from crawlo import Request`（运行时导入顶层包）、`aioredis_filter.py:5 → crawlo.crawler`（豁免 `:128`）。三条豁免可通过本切片内改动消除。

9. **死代码 / 零调用者**（均已 grep `crawlo/ tests/ examples/ docs/`）：`queue_helper.py` 全文件；`DomainAwareQueue`；`IRequestQueue`；`filters/interfaces.IFilter`；`RedisPriorityQueue._execute_with_cluster_support`、`fail`；`AioRedisFilter._execute_with_cluster_support` 的间接层；`RedisStreamQueue._read_with_priority`、`_resolve_stats`、`_low_stream`；`stream_utils.dual_stream_read`（只在定义处出现）；智能背压三件套在框架内不生效；`PriorityCalculator.update_response_time/update_error_count`；`MemoryFilter._temp_weak_refs`；`QueueManager.error_handler`；`DiskQueue._connection_pool` 实际不用。

10. **指纹缓存**（focus）：指纹每次重新计算（`filters/__init__.py:48-78`：headers 拷贝 + canonicalize_url + MD5），无缓存；`MemoryFilter` 在锁内计算。建议 Request 级缓存（`functools.cached_property` 式，`url/method/body` setter 失效），或至少 filter 在锁外计算。

---

## 目标设计（1.8）

### 模块布局
```
crawlo/queue/
  __init__.py            # 公开导出不变
  protocol.py            # 新：QueueBackend Protocol + Receipt 类型
  codec.py               # 新：encode_request / decode_request（json|msgpack，compact 规则），legacy_pickle 复用
  manager.py             # QueueManager（~250 行）：选择后端 + 一层容量控制
  queue_manager.py       # 兼容 shim：from .manager import *（保留导入路径）
  config.py              # QueueConfig dataclass（含 stream/redis 拓扑字段，按最终类型解析前缀）
  backends/memory.py     # MemoryBackend（=SpiderPriorityQueue 别名）；MemoryQueue/DomainAwareQueue 弃用
  backends/redis_priority.py  # 修 key + Lua 原子 pop
  backends/redis_stream.py    # 一次多流读、EVALSHA、receipt 自带流名
  backends/disk.py       # 冻结；默认 msgpack；不接入
  backpressure/          # Controller + 3 策略保留；智能三件套弃用
  task_tracker.py / legacy_pickle.py / exceptions.py / queue_types.py  保留
  # 删除（弃用期后）：queue_helper.py, priority_calculator.py, queue_status.py/queue_backpressure.py（并入 manager/config）
crawlo/filters/
  __init__.py            # BaseFilter：async requested_async 默认实现 + 原子 _add(fp)->bool
  memory_filter.py / aioredis_filter.py
```

### 核心协议（最小，不为“灵活性”增加方法）
```python
class QueueBackend(Protocol):
    async def put(self, request: "Request", priority: int) -> bool: ...
    async def get(self, timeout: float) -> "tuple[Request, Receipt | None] | None": ...  # 阻塞至多 timeout
    async def ack(self, receipt: Receipt) -> None: ...          # 内存/ZSET: no-op
    async def nack(self, receipt: Receipt, error: str | None, result: TaskResult) -> None: ...
    async def size(self) -> int: ...
    async def empty(self) -> bool: ...
    async def close(self) -> None: ...
```
- 可选能力用独立小 Protocol + `isinstance(runtime_checkable)` 检查一次：`SupportsRecovery.recover_stale(min_idle_sec, count)`、`SupportsPendingInfo.pending_info()`。
- QueueManager 公开 `get_with_receipt / ack / nack / recover_stale / pending_info`，`get()/get_blocking()` 保持旧签名（内部调用 `backend.get(timeout)` 并丢弃 receipt；Stream 的 receipt 继续写入 `meta['__stream_message_id']` 以兼容 coordinator）。
- `register_queue_backend(name: str | QueueType, builder)`：builder 返回 `QueueBackend`；字符串名任意（`QUEUE_TYPE='my_queue'` 可用）。旧行为（只能覆盖内置）是子集，兼容。

### 数据流
- 入队：Scheduler 去重（1 次 `await filter.requested_async`）→ `set_request` → `QueueManager.put`：`size()`≥max → 等待（内存 Condition；Redis 每 50ms 重查，最长 timeout）→ `backend.put`。不再有 PriorityCalculator、Semaphore、队列侧背压延迟（`QUEUE_LEGACY_BACKPRESSURE=True` 开关保留旧行为一版）。
- 出队：引擎调用 `get(timeout)` 真阻塞（内存 `asyncio.wait_for(queue.get())`，ZSET Lua/BZPOPMIN，Stream 单次 XREADGROUP 多流）。
- Redis 往返目标：ZSET 入队 1、出队 1（Lua）；Stream 入队 1、出队 1、ACK 1；去重 1 → **分布式每请求 ≈3 次**（v1.8 草案目标 ≤6）。

### 去重
- `BaseFilter.requested_async(request)`：`fp = self.fingerprint(request)`（Request 级缓存）→ `added = await self._add(fp)` → `return not added`；统计在基类一处完成，Scheduler 不再调 `log_stats`。
- `MemoryFilter._add`：`set` 无锁；容量上限默认只告警不删除（`MEMORY_FILTER_EVICT=True` 回到旧随机删除）。
- `MemoryFileFilter._add`：缓冲写，`FILTER_FSYNC='close'|'always'|'interval'`（默认 interval 1s；`always` 回到旧行为）。
- `AioRedisFilter._add`：`SADD`（+可选 EXPIRE，pipeline）1 RTT；连接失败带退避重试，放行计数写 stats。
- 同步 `requested/add_fingerprint/__contains__` 保留为兼容层（MemoryFilter 不再发 DeprecationWarning；按 DEPRECATION 政策在 docs 标注 2.0 移除）。

### 保持公开与兼容 shim
- 保持：api-surface §8/§9 全部符号与签名（QueueManager 方法、四个后端类名、背压类、TaskTracker、BaseFilter 方法、FILTER_MAP/get_filter_class）。
- shim：`crawlo.queue.queue_manager` 模块路径；`SpiderPriorityQueue = MemoryBackend`；`IQueue`/`BackpressureableQueueMixin`/`MemoryQueue`/`DomainAwareQueue`/`QueuePriority`/`IRequestQueue`/`queue_helper`/智能三件套 → 访问时 DeprecationWarning（模块 `__getattr__`），2.0 删除。
- 行为开关：`QUEUE_SMART_PRIORITY`（默认 False）、`QUEUE_LEGACY_BACKPRESSURE`（默认 False）、`STREAM_TRIM_UNACKED`（默认 False；True=旧 MAXLEN 行为）、`STREAM_COMPACT_DROP_HEADERS`（默认 False）、`REDIS_QUEUE_KEY_MODE='fingerprint'|'legacy_hash'`、`MEMORY_FILTER_EVICT`、`FILTER_FSYNC`。

---

## 工作项

| ID | 内容 | 文件 | 风险 | 工作量 | 兼容策略 | 验证 |
|---|---|---|---|---|---|---|
| W1 | 修 `QueueManager.size/async_empty` 走后端 `size()/empty()`（B1）；给 ZSET 加 `empty()` | queue_manager.py, redis_priority.py | 中：Redis 下硬上限/背压/生成背压首次真正生效，可能引入入队阻塞 | S | 修 bug；对 Redis 默认 `REDIS_SCHEDULER_MAX_QUEUE_SIZE=100000` 足够大 | v1.py#1 断言；fakeredis 单测 |
| W2 | 修 `get_queue_stats` AttributeError（B2）、`QueueConfig` extra_config 嵌套与 None 默认值（B7/B8）、`_recreate_backpressure_controller` 忽略 BACKPRESSURE_ENABLED（B9） | queue_status.py, config.py, queue_backpressure.py | 低 | S | 纯修 bug | v1.py#4/#6/#7 |
| W3 | 定义 `QueueBackend` Protocol + `codec.py`；三个后端适配；QueueManager 去掉 isinstance 分支；公开 ack/nack/get_with_receipt/recover_stale/pending_info；改写 5 处 `_queue` 访问方 | queue/*, task_scheduler.py, engine_helpers.py, engine_distributed.py, coordinator_lifecycle.py, log_interval.py | 中 | L | 旧方法签名保留；`_queue` 属性保留（内部） | 现有 tests + 新增协议一致性测试（同一组用例跑 3 个后端） |
| W4 | PriorityCalculator 默认关闭（B4），`QUEUE_SMART_PRIORITY` 开关；内存后端 `(priority, seq, request)` 保证 FIFO（B5） | queue_manager.py, memory.py, priority_calculator.py | 中：出队顺序变化 | S | 开关回退 | 顺序测试：同优先级 FIFO、DEPTH_PRIORITY ±1 |
| W5 | 去掉 put 路径多余层：Semaphore、队列侧背压延迟（保留生成侧）；`QUEUE_LEGACY_BACKPRESSURE` 开关 | queue_manager.py, queue_backpressure.py | 中 | M | 开关 | 基准：enqueue 吞吐、内存峰值；死锁回归测试（pending_enqueue_count） |
| W6 | Stream：一次多流 XREADGROUP；EVALSHA；receipt 编码流名；死信 XADD 并入 Lua；`_retry_message` 异常不 ACK；`empty()` 按数值比较 ID（B6）；`pending_info` 两流求和（B11）；分流阈值可配置（B10）；compact 不丢 headers/cookies（B12） | redis_stream.py, stream_utils.py | 中 | M | 消息字段格式不变；阈值默认值保持“<0 进高优”可选 | fakeredis：v2.py#A/B/C；ACK 跨进程测试 |
| W7 | Stream 默认不按 MAXLEN 裁剪未 ACK 消息（`STREAM_TRIM_UNACKED`） | redis_stream.py | 中：Redis 内存可能增长 | S | 开关回退 | 生产>消费压测，确认零丢失 |
| W8 | ZSET：key 改为请求指纹+唯一后缀（B3）、Lua 原子 pop+hget+hdel（修 HASH 泄漏 B3b）、去 PING（W1.6）、cluster hash tag 用项目/爬虫 | redis_priority.py, commands/migrate_queue.py | 高：Redis 数据格式变化（v1.8 草案要求“数据格式不变”） | M | 新 key 模式只影响新写入；读取兼容旧 key（payload 结构不变）；`REDIS_QUEUE_KEY_MODE=legacy_hash` 回退；HDEL 对旧数据同样适用 | v1.py#2/#3；混合新旧数据的 fakeredis 测试 |
| W9 | 去重接口：BaseFilter 提供 async 默认实现 + 原子 `_add`；Scheduler 只调 `requested_async`；统计单点（B13 双计数）；AioRedisFilter 单次 SADD（B14 竞态）、EXPIRE 顺序（B15）、连接失败重试（B16）；Scheduler 关闭调用 `close`（B17） | filters/*, task_scheduler.py | 中 | M | 同步方法保留 | 并发去重测试（两个 filter 实例共享 fakeredis，同 URL 并发 → 只放行一个）；v2.py#D/E |
| W10 | MemoryFileFilter 缓冲 fsync（`FILTER_FSYNC`）；MemoryFilter 去锁、去随机淘汰（`MEMORY_FILTER_EVICT`） | memory_filter.py | 低 | S | 开关 | 基准：10 万请求去重耗时 |
| W11 | Request 级指纹缓存 | http/request.py（跨切片）, filters/__init__.py | 中：Request 可变字段失效 | S | 内部 | 修改 url 后指纹变化的单测 |
| W12 | DiskQueue 默认序列化改 msgpack、默认目录私有化、出队删除行、单长连接、`to_thread`；文档写明 pickle 风险 | disk.py, docs | 低（框架不使用） | M | `serialization='pickle'` 仍可显式使用并告警 | tests/ 3 个 DiskQueue 测试 |
| W13 | 弃用：queue_helper、IQueue/BackpressureableQueueMixin、MemoryQueue/DomainAwareQueue、IRequestQueue、QueuePriority、智能三件套、filters/interfaces.IFilter；删除内部死代码（`_execute_with_cluster_support` ×2、`_read_with_priority`、`_resolve_stats`、`dual_stream_read`、`get_module_error_handler`） | 多文件 | 低 | S | 公开者模块 `__getattr__` DeprecationWarning，2.0 删除；内部私有直接删 | grep 零引用；arch 签名基线更新 |
| W14 | 消除 importlinter 豁免 3 条（redis_priority→core.application、aioredis_filter→crawler、queue_manager→crawlo）+ coordinator_lifecycle→redis_stream（随 W3） | 同上 | 低 | S | — | `lint-imports` |
| W15 | 合并默认值：只保留 default_settings；QueueConfig 按最终类型解析前缀；Stream/拓扑配置进 QueueConfig；`register_queue_backend` 接受任意字符串并修 api-surface 文档 | config.py, queue_manager.py, docs/reference/api-surface.md | 中：缺键场景默认值变化 | M | 以 default_settings 当前值为准（即用户可见行为不变） | 配置矩阵单测（memory/redis/stream/auto × 有无前缀键） |

建议顺序：W2 → W1 → W4 → W9 → W6 → W3 → W5 → W8 → W7 → W10 → W11 → W15 → W12 → W13 → W14。

---

## 发现的 bug

| # | 位置 | 描述 / 失败场景 | 复现 |
|---|---|---|---|
| B1 | `queue_manager.py:475-491`, `:534-536` | `QueueManager.size()` 只认 `qsize`，两个 Redis 后端没有 → 恒 0。场景：QUEUE_TYPE=auto 且本地 Redis 可用（默认会选 ZSET）→ `SCHEDULER_MAX_QUEUE_SIZE` 硬上限、队列侧背压、生成侧背压（`engine_generation.py:61`）全部失效；`async_empty()` 对 ZSET 恒 True，引擎 idle 判断只剩下载器/任务管理器（可能提前退出，推测） | **已复现**（v1.py#1：后端 size=2，QueueManager.size=0，async_empty=True） |
| B2 | `queue_status.py:88-90` | `get_queue_stats()`（frozen 公开 API）访问 Controller 不存在的属性，必抛 AttributeError | **已复现**（v1.py#4） |
| B3 | `redis_priority.py:760`, `:300-328` | ZSET member = `hash(url)&0x7FFFFFFF`：同 URL 不同 method/body 的请求合并为一个（后者覆盖前者 payload）；不同 URL 31 位碰撞互相覆盖（100 万 URL 期望 ~116 对）；`PYTHONHASHSEED` 随机导致多进程 key 不一致 | 合并**已复现**（v1.py#3）；碰撞为推算 |
| B3b | `redis_priority.py:510-517`, `:555-622` | 成功出队后从不 HDEL，`requests_data` HASH 无限增长（Redis 内存泄漏）；ZPOPMIN 与 HGET 非原子，之间崩溃丢请求 | 泄漏**已复现**（v1.py#2：zcard=1，hlen=2） |
| B4 | `queue_manager.py:252-253` + `priority_calculator.py:41-100` | 用户优先级被加两次；所有“降低优先级”实为提高（深度越深、域名刚访问、重复 URL 反而越先出），并抵消 `DEPTH_PRIORITY=-1`（广度优先） | **已复现**（v1.py#5） |
| B5 | `queue_manager.py:335` + `memory.py:671-680` | 内存队列双层包装 `(0,(p,req))`，同优先级比较落到 `Request.__lt__`，堆不稳定 → 同优先级不保证 FIFO | **已复现**（v1.py#8：0..7 入队，出队 0,2,6,5,7,4,1,3） |
| B6 | `redis_stream.py:818` | `empty()` 字符串比较消息 ID：last-delivered `5-9`、last-generated `5-10` 时判为空，实际仍有未投递消息 → standalone + redis_stream 可能提前退出 | **已复现**（v2.py#B） |
| B7 | `config.py:71` + `:167-171` | `extra_config` 被嵌套成 `{'extra_config': {...}}`，`backpressure_check_interval/warning/critical` 读不到 | 阅读验证 |
| B8 | `config.py:192,195,198` | 前缀默认值查找 `split('_')[-1]` 键名错误，settings 缺键时 `max_queue_size/backpressure_delay_base/delay_max` 为 None，背压计算会 TypeError | **已复现**（v1.py#6：None 0.8 None None） |
| B9 | `queue_backpressure.py:148-151` | AUTO（默认）模式下重建 Controller 硬编码 `enabled=True`，`BACKPRESSURE_ENABLED=False` 失效 | **已复现**（v1.py#7：False→True） |
| B10 | `redis_stream.py:511` + `utils/request/request.py:172-173` | 默认 `DEPTH_PRIORITY=1` 使所有请求内部 priority ≤ -1 → 全部进高优流；双流优先级形同虚设，且每次出队多 1 RTT + 10ms 阻塞 | **已复现**（v2.py#A、#C：一次 get 两次 XREADGROUP block=10） |
| B11 | `redis_stream.py:758-767` | `pending_info()` 只统计普通流，消息几乎都在高优流 → 监控（`cluster/monitor.py`、`log_interval.py`）pending 恒为 0 | 阅读验证（结合 B10） |
| B12 | `redis_stream.py:903-908` | 默认 `STREAM_COMPACT=True` 丢弃请求上显式设置的 headers 与 cookies（Authorization/Referer 等），分布式模式下请求被改变 | 阅读验证 |
| B13 | `filters/__init__.py:92` + `task_scheduler.py:372-374` | 走同步 `requested` 路径的过滤器（MemoryFileFilter、自定义 BaseFilter 子类）`filtered_count` 被计两次 | 阅读验证 |
| B14 | `aioredis_filter.py:265-286` | SISMEMBER→SADD 非原子，多 worker 并发遇到同一新 URL 都放行 → 分布式重复抓取 | 阅读验证（竞态，未复现） |
| B15 | `aioredis_filter.py:340-362` | `REDIS_TTL>0` 时先 await EXPIRE 再 await SADD，key 首次创建时 EXPIRE 打在不存在的 key 上 → 指纹集合在下一次添加前没有 TTL | 阅读验证 |
| B16 | `aioredis_filter.py:172-186` | 一次获取连接失败后 `_connection_failed` 永久为 True，整个运行不再去重 | 阅读验证 |
| B17 | `task_scheduler.py:486-487` | Scheduler 关闭只调用 `closed()`；`AioRedisFilter`/`BaseFilter` 没有 `closed` → Redis 过滤器永不关闭 | **已复现**（v2.py#E：hasattr closed=False） |
| B18 | `memory_filter.py:307-320` + `filters/__init__.py:95` | `MemoryFileFilter` 无 `requested_async`，每个新请求经 `BaseFilter.requested → add_fingerprint` 触发 DeprecationWarning；在 `error::DeprecationWarning` 下直接抛异常 | **已复现**（v2.py#D） |
| B19 | `memory_filter.py:332-340` | 每条指纹同步 `fsync`，阻塞事件循环（每个新请求毫秒级） | 阅读验证 |
| B20 | `redis_stream.py:521-524`（XADD MAXLEN ~） | 生产快于消费时裁剪未投递 / 未 ACK 消息，任务静默丢失，违背 at-least-once | 阅读验证（Redis 语义） |
| B21 | `redis_stream.py:1119`, `:1158`, `:440` | 重试 Lua 异常时 fallback 为 ACK（丢任务）；死信 XADD 在 XDEL 之后的 Python 层执行，崩溃窗口丢消息 | 阅读验证 |
| B22 | `strategies.py:256-259`, `:271-272` | AdaptiveStrategy 动态阈值可无限上升（>1 后永不背压）；base_delay=0 且有历史时 `avg/base_delay` ZeroDivisionError | 推测（阅读） |
| B23 | `disk.py:368-372`, `:394-396` | `DiskQueue.get(timeout=None)` 空队列立即返回 None（IQueue 文档为无限等待）；默认 ttl=0 时已处理行永不删除 | 阅读验证 |
| B24 | `disk.py:54,77` | 默认 pickle + 共享 `/tmp/crawlo_disk_queue`：多用户主机上可被植入恶意 pickle 导致代码执行 | 推测（安全分析） |
| B25 | `redis_priority.py:785` + `:56-58` | 无全局 context 时 `get_module_error_handler()` 返回 None，`size()` 的异常分支再抛 AttributeError | 推测（阅读） |
| B26 | `metrics_collector.py:189-195` | 性能分 = 成功率越高分越高，综合分越高背压越重（方向反了）；仅影响框架未使用的 MemoryQueue | 阅读验证 |
