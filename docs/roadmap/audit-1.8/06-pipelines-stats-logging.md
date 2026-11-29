# 数据管道、统计、检查点、日志 审计

范围：`crawlo/pipelines/`（全部）、`crawlo/stats/`、`crawlo/checkpoint/`、`crawlo/logging/`。共 36 个文件、7015 行（`wc -l`）。
每个文件都已完整读过。「已复现」= 在 `.venv` 里跑过脚本（脚本放在 本地验证脚本（未入库））；「已核实」= 读过完整调用路径；「疑似」= 推断，没有运行验证。

## 包职责与现状概览

| 包 | LOC | 职责 |
|---|---|---|
| pipelines/ | 4471 | `PipelineManager`（加载、排序、串行执行、关闭）、3 层基类（`BasePipeline` → `ResourceManagedPipeline` → `DedupPipeline`/`FileBasedPipeline`）、2 个存储通用基类（`GenericSQLPipeline`、`GenericDocumentPipeline`）、13 个内置管道 |
| stats/ | 1093 | `StatsCollector`（门面）+ `StatsBackend` ABC + Memory/Redis/File/Prometheus 4 个后端 + 工厂；收尾时计算速率、聚合 key 再打印 |
| checkpoint/ | 859 | `CheckpointManager`：Ctrl+C 时把内存队列里的请求、MemoryFilter 指纹、stats 写到 JSON/SQLite，重启时恢复。由 `core/checkpoint_coordinator.py` 编排，`commands/run.py:224` 用它做 `--clean-checkpoint` |
| logging/ | 866 | `LogConfig`（dataclass）、`LogManager`（单例，只存配置）、`LoggerFactory`（为**每个 logger** 各建一套 handler）、`SafeTimedRotatingFileHandler` |

**数据流（已核实）**：`Processor._run_loop`（单消费者，`core/processor.py:141`）→ `_handle_result`（每个结果要拿 4 次 `asyncio.Lock`，processor.py:174-204）→ `PipelineManager.process_item`（manager.py:211）→ 按优先级串行 `await common_call(method, item, spider)` → 成功时 `create_task(subscriber.notify(ITEM_SUCCESSFUL))`，丢弃时 `create_task(notify(ITEM_DISCARD))` 并重新抛出 → `Processor._process_item` 吞掉 `ItemDiscard`。其他异常由 `_handle_result` 记一条 error 日志，**不发事件、不记 stats**（processor.py:198-201）。

**默认栈**：`DEFAULT_DEDUP_PIPELINE='crawlo.pipelines.MemoryDedupPipeline'`（default_settings.py:548，固定插在优先级 1）+ `PIPELINES={'ConsolePipeline':100}`（default_settings.py:357）。所以默认情况下每个 item 都要算一次 item 指纹、3 次 `inc_value`、一行 INFO 日志（含 `item.to_dict()` 的 f-string）、1 个 notify task（notify 内部再按订阅者各 spawn 一个 task）。

**批处理归属（回答焦点问题）**：没有统一的归属方，一共 **5 套**批处理实现：
1. `ResourceManagedPipeline.batch_buffer / process_item_batched / _flush_buffer_internal`（base_pipeline.py:212-352）—— 框架内没有调用方，属于死代码；
2. `GenericSQLPipeline._add_to_batch/_flush_batch`（generic_sql.py:308-375）；
3. `GenericDocumentPipeline` 一份几乎逐行相同的拷贝（generic_doc.py:201-256）；
4. `MongoPipeline._flush_batch` 又套了一层锁，**并且吞掉了数据**（见 Bug B1）；
5. `HBasePipeline` 自己的一套（hbase.py:209-258），以及 `CsvPipeline._flush_buffer`（file/csv.py:107）。

flush-on-close 靠各管道的 `_cleanup_resources`，由 `PipelineManager.close` 调用（manager.py:250）。`ResourceManagedPipeline._on_spider_closed` 没有任何订阅者（grep `crawlo/` 只命中注释），只有测试直接调用它（tests/unit/test_extreme_pipeline.py:59 等）。

## 逐文件审计

### crawlo/pipelines/__init__.py (95 行)
- 职责：导出公开类；可选依赖的管道通过 `__getattr__` 延迟导入。
- 结论：**保留**。实现简洁，符合 api-surface §7 的「延迟加载语义 frozen」。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | 顶层 import 块 | 27-50 | 是 | 一 import 就会加载 generic_sql（→ `utils.db.pipeline_utils`、`ring_buffer`）和 generic_doc，即使用户只用 Console | 把 `GenericSQLPipeline`/`GenericDocumentPipeline` 也放进 `_lazy_map` |
  | `__getattr__` | 53 | 是 | `_lazy_map` 每次调用都重建（只在首次访问时触发，影响小）；`dedup/__init__.py:12` 有一份重复的映射 | 提为模块常量 |
  | `JsonPipeline` 别名 | 79 | 是(frozen) | 无问题 | 保留 |
  | `register_pipeline`/`unregister_pipeline` 再导出 | 47 | 是(frozen) | 无问题 | 保留 |
- 调用方：用户的 `PIPELINES` 字符串路径（`load_object`）、tests 34 个文件。

### crawlo/pipelines/manager.py (296 行)
- 职责：解析 `PIPELINES`（dict/list），插入默认去重管道，实例化后串行执行，关闭时清理并「破环」。
- 结论：**重写 close，其余保留**。执行路径本身简单正确；close 里的「破环」是过度设计，逼出了 base_pipeline 里整套 Stub 体系。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `get_builtin_dedup_pipeline_classes` | 33 | 否(未列出) | 用字符串硬编码短路径；用户写长路径 `crawlo.pipelines.dedup.memory.MemoryDedupPipeline` 时不会被去重，会多出一个去重实例（疑似，按代码推断） | 比较 `load_object` 后的类对象（或类上的 `is_builtin_dedup=True` 标记） |
  | `get_manual_dedup_pipeline_classes` / `get_all_…` / `get_dedup_pipeline_classes` 别名 | 45-64 | 否 | 框架内除 `_initialize` 外无调用方（grep `crawlo/ tests/` 只命中定义处） | 合并成一个私有常量；别名先弃用 |
  | `normalize_pipelines_config` | 67 | 否 | list 格式按 500+i 排；dict 的值为 `None` 时直接抛 ValueError（Scrapy 用户习惯用 `None` 禁用一个管道） | 允许 `None` = 禁用（可加开关），与 MIDDLEWARES 保持一致 |
  | `_validate_pipeline_priorities` | 95 | 否 | 每次调用都 `get_logger`；无其他问题 | — |
  | `PipelineManager.__init__` | 134 | 内部 | 无问题 | — |
  | `_initialize` | 148 | 内部 | 去重管道固定用优先级 1：用户如果把自己的管道设成 0，会排在去重之前（这可能正是用户想要的）。无问题 | — |
  | `from_crawler` | 165 | 内部 | 无问题 | — |
  | `_add_pipelines` | 171 | 内部 | 用 `hasattr(result,'__await__')` 兼容同步/异步 `from_crawler`，可以接受；日志拼接手写 | 用 `inspect.isawaitable` |
  | `_add_methods` | 206 | 内部 | 只收 `process_item`；而 `open_spider` 由 `Processor.open` 另行反射调用（processor.py:104-110），生命周期被拆在两个类里 | 由 Manager 统一负责 `open_spider`/`close_spider` |
  | `process_item` | 211 | 内部 | ①每个 item 都 `create_task(notify(...))`，task 没有保存引用（可能被 GC；notify 内部还会再按订阅者 spawn）；②内外两层 `try` 冗余；③非 `ItemDiscard` 异常不发事件也不记 stats，item 静默丢失（只有 Processor 的一条 error 日志）；④批量模式下 `ITEM_SUCCESSFUL` 在数据真正落库前就发出了 | 直接 `await self._emit(...)`，或交给事件总线做同步分发；增加 `item_error_count` stat 与 `ITEM_ERROR` 事件（新增，不破坏兼容） |
  | `close` | 229 | 内部 | 「破环」（265-297）把 pipeline 的 `crawler/pool/redis…` 置 None，还会 `.clear()` 掉用户对象的 list/dict（例如用户自定义的 `batch_buffer`）。CPython 的 GC 能回收循环引用，这一段没有必要，反而引出了 `_StubCrawler/_StubSettings/_StubStats`（base_pipeline.py:93-172）。另外：`_cleanup_resources` 抛异常时会跳过 `_resource_manager.cleanup_all()`，资源泄漏（见 B6） | 只保留 `_closed` 幂等 + 对每个 pipeline 做 `try: await p.close_spider(spider) finally: await rm.cleanup_all()`；删除破环段，Stub 走弃用流程 |
- 调用方：`core/processor.py:100-101`、`core/engine.py:592`；tests 6 个文件。

### crawlo/pipelines/base_pipeline.py (639 行)
- 职责：`BasePipeline`（ABC）、3 个 Stub、`ResourceManagedPipeline`（懒初始化、ResourceManager、批量缓冲）、`DedupPipeline`、`FileBasedPipeline`。
- 结论：**拆分并瘦身**。`BasePipeline`/`ResourceManagedPipeline`/`FileBasedPipeline` 都是 frozen，名字和签名必须保留；内部可以删掉 Stub、死掉的批处理代码和 `_on_spider_closed`。`DedupPipeline` 移到 `dedup/base.py`（在原位置保留再导出）。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `BasePipeline` | 68 | 是 frozen | `from_crawler` 被标成 abstract，但 `ConsolePipeline` 之外的子类都靠 `ResourceManagedPipeline.from_crawler` 提供；`process_item` 签名带 `**kwargs`，与 `IPipeline` 冲突 | 给 `from_crawler` 加默认实现 `cls(crawler)`；增加可选钩子 `open_spider/close_spider`（默认空实现） |
  | `BasePipeline.create_instance` | 88 | 是（在 api_signatures_baseline 里） | 管道路径上没有调用方（Manager 用的是 `from_crawler`） | 弃用（1.8 发 warning，2.0 删除） |
  | `_StubStats`/`_StubSettings`/`_StubCrawler` | 93-172 | 否 | 只为 manager.close 的破环服务 | 去掉破环后删除 |
  | `ResourceManagedPipeline.__init__` | 190 | 是 | 每个实例都建一个 `ResourceManager`、一把 `asyncio.Lock`；读 `PIPELINE_BATCH_SIZE/PIPELINE_USE_BATCH`，这两个键在 default_settings 里不存在，只被死方法使用 | 删掉这两个键的读取（或保留成 property 的兼容默认值） |
  | `crawler`/`settings`/`stats` property+setter | 223-252 | 是（属性） | 为 Stub 服务；子类 `GenericSQLPipeline.__init__` 又 `self.crawler = crawler`、`self.settings = …` 重复赋值（generic_sql.py:77-78） | 改回普通属性 |
  | `_ensure_initialized` | 254 | 内部 | 被 GenericSQL/GenericDoc/HBase/MySQL 四处重写成自己的 DCL（各用自己的 `_lock`），本方法基本只在 JsonArray 的路径上生效 | 统一用一个实现，子类只实现 `_initialize_resources` |
  | `from_crawler` | 258 | 是 | 无问题 | — |
  | `_ensure_lazy_init` | 263 | 内部 | 无问题 | — |
  | `_initialize_resources` / `_cleanup_resources`（abstract） | 277/295 | 是（覆盖点） | 强制每个子类都写空实现 | 提供空默认实现 |
  | `_flush_batch` | 303 | 内部 | 只打一条 warning | 删除（批处理移到 `BufferedStoragePipeline`） |
  | `process_item_batched` | 318 | 是（baseline 有签名） | 无调用方；失败时吞掉整批（350-352 的注释承认了） | 弃用 |
  | `_flush_buffer_internal` | 338 | 内部 | 同上 | 删除 |
  | `_on_spider_closed` | 354 | 内部 | 没有订阅者，只有 tests 在调用 | 改成调用 `close_spider` 的薄别名，tests 迁移 |
  | `register_resource` | 385 | 是 | 不校验 `resource_type`，传 None 会在 ResourceManager 里崩（见 B2） | `resource_type or ResourceType.OTHER` |
  | `DedupPipeline` | 410 | 否（不在 api-surface，但 4 个子类依赖） | 每个 item 3~4 次 `inc_value`，其中 `dedup/process_time` 每次都对浮点累加；check 和 record 是两次 await（Redis 两次往返；可以用 `SADD` 返回值一次完成，Memory 一次 `set.add` 加长度比较即可）；出错时 fail-open 返回 item（合理） | 抽象改为 `async def _add_if_absent(fp) -> bool`（默认实现 = check+record）；Redis 用 `SADD`，MySQL 用 `INSERT IGNORE` 的 rowcount；计时 stat 放到 DEBUG 开关后面 |
  | `DedupPipeline._initialize_resources/_cleanup_resources` | 431/436 | 内部 | `process_item` 从不调 `_ensure_initialized`，所以子类的 `_initialize_resources` 永远不会执行（MySQLDedup 的 pool 注册、`dedup/initialization_count` 都是死代码，已核实） | `process_item` 首行调用 `_ensure_initialized` |
  | `_generate_item_fingerprint` | 494 | 内部 | 无问题 | — |
  | `FileBasedPipeline.__init__` | 544 | 是 | 无问题 | — |
  | `_get_file_path` | 552 | 内部 | 同步 `mkdir` 可以接受 | — |
  | `_open_file` | 576 | 内部 | aiofiles 每次 write 都跳一次线程池 | 文件管道统一改成「内存缓冲 + 批量 `to_thread` 写入」，aiofiles 可选依赖可以去掉 |
  | `_close_file` | 621 | 内部 | 无问题 | — |
  | `_initialize_resources/_cleanup_resources` | 633/637 | 内部 | 空实现 | — |
- 调用方：所有内置管道；tests 6 个文件（test_memory_leak、test_extreme_pipeline、test_pipeline_fixes 直接用 `_on_spider_closed`）。

### crawlo/pipelines/interfaces.py (72 行)
- 职责：`IPipeline` Protocol。
- 结论：**删除（走弃用期：是）**。不在 api-surface；grep `crawlo/ tests/ examples/` 除自身外 0 次引用。它的签名 `process_item(self, item)` 少了 `spider`，与实际调用约定（manager.py:215 传 `item, spider`）矛盾；`open/close` 与实际的 `open_spider/close_spider` 也不一致。
- 逐个符号：`IPipeline`（20）：问题如上 → 如果需要类型协议，改成与真实约定一致的 `PipelineProtocol`，放在 base_pipeline 里。
- 调用方：无。

### crawlo/pipelines/console.py (62 行)
- 职责：把 item 打到日志。
- 结论：**保留，小修**。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `ConsolePipeline.__init__` | 23 | 是 | `log_level` 参数存下了但没用，始终 `logger.info` | 用 `logger.log(level, …)`，默认 DEBUG（默认值变更需要开关） |
  | `from_crawler` | 37 | 是 | 传入的是全局 `LOG_LEVEL`，语义不对 | 新键 `CONSOLE_PIPELINE_LEVEL` |
  | `process_item` | 45 | 是 | 每个 item 先算 f-string 再打 INFO；它是默认管道 | 先判断 `isEnabledFor`，再用 `%s` 惰性格式化 |
  | `_convert_to_serializable` | 56 | 内部 | 无问题 | — |
- 调用方：default_settings.py:358；examples 5 个、tests 9 个文件。

### crawlo/pipelines/generic_sql.py (434 行)
- 职责：SQL 管道通用基类：按 `_PREFIX` 拼配置键、批量缓冲、重试、降级、事务开关、错误分类、stats、p99。
- 结论：**合并到 `BufferedStoragePipeline`**（与 generic_doc 共用），`GenericSQLPipeline` 保留为 frozen 子类，只负责 SQL 相关的配置（table、auto_update、insert_ignore、update_columns、use_transaction）。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `__init__` | 75 | 是 | 重复设置 `crawler/settings/logger`，并且自建 `_lock`，与基类 `_init_lock` 并存 | 去重 |
  | `p99_latency_ms` | 99 | 是（LogIntervalExt 读，log_interval.py:430） | 每次读都 `sorted(1000)`（ring_buffer.py:115），只在定时日志里读，可以接受 | 放进共用基类，让 doc 管道也有 |
  | `_init_config` | 107 | 内部(覆盖点) | 用 `f'{prefix}_XXX'` 拼了 11 个键；`{PREFIX}_TABLE` 还会查 spider 的 `custom_settings` 和 `{prefix}_table` 属性。`MYSQL_BATCH_TIMEOUT`（default_settings.py:401）定义了却从没读过（grep 只命中定义） | 一个 `@dataclass StorageOptions.from_settings(settings, prefix)` 统一解析；没人读的键标为弃用 |
  | `_sanitize_table_name` / `_parse_columns` | 139/149 | 内部 | 无问题 | — |
  | `open_spider` | 161 | 是 | 无问题 | — |
  | `process_item` | 176 | 是 | 每个 item 都 `await _ensure_initialized()`（快路径只是一次属性判断，可以接受） | — |
  | `_ensure_initialized` | 183 | 内部 | 第 4 份 DCL | 统一 |
  | `_initialize_resources` | 198 | 内部 | 无问题 | — |
  | `_initialize_pool/_create_helper/_check_table_exists/_close_pool`（abstract） | 210-227 | 覆盖点 | `_create_helper` 在 PG/SQLite/CH 里都是空实现，抽象过多 | 给默认空实现 |
  | `_close_pool_wrapper` | 229 | 内部 | 纯转发 | 删除 |
  | `_cleanup_resources` | 233 | 内部 | flush 失败时 `raise`，导致 manager 跳过 `cleanup_all`，连接池（MySQL 共享池的引用计数）泄漏（B6） | 在 finally 里释放 |
  | `_insert_single` | 263 | 内部 | 重试退避在持有 Processor 唯一消费者的情况下 sleep，整个 item 管线停住（Processor 串行） | 可以接受（与 brief 里 retry sleep 占槽同类）；建议批量为默认 |
  | `_add_to_batch` | 308 | 内部 | 持有 `self._lock` 时调用 `_flush_batch`，而后者也要拿 `self._lock`，asyncio.Lock 不可重入，会**死锁**。当前顺序消费下 buffer 不会到达 `max_buffer_size`，所以是潜在问题（B5） | 锁内只做 swap，锁外 flush |
  | `_flush_batch` | 320 | 内部 | 失败计数达到阈值时 `raise ItemDiscard`：整批数据丢弃，而且只有触发 flush 的那一个 item 被记为 discard，其余 item 早已发出 `ITEM_SUCCESSFUL`；降级失败的行只打日志，不像 doc 那样写到文件 | 失败批次写入 dead-letter（与 doc 共用 `_save_failed_batch`）；stats 记 `{prefix}/failed += n` |
  | `_do_insert/_do_batch_insert/_do_batch_insert_no_tx`（abstract） | 300/378/383 | 覆盖点 | 3 个钩子，实际上可以合成 `write_many(rows, tx: bool)` | — |
  | `_fallback_insert` | 391 | 内部 | 同上 | 共用 |
  | `_before_insert/_after_insert/_record_success` | 414-426 | 覆盖点 | 无问题 | — |
  | `from_crawler` | 433 | 是 | 与基类重复 | 删除 |
- 调用方：sql/* 4 个子类；tests 1 个文件。

### crawlo/pipelines/generic_doc.py (346 行)
- 职责：文档库通用基类，与 generic_sql「对称」。
- 结论：**合并到 `BufferedStoragePipeline`**，`GenericDocumentPipeline` 保留为 frozen 薄子类（只负责 `_compute_doc_id`）。
- 重复证据：`open_spider`（84 vs sql:161）、`process_item`（98 vs 176）、`_ensure_initialized`（105 vs 183）、`_insert_single`（159 vs 263，逐行同构）、`_add_to_batch`（201 vs 308，逐字相同）、`_flush_batch`（213 vs 320，只有 stats 键 `batch_docs` 和 `batch_items` 不同）、`_fallback_upsert`（267 vs 391）、`_record_success`（333 vs 421）。合计约 200 行重复。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `_compute_doc_id` | 149 | 覆盖点 | 每个 doc 都做一次 `json.dumps(sort_keys)` + md5；没有可配置的 id 字段 | 新增 `{PREFIX}_ID_FIELDS` 设置 |
  | `_cleanup_resources` | 133 | 内部 | 无 try/finally | 同 sql |
  | `_save_failed_batch` | 292 | 内部 | `open()` 写在 lambda 里，文件句柄不会关闭（`json.dump(…, open(...))`）；`asyncio.get_event_loop()` 已过时 | `asyncio.to_thread` + `with open` |
  | 其余 | — | — | 见上方重复说明，以及 B5 的潜在死锁 | — |
- 调用方：doc/mongo、doc/elasticsearch；tests 1 个文件。

### crawlo/pipelines/hbase.py (258 行)
- 职责：基于 happybase 的 HBase 管道（同步库，跑在 executor 里）。
- 结论：**改为继承 `BufferedStoragePipeline`**，只实现 `connect/write_one/write_many/close`，可删掉约 120 行。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `__init__` / `_init_config` | 39/54 | 是 | `HBASE_USE_BATCH` 默认 True，与其他管道（默认 False）不一致；设置键没有走统一的前缀解析 | 共用 options |
  | `process_item` / `_ensure_initialized` | 78/86 | 是/内部 | 表对象为 None 时（58 行之后 table 获取失败）快路径永远不会命中，每个 item 都进锁里重新初始化并建立新连接（疑似；happybase 的 `table()` 通常不抛异常） | 共用 |
  | `_initialize_resources` | 100 | 内部 | `get_event_loop()` 已过时 | `to_thread` |
  | `_close_connection` | 138 | 内部 | 无问题 | — |
  | `_cleanup_resources` | 148 | 内部 | 同 sql | — |
  | `_build_rowkey` / `_build_columns` | 164/174 | 覆盖点 | rowkey = 整条记录的 md5，与 doc 的 `_compute_doc_id` 重复 | 共用 id 计算 |
  | `_put_single` | 186 | 内部 | 没有重试，与 sql/doc 不一致 | 共用 |
  | `_add_to_batch` / `_flush_batch` | 209/218 | 内部 | 失败时 `raise ItemDiscard`，整批丢弃，没有 fallback | 共用 |
- 调用方：只有用户配置；tests 2 个文件。

### crawlo/pipelines/sql/__init__.py (14 行)
- 结论：**保留**。注意：导入这个子包会一次性导入 4 个驱动（aiosqlite 在 sqlite.py:21 是硬 import）；顶层 `crawlo.pipelines.__getattr__` 走的是子模块路径，不会触发这里。无其他问题。

### crawlo/pipelines/sql/mysql.py (148 行)
- 职责：asyncmy 连接池（通过 `MySQLConnectionPoolManager` 按引用计数共享）+ `MySQLHelper`。
- 结论：**保留**（迁到新基类后只剩方言部分）。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `_initialize_pool` | 32 | 内部 | 共享池按 config 做键并引用计数，设计合理；但 `_helper = MySQLHelper.get_instance(settings)`（87）是**另一套**单例池，pipeline 实际执行 SQL 走的是 helper，`self.pool` 只用来查表是否存在。结果是两套池 | 只保留一个：helper 接收 pool 参数 |
  | `_close_pool` | 46 | 内部 | 无问题 | — |
  | `_ensure_initialized` | 70 | 内部 | 每个 item 调一次 `is_pool_active`（便宜）；pool 被关闭后会重新初始化并**重复注册**资源（register 只追加不去重） | register 前先判断 |
  | `_create_helper` / `_check_table_exists` | 85/94 | 内部 | 无问题 | — |
  | `_do_insert/_do_batch_insert/_do_batch_insert_no_tx` | 115-148 | 内部 | 第 128 行访问私有 `_helper._sql_builder` | helper 增加公开的 `insert_many(tx=True)` |
- 调用方：examples 5 个、tests 11 个文件。

### crawlo/pipelines/sql/postgresql.py (190 行)
- 结论：**保留，重写批量路径**。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `_init_config` | 39 | 内部 | 无问题（强制要求 `PG_CONFLICT_COLUMNS`，合理） | — |
  | `_initialize_pool` / `_close_pool` | 67/80 | 内部 | 每个 pipeline 实例单独建池，与 MySQL 的共享池策略不一致 | 统一池策略（见目标设计） |
  | `_create_helper` / `_check_table_exists` | 93/100 | 内部 | `table_schema='public'` 写死了 | `PG_SCHEMA` |
  | `_do_insert` | 120 | 内部 | 始终返回 1 | 解析 `"INSERT 0 n"` |
  | `_do_batch_insert` / `_no_tx` | 139/166 | 内部 | 所谓「批量」其实是逐行 `execute`，N 次往返；第 144/171 行的 `list(batch[0].keys())` 是无效表达式 | `conn.executemany(sql, rows)`（asyncpg 内部会做 pipeline）；两个方法合并成一个加 `tx` 参数 |
- 调用方：tests 2 个文件。

### crawlo/pipelines/sql/sqlite.py (169 行)
- 结论：**保留，小修**。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `_init_config` | 35 | 内部 | 覆盖 `use_transaction` 默认为 False，合理 | — |
  | `_initialize_pool` / `_close_pool` | 48/56 | 内部 | 无问题 | — |
  | `_check_table_exists` | 76 | 内部 | 日志说「会在第一次 INSERT 时自动建表」，实际上没有建表逻辑（grep 没有 CREATE） | 改正日志，或实现建表 |
  | `_do_insert` | 99 | 内部 | 每条 commit | 可以接受 |
  | `_do_batch_insert` / `_no_tx` | 114/145 | 内部 | 列以 `batch[0]` 为准，后续行多出的列被静默丢弃，缺失的列填 `''` 而不是 NULL（数据正确性问题，已核实代码） | 取所有行列的并集，缺失填 `None` |
- 调用方：tests 2 个文件。

### crawlo/pipelines/sql/clickhouse.py (168 行)
- 结论：**保留，小修**。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `_init_config` | 39 | 内部 | `if not self.use_batch:` 再读一次同一个键（`CLICKHOUSE_USE_BATCH`，默认 True），而 `batch_size=10000` 只在这个分支里生效：用户显式设 `CLICKHOUSE_USE_BATCH=True` 时 batch_size 反而回落到 100（已核实代码） | 默认值写进 options 的按前缀默认表 |
  | `upsert_mode` | 61 | 内部 | 读了从没用过 | 删除或实现 |
  | `_initialize_pool` / `_close_pool` / `_check_table_exists` | 69/91/112 | 内部 | 同步客户端走 executor，可以接受；`get_event_loop` 已过时 | `to_thread` |
  | `_do_insert` | 135 | 内部 | 每条都打 WARNING | 只告警一次 |
  | `_do_batch_insert_no_tx` / `_insert_rows` | 147/157 | 内部 | 与 SQLite 一样，列以首行为准，缺失填 `''` | 同上 |
- 调用方：tests 2 个文件。

### crawlo/pipelines/doc/__init__.py (10 行)
- 结论：**保留**。无问题（硬 import mongo → pymongo；顶层走延迟导入，不受影响）。

### crawlo/pipelines/doc/mongo.py (210 行)
- 结论：**重写 `_flush_batch`（删除即可）**。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `__init__` | 37 | 是 | `_flush_lock` 是多余的第二把锁 | 删除 |
  | `_init_config` | 45 | 内部 | 无问题 | — |
  | `_initialize_resources` | 77 | 内部 | 全局共享 client，可以接受 | — |
  | `_check_collection_exists` | 101 | 内部 | `not self.db`：pymongo/motor 的 Database 对象禁止真值测试（会抛 NotImplementedError），这一行在 try 之外 → 初始化失败（**疑似**，未安装 pymongo/motor，无法复现） | `self.db is None` |
  | `_close_client` | 114 | 内部 | 空实现 | — |
  | `_do_upsert` | 121 | 内部 | insert 模式用 `except Exception: return 0` 吞掉了所有错误（包括连接错误） | 只捕获 `DuplicateKeyError` |
  | `_do_batch_upsert` | 145 | 内部 | 无问题 | — |
  | `_flush_batch` | 178 | 内部 | **把 buffer 取出并清空，然后调 `super()._flush_batch`，父类看到 buffer 为空直接 return → 整批数据静默丢失**（B1，已复现） | 删除这个重写 |
  | `_cleanup_resources` | 199 | 内部 | 与父类重复 | 删除 |
- 调用方：tests 4 个文件。

### crawlo/pipelines/doc/elasticsearch.py (172 行)
- 结论：**修 bug 后保留**。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `_init_config` | 38 | 内部 | 无问题 | — |
  | `_initialize_resources` | 62 | 内部 | `register_resource(resource_type=None)` → `ResourceManager.register` 在 resource_manager.py:57/175 访问 `None.value`，抛 AttributeError → **ES 管道永远初始化失败**，而且 client 没有关闭（B2，已复现 register 抛错） | 删掉这个参数 |
  | `_check_collection_exists` / `_close_client` | 86/102 | 内部 | 无问题 | — |
  | `_do_upsert` / `_do_batch_upsert` | 115/129 | 内部 | 批量里部分失败的 doc 只打 warning，不进 dead-letter | 共用 |
  | `_cleanup_resources` | 161 | 内部 | 与父类重复 | 删除 |
- 调用方：tests 2 个文件（显然没有覆盖到真实的初始化路径）。

### crawlo/pipelines/dedup/__init__.py (30 行)
- 结论：**保留**；`_lazy_map` 与 pipelines/__init__ 重复，可以接受。

### crawlo/pipelines/dedup/memory.py (55 行)
- 结论：**保留**。
- 逐个符号：`__init__`（22）：`log_level` 参数没用；`from_crawler`（29）：传 `LOG_LEVEL`，没有意义；`_cleanup_resources`（38）、`_check_fingerprint_exists`（51）、`_record_fingerprint`（54）：无问题。集合无上限（MemoryFilter 有 `_max_capacity`，这里没有），长时间运行会持续涨内存 → 建议增加可选的 `DEDUP_MAX_ITEMS`。
- 调用方：默认 `DEFAULT_DEDUP_PIPELINE`；project.py:273；tests 13、examples 2 个文件。

### crawlo/pipelines/dedup/redis.py (150 行)
- 结论：**保留，改成单次往返**。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `__init__` / `from_crawler` | 19/40 | 是 | 自己拼 RedisConfig，没有复用 `REDIS_URL` | 复用 `get_redis_pool(settings)` |
  | `_ensure_redis_connection` | 59 | 内部 | `get_connection()` 每次都 `_test_connection()`（pool.py:222）；只在首次调用 | 可以接受 |
  | `_initialize_resources` | 84 | 内部 | 永远不会执行（DedupPipeline 不调 `_ensure_initialized`），所以 `_close_redis_client` 也不会执行；而且即使执行，`aclose()` 关闭的是 `shared=True` 的共享 client（疑似会影响其他组件） | 共享 client 不归管道所有，不要关闭 |
  | `_cleanup_resources` | 103 | 内部 | 只为一条 debug 日志就去 `SCARD` | 放到 DEBUG 开关后面 |
  | `_check_fingerprint_exists` + `_record_fingerprint` | 134/144 | 内部 | 每个 item 2 次往返（SISMEMBER + SADD），而且不原子：两个 worker 可能同时判定为新 item | `added = await SADD`，返回 0 即重复（1 次往返，原子） |
- 调用方：project.py:269（Redis 模式默认）；tests 10 个文件。

### crawlo/pipelines/dedup/bloom.py (92 行)
- 结论：**保留**；fallback 是个用 set 冒充的 BloomFilter（17-30），与 MemoryDedup 重复。
- 逐个符号：`BloomFilter` 回退类（17）：静默退化，只在关闭时 warning → 改成初始化时 warning；`__init__`（38）、`from_crawler`（63）、`_cleanup_resources`（72）、`_check_fingerprint_exists`（87）、`_record_fingerprint`（90）：无问题。`pybloom_live` 无人维护、与新版 Python 不兼容（疑似）→ 建议 2.0 时考虑去掉。
- 调用方：tests 6 个文件。

### crawlo/pipelines/dedup/mysql.py (140 行)
- 结论：**修 bug，或者弃用**。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | 模块级 `import asyncmy` | 13 | — | 无 | — |
  | `from_crawler` | 50 | 是 | `settings.getint(...)`：SettingManager 没有这个方法（只有 `get_int`，setting_manager.py:354）→ **永远抛 AttributeError，这个管道无法使用**（B3，已复现）；用的是 `DB_HOST/DB_*`，与 `MYSQL_*` 不一致 | `get_int`；读 `MYSQL_*`，旧的 `DB_*` 作为兼容回退 |
  | `open_spider` | 63 | 是 | 每个实例单独建池，不走共享池；minsize/maxsize 写死 | 复用 `MySQLConnectionPoolManager` |
  | `_create_dedup_table` | 81 | 内部 | 无问题 | — |
  | `_initialize_resources` / `_close_pool` | 95/105 | 内部 | 永远不会执行 → pool 永不关闭 | 见 DedupPipeline 修复 |
  | `_check_fingerprint_exists` + `_record_fingerprint` | 116/124 | 内部 | 2 次往返 + 两次 acquire | `INSERT IGNORE` 后看 rowcount，1 次往返 |
  | `DatabaseDedupPipeline` 别名 | 140 | 是 | 无 | 保留 |
- 调用方：tests 3 个文件（显然没有走 from_crawler）。

### crawlo/pipelines/file/__init__.py (12 行)
- 结论：**保留**。无问题。

### crawlo/pipelines/file/csv.py (214 行)
- 结论：**保留，小修**。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `CsvPipeline.__init__` | 26 | 是 | `[] if … else []` 是无意义表达式 | — |
  | `_initialize_resources` / `_cleanup_resources` | 44/57 | 内部 | 无问题 | — |
  | `process_item` | 67 | 是 | 每个 item 都在事件循环里做同步写 + `flush()`（阻塞 I/O）；表头取第一个 item 的键，之后按各 item 自己的 `values()` 顺序写，键的顺序或集合一变就错列（已核实代码）；每个 item 都读一次 `CSV_BATCH_SIZE` | 按表头取值（`[d.get(h) for h in headers]`）；默认开启缓冲；批量写放进 `to_thread` |
  | `_ensure_open` / `_flush_buffer` | 102/107 | 内部 | 无问题 | — |
  | `CsvDictPipeline.*` | 120-214 | 是 | 每个 item 同步 flush；`_close_file` 与基类重复 | 同上 |
- 调用方：tests 5 个文件。

### crawlo/pipelines/file/json.py (221 行)
- 结论：**保留，小修**。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `JsonLinesPipeline.process_item` | 60 | 是 | aiofiles 每行跳一次线程；每 100 条打一次 INFO | 缓冲 N 行后一次写入 |
  | `_initialize_resources/_cleanup_resources/_ensure_open` | 47/52/95 | 内部 | 无问题 | — |
  | `JsonArrayPipeline` | 100 | 是 | 超过 `max_items` 会写临时文件，但收尾时 `_write_final_array` 又把全部数据读回内存再整体 dump（183-208），临时文件起不到限制内存的作用 | 流式写：先写 `[`，逐条 `,\n` 追加，最后写 `]` |
  | `_flush_to_temp_file/_sync_write_json/_write_final_array/_sync_read_json` | 154-221 | 内部 | 同上 | — |
- 调用方：tests 4 个文件。

### crawlo/stats/__init__.py (42 行)
- 结论：**保留**。`PrometheusStatsBackend` 没有从这里导出（optional，由工厂延迟加载），符合 api-surface。

### crawlo/stats/interfaces.py (90 行)
- 结论：**删除（走弃用期：是）**。`IStatsCollector` 除自身外 0 次引用，不在 api-surface。与 `StatsBackend`（ABC）、`_StubStats` 一起形成了 3 套「stats 接口」。
- 逐个符号：`IStatsCollector`（17）→ 如果需要协议，统一为 `StatsBackend`。

### crawlo/stats/collector.py (337 行)
- 职责：stats 门面；`close_spider` 计算速率并收集 TaskManager 指标；`close` 格式化、聚合后打印；`write_stats_record` 写 JSON 记录。
- 结论：**保留，修 key 前缀 bug，删除重复代码**。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `__init__` | 30 | 是 | 无问题 | — |
  | `inc_value` | 46 | 是 frozen | 热路径：一次比较 + 一次方法调用（Memory 后端里还有一次 f-string 拼前缀，见 backends）。`start` 参数需要 `has_key`（Redis 下是一次往返） | 可以接受；Memory 后端去掉前缀拼接后约 0.2µs |
  | `get_value/set_value/get_stats/set_stats/clear_stats` | 60-83 | 是 | 无问题 | — |
  | `close_spider` | 85 | 是 | 读 `crawler._engine.task_manager`，跨层访问私有属性 | Engine 在关闭时把指标推给 stats |
  | `_collect_task_manager_stats` | 110 | 内部 | 同上 | — |
  | `__getitem__/__setitem__` | 142/145 | 是 | 无问题 | — |
  | `close` | 148 | 是 | 用 `backend.get_stats()` 的快照去找 `spider_name/start_time` 和 `request_ignore_count/…` 前缀，但默认 `STATS_PREFIX='crawlo'` 下快照里的 key 全都是 `crawlo:xxx` → `_calculate_performance_metrics` 和 `_aggregate_similar_stats` 实际上都不起作用，打印出来的 key 也都带前缀（B4，已复现） | 后端 `get_stats()` 返回去掉前缀的 key（前缀只用于 Redis 共享命名空间） |
  | `_calculate_rate_metrics` | 183 | 内部 | 与 `_calculate_performance_metrics` 重复 | 合并 |
  | `_calculate_performance_metrics` | 216 | 内部 | 重复；并且是在打印快照之后才 set，打印里看不到 | 删除 |
  | `_aggregate_similar_stats` | 249 | 内部 | 第 273-282 行两次完全相同的正则（注释写的是「格式 1/格式 2」）；靠匹配中文 reason 文本来提取状态码，很脆弱 | 在写入端就用结构化 key（`request_ignore_count/status_code/403`） |
  | `write_stats_record` | 328 | 否（被 `_crawler.py:431` 使用） | 同步文件 I/O（只在收尾执行，可以接受） | — |
- 调用方：crawlo 16 个文件（各扩展、中间件、pipeline 的 `inc_value`）；tests 11 个文件。

### crawlo/stats/backends.py (332 行)
- 结论：**保留 Memory/File，重写 Redis，简化工厂**。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `StatsBackend` | 26 | 是 frozen | `max_value/min_value/append_value` 是读-改-写，在 Redis 下不原子 | 可以接受 |
  | `MemoryStatsBackend` | 79 | 是 | 默认带前缀（`STATS_PREFIX='crawlo'`，default_settings.py:663），每次 inc 都拼一次 `f"{prefix}:{key}"`；内存后端根本不需要命名空间，`get_stats()` 还原样返回带前缀的 key（B4） | Memory 后端忽略 prefix（或者存储时不加前缀） |
  | `RedisStatsBackend` | 112 | 是 frozen | 方法都是同步的，但工厂优先传入 `redis.asyncio` 客户端（275-276）→ `hincrby` 只返回一个从未 await 的协程，**所有写入静默丢失**，`get_value` 返回协程对象（B7，已复现：RuntimeWarning + `type=coroutine`）。即便换成同步客户端，每次 `inc_value` 也是一次阻塞事件循环的网络往返 | 本地累计 + 定期 `HINCRBY` pipeline flush（在 close 时或用 asyncio 定时任务）；内部用同步客户端或异步 flush |
  | `RedisStatsBackend._parse_value` | 122 | 内部 | 无问题 | — |
  | `FileStatsBackend` | 186 | 是 | 启动时 `_load()` 把上次运行的 stats 读进来，计数会跨运行累加（疑似并非本意）；`_save` 不是原子写 | 默认不加载（加载另设开关）；用 tmp + replace |
  | `StatsBackendFactory._backends` / `create` | 249/256 | 是 | `_backends` 里没有 prometheus，`create('prometheus')` 会抛错，与 `from_settings` 不一致 | 一张注册表，`from_settings` 也走它 |
  | `StatsBackendFactory.from_settings` | 263 | 是 | Redis 分支完全没用 `REDIS_URL` 以外的统一 redis 工具（`utils/redis`）；Prometheus 的 `spider` 标签用的是 `PROJECT_NAME`，语义不对 | 复用 `get_redis_pool`；标签改用 `SPIDER_NAME` |
- 调用方：`StatsCollector`；tests 5 个文件。

### crawlo/stats/prometheus_backend.py (292 行)
- 结论：**保留，加缓存**。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `_sanitize_metric_name` | 44 | 内部 | 每次 `inc_value` 都跑一次正则 + while 循环 | 用 `dict[key]→name` 缓存（key 集合有限） |
  | `__init__` | 73 | 是 | 在构造函数里启动 HTTP server，副作用；`atexit.register(self.close)` 会让实例常驻；`import re as _re` 重复导入 | 把 server 的启动放到 `open()` |
  | `_find_free_port` | 140 | 内部 | 有 TOCTOU 竞态（先查空闲端口，再绑定） | 直接 `start_http_server(0)`，从返回值读取端口 |
  | `_label_names/_get_or_create_counter/_get_or_create_gauge` | 147-176 | 内部 | 无问题 | — |
  | `inc_value/set_value` | 180/192 | 是 | 每次都要拿锁 + 正则 + `labels(**)`，在热路径上开销大约是 Memory 的 10 倍以上（疑似，未做基准测试）；字符串值被丢弃，导致 `start_time` 丢失，进而 `_calculate_rate_metrics` 没有速率 | 缓存 `metric.labels(...)` 的子对象；字符串值保存在本地 dict 里 |
  | `get_value` | 206 | 是 | 读不到字符串 | 同上 |
  | `get_stats` | 215 | 是 | 只返回元信息（endpoint/count），所以 `close()` 打印、checkpoint、`write_stats_record` 拿到的全是空的统计 | 返回本地值的镜像 |
  | `clear/max_value/min_value/append_value/close` | 225-292 | 是 | 无问题 | — |
- 调用方：工厂；tests 4 个文件。

### crawlo/checkpoint/__init__.py (9 行)
- 结论：**保留**。

### crawlo/checkpoint/manager.py (537 行)
- 职责：save/load/clear；从调度器提取请求（get 全部再 put 回去）和 MemoryFilter 指纹；恢复请求和 callback。
- 结论：**重写序列化部分**：统一用 `Request.to_dict/from_dict` 加 callback 路径，删掉 3 条回退路径。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `TYPE_CHECKING` 里的 `from crawlo.commands.scheduler import SchedulerDaemon` | 24 | — | **类型写错了**：`SchedulerDaemon`（commands/scheduler.py:20）是 cron 守护进程，实际传进来的是 engine 的调度器（`core/scheduling/task_scheduler.py`）。这一行就是 import-linter 白名单 `crawlo.checkpoint.manager -> crawlo.commands.scheduler`（pyproject.toml:95）的唯一原因 | 换成本地 `Protocol`（含 `queue_manager`/`dupe_filter`/`request_serializer`），删掉白名单。零风险 |
  | `__init__` / `storage` / `_create_storage` / `enabled` | 31-83 | 是 frozen | 无问题；`CHECKPOINT_STORAGE` 拼错（例如 'sqlite3'）时静默回退为 json | 未知值时 warning |
  | `save` | 85 | 是 | 只在 `reason=='shutdown'` 且 `CHECKPOINT_SAVE_ON_SIGNAL=True` 时被调用（engine.py:577-582）；进程崩溃或被 kill -9 时没有检查点；Processor 队列里还没进管道的 item 不会保存 | 可选的周期性保存（`CHECKPOINT_INTERVAL`）；文档写明只覆盖优雅关闭 |
  | `load` / `has_checkpoint` / `clear` | 134-176 | 是 | `stats` 存了，但 coordinator 从不恢复（checkpoint_coordinator.py:33-90 没有读 'stats'，已核实） | 恢复 stats，或不再保存 |
  | `_extract_pending_requests` | 180 | 内部 | 把队列全部取出再放回：Redis 队列下会改变顺序，并与其他 worker 竞争（代码自己也承认）；`put` 失败的请求直接丢失，只打一条 error 日志 | 队列提供 `snapshot()`（Memory 队列可直接读堆），不再 get/put |
  | `_serialize_request` | 271 | 内部 | 第三套序列化格式（scheduler 有 `request_serializer` 时不会走到这里） | 删除 |
  | `_extract_fingerprints` | 321 | 内部 | 用鸭子类型读 `dupe_filter.fingerprints`；Redis 过滤器只打 warning | 过滤器提供 `export()/import_()`（可选协议） |
  | `_extract_stats` | 358 | 内部 | 回退去读 `_stats` 私有属性 | 删除 |
  | `restore_request` | 381 | 是（方法） | **保存端用 `Request.to_dict()`（经 `request_serializer.prepare_for_serialization`，request_serializer.py:59），恢复端用 `utils.request.request.request_from_dict`，两者格式不匹配**：①`to_dict` 不含 callback，`_callback_info` 放在 meta 里，但 `request_from_dict` 只认 `_callback`，callback 丢失，恢复后回到 `parse`；②`to_dict` 把 `params` 单独存放、url 用 `_original_url`，而 `request_from_dict` 不传 params，**query 参数丢失**；③`to_dict` 写的是 `-self.priority`（=用户传入的值），第 397-399 行再 `setattr(request,'priority',…)` 直接写入内部（取负存储，request.py:156）的字段 → **优先级符号反转**（B8，已复现：url `?page=3` 丢失、callback=None、内部 priority 从 -10 变成 10）。另外 `request_from_dict` 会 pop 掉 `request_data` 里的键，失败后回退路径拿到的是被改过的 dict | 恢复用 `Request.from_dict(data)` + `RequestSerializer.restore_after_deserialization(spider)`，与保存端对称；删除手动路径 |
  | `_resolve_function` | 461 | 内部 | 第三套 callback 解析逻辑（另外两套是 `utils.request._get_function_from_path` 和 `RequestSerializer`） | 删除 |
  | `restore_fingerprints` | 508 | 是 | 鸭子类型 | 同上 |
- 调用方：`core/checkpoint_coordinator.py`（每个生命周期新建 3 次实例，开销很小）、`commands/run.py:224`；tests 7 个文件（包括 tests/integration/test_curl_checkpoint.py，它显然没有覆盖 callback/params/priority 的往返）。

### crawlo/checkpoint/storage.py (313 行)
- 结论：**保留，小修**。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `BaseStorage` | 18 | 否 | 无问题 | — |
  | `JsonStorage.__init__` | 45 | 否 | 无问题 | — |
  | `JsonStorage.save` | 65 | 否 | tmp + `os.replace` 是原子替换，好；但 replace 前没有 `fsync`，掉电后可能留下空文件；`indent=2` 在大检查点下会让体积和耗时翻倍；同步 I/O 跑在事件循环里（关闭阶段，可以接受） | 加 `f.flush(); os.fsync()`；去掉 indent |
  | `load/exists/clear` | 105-136 | 否 | 无问题 | — |
  | `SqliteStorage.__init__/_init_tables` | 146/169 | 否 | 构造时就建库；`with sqlite3.connect()` 只负责提交事务，**不关闭连接**（每次 save/load 泄漏一个 fd 直到 GC） | `contextlib.closing` |
  | `SqliteStorage.save` | 200 | 否 | 显式事务，全量 DELETE 再 INSERT，原子性 OK；逐行 `execute` | `executemany` |
  | `SqliteStorage.load` | 251 | 否 | `ORDER BY priority ASC`：存的是用户语义的 priority（越大越优先），升序读出等于先读低优先级的；重新入队时调度器会重排，影响不大 | — |
  | `exists/clear` | 300/304 | 否 | 无问题 | — |
- 调用方：manager.py。

### crawlo/logging/__init__.py (42 行)
- 结论：**保留**。`get_logger/configure_logging/is_configured/LogManager/LoggerFactory/LogConfig` 全都是 frozen。无问题。

### crawlo/logging/config.py (295 行)
- 结论：**保留，小修**。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `TEMPLATES` | 17 | 是（类属性） | 是 dataclass 上的可变类属性（没有注解，所以不是字段） | 可以接受 |
  | 字段 | 48-74 | 是 | `module_levels` 存了，但 factory 从不应用（B9） | — |
  | `from_settings` | 77 | 是 | 第 4 种读取 setting 的方式（又一套 `safe_get_*`） | 改用 `settings.get_int/get_bool` |
  | `from_dict` / `from_template` | 138/174 | 是 | 无问题 | — |
  | `get_module_level` | 189 | 是 | 计算正确，但 factory 拿到返回值后丢弃了（factory.py:79） | 见 factory |
  | `get_console_level/get_file_level/get_format` | 205-255 | 是 | 无问题 | — |
  | `validate` | 257 | 是 | 在 validate 里 `makedirs`，副作用 | 移到 handler 创建处（那里已经做了） |
- 调用方：built_in.py、coordinator_lifecycle；tests 11 个文件。

### crawlo/logging/manager.py (261 行)
- 结论：**保留 API，内部去掉 SingletonMeta**。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `LogManager(metaclass=SingletonMeta)` | 24 | 是 frozen | 依赖 `crawlo.core.singleton`，是白名单项 `crawlo.logging.manager -> crawlo.core.singleton`（pyproject.toml:130）；而且模块里还有一个 `_log_manager` 全局（232），两套单例 | 用 `__new__` 返回模块级实例（10 行代码），去掉 core 依赖 |
  | `config` / `is_configured` | 46/52 | 是 | 无问题 | — |
  | `configure` | 56 | 是 | 不会刷新已存在的 logger；调用方必须自己再调 `LoggerFactory.clear_cache()`（built_in.py:283、job_executor.py:111）。而 clear_cache 只清缓存，不重建；只有下次 `get_logger(name)` 被调用时才会重建那个 logger。模块级 `logger = get_logger(...)` 在 configure 之前创建的话，会一直用默认配置（无文件 handler），直到同名 logger 再次被请求（疑似部分 logger 漏写文件） | 改成共享 handler 模型（见目标设计）：configure 只替换根 `crawlo` logger 的 handler，子 logger 靠 propagate，天然生效 |
  | `reset` | 91 | 是 | 无问题 | — |
  | `set_file_path` | 97 | 是 | 遍历 `loggerDict` 里**所有** logger（包括 asyncio、aiohttp 等第三方），对每个都无条件 `addHandler(new_handler)`：第三方 logger 本来没有文件 handler，也被加上了一个；每个 logger 各开一个 fd（B10，已复现：asyncio logger 的 handler 从 0 变 1，5 个 logger 都有文件 handler） | 只替换 `crawlo` 根 logger 上的那一个 handler |
  | `cleanup_old_logs` | 144 | 是 | 删除目录下所有 mtime 超期的 `*.log`，不区分是不是 crawlo 自己的文件（如果 LOG_FILE 放在共享目录，会误删）；轮转产生的备份 `app.log.2026-11-28` 不以 `.log` 结尾，永远不会被清理（由 backupCount 负责，可以接受） | 只匹配 `{basename}*` |
  | `worker_log_path` | 221 | 否 | 无问题 | — |
  | `_get_log_manager/configure/is_configured/get_config/reset` | 235-261 | 否（模块函数） | 与 `LogManager()` 重复 | 保留为薄转发 |
- 调用方：`core/engine.py:601`、`cluster/coordinator_lifecycle.py:9,270`、logging/factory；tests 14 个文件。

### crawlo/logging/factory.py (164 行)
- 结论：**重写 `_create_logger`**（handler 改为全局共享），对外 API 不变。
- 逐个符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `_logger_cache: WeakValueDictionary` | 29 | 内部 | `logging.Logger` 本来就被 `logging.root.manager.loggerDict` 强引用，弱引用缓存没有意义 | 普通 dict，或直接 `logging.getLogger` |
  | `get_logger` | 33 | 是 frozen | 每次调用：`is_configured()`（3 层函数调用）+ `RLock` + dict 查询。代码库里有 237 处调用，大部分在 `__init__` 里，少数在函数体内（如 manager.py:105） | 共享 handler 后可以直接 `return logging.getLogger(name)`，不需要锁 |
  | `_create_logger` | 58 | 内部 | ①**每个 logger 各建一个 StreamHandler 和一个 `SafeTimedRotatingFileHandler`**，同一个文件被 N 个 handler 打开，轮转时互相干扰：已复现，3 个 logger、`when='S'` 时，L1/L2 的日志继续写进已被重命名的备份文件，并且每次轮转都误报「重命名失败」warning；stdlib 的 `doRollover` 在目标文件存在时会先 `os.remove(dfn)`，可能删掉别的 handler 刚轮转出来的备份（疑似日志丢失）；②`logger.setLevel(DEBUG)` 固定，所以 `isEnabledFor(DEBUG)` 永远为 True，热路径上每个 `logger.debug(f"...")` 都会构造 LogRecord 并走完所有 handler 才被过滤（已复现：`isEnabledFor(DEBUG)=True`）；③`config.get_module_level(name)` 的返回值被丢弃，`LOG_LEVELS` 完全无效（B9，已复现：设置 noisy=ERROR 后，WARNING 仍然输出）；④`propagate=False`，用户无法在根 logger 上统一挂 handler | 在 `crawlo` 根 logger 上挂一组共享 handler；子 logger 不挂 handler，`propagate=True`，`setLevel(module_level)`；handler 级别 = console/file level；logger 级别 = min(console, file, module)，这样 DEBUG 调用会在 `isEnabledFor` 处就短路 |
  | `clear_cache` / `refresh_loggers` | 124/130 | 是 | `refresh_loggers(new_config)` 不使用参数，与 clear_cache 等价 | 保留，转发即可 |
  | 模块级 `get_logger` | 138 | 否 | 与 `crawlo.logging.get_logger` 重复 | — |
  | `_create_file_handler` | 143 | 内部 | 无问题 | — |
- 调用方：全仓库 237 处 `get_logger(`；tests 3 个文件直接用 LoggerFactory。

### crawlo/logging/rotation.py (104 行)
- 结论：**保留**。共享 handler 修好以后，「重命名失败」检测才有意义（现在多 handler 场景下几乎每次轮转都会误报）。
- 逐个符号：`SafeTimedRotatingFileHandler.doRollover`（38）：检测逻辑合理；`emit`（68）：StreamHandler.emit 本来就会 flush，多 flush 一次，而 `super().emit` 自己已经捕获异常，外层 try 冗余 → 可以删；`_reopen_stream`（76）：无问题；`_warn_rollover_failed`（84）：模块级 `_in_rollover_warn` 不是线程安全的（可以接受）。
- 调用方：factory；tests 1 个文件。

## 跨文件问题

1. **批处理/重试/降级实现了 5 遍**：generic_sql.py:263-426 与 generic_doc.py:159-338 逐行同构；hbase.py:186-258、mongo.py:178-193、base_pipeline.py:303-352、csv.py:107 又各一份。真正因库而异的只有 `connect / write_one / write_many / close / table_exists` 这 5 个动作。
2. **DCL 懒初始化 5 份**：base_pipeline.py:254/263、generic_sql.py:183、generic_doc.py:105、hbase.py:86、sql/mysql.py:70，用的是 3 把不同的锁（`_init_lock`/`_lock`/`_flush_lock`）。
3. **设置解析**：前缀拼键（generic_sql.py:121-136、generic_doc.py:67-78）+ 子类再覆盖（clickhouse.py:51、sqlite.py:42）+ HBase/MySQLDedup 自己读 `DB_*`（dedup/mysql.py:54-59）+ `safe_get_config`（checkpoint、stats）+ `safe_get_*`（logging/config.py:93-116）。同一个包里就有 4 种读法。默认值不一致：`MYSQL_USE_BATCH=True`（default_settings.py:400，而代码里的默认是 False）、`MONGO_USE_BATCH=False`、`HBASE_USE_BATCH` 代码默认 True、`CLICKHOUSE_USE_BATCH` 代码默认 True；有定义却从未读取的：`MYSQL_BATCH_TIMEOUT`、`CLICKHOUSE_UPSERT_MODE`；只被死代码读取的：`PIPELINE_BATCH_SIZE/PIPELINE_USE_BATCH`。
4. **连接池归属不统一**：MySQL 走引用计数共享池（`MySQLConnectionPoolManager`）**加上** `MySQLHelper.get_instance` 的第二个单例；Mongo 用全局单例且永不关闭；PG/SQLite/CH/ES/HBase 每个实例各自持有；MySQLDedup 自建池且永不关闭；RedisDedup 用 `shared=True`，却在 `_close_redis_client` 里 `aclose`（这段代码目前不会执行）。
5. **去重管道 vs 请求去重过滤器**：`filters/`（请求指纹，`FILTER_CLASS`）和 `pipelines/dedup/`（item 指纹，`DEFAULT_DEDUP_PIPELINE`）由 project.py:259-302 联动切换（Redis 模式两边一起换成 Redis）。命名上 `MemoryFilter` 对 `MemoryDedupPipeline`、`AioRedisFilter` 对 `RedisDedupPipeline` 容易让人混淆，但两者确实职责不同（请求 vs item），**不建议合并**。可以共享的部分：指纹存储后端（memory set / redis set / bloom）可以作为同一个 `FingerprintStore` 协议，同时被 filter 和 dedup pipeline 使用；Redis 都改成 `SADD` 单次往返（brief 已提到 redis dedup 要 3 次往返，item dedup 这边是 2 次往返）。
6. **stats 接口有 3 套**：`StatsBackend`（ABC）、`IStatsCollector`（Protocol，无人使用）、`_StubStats`（鸭子类型）。
7. **checkpoint 请求序列化有 3 套**，且保存端和恢复端不对称（B8）：`Request.to_dict/from_dict`、`utils.request.request.request_to_dict/request_from_dict`、`CheckpointManager._serialize_request/_resolve_function`。
8. **分层**：本切片相关的白名单有 `crawlo.checkpoint.manager -> crawlo.commands.scheduler`（只是一个写错的 TYPE_CHECKING 注解）、`crawlo.logging.manager -> crawlo.core.singleton`、`crawlo.pipelines.base_pipeline -> crawlo.spider`、`crawlo.pipelines.console -> crawlo.spider`、`crawlo.pipelines.dedup.mysql -> crawlo.spider`（这三条都只是 TYPE_CHECKING 注解，改成 `Any` 或本地 Protocol 即可）、`crawlo.pipelines.manager -> crawlo.project`（`common_call`，可以挪到 `utils`）。6 条都可以清零。另外 `pipelines` 和 `checkpoint` 同属一层，`checkpoint` 直接 import `crawlo.http.request`，没有问题。
9. **生命周期分散**：`open_spider` 由 Processor 反射调用（processor.py:104），`close` 由 Engine 经 `processor.pipelines.close()` 调用（engine.py:592），`_on_spider_closed` 没人调用，`close_spider` 只在没有 `_cleanup_resources` 时才调用（manager.py:250-253）：用户继承 `ResourceManagedPipeline` 后写了 `close_spider`，**不会被调用**（因为基类有 `_cleanup_resources`），这是一个容易踩的坑（已核实代码）。
10. **asyncio 过时 API**：`asyncio.get_event_loop()` 出现在 generic_doc.py:309、hbase.py:102/142/193/232、clickhouse.py:78/95/117/159、json.py:170/192/205。

## 目标设计

原则：对外的类名、签名、设置键全部保留（api-surface §7、§11、§13、§15 都是 frozen）；只重构内部，去掉重复。

**pipelines**
```
pipelines/
  base_pipeline.py   BasePipeline(ABC: from_crawler 默认 cls(crawler); open_spider/close_spider 默认空)
                     ResourceManagedPipeline(懒初始化 _ensure_initialized 唯一实现; _initialize_resources/_cleanup_resources 默认空;
                                             close_spider = flush + _cleanup_resources + rm.cleanup_all，用 finally 保证释放)
                     FileBasedPipeline(缓冲写 + to_thread 批量落盘)
  _buffered.py       BufferedStoragePipeline(ResourceManagedPipeline)   # 内部，新
                       options: StorageOptions.from_settings(settings, prefix, defaults)   # 唯一的前缀解析
                       process_item -> write_one(重试) | buffer -> flush(swap 后锁外 write_many; 失败 -> fallback 逐条 -> dead-letter 文件)
                       钩子: connect() / close_conn() / write_one(row) / write_many(rows, tx) / check_target()
                       stats: f"{prefix}/success|failed|rows|batch_*"; p99 ring buffer
  generic_sql.py     GenericSQLPipeline(BufferedStoragePipeline)  # frozen 名字; 只处理 table/auto_update/insert_ignore/update_columns/tx
  generic_doc.py     GenericDocumentPipeline(BufferedStoragePipeline)  # frozen; 只处理 doc_id
  hbase.py           HBasePipeline(BufferedStoragePipeline)
  dedup/base.py      DedupPipeline: process_item 先 _ensure_initialized；抽象 _add_if_absent(fp)->bool
  manager.py         PipelineManager: open()（统一调 open_spider）/ process_item / close()（幂等，去掉破环）
```
- 旧的覆盖点（`_do_insert`、`_do_batch_insert`、`_do_batch_insert_no_tx`、`_do_upsert`、`_do_batch_upsert`、`_check_table_exists`、`_initialize_pool`…）在适配层里保留：基类默认的 `write_one` 调 `_do_insert`，等等。这样用户自定义的 `OraclePipeline(GenericSQLPipeline)`（generic_sql.py:26 文档里的示例）不需要改动。
- 连接池策略：一个 `utils/db` 层的 `SharedPool.acquire(key, factory)` 引用计数单例，被 MySQL/PG/Mongo/MySQLDedup 共用；ES/CH/HBase/SQLite 由各实例自行持有（这些客户端本来就是单连接或单 client）。
- 事件：`process_item` 直接 `await` 事件分发（或交给事件总线的统一队列），不再每个 item 都 `create_task`；新增 `item_error_count` 和 `ITEM_ERROR`（只新增，不破坏兼容）。
- 去掉 `_Stub*` 和破环段（内部，不需要弃用期）；`process_item_batched`、`create_instance`、`_on_spider_closed` 发弃用 warning，2.0 删除；`IPipeline` 弃用。

**stats**
- `StatsBackend` ABC 不变。`MemoryStatsBackend` 不再拼前缀（prefix 参数保留但不生效，或者只影响导出），`get_stats()` 返回原始 key → 修好 close 里的速率和聚合。
- `RedisStatsBackend`：本地 `Counter` 累计，加上 `flush()`（close 时调用，并可选由一个 `STATS_REDIS_FLUSH_INTERVAL` 定时任务调用），用同步客户端或异步 pipeline。每次 `inc_value` 的开销与 Memory 相同。
- `PrometheusStatsBackend`：缓存名字和带标签的子指标；字符串值放在本地镜像；`get_stats()` 返回镜像。
- `StatsCollector.close`：一个 `_finalize()` 负责计算速率；聚合改为在写入端使用结构化 key。删除 `IStatsCollector`（走弃用期）。

**checkpoint**
- 只用一套序列化：保存用 `RequestSerializer.prepare_for_serialization`（`to_dict`，需要补上 `_callback`/`_errback` 路径），恢复用 `Request.from_dict` + `restore_after_deserialization`。删掉 `_serialize_request`、`_resolve_function`、手动恢复路径。
- 用本地 `SchedulerLike` Protocol 替换 TYPE_CHECKING 的 `SchedulerDaemon`，删掉白名单。
- 队列和过滤器提供可选的 `snapshot()/export()/import_()` 能力，替代 get/put 往返和鸭子类型。
- JsonStorage 加 fsync，SqliteStorage 用 `closing` 关闭连接。stats 要么恢复，要么不再保存（建议恢复，并加 `CHECKPOINT_RESTORE_STATS=True` 开关）。

**logging**
- 共享 handler 模型：`configure()` 在 `logging.getLogger('crawlo')` 上安装**一组** console/file handler（全局只有一个 `SafeTimedRotatingFileHandler`）。`get_logger(name)` 返回 `logging.getLogger(name)`；非 `crawlo.` 开头的名字（例如 'PipelineManager'、'MySQLPipeline'）映射成 `crawlo.<name>`，或者对这些 logger 只设置 `parent`/level（需要兼容层：现在的名字没有前缀，日志格式里的 `%(name)s` 会因此变化 → 用 `LOG_LEGACY_LOGGER_NAMES=True` 开关保留旧名，并给这些 logger 挂同一组共享 handler 实例，而不是新建）。
- logger 级别 = `config.get_module_level(name)` 与 handler 最低级别中较高的那个，于是 `debug` 调用会在 `isEnabledFor` 处短路，`LOG_LEVELS` 也开始生效。
- `set_file_path` 只替换这一个共享 file handler。`LogManager` 去掉 SingletonMeta。`LoggerFactory`、`LogConfig` API 不变。

## 工作项

| ID | 内容 | 文件 | 风险 | 工作量 | 兼容策略 | 验证 |
|---|---|---|---|---|---|---|
| P0-1 | 修 B1：删掉 `MongoPipeline._flush_batch`/`_cleanup_resources` 重写 | doc/mongo.py | 低 | S | 纯修复 | t2b.py 断言 `batch_upsert calls == [2,1]` |
| P0-2 | 修 B2：ES 不再传 `resource_type=None`；`register_resource` 用 `or OTHER` 兜底 | doc/elasticsearch.py、base_pipeline.py:385 | 低 | S | 纯修复 | 单测：用 stub ES 跑 `_initialize_resources` |
| P0-3 | 修 B3：`getint`→`get_int`；读 `MYSQL_*`，回退 `DB_*` | dedup/mysql.py | 低 | S | 旧键作为回退 | 单测：`from_crawler` |
| P0-4 | 修 B8：checkpoint 恢复与保存对称（`Request.from_dict` + serializer restore），to_dict 补 callback 路径 | checkpoint/manager.py、http/request.py（to_dict/from_dict）、utils/request/request_serializer.py | 中（已有检查点文件格式：读取时兼容旧 dict） | M | 加载时同时识别旧格式 | t5.py 往返：url/params/callback/priority 全部相等；integration test_curl_checkpoint 扩展 |
| P0-5 | 修 B7：Redis stats 后端改为本地累计 + flush | stats/backends.py | 中 | M | 类名和构造参数不变 | t1.py 不再出现 RuntimeWarning；fakeredis 测试 |
| P0-6 | 修 B4：Memory 后端 get_stats 返回无前缀的 key | stats/backends.py、collector.py | 中（有人可能依赖带前缀的输出：grep `crawlo/ tests/` 没有找到依赖 `crawlo:` 前缀的消费方） | S | `STATS_MEMORY_PREFIX_KEYS=False` 开关可回退 | close 打印出 `items_per_minute` 和 `response_status_code/2xx` |
| P0-7 | 修 B9/B10/轮转：共享 handler 的日志模型 | logging/factory.py、manager.py | 中高（全仓库 237 处调用；日志格式中的 name 可能变化） | M | `LOG_LEGACY_LOGGER_NAMES` 开关；handler 共享但 logger 名字不变是默认行为 | t3.py/t4.py：`LOG_LEVELS` 生效、第三方 logger 不被挂 handler、轮转后每个备份只包含它那个时间段的日志、不再有误报 |
| P1-1 | 清零 6 条白名单（checkpoint→commands、logging→core.singleton、pipelines→spider×3、pipelines.manager→project） | checkpoint/manager.py、logging/manager.py、base_pipeline.py、console.py、dedup/mysql.py、manager.py（`common_call` 挪到 utils，project 里保留再导出） | 低 | S | 只改注解/位置，旧路径保留再导出 | `lint-imports` 通过且白名单少 6 条 |
| P1-2 | 引入 `BufferedStoragePipeline` 和 `StorageOptions`，把 GenericSQL/GenericDoc/HBase 迁上去；旧钩子通过适配层保留 | 新增 _buffered.py，generic_sql.py、generic_doc.py、hbase.py、sql/*、doc/* | 中 | L | 旧的 `_do_*` 钩子和设置键全部保留 | 现有 pipeline 测试 + 新增「自定义 OraclePipeline 示例」测试；B5/B6 一并修复 |
| P1-3 | PipelineManager.close 去掉破环；删除 `_Stub*`；`close_spider` 无论是否有 `_cleanup_resources` 都会被调用 | manager.py、base_pipeline.py | 中（tests/unit/test_memory_leak.py、test_critical3_double_cleanup.py 断言了破环后的状态） | M | `_on_spider_closed` 保留为别名并发弃用 warning | resource_scope 的泄漏检测（core/resource_scope.py:225）仍然不报泄漏 |
| P1-4 | 去重：`_add_if_absent` 单次往返（Redis SADD / MySQL INSERT IGNORE rowcount）；`process_item` 先初始化 | dedup/* | 低 | S | 旧的 check/record 钩子作为默认实现 | 计数测试：每个 item 一次 Redis 命令 |
| P1-5 | 管道事件改为不再每个 item 都 create_task；新增 `ITEM_ERROR` 和 `item_error_count` | manager.py、event.py | 中（依赖事件总线方案，由 core 切片决定） | S | 只新增 | 基准：每个 item 少 1 个 task |
| P2-1 | Prometheus 缓存；get_stats 返回镜像；server 的启动移到 open | prometheus_backend.py | 低 | S | — | 基准 `inc_value` 100 万次 |
| P2-2 | 文件管道：按表头取值的 CSV、缓冲写、JsonArray 流式写 | file/* | 低 | M | 默认行为（列对齐）的变化属于修 bug | 对比输出文件 |
| P2-3 | SQL 方言修复：PG 用 executemany、SQLite/CH 取列并集并填 NULL、CH 的 batch_size 默认值、删掉无人读取的设置键 | sql/* | 低 | S | 填 NULL 的行为变化，用 `SQL_FILL_MISSING_WITH_EMPTY` 开关回退 | 单测 |
| P2-4 | checkpoint 存储：fsync、closing、stats 恢复开关 | checkpoint/storage.py | 低 | S | — | 单测 |
| P2-5 | 弃用：`IPipeline`、`IStatsCollector`、`process_item_batched`、`create_instance`（管道）、`get_dedup_pipeline_classes` 别名 | 对应文件 | 低 | S | 1.8 发 DeprecationWarning，2.0 删除 | 弃用测试 |

## 发现的 bug

| ID | 位置 | 描述与失败场景 | 状态 |
|---|---|---|---|
| B1 | crawlo/pipelines/doc/mongo.py:178-193 | `MONGO_USE_BATCH=True` 时，`_flush_batch` 先把 buffer 复制出来并清空，再调 `super()._flush_batch`；父类在 generic_doc.py:216-218 看到 buffer 为空就直接 return，**每一批数据都被静默丢弃**，没有日志、没有 stats，而 item 仍然被记为 successful | **已复现**（t2b.py：3 个 item，`_do_batch_upsert` 调用 0 次，buffer 为空） |
| B2 | crawlo/pipelines/doc/elasticsearch.py:80 → crawlo/utils/resource_manager.py:57/175 | `register_resource(resource_type=None)` → `None.value` 抛 AttributeError → `_initialize_resources` 失败 → `open_spider` 抛错 → Processor.open 失败，爬虫无法启动；已创建的 AsyncElasticsearch client 也没有关闭 | **已复现**（register 以 None 调用时抛 AttributeError） |
| B3 | crawlo/pipelines/dedup/mysql.py:55 | `settings.getint` 不存在 → `MySQLDedupPipeline.from_crawler` 永远抛 AttributeError，`MySQLDedupPipeline`/`DatabaseDedupPipeline` 完全不可用 | **已复现**（SettingManager 没有 getint） |
| B4 | crawlo/stats/backends.py:87-104 + default_settings.py:663 + collector.py:159-178 | 默认 `STATS_PREFIX='crawlo'`，`get_stats()` 返回 `crawlo:xxx`；`close()` 在快照里找不到 `start_time`/`spider_name`/`request_ignore_count/`/`response_status_code/`，导致性能指标计算和聚合都不生效，打印出的 key 全带前缀；`write_stats_record`、checkpoint 保存的 stats 也带前缀 | **已复现**（get_stats 返回的 key 是 `['crawlo:item_successful_count','crawlo:start_time']`） |
| B5 | crawlo/pipelines/generic_sql.py:310-313、generic_doc.py:203-206 | 持有 `self._lock` 时调用 `_flush_batch`，而后者再次 `async with self._lock` → asyncio.Lock 不可重入，死锁。当前 Processor 单消费者 + flush 先 swap，buffer 到不了 `max_buffer_size`，所以是潜在问题；一旦管道并发调用（例如将来多消费者，或用户直接并发调用 process_item）就会触发 | 已核实代码，**未复现** |
| B6 | crawlo/pipelines/generic_sql.py:255 + manager.py:249-263 | 批量 flush 失败次数超过阈值时 `_cleanup_resources` 会 `raise`；manager 捕获后跳过 `_resource_manager.cleanup_all()` 和 `_cleaned_up=True`，MySQL 共享池的引用计数不会释放，连接池泄漏（定时任务模式下多次运行会逐次累积） | 已核实代码，未复现 |
| B7 | crawlo/stats/backends.py:139-181、274-276 | `STATS_BACKEND='redis'` 时工厂优先用 `redis.asyncio` 客户端，但后端方法是同步的：`hincrby/hset` 只返回从未 await 的协程，**所有统计静默丢失**；`get_value` 返回协程对象 | **已复现**（RuntimeWarning: coroutine never awaited；`type(get_value)=coroutine`） |
| B8 | crawlo/checkpoint/manager.py:381-405 vs request_serializer.py:59 / http/request.py:391-410 | 检查点恢复与保存格式不对称：恢复出来的请求丢失 query 参数（`params`）、丢失 callback（回落到 `parse`）、优先级符号反转（高优先级变成低优先级） → 断点续爬会请求错误的 URL，并用错误的回调解析 | **已复现**（t5.py：`http://e.com/list?page=3`→`http://e.com/list`，callback `parse_detail`→None，内部 priority -10→10） |
| B9 | crawlo/logging/factory.py:79 | `config.get_module_level(name)` 的返回值被丢弃，logger 级别固定为 DEBUG：`LOG_LEVELS` 设置完全无效，而且 DEBUG 调用无法短路（每次都构造 LogRecord） | **已复现**（`LOG_LEVELS={'noisy':'ERROR'}` 后 WARNING 仍输出；`isEnabledFor(DEBUG)=True`） |
| B10 | crawlo/logging/manager.py:117-139 | `set_file_path`（分布式模式下 worker 注册后由 coordinator_lifecycle.py:270 调用）给进程里**所有** logger（包括 asyncio/aiohttp 等第三方）各加一个新的文件 handler：第三方日志被写进 crawlo 的日志文件，并且同时 propagate 到根 logger；每个 logger 各开一个 fd | **已复现**（asyncio logger 的 handler 从 0 变 1；5 个 logger 都挂了文件 handler） |
| B11 | crawlo/logging/factory.py:94-109 | 每个 logger 一个独立的 `SafeTimedRotatingFileHandler`，指向同一个文件：轮转时只有第一个 handler 真正切换，其余 handler 继续写已被重命名的备份文件；每次轮转都误报「重命名失败」warning；stdlib 在目标备份已存在时 `os.remove(dfn)`，可能删掉其他 handler 的备份（日志丢失：疑似） | **已复现**（t4.py：3 个 logger，`when='S'`，L1/L2 的 second/third 都写进了 `app.log.<旧时间戳>`，并出现 4 条误报 warning） |
| B12 | crawlo/pipelines/manager.py:250-253 | 只有没有 `_cleanup_resources` 的 pipeline 才会调用 `close_spider`；所有 `ResourceManagedPipeline` 子类（包括 frozen 的 `FileBasedPipeline`、`GenericSQLPipeline`）里用户自己写的 `close_spider` 永远不会被调用 | 已核实代码，未复现 |
| B13 | crawlo/pipelines/sql/sqlite.py:136/164、clickhouse.py:153 | 批量模式下列以第一行为准：后续行多出的列被静默丢弃，缺失的列写 `''`（而不是 NULL） | 已核实代码，未复现 |
| B14 | crawlo/pipelines/file/csv.py:78/85/90 | 表头取第一个 item 的键，之后每行按该 item 自己的 `values()` 顺序写；item 的键顺序或集合一变就错列 | 已核实代码，未复现 |
| B15 | crawlo/pipelines/base_pipeline.py:441（DedupPipeline.process_item） | 从不调用 `_ensure_initialized`，所以子类的 `_initialize_resources` 永远不会执行：MySQLDedup 的 pool 不会注册（也就永远不会关闭）；RedisDedup 的 client 不会注册 | 已核实代码，未复现 |
| B16 | crawlo/pipelines/doc/mongo.py:103 | `not self.db`：pymongo/motor 的 Database 对象不允许真值测试，会抛 NotImplementedError，且这一行在 try 之外 → Mongo 管道初始化失败 | **疑似**（本地没有安装 pymongo/motor，未复现） |
| B17 | crawlo/stats/prometheus_backend.py:215 + collector.py:159 | Prometheus 后端的 `get_stats()` 只返回元信息：收尾打印、`write_stats_record`、checkpoint 拿到的都没有统计数据；字符串值被丢弃，所以没有速率指标 | 已核实代码，未复现 |
| B18 | crawlo/pipelines/generic_doc.py:310-316 | `json.dump(…, open(error_file,'w'))` 文件句柄不会显式关闭（依赖 GC 才会 flush/close） | 已核实代码 |
