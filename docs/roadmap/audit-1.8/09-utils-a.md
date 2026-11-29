# 工具包 A（db / redis / request / encoding / errors / batch / concurrency）审计

> 范围：`crawlo/utils/{db,redis,request,encoding,errors,batch,concurrency}/` 全部 31 个文件，共 6381 行（占 `utils/` 10.4k 行的 61%）。每个文件均已完整阅读。
> 证据标注：**[已验证]** = 读过完整调用路径或运行了片段（脚本在 本地验证脚本（未入库），用 `.venv/bin/python -I` 运行）；**[推测]** = 只基于阅读推断。
> 调用方统计用 本地验证脚本（未入库） 扫描 `crawlo/ tests/ examples/ docs/`（排除本切片内部引用）。

## 包职责与现状概览

| 子包 | 行数 | 做什么 | 谁在用（框架 / 仅用户 / 无人） | 应在何处 |
|---|---|---|---|---|
| `db/` | 2115 | MySQL/Mongo 连接池单例、MySQLHelper（CRUD）、SQLBuilder（MySQL 方言 SQL）、SQLDialect（PG/SQLite 方言）、MySQL 错误码分类、存在性检查器、未被继承的 `BasePoolManager` | 框架：`pipelines/sql/*`、`pipelines/generic_sql.py`、`pipelines/doc/mongo.py`、`extensions/monitor/mysql.py`、`core/resource_scope.py`、`commands/cleanup.py`；仅用户：`MySQLExistsChecker`、`check_exists`、`get_mysql_helper`；无人：`BasePoolManager`、`database_connection_pool.py`、`get_mongo_client`、`SQLStatementType` 等 | 应移到 `crawlo/pipelines/sql/_db/`（或 `crawlo/contrib/db/`）随 `database` extra 走；`utils.db` 留 re-export shim |
| `redis/` | 1360 | Redis 配置/URL、连接池封装（含集群分支）、Key 命名管理与校验、Streams 辅助 | 框架：queue 后端、filters、pipelines/dedup、cluster、commands、core/application、resource_scope | 是真正的跨层共享基础设施，可留在 utils，但校验器/报告/`CrawloRedisManager` 等应弃用 |
| `request/` | 697 | 请求指纹、Request↔dict（checkpoint 用）、RequestSerializer（队列用）、Response 辅助正则/cookie | 框架：filters、pipelines/base_pipeline、checkpoint、core/scheduling、queue 后端、http/response | 指纹留 utils；`request.py` 的 dict 序列化与 `Request.to_dict/from_dict` 重复，应合并进 `crawlo/http/request.py`；`response_helper` 应移到 `crawlo/http/` |
| `encoding/` | 658 | 响应编码检测 | 框架：`http/response.py:122`（每个 Response 构造时调用）、`:227` | 应移到 `crawlo/http/_encoding.py`，大幅瘦身 |
| `errors/` | 327 | `ErrorHandler`（日志+历史+重试装饰器）、`handle_exception` 装饰器 | 框架：queue_manager、redis_priority、task_scheduler、redis/pool、performance_monitor、core/application（DI 注册） | 是第二套错误系统，应弃用；内部调用改为直接 `logger` |
| `batch/` | 521 | 通用批处理 + Redis pipeline 批处理；`batch_processor.py` 是 `batch_manager.py` 的弃用转发副本 | 框架内**无人**使用（仅 `utils/__init__.py` 懒导出）；tests 1 处 | 弃用，2.0 删除 |
| `concurrency/` | 703 | asyncio 原语包装（AsyncRLock 等）、Windows 补丁、信号处理、爬虫发现、配置合并 | 框架：`AsyncRLock`（memory_filter、processor、component_registry）、`apply_windows_patches`（`crawlo/__init__.py:11`）、`ProcessSignalHandler/SpiderDiscoveryUtils/SettingsUtils`（crawler/_process、spider/resolver）、`run_with_cleanup`（commands/run）；无人：`AsyncLock/AsyncSemaphore/AsyncEvent/AsyncCondition` | `process_utils` 应拆到 `crawler/` / `spider/` / `settings/`（消除 2 条 import-linter 例外）；包装原语弃用 |

公开面：`docs/reference/api-surface.md:361-371` 把 `crawlo.utils`、`crawlo.utils.db/redis/concurrency/encoding/request/errors` 的全部 `__all__` 列为 **frozen**。因此 1.8 只能弃用+迁移，不能删除；带下划线的 `_get_global_error_handler` 明确为 internal。

导入成本：`import crawlo` 不会加载本切片任何模块 **[已验证 v4: sys.modules 为空]**；它们在首次 `import crawlo.http.response` / 队列后端时才加载。`batch_manager` 顶层 `import aioredis`（已废弃的第三方包，Py3.12 下抛 TypeError 被吞）。

import-linter 例外中属于本切片的有 7 条（`pyproject.toml` `ignore_imports`）：`utils.concurrency.process_utils -> settings.setting_manager / spider`、`utils.db.mysql_helper -> settings.setting_manager`、`utils.errors.error_handler -> core.application`、`utils.redis.pool -> core.application`、`utils.request.request -> crawlo`、`utils.request.request_serializer -> spider`，外加 `utils -> middleware.priority`（`utils/__init__.py` 重导出 `MiddlewarePriority`，属另一位审阅者，但同根因）。

---

## 逐文件审计

### crawlo/utils/db/__init__.py (42 行)
- 职责：re-export MySQL/方言/池管理符号。
- 结论：保留（改为兼容 shim）。导入它会顺带导入 `mysql_helper` → `settings.setting_manager`（层级例外的来源）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `__all__` | 22 | 是(frozen) | 不导出 Mongo 池、`pipeline_utils`；导出未使用的 `BasePoolManager` | 1.8 保持；新位置导出后这里转发并对 `BasePoolManager` 发 DeprecationWarning（模块级 `__getattr__`） |

- 调用方：`tests/` 1 处 `from crawlo.utils.db import`；框架代码全部用子模块路径。

### crawlo/utils/db/database_connection_pool.py (51 行)
- 职责：聚合关闭/统计 MySQL+Mongo 池。
- 结论：删除（需弃用期：否——不在 api-surface，未在 `db/__init__` 导出）。1.8 加 DeprecationWarning，2.0 删除。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `close_all_database_pools` | 32 | 否 | 无调用方（crawlo/tests/examples/docs 0 处）；`core/resource_scope.py:310-330` 自己重写了同样逻辑 | 删除 |
| `get_database_pool_stats` | 46 | 否 | 仅 tests 1 处 | 删除；`resource_scope.capture_pool_snapshot` 已覆盖 |
| docstring | 9-10 | — | 路径写错（`crawlo.utils.mysql_connection_pool`） | — |

- 调用方：tests 1 个文件。

### crawlo/utils/db/dialect.py (177 行)
- 职责：声明式 SQL 方言（占位符/引号/模板）。
- 结论：重写（小）+ 移动到 `pipelines/sql/`。PG/SQLite 管道在用；`MySQLDialect` 与 `sql_builder.SQLBuilder` 是两套 MySQL SQL 生成。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `SQLDialect` | 13 | 是 | 全 classmethod，无状态，OK | 保留 |
| `.quote` | 29 | 是 | 不转义标识符里的引号字符；列名来自 item 键 → 标识符注入面 **[推测]** | `name.replace(q, q*2)` |
| `.build_cols_str` | 35 | 是 | 无问题 | — |
| `.build_placeholder` | 40 | 是 | 无问题 | — |
| `.build_placeholders` | 45 | 是 | 无问题 | — |
| `.build_insert` | 50 | 是 | 无问题 | — |
| `.build_upsert` | 59 | 是 | `updates` 硬编码 `EXCLUDED.col`（PG 语法），基类被 MySQL 继承后生成非法 SQL；`update_cols` 为空时生成 `DO UPDATE SET `（非法） | 每方言提供 `update_expr(col)`；空 update_cols 时 PG 走 `DO NOTHING` |
| `.build_insert_ignore` | 90 | 是 | 无问题 | — |
| `.build_replace` | 108 | 是 | 无问题 | — |
| `MySQLDialect` | 123 | 是 | **bug**：`build_upsert` 产出 `ON DUPLICATE KEY UPDATE \`b\` = EXCLUDED.\`b\``，MySQL 非法 **[已验证 v1 #1]**；框架无人使用（仅 tests/docs） | 修 `update_expr` 为 ``VALUES(`c`)``，或删掉 MySQL 方言里的 upsert 模板并让 `SQLBuilder` 委托 `MySQLDialect` |
| `PostgreSQLDialect` | 135 | 是 | 行 143 注释"asyncpg 使用 %s 占位符，内部自动转为 $1"是错的（真正生效的是 `build_placeholder` 覆写 `$n`）；空 update_cols 生成非法 SQL **[已验证 v1 #1b]** | 删 `placeholder` 误导注释；见上 |
| `.build_placeholder` | 155 | 是 | 无问题 | — |
| `SQLiteDialect` | 160 | 是 | 无问题 | — |
| `ClickHouseDialect` | 168 | 是 | `pipelines/sql/clickhouse.py` 没用它（0 处）；`insert_template` 与基类相同 | 保留（frozen），标注未使用 |

- 调用方：`pipelines/sql/postgresql.py:20,123-185`、`pipelines/sql/sqlite.py:23,103-161`；tests 1。

### crawlo/utils/db/mongo_connection_pool.py (220 行)
- 职责：按 `uri:db` 缓存 motor 客户端。
- 结论：重写（并入统一的引用计数池注册表）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `MONGO_AVAILABLE` 导入块 | 23 | 否 | 顶层 import motor（重） | 延迟到 `_ensure_client` |
| `MongoConnectionPoolManager` | 31 | 否（未在 db/__init__ 导出，不在 api-surface） | 类级 `asyncio.Lock()` 跨事件循环复用 **[推测]**；无引用计数（与 MySQL 不一致） | 统一 `PoolRegistry` |
| `.__init__` | 37 | — | logger 名包含 `pool_key`=完整 URI（含密码） | key 去掉凭据 |
| `.get_client` | 52 | — | `info` 日志打印 `pool_key`（`mongodb://user:pass@...`）→ **凭据泄漏到日志** **[已验证 阅读 93-96]**；`**kwargs` 存进 `_config` 但 `_ensure_client` 从不传给 `AsyncIOMotorClient` → 用户的 TLS/replicaSet 等参数被静默丢弃 **[已验证 阅读 112-118]** | 透传 kwargs；脱敏 |
| `._ensure_client` | 102 | — | 无问题（DCL 正确） | — |
| `.close_all_clients` | 133 | — | 不持锁迭代 `_instances` | 持锁 |
| `.get_pool_stats` | 151 | — | 返回键 `total_pools`，而 `core/resource_scope.py:175-176` 读 `total_clients` → Mongo 统计永远为 0 **[已验证 v3 #12]** | 统一键名 |
| `get_mongo_client` | 171 | 否 | 无调用方 | 弃用 |
| `close_all_mongo_clients` | 209 | 否 | 无问题 | — |
| `get_mongo_pool_stats` | 219 | 否 | 同上键名问题 | — |

- 调用方：`core/resource_scope.py:173,324`、`pipelines/doc/mongo.py:26`、`commands/cleanup.py:94`。

### crawlo/utils/db/mysql_connection_pool.py (398 行)
- 职责：asyncmy 池，共享模式按 `host:port:db` 单例+引用计数；独立模式每次新建。
- 结论：重写（引用计数语义与 key 均有缺陷）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `is_pool_active` | 22 | 是 | 读私有 `pool._closed`；OK | 保留 |
| `MYSQL_AVAILABLE` 导入块 | 40 | 否 | 顶层 import asyncmy | 延迟 |
| `MySQLConnectionPoolManager` | 48 | 是 | 类级 `_lock = asyncio.Lock()` **[推测：跨 asyncio.run 争用时 "bound to a different event loop"]** | 惰性按 loop 创建 |
| `.__init__` | 64 | — | 无问题 | — |
| `.get_pool` | 81 | — | (1) **key 不含 user/password**：不同账号同库共享同一个池，第二个调用方以第一个账号身份执行 SQL **[已验证 v3 #11]**；(2) 后来者的 minsize/maxsize 静默忽略；(3) 先 `ref+1` 再 `_ensure_pool`，建池失败时引用计数泄漏（行 141 vs 146）；(4) 共享返回 `pool`，独立返回 `(pool, instance)`——同一方法两种返回类型 | key 包含 user（hash 密码）；失败回滚 ref；拆成 `acquire_shared()` / `create_isolated()` |
| `._ensure_pool` | 168 | — | 无问题（已修过 DCL） | — |
| `._create_pool` | 207 | — | `**kwargs` 收进 `_config` 但不传 asyncmy（charset/autocommit/ssl 丢失） **[已验证 阅读 211-220]** | 透传 |
| `.close_pool` | 222 | — | 实例方法，无人调用 | 删除/内部化 |
| `.release_pool` | 237 | — | 需要调用方再传一次完整配置来重算 key；与 get_pool 的 key 规则必须同步 | 返回一个 `PoolLease` 对象，`await lease.release()` |
| `.close_all_pools` | 277 | — | 不持锁 | 持锁 |
| `.get_pool_stats` | 299 | — | 无问题 | — |
| `get_mysql_pool` | 334 | 是 | 每次调用都 `ref+1`，无对应 release 函数 | 见上 |
| `close_all_mysql_pools` | 386 | 是 | 无问题 | — |
| `get_mysql_pool_stats` | 396 | 是 | 无问题 | — |

- 调用方：`core/resource_scope.py:159,314`、`pipelines/sql/mysql.py:16,43,65`、`extensions/monitor/mysql.py:11`、`commands/cleanup.py:92`、`db/mysql_helper.py:22`、`db/mysql_exists_checker.py:36`；tests 2。

### crawlo/utils/db/mysql_exists_checker.py (154 行)
- 职责：给用户在 spider 里查"是否已采集"。
- 结论：重写（小）。仅用户 API（examples 2、docs 3）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| docstring | 12 | — | 示例 import 路径 `crawlo.helpers.mysql_exists_checker` 不存在 | 修正 |
| `MySQLExistsChecker` | 39 | 是 | — | — |
| `.__init__` | 46 | — | 无问题 | — |
| `_DEFAULTS/_KEY_MAP/_INT_KEYS` | 52-64 | 否 | `db` 默认 `'crawlo'`，与 `default_settings.py:395` `MYSQL_DB='crawlo_db'`、`pipelines/sql/mysql.py:39` 不一致；pool 默认 2/5 vs pipeline 3/10 vs settings 2/30 | 统一从 settings 读取 |
| `.from_settings` | 67 | — | 无问题 | — |
| `._get_pool` | 81 | — | **每次 exists()/count() 都调用 `get_mysql_pool` → ref_count +1 且永不释放**；`close()` 也不释放 **[已验证 v3 #10：5 次 exists 后 ref=5]**；且每次都抢全局类锁 | 首次获取后缓存 pool；`close()` 调 `release_pool` |
| `.exists` | 87 | — | 同上 | — |
| `.batch_exists` | 99 | — | N 次往返 | 单列时用 `IN` |
| `.count` | 119 | — | 同上 | — |
| `.close` | 131 | — | 不释放引用 | 释放 |
| `.close_all` | 136 | — | 一个用户对象的 classmethod 会关闭进程内所有 MySQL 池（包括其他爬虫的管道池） | 弃用 |
| `.is_closed` | 140 | — | 无问题 | — |
| `check_exists`（本模块） | 145 | 否 | 与 `mysql_helper.check_exists`（签名不同！）同名；`db/__init__` 导出的是 helper 版 | 弃用本模块版 |

- 调用方：`core/resource_scope.py:255`（仅名字字符串）；examples 2、tests 1。

### crawlo/utils/db/mysql_helper.py (570 行)
- 职责：MySQL CRUD 辅助；MySQLPipeline 委托它做插入。
- 结论：重写（拆分：管道需要的插入逻辑并入 `pipelines/sql/mysql.py`；用户 CRUD 助手留作 contrib）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `MySQLHelper` | 30 | 是 | 顶层 import `SettingManager`（只给弃用函数用）→ import-linter 例外 | 延迟导入或删除 |
| `.__init__` | 37 | — | `_lock` 创建但从不使用 | 删除 |
| `.get_instance` | 51 | — | 名叫 get_instance 但每次新建；async 却无 await | 保留（frozen），文档说明 |
| `._get_pool` | 55 | — | (1) **获取共享池 ref+1 但 MySQLHelper 没有 close/release** → 在 `MySQLPipeline` 中，管道 `get_pool`(+1)+helper(+1)，管道关闭只 `release`(-1) → ref 永不归零，池只能靠 `_force_close_all_pools` 关闭 **[已验证 v3 #10b + 阅读 pipelines/sql/mysql.py:43,65,87]**；(2) 用 `settings.get('MYSQL_PORT')` 而非 `get_int`（环境变量来的字符串端口）；(3) 默认 db `'crawlo'` 与 settings 不一致 | 管道把自己的 pool 注入 helper：`MySQLHelper(pool=...)`；helper 独立使用时提供 `aclose()` |
| `.exists` | 77 | — | 未知操作符静默降为 `=`；`__in` 依赖驱动对 list 的转义 | 未知操作符抛错 |
| `.fetch_one` | 118 | — | 无问题 | — |
| `.fetch_all` | 146 | — | `"LIMIT" not in sql.upper()` 对列名含 limit 误判 | 小问题，保留 |
| `.count` | 179 | — | 无问题 | — |
| `.insert` | 216 | — | `table_name.strip("`")` 对 `db.table` 生成 ``db`.`table`` 后再被 SQLBuilder 包一层，碰巧正确 | 显式传 db |
| `.insert_many` | 252 | — | 无问题 | — |
| `.update` | 306 | — | 空 conditions 会生成 `WHERE ` 非法 SQL（而不是全表更新——这其实是安全的失败） | 显式校验 |
| `.delete` | 344 | — | 同上 | 同上 |
| `.transaction` | 376 | — | `raise e` 应为 `raise` | 小 |
| `.bulk_check_exists` | 398 | — | 无调用方；多列退化为 N 次查询 | 保留 |
| `._execute_exists` | 449 | — | 无问题 | — |
| `._execute_write` | 458 | — | 无问题 | — |
| `._get_operator` | 467 | — | 每次构建 dict | 模块常量 |
| `get_mysql_helper` | 484 | 是 | 已弃用（DeprecationWarning）；同步函数返回协程，用法别扭 | 2.0 删除 |
| `check_exists` | 549 | 是 | 已弃用 | 2.0 删除 |

- 调用方：`pipelines/sql/mysql.py:15,87,117,127-141`（且直接访问私有 `_helper._sql_builder`）；examples 1、tests 2。

### crawlo/utils/db/pipeline_utils.py (133 行)
- 职责：MySQL 错误码 → skip/retry 分类；`PerformanceStats`。
- 结论：合并到 `pipelines/generic_sql.py` 附近（`pipelines/_errors.py`）。名字 `ErrorClassifier` 与 `crawlo/errors.py:37` 的 `ErrorClassifier` **同名不同义**。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `ErrorConfig` | 13 | 否 | 无问题 | — |
| `PerformanceStats` | 22 | 否 | 框架无人用（tests 1） | 删除（不在 api-surface） |
| `.get_avg_insert_time` / `.get_avg_batch_time` | 31/34 | 否 | 同上 | — |
| `ErrorClassifier` | 38 | 否 | 与 `crawlo.errors.ErrorClassifier` 重名；被 `generic_doc.py:35`（Mongo 管道）使用，但表里全是 MySQL 错误码 → Mongo 错误永远不可跳过/重试 **[推测]**；1205/1213 死锁/锁超时标为 skipable（应 retryable） | 改名 `MySQLErrorClassifier`；文档管道用自己的分类 |
| `.extract_error_code` | 88 | 否 | 正则 `\((\d+),` 兜底 OK | — |
| `.get_error_config` / `.is_skipable` / `.is_retryable` / `.get_error_description` | 110-133 | 否 | 无问题 | — |

- 调用方：`pipelines/generic_sql.py:64,281-288`、`pipelines/generic_doc.py:35`；tests 2。

### crawlo/utils/db/pool_manager.py (139 行)
- 职责：通用"单例+引用计数"池基类。
- 结论：删除（需弃用期：是，frozen）。**没有任何子类**（crawlo/tests/examples 0 处继承）；`pipelines/sql/mysql.py:51` 注释声称用了它，实际用的是 `MySQLConnectionPoolManager`。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `BasePoolManager` | 28 | 是 | `_pools/_ref_counts/_pool_lock` 定义在基类上 → 所有子类共享同一字典（若真有子类会互相污染）；`get_pool` 在全局锁内 await 建池（串行化所有池创建） | 1.8 发 DeprecationWarning；其思想并入新 `PoolRegistry` |
| `._config_key` | 43 | — | key 是 `str(sorted(items))`，包含明文密码 | — |
| `._create_pool_internal` / `._close_pool_internal` | 55/60 | — | 抽象 | — |
| `.get_pool` / `.release_pool` / `.close_all` / `.get_pool_stats` | 71-139 | — | 见上 | — |

- 调用方：无（仅 docs 1 处提及）。

### crawlo/utils/db/sql_builder.py (231 行)
- 职责：MySQL INSERT/REPLACE/UPSERT/批量 SQL。
- 结论：合并到 `dialect.MySQLDialect`（一套 MySQL SQL 生成）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `SQLStatementType` | 12 | 否 | 无人使用 | 删除 |
| `SQLBuilder` | 21 | 是 | 全 staticmethod，`MySQLHelper` 却实例化它 | — |
| `.format_value` | 25 | — | list/dict → JSON、date → str：OK | — |
| `.list_to_tuple_str` | 53 | — | 无人使用；生成拼接 SQL 字面量（注入风险） | 弃用 |
| `._build_key_value_pairs` | 71 | — | 无人使用 | 删除 |
| `._build_update_clause` | 86 | — | 无问题 | — |
| `.make_insert` | 96 | — | 默认 `prefer_alias=True` 生成 `VALUES (...) AS \`excluded\` ON DUPLICATE KEY UPDATE` **[已验证 v1 #2]**，该语法需 MySQL ≥ 8.0.19；MySQL 5.7 / MariaDB 上 `MYSQL_UPDATE_COLUMNS` 直接语法错误。无配置开关 **[推测 兼容性]** | 增加 `MYSQL_UPSERT_ALIAS`（默认 True 保持现状）或探测服务器版本 |
| `.make_update` | 140 | — | 无调用方；`condition` 原样拼接 | 保留 |
| `.make_batch` | 168 | — | 行 194 对非 dict 先调用 `.keys()` 崩溃，行 202 的"跳过非字典"是死代码 **[已验证 v1 #3]**；`format_value` 失败静默写 None（数据丢失）；列取并集后缺失键写 NULL 会覆盖默认值 | 先过滤再求并集；失败抛错 |

- 调用方：`db/mysql_helper.py:23`、`pipelines/sql/mysql.py:128`（经私有属性）；tests 4-5。

### crawlo/utils/redis/__init__.py (63 行)
- 结论：保留（frozen re-export）。导入即加载 `pool.py` → `redis.asyncio`（Redis 是核心依赖 `setup.cfg:32`，可接受）。

### crawlo/utils/redis/config.py (249 行)
- 职责：Redis 连接参数对象、URL 生成/解析。
- 结论：重写（小）——修 URL 编码，删单例缓存。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `RedisConfig` | 13 | 是 | 一个值对象却带"单例缓存" | 改为 `@dataclass(frozen=True)` |
| `.__init__` | 20 | — | 无问题 | — |
| `._generate_key` | 40 | — | key 含明文密码，不含 extra_params | — |
| `.get_instance` | 53 | — | 进程级永久缓存（含密码），框架里没人调用（框架都直接 `RedisConfig(...)`：`filters/aioredis_filter.py:99`、`pipelines/dedup/redis.py:63`、`project.py:324`、`core/config/factories.py:54,124`） | 弃用 |
| `.get_default` / `.clear_instances` | 87/92 | — | 同上 | 弃用 |
| `.to_url` | 97 | — | 见 `generate_redis_url` | — |
| `.to_dict` | 109 | — | 无问题 | — |
| `.from_url` | 122 | — | `parsed.password` 不做 `unquote` → `%40` 原样当密码 **[已验证 v1 #4b]** | `urllib.parse.unquote` |
| `generate_redis_url` | 173 | 是 | **密码/用户名不做 percent-encode**：密码含 `@ / : #` 时 URL 被错误解析（`p@ss/w:rd` → 密码 `p`、host `ss`）**[已验证 v1 #4]**；query 参数也不编码。框架 `filters/aioredis_filter.py`、`dedup/redis.py` 都经 `RedisConfig(...).to_url()` 建连 | `quote(password, safe='')` |
| `parse_redis_url` | 224 | 是 | 同 from_url | — |
| `create_redis_config` / `redis_url_to_config` | 238/243 | 是 | 走单例缓存；框架无人用 | 弃用（改为直接构造） |
| `config_to_redis_url` | 248 | 是 | 一行转发 | 保留 |

- 调用方：见上；tests 1。

### crawlo/utils/redis/keys.py (318 行)
- 职责：生成 `crawlo:{project}[:{spider}]:{component}:{sub}` 键；键名校验与报告。
- 结论：拆分——`RedisKeyManager` 保留（瘦身、缓存键）；校验器/报告函数弃用。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `validate_redis_key_naming` | 13 | 是 | 每次新建 `RedisKeyValidator` | — |
| `RedisKeyManager` | 28 | 是 | — | — |
| `.__init__` / `.set_spider_name` | 31/48 | — | 无问题 | 用 property 计算 namespace |
| `._generate_key` | 56 | — | 每次生成键都跑一次校验（split + 分支）；~0.31µs vs 纯 f-string 0.03µs **[已验证 v4/v1 #6]**。`redis_priority.py:315,327,402,424,505` 每次入/出队都调用 → 有开销但绝对值很小 | 在 `__init__`/`set_spider_name` 中一次性算好并缓存全部键；校验移到构造时做一次 |
| `.get_requests_queue_key` … `.get_dedup_item_key` | 67-107 | — | 旧名 `get_filter_fingerprint_key`/`get_item_fingerprint_key` 是别名（tests 4 处在用） | 保留，标注 legacy |
| `.get_failed_retries_key` | 87 | — | 无调用方 | 保留 |
| `.from_settings` / `._get_setting` | 112/119 | — | 无问题 | — |
| `.extract_project_name_from_key` | 126 | — | 无问题 | — |
| `.extract_spider_name_from_key` | 137 | — | 排除列表 `['queue','filter','item']` 缺 `dedup/stream/group` → `crawlo:P:dedup:request` 返回 spider=`dedup` **[已验证 v1 #5]** | 与校验器共用组件表 |
| `create_redis_key_manager` / `get_redis_key_manager_from_settings` | 150/155 | 是 | 一行转发，无人用 | 弃用 |
| `RedisKeyValidator` | 160 | 是 | 两大段几乎镜像的分支（行 190-213 vs 214-233），`group` 只在一侧；行 193 重复判断 | 单张表驱动 |
| `.validate_key_naming` | 173 | — | 同上；cluster 模块自己拼的 `registry/progress/rate/control` 键（`cluster/registry.py:66`、`cluster/progress.py:41`）全都不在白名单 → 若用 manager 生成就会刷警告 | 白名单与 cluster 键对齐，或取消校验 |
| `.validate_multiple_keys` | 237 | — | 无问题 | — |
| `.get_key_info` | 246 | — | 组件列表缺 `stream/group` → `crawlo:P:S:stream:tasks` 被解析成 component=`S` **[已验证 v1 #5b]** | 同上 |
| `validate_multiple_redis_keys` / `get_redis_key_info` / `print_validation_report` | 275-318 | 是 | 运维/调试用，框架无人调用 | 弃用，移到 `commands/` |

- 调用方：`cluster/registry.py:18`、`cluster/coordinator_lifecycle.py:125`、`commands/migrate_queue.py:35`、`queue/queue_manager.py:724,809`、`queue/backends/redis_priority.py:23,113`、`filters/aioredis_filter.py:117`、`pipelines/dedup/redis.py:42`；tests 3+。

### crawlo/utils/redis/pool.py (426 行)
- 职责：`redis.asyncio` 客户端/池封装，集群自动识别；共享池存于 `RuntimeContext.connection_pools`；多个"管理器"。
- 结论：重写。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `REDIS_CLUSTER_AVAILABLE` | 15 | 否 | redis>=4.6 必带 cluster，分支永远为真 | 直接导入 |
| `RedisConnectionPool` | 31 | 是 | — | — |
| `DEFAULT_CONFIG` / `CLUSTER_UNSUPPORTED_CONFIG` | 38/50 | — | 无问题 | — |
| `.__init__` | 56 | — | 构造即建池（无 IO，OK） | — |
| `.logger` / `.error_handler` | 75/83 | — | 为每个池实例化一个 `ErrorHandler`（带历史列表）仅用于 log+raise | 直接 `logger.exception` |
| `._is_cluster_url` | 90 | — | URL 含逗号即视为集群 | — |
| `._parse_cluster_nodes` | 100 | — | **集群 URL 解析错误**：不剥离 `user:pass@` → host=`:secret@h1`；不剥离 `/db` → `h2:7001/0` 被当无效节点丢弃；`redis-cluster://` scheme 被识别却不剥离 → host=`redis-cluster://h1` **[已验证 v1 #7/#7b]** | 逐节点用 `urlparse` |
| `._get_cluster_config` | 126 | — | 无问题 | — |
| `._initialize_pool` | 133 | — | **集群模式不传 password/username/ssl**（只传 DEFAULT_CONFIG+kwargs），带密码集群必然认证失败 **[已验证 v1 #7c：节点 password=None]**；`info` 日志打印完整 `redis_url`（含密码）行 186-189、174 → **凭据泄漏** **[已验证 阅读]**；无 Sentinel 支持 | 集群用 `RedisCluster.from_url` + 显式 startup_nodes；日志脱敏 |
| `._test_connection` | 203 | — | 只测一次；OK | — |
| `.get_connection` | 217 | — | 返回的是共享客户端而非"连接"，命名误导 | 保留 |
| `.ping` / `.close` / `.get_stats` | 226/237/258 | — | `get_stats` 读私有 `_available_connections` | — |
| `.connection_context` | 269 | — | 空壳（不归还任何东西），无人使用 | 弃用 |
| `_resolve_runtime_context` | 275 | 否 | 反向依赖 `core.application`（层例外）；被 `core/resource_scope.py:167` 跨包调用私有函数 | 由 core 注入池注册表 |
| `get_redis_pool` | 288 | 是 | 共享 key 不含 kwargs → 第一个调用方的 `decode_responses/max_connections` 决定所有人的配置；池绑定首次使用的事件循环，存在进程级 RuntimeContext 中，跨 `asyncio.run` 复用会报 "attached to a different loop" **[推测]** | key 含关键 kwargs；按 loop 隔离或由 Crawler 生命周期持有 |
| `close_all_pools` | 301 | 是 | 无问题 | — |
| `CrawloRedisManager` | 310 | 是 | 以 url 为 key 覆盖字典 → 同 url 调两次泄漏前一个池；`print()` 报错；框架无人用 | 弃用 |
| `get_isolated_redis_pool` | 359 | 是 | `crawler_id` 参数完全没用 | 弃用 |
| `GlobalRedisManager` | 374 | 否（未导出） | 仅 `core/application.py:54,263` 注册进 DI；框架无业务调用 | 删除（内部） |
| `get_redis_manager` | 409 | 是 | DI + RuntimeContext 双路查找 | 弃用 |

- 调用方：`filters/aioredis_filter.py:19,149,177`、`queue/backends/redis_priority.py:23,176-190`、`pipelines/dedup/redis.py:71-79`、`core/resource_scope.py:167,319`、`crawler/_framework.py:153`、`commands/cleanup.py:93`、`core/application.py`；tests 4。

### crawlo/utils/redis/stream_utils.py (304 行)
- 职责：Redis Streams 辅助（版本探测、消费组、读取、手动 claim）。
- 结论：移动到 `crawlo/queue/backends/_stream_utils.py`（唯一消费者是 `redis_stream.py`），修异常吞掉。不在 api-surface。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `detect_redis_version` | 14 | 否 | 每次 `INFO server` | 后端已缓存（`redis_stream.py:252`），OK |
| `supports_xautoclaim` | 30 | 否 | 再发一次 INFO（`redis_stream.py:252-253` 连续两次 INFO） | 由版本元组计算 |
| `supports_xstream` / `get_version_str` | 36/42 | 否 | 无人用 | 删除 |
| `create_consumer_group_safe` | 48 | 否 | 非 BUSYGROUP 错误被吞且无日志 | 记录异常 |
| `get_pending_count` | 74 | 否 | 无问题 | — |
| `get_stream_info` / `get_consumer_group_info` | 89/103 | 否 | 无人用 | 删除 |
| `stream_read` | 121 | 否 | **吞掉所有异常（含 ConnectionError、NOGROUP）只记 debug 并返回 None** → Redis 宕机/消费组被删时消费者表现为"队列空"，可能导致提前判定爬取完成 **[已验证 阅读 171-172；后果为推测]**；行 168 不可达 `return None`；"Cluster 不支持 XREADGROUP BLOCK" 说法存疑（单 key 阻塞读在 Cluster 可用）→ 50ms 轮询 **[推测]** | 只吞 `TimeoutError`，其余上抛；去掉 cluster 轮询分支或加开关 |
| `dual_stream_read` | 178 | 否 | 已弃用、无人用 | 删除（不在 api-surface，无需弃用期） |
| `claim_pending_manual` | 233 | 否 | 吞全部异常 | 同上 |

- 调用方：`queue/backends/redis_stream.py:30-36,252,324,453,762,1001,1011,1200`；tests 1。

### crawlo/utils/request/__init__.py (29 行)
- 结论：保留（frozen）。

### crawlo/utils/request/fingerprint.py (136 行)
- 职责：请求指纹（MD5）与数据项指纹（SHA256）。
- 结论：保留（小修）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `generate_data_fingerprint` | 20 | 否（经 `FingerprintGenerator` 公开） | 对值用 `str(v)` → 嵌套 dict 插入顺序不同则指纹不同（`{'x':1,'y':2}` vs `{'y':2,'x':1}`）**[已验证 v4]**；键类型混合时 `sorted` 抛 TypeError | 用 `json.dumps(sort_keys=True, default=str)` ——会改变已有指纹值，需开关（Redis 中已存的 item 指纹失效） |
| `generate_request_fingerprint` | 53 | 否 | 每请求 ~4.8µs，其中 `canonicalize_url` 占 ~4.3µs **[已验证 v4]**；相对下载耗时可忽略，无需缓存 | 无需改；可选 `request` 对象上缓存 fp（同一请求被 filter 与 queue 各算一次时有用） |
| `FingerprintGenerator` | 101 | 是 | — | — |
| `.item_fingerprint` | 105 | 是 | 无问题 | — |
| `.request_fingerprint` | 115 | 是 | 不支持 `include_headers` 参数（自由函数支持）→ 传 headers 也不会生效 | 增加 `include_headers` |
| `.data_fingerprint` | 129 | 是 | 与 `item_fingerprint` 完全相同 | 保留别名 |

- 调用方：`filters/__init__.py:19,71`（热路径）、`pipelines/base_pipeline.py:62,507`；tests 6。

### crawlo/utils/request/request.py (309 行)
- 职责：`set_request`（深度优先级）、`request_to_dict/request_from_dict`（checkpoint 用）、已弃用 `request_fingerprint`、`to_bytes`。
- 结论：拆分——`set_request` 移到 `core/scheduling`；dict 序列化合并到 `Request.to_dict/from_dict`（`http/request.py:378,414`）；本模块留 shim。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `Request = None` / `_get_request_class` | 14/17 | 否 | 全局可变 + 反向依赖 `crawlo`（层例外） | 依赖 `crawlo.http.request` |
| `to_bytes` | 26 | 否 | 无调用方 | 删除 |
| `request_fingerprint` | 79 | 否（已弃用，不在 api-surface） | 签名注解 `request: Request` 在定义时为 `None`；无害 | 2.0 删除 |
| `set_request` | 152 | 是 | 在调度热路径（`task_scheduler.py:383`）；逻辑 OK | 移到 scheduler，留别名 |
| `request_to_dict` | 176 | 是 | 不保存 `dont_filter/priority/timeout/proxy/cookies/encoding`（checkpoint `manager.py:396-403` 手工补）；与 `Request.to_dict` 是两套格式 | 统一 `Request.to_dict` |
| `request_from_dict` | 217 | 是 | **(1) spider 方法回调永远无法恢复**：`_get_function_path` 存 `module.Class.method`，`_get_function_from_path` 用 `rsplit('.',1)` 把 `module.Class` 当模块导入 → ValueError **[已验证 v3 #8]**；checkpoint 捕获后走手工恢复（`checkpoint/manager.py:407-408`），所以该函数在主要用例下等于失效；**(2)** 会 `pop` 修改调用方传入的 dict **[已验证 v3 #8b]**；**(3)** `_class` 来自数据，任意 `importlib.import_module`+`getattr`+调用 → checkpoint 文件可触发任意可调用对象 **[推测 安全]** | 用 `_callback_info`（`http/request.py:165`）的"按方法名在 spider 上 getattr"方案；`_class` 只接受 `Request` 子类 |
| `_get_function_path` | 274 | 否 | `module == 'builtins'` 检测不到 lambda | — |
| `_get_function_from_path` | 287 | 否 | 即便解析成功，`spider_method is func`（绑定方法 vs 函数）永远 False → 返回未绑定函数 **[已验证 阅读 302-305]** | 见上 |

- 调用方：`core/scheduling/task_scheduler.py:14,383`、`checkpoint/manager.py:281,393`；tests 4。

### crawlo/utils/request/request_serializer.py (93 行)
- 职责：队列后端 Request ↔ dict。
- 结论：重写（极简化或并入 `Request`）。"pickle" 只剩名字：实际始终走 `request.to_dict()`，没有 pickle 代码。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `MSGPACK_AVAILABLE` | 11 | 否 | `try:` 块里没有任何 import → 恒为 True **[已验证 v3 #15]** | 删除 |
| `RequestSerializer` | 23 | 是 | — | — |
| `.__init__` | 26 | — | `serialization_format` 只被保存，从不影响行为；默认值 `'pickle'` 误导（pickle 已因安全原因移除，见 `queue/legacy_pickle.py`） | 参数保留但忽略，文档说明 |
| `.logger` | 42 | — | 无问题 | — |
| `.prepare_for_serialization` | 48 | — | 每次 f-string 格式化 debug 日志（即使 debug 关闭也会格式化）——每次入队一次 | `logger.debug("...%s", url)` 或删除 |
| `.restore_after_deserialization` | 61 | — | 回调恢复逻辑与 `Request.from_dict` 部分重复 | 并入 `Request.from_dict(data, spider=)` |

- 调用方：`core/scheduling/task_scheduler.py:16,61,331,513`、`queue/backends/redis_priority.py:22,135,234,303,407,419`、`queue/backends/redis_stream.py:852,883`、`checkpoint/manager.py:233-235`；tests 2。与队列后端自身的 msgpack 编码（后端里）是两层：本类只做 dict 化，真正的字节编码在后端——重复点在"两套 dict 格式"（`request_to_dict` vs `Request.to_dict`），而不是 pickle。

### crawlo/utils/request/response_helper.py (130 行)
- 职责：`Response.re/re_first/cookies/content_type` 的底层函数。
- 结论：移动到 `crawlo/http/_helpers.py`（唯一消费者 `http/response.py`），utils 保留 re-export。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `parse_cookies` | 20 | 是 | 多个 Set-Cookie 用 `", "` 连接再交给 SimpleCookie；解析失败整体返回 `{}` | 逐条解析 |
| `regex_search` / `regex_findall` / `regex_findone` | 42/58/74 | 是 | 每次走 `re` 模块缓存，OK | 无问题 |
| `get_header_value` | 91 | 是 | 4 次字典查找猜大小写；`Response.headers` 若为大小写不敏感结构则多余 | 无问题（小） |

- 调用方：`http/response.py:33-38,286,296,615-679`。

### crawlo/utils/encoding/__init__.py (18 行)
- 结论：保留（frozen re-export）。

### crawlo/utils/encoding/encoding_detector.py (640 行)
- 职责：响应编码检测与解码。
- 结论：重写（目标 < 150 行）。
- 关键事实：`w3lib>=2.1.0` 与 `chardet>=5.2.0` 均为**硬依赖**（`setup.cfg:24,35`）→ 所有 "w3lib 不可用" 分支是死代码；`Response.__init__` 在 `http/response.py:122` **对每个响应急切调用** `detect()`，无论是否访问 `.text`。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| w3lib 导入块 | 32-46 | 否 | except 分支死代码 | 直接导入 |
| `_GB_FAMILY` / `_prefer_gb18030` | 51/54 | 否 | 有用（GBK → gb18030 超集） | 保留 |
| `_read_bom` | 68 | 否 | 有用（w3lib 2.6 不识别 UTF-32 BOM） | 保留 |
| `_http_content_type_encoding` / `_html_body_declared_encoding` / `_resolve_encoding` | 83/94/147 | 否 | w3lib 必装 → 死代码（~130 行） | 删除 |
| `resolve_encoding` / `http_content_type_encoding` | 207/217 | 否 | 有用 | 保留 |
| `EncodingDetector` | 227 | 是 | — | — |
| `CHINESE_ENCODINGS` | 238 | 是(类属性) | 无人使用 | 保留常量 |
| `_has_cjk_chars` | 250 | — | 只看前 500 字符——HTML 头部通常全 ASCII，导致判断不可靠 | 采样正文中段 |
| `.detect` | 266 | 是 | `use_w3lib` 参数在硬依赖下无意义 | 保留参数，忽略 |
| `._detect_with_w3lib` | 305 | — | 行 343-349 的"GB 结果再验证"：一旦未发现 CJK 就调用 `_detect_fallback`，但 fallback 按同样顺序（BOM→header→meta→内容）重新检测，结果与第一次相同 → **等价空操作**，却额外整体解码一次 body **[已验证 阅读 + v2：header=gbk 的 GBK 页面仍返回 gb18030]** | 删除该段 |
| `._detect_fallback` | 353 | — | 与上一方法重复 | 合并 |
| `._detect_bom` / `._detect_from_headers` / `._detect_from_html_meta` | 401/415/436 | — | 无问题 | — |
| `._detect_from_content` | 455 | — | 与 `_auto_detect_callback` 95% 重复；**"安全阀"会覆盖 chardet 的正确结果**：只要中段字节能按 gb18030 解码出 CJK 就返回 gb18030 —— EUC-KR、Shift_JIS 字节几乎总能被 gb18030 解码成汉字 → 无声明的韩文/日文页面被判为 gb18030（乱码）**[已验证 v2：ko→gb18030（chardet=CP949）、ja→gb18030（chardet=CP932）]**；俄文 cp1251 落到 latin-1→`cp1252` **[已验证 v2]** | 安全阀只在 chardet 返回单字节西欧编码（latin-1/cp1252）时才生效 |
| `._auto_detect_callback` | 515 | — | 同上（重复） | 删除，只留一个 |
| `.decode_body` | 570 | 是 | `Response.text` 传入已算好的 encoding，OK | — |
| `detect_encoding` / `decode_body` | 602/623 | 是 | 转发 | 保留 |

- 成本 **[已验证 v2]**：有 charset header 时 ~2-14µs；1.2MB 纯 ASCII 无声明 ~0.08ms；300KB 二进制（如图片）无 charset → 进入 chardet ~2.3ms 并返回 `cp1252`——对图片/PDF 毫无意义。建议：`Response.encoding` 改为惰性 `cached_property`（行为不变，仅时机变化）；`Content-Type` 非 text/json/xml 时跳过内容探测。
- 调用方：`http/response.py:32,122,205,227`；tests 3。

### crawlo/utils/errors/__init__.py (23 行)
- 结论：保留（frozen re-export）；同时重导出 `crawlo.errors` 的 `ErrorContext/DetailedException`。

### crawlo/utils/errors/error_handler.py (304 行)
- 职责：`ErrorHandler`（记录日志、保存最近 100 条错误历史、safe_call、retry 装饰器）；`handle_exception` 装饰器；全局单例。
- 结论：删除（需弃用期：是，frozen）。**这是第二套错误系统**：`crawlo/errors.py` 已有异常层级 + `ErrorClassifier` + `ErrorContext/DetailedException`；本模块只在其上加了"日志+历史"，框架内所有用法都是 `handle_error(e, context=ErrorContext("..."), raise_error=...)`，等价于 `logger.error(...)`（+ 可选 raise）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `ErrorHandler` | 19 | 是 | 每个使用者各建一个实例 | 弃用 |
| `.__init__` | 22 | — | `log_level` 参数未用 | — |
| `.handle_error` | 27 | — | `error_history` 保存异常对象 → 持有 traceback/帧引用（最多 100 个/实例）→ 内存保留 **[推测]**；`traceback.format_exc()` 在非 except 上下文调用时得到 `NoneType: None`；`raise exception` 会把当前帧加到 traceback | `logger.exception()` |
| `._log_error` / `._record_error` | 67/85 | — | `pop(0)` O(n) | `deque(maxlen=)` |
| `.safe_call` | 92 | — | 框架无人用（tests 3） | 弃用 |
| `.retry_on_failure` | 113 | — | 框架无人用；与 `middleware/retry` 及各处重试重复 | 弃用 |
| `.get_error_history` / `.clear_error_history` | 183/187 | — | 框架无人用 | 弃用 |
| `_resolve_runtime_context` | 192 | 否 | 与 `redis/pool.py:275` 完全复制；反向依赖 `core.application`（层例外） | 删除 |
| `_get_global_error_handler` | 205 | internal | 同上 | 删除 |
| `handle_exception` | 225 | 是 | **把任意异常包装成 `DetailedException(str(e))` 再抛出，且没有 `from e`** → 原始类型丢失（`except KeyError` 不再命中），`__cause__` 为 None **[已验证 v3 #13]**；框架代码无人使用（tests 4） | 弃用；如保留则 `raise ... from e` |

- 调用方：`core/application.py:53,157,243-246`（仅 DI 注册）、`core/scheduling/task_scheduler.py:15`、`queue/queue_manager.py:26`、`queue/backends/redis_priority.py:21`、`extensions/monitor/performance_monitor.py:18`、`utils/redis/pool.py:28`、`utils/batch/*`；tests 6。

### crawlo/utils/batch/__init__.py (17 行)
- 结论：保留至 2.0（frozen，经 `crawlo.utils` 懒导出）。

### crawlo/utils/batch/batch_manager.py (340 行)
- 职责：通用 async 批处理 + Redis pipeline 批量 set/get/delete。
- 结论：删除（需弃用期：是）。框架内 0 调用方；功能就是 `asyncio.Semaphore + gather` 与 `redis pipeline` 的薄包装。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `aioredis` 导入块 | 17-24 | 否 | 导入已废弃的 `aioredis` 包（装了就付导入成本，Py3.12 抛 TypeError），`REDIS_AVAILABLE` 从未使用 | 删除 |
| `BatchProcessor` | 27 | 是 | — | 弃用 |
| `.process_batch` | 36 | — | `max_concurrent_batches` 实际限制的是**单项**并发；失败被转成 `None` 留在结果里，随后"过滤异常"的代码无效 **[已验证 v3 #14b：返回 [None, None]]** | — |
| `.process_in_batches` | 71 | — | 批次串行 | — |
| `.batch_process_decorator` | 101 | — | 同步包装在已运行事件循环中开线程跑 `asyncio.run` 并阻塞调用线程（会卡住事件循环）；`asyncio.get_event_loop()` 已弃用 | — |
| `RedisBatchProcessor` | 142 | 是 | `iscoroutine(result)` 判断是为兼容同步 client；返回"排队数"而非成功数；异常吞掉返回 0 | 弃用 |
| `.batch_set` / `.batch_get` / `.batch_delete` | 151/195/234 | — | 同上 | — |
| `process_in_batches` | 279 | 是 | `*args` 位于有默认值参数之后 → `process_in_batches(items, f, extra)` 把 `extra` 当 `batch_size` **[已验证 v3 #14：TypeError]** | — |
| `batch_process` | 300 | 是 | 返回的 wrapper 总是同步的（即便被装饰函数是 async），且同上阻塞问题 | — |

- 调用方：框架无；tests 1。

### crawlo/utils/batch/batch_processor.py (164 行)
- 职责：`batch_manager` 的"已弃用"转发副本（构造时 `logger.warning` 而非 `DeprecationWarning`）。
- 结论：删除（需弃用期：否——不在 api-surface、不被 `batch/__init__` 导出、0 调用方）。1.8 可直接删或发 DeprecationWarning。
- 符号：`BatchProcessor`(15)、`RedisBatchProcessor`(93)、`process_in_batches`(150)、`batch_process`(160) 及其方法——全部为转发，问题同上；无调用方。

### crawlo/utils/concurrency/__init__.py (39 行)
- 结论：保留（frozen re-export）；导入它会加载 `process_utils`（`crawlo/__init__.py:11` 只要 `apply_windows_patches`）。

### crawlo/utils/concurrency/async_lock.py (289 行)
- 职责：asyncio 原语包装。
- 结论：重写（AsyncRLock 保留但修正；其余四个包装弃用）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `AsyncRLock` | 24 | 是 | 每次 acquire/release ~0.25µs vs `asyncio.Lock` 0.15µs **[已验证 v4]**；`_waiters` 未使用；**框架三处使用者都不需要可重入，甚至不需要锁**：`processor.py:178-204`、`memory_filter.py:117-125`、`component_registry.py:51-74` 的临界区内**没有 await**，单线程 asyncio 下本就原子 —— `Processor` 每个结果拿 3 次锁 **[已验证 阅读]** | 1.8 由各包 owner 删除这些锁；`AsyncRLock` 本身保留 |
| `.acquire` | 57 | — | 在无 Task 的上下文中 `current_task()` 为 None，若 `_owner` 也为 None 则 `None == None` → 不获取底层锁直接"重入"计数 **[推测：仅在 loop 回调中调用时触发]** | `if current is not None and current is self._owner` |
| `.release` / `__aenter__` / `__aexit__` / `.locked` | 77-104 | — | 无问题 | — |
| `AsyncLock` | 107 | 是 | `asyncio.Lock` 的纯包装，框架无人用（仅被 AsyncCondition 使用） | 弃用 → `asyncio.Lock` |
| `AsyncSemaphore` | 155 | 是 | 纯包装；`.value` 读私有 `_value`；框架无人用 | 弃用 |
| `AsyncEvent` | 207 | 是 | 纯包装；无人用 | 弃用 |
| `AsyncCondition` | 246 | 是 | **没有 `__aenter__/__aexit__`**：docstring 示例 `async with condition:` 直接 TypeError **[已验证 v3 #9]**；只能 `async with condition():` | 弃用；1.8 补上 `__aenter__/__aexit__` 以兑现文档 |
| `.wait` / `.notify` / `.notify_all` / `.__call__` | 272-289 | — | 同上 | — |

- 调用方：`filters/memory_filter.py:21,48,273`、`core/processor.py:24,76`、`core/component_registry.py:23,47`；tests 2。

### crawlo/utils/concurrency/asyncio_utils.py (80 行)
- 职责：Windows Proactor 析构补丁；`run_with_cleanup`。
- 结论：保留（小修）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `apply_windows_patches` | 17 | 是 | 在 `import crawlo` 时执行（`crawlo/__init__.py:11`），Windows 上全局 monkeypatch 标准库并安装**进程级** `warnings.filterwarnings('ignore', 'unclosed transport')` → 用户自身代码的资源泄漏警告也被吞 | 移到 `CrawlerProcess.start()` / CLI 入口，不在 import 时做 |
| `_patch_proactor_pipe_transport` / `_patch_base_subprocess_transport` | 38/56 | 否 | 无幂等保护（重复调用会层层包裹） | 设标志位 |
| `run_with_cleanup` | 74 | 是 | 就是 `asyncio.run`，名字暗示有额外清理 | 保留别名 |

- 调用方：`crawlo/__init__.py:11`、`commands/run.py:25,289,341`；tests 3。

### crawlo/utils/concurrency/process_utils.py (295 行)
- 职责：信号处理与优雅关闭、爬虫模块发现、配置合并。
- 结论：拆分——`ProcessSignalHandler` → `crawlo/crawler/_signals.py`；`SpiderDiscoveryUtils` → `crawlo/spider/discovery.py`；`SettingsUtils.merge_settings` → `crawlo/settings/`。本文件保留 re-export。可消除 2 条 import-linter 例外。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `ProcessSignalHandler` | 17 | 是 | 放在 utils 但深度访问 crawler 私有：`crawler._state`、`crawler._engine.task_manager.current_task`、`crawler._cleanup`（行 102-130），用字符串比较状态 | 移到 crawler 包，调用公开 `crawler.stop(reason=)` |
| `.__init__` | 20 | — | 在构造时创建 `asyncio.Event()`（3.10+ 无 loop 绑定问题，OK） | — |
| `.setup_signal_handlers` | 34 | — | `asyncio.get_event_loop()`（3.12 无运行循环时 DeprecationWarning）；第二次信号在 asyncio 信号回调中 `sys.exit(1)` → 抛 SystemExit 进事件循环 | `get_running_loop()` |
| `.set_crawlers` | 86 | — | 无问题 | — |
| `.graceful_shutdown` | 94 | — | 见类问题 | — |
| `SpiderDiscoveryUtils` | 135 | 是 | 属于 spider 包（`utils -> spider` 层例外的来源） | 移动 |
| `.register_spider_modules` | 139 | — | 无问题 | — |
| `.auto_discover_spider_modules` | 174 | — | 自己遍历 `sys.path` 推断目录，而不是 `importlib.util.find_spec(pkg).submodule_search_locations` / `pkgutil.iter_modules` → 命名空间包/zip/同名包错判 **[推测]** | `pkgutil.iter_modules(pkg.__path__)` |
| `SettingsUtils` | 262 | 是 | 属于 settings 包 | 移动 |
| `.merge_settings` | 266 | — | 非 SettingManager 时复制 `__dict__`；与 `crawlo/project.py:29 merge_settings` 同名不同义 | 合并到 `SettingManager.copy_with()` |

- 调用方：`crawler/_process.py:19,51,359`、`spider/resolver.py:95`。

---

## 跨文件问题

1. **两套 MySQL SQL 生成器**：`db/sql_builder.py:SQLBuilder`（MySQL 实际在用，经 `MySQLHelper` 与 `pipelines/sql/mysql.py:128`）vs `db/dialect.py:MySQLDialect`（无人用且 upsert 生成非法 SQL）。PG/SQLite 用 dialect，MySQL 用 builder，ClickHouse 两个都不用。
2. **三种池管理器、三种语义**：`MySQLConnectionPoolManager`（共享+引用计数，key 不含用户）、`MongoConnectionPoolManager`（共享，无引用计数）、`BasePoolManager`（通用引用计数，无子类）、Redis 池在 `RuntimeContext.connection_pools`（共享，无引用计数，靠 `close_all_pools`）。`core/resource_scope.py:156-330` 又分别知道每一种的内部统计格式（且读错 Mongo 键）。
3. **引用计数不对称导致 MySQL 池永不按引用计数关闭**：`MySQLHelper._get_pool`（mysql_helper.py:63）与 `MySQLExistsChecker._get_pool`（mysql_exists_checker.py:85）都 acquire 不 release；pipeline 的 release 只抵消自身那一次。实际关闭依赖 `resource_scope._force_close_all_pools`。
4. **默认值不一致**：MySQL 库名 `'crawlo'`（mysql_connection_pool.py:87, mysql_helper.py:68, mysql_exists_checker.py:54）vs `'crawlo_db'`（default_settings.py:395, pipelines/sql/mysql.py:39）；池大小 2/5、3/10、2/30 三套。
5. **两个 `ErrorClassifier`**：`crawlo/errors.py:37`（框架异常分类）vs `db/pipeline_utils.py:38`（MySQL 错误码），且后者被 Mongo 管道使用。**两个 `check_exists`**：`mysql_helper.py:549`（table, conditions）vs `mysql_exists_checker.py:145`（sql, params）。**两个 `merge_settings`**：`project.py:29` vs `process_utils.py:266`。
6. **两套错误处理**：`crawlo/errors.py` vs `utils/errors/error_handler.py`（见上）；`_resolve_runtime_context` 在 `redis/pool.py:275` 与 `errors/error_handler.py:192` 逐字复制，二者都是 `utils -> core.application` 层例外。
7. **两套 Request dict 格式**：`utils/request/request.py:request_to_dict`（checkpoint）vs `http/request.py:Request.to_dict`（队列，经 RequestSerializer）；回调恢复也有两种机制（函数路径 vs `_callback_info`），前者对 spider 方法完全失效。
8. **凭据进日志**：`redis/pool.py:174,186-189`（完整 redis_url）、`mongo_connection_pool.py:49,93-96`（完整 mongo URI 作为 pool_key/logger 名）；`RedisConfig._generate_key`/`BasePoolManager._config_key` 把密码放进缓存 key。
9. **用户参数被静默丢弃**：MySQL `**kwargs`（mysql_connection_pool.py:132 存、211-220 不传）、Mongo `**kwargs`（mongo_connection_pool.py:90 存、112-118 不传）、Redis 集群不传密码（pool.py:144-154）、共享 Redis 池忽略后来者的 kwargs（pool.py:293）。
10. **吞异常**：`stream_utils.py` 5 个函数吞全部异常；`batch_manager` 失败返回 0/{}；`create_consumer_group_safe` 无日志。
11. **死代码**：`database_connection_pool.py`、`pool_manager.py`、`batch_processor.py`、`SQLStatementType`、`list_to_tuple_str`、`_build_key_value_pairs`、`to_bytes`、`dual_stream_read`、`supports_xstream`、`get_version_str`、`get_stream_info`、`get_consumer_group_info`、`get_mongo_client`、`connection_context`、`MSGPACK_AVAILABLE`、encoding 的 w3lib 缺失分支（~130 行）、`_detect_with_w3lib` 的 GB 再验证段、`AsyncRLock._waiters`、`MySQLHelper._lock`。
12. **放错位置（导致 import-linter 例外）**：`process_utils`（→ crawler/spider/settings）、`mysql_helper` 顶层 import SettingManager、`redis/pool` 与 `errors/error_handler` 反向查 DI 容器、`request/request.py` 导入 `crawlo` 顶层。

---

## 目标设计

原则：本切片只保留"无框架依赖的纯工具"；有唯一消费者的模块搬到消费者旁边；`utils.*` 旧路径全部变成 re-export shim（frozen 要求），对无人使用的符号发 `DeprecationWarning`，2.0 删除。

1. **`crawlo/utils/redis/`（保留，瘦身）**
   - `config.py`：`RedisConfig` 改为 frozen dataclass，`to_url()` 对凭据 `quote()`，`from_url()` `unquote()`；`get_instance/create_redis_config/redis_url_to_config` 弃用（返回新实例，不再缓存）。
   - `pool.py`：一个 `RedisConnectionPool`，单机用 `ConnectionPool.from_url`，集群用 `RedisCluster.from_url(first_node_url, startup_nodes=...)`（继承认证/SSL）；日志脱敏（`redact_url()`）；共享池注册表 `RedisPoolRegistry` 由 `core` 构造并通过参数传入 → 删除 `_resolve_runtime_context` 及其层例外。`get_redis_pool()` 保留签名，key 包含 `decode_responses/max_connections`。`CrawloRedisManager/get_isolated_redis_pool/get_redis_manager/connection_context` 弃用；`GlobalRedisManager` 删除（内部）。
   - `keys.py`：`RedisKeyManager` 在构造/`set_spider_name` 时一次性生成并缓存所有键；校验只做一次。组件表单一来源（含 cluster 的 registry/progress/rate/control/seed）。`RedisKeyValidator` 与报告函数弃用（如需要移到 `commands/`）。
   - `stream_utils.py` → `crawlo/queue/backends/_stream_utils.py`（不在 api-surface，旧路径 shim 一个版本即可），只吞 timeout，其余上抛。
2. **`crawlo/pipelines/sql/_db/`（新，属于 `database` extra）**
   - `pool_registry.py`：一个 `PoolRegistry[K]`（引用计数 + `PoolLease` 对象：`lease = await registry.acquire(cfg)`；`await lease.release()`），key = `(driver, host, port, db, user)`；MySQL/Mongo 各写一个 30 行 factory。替代 `MySQLConnectionPoolManager`/`MongoConnectionPoolManager`/`BasePoolManager` 的实现；旧类保留为薄 shim（`get_pool` 内部 acquire 并记录 lease，`release_pool` 按 key 释放），行为兼容。
   - `dialect.py`：唯一 SQL 生成；`MySQLDialect` 吸收 `SQLBuilder` 的 batch/alias 逻辑（`MYSQL_UPSERT_ALIAS` 开关，默认 True 保持 1.7 行为）；`SQLBuilder` 变为委托 `MySQLDialect` 的 shim。
   - `mysql_errors.py`：`MySQLErrorClassifier`（`pipeline_utils.ErrorClassifier` 别名保留）。
   - `MySQLHelper(settings=None, *, pool=None)`：管道注入自己的 pool；独立使用时提供 `aclose()` 释放 lease。`MySQLExistsChecker` 缓存 lease、`close()` 释放。
   - `crawlo.utils.db` 保持全部 frozen 名字的 re-export；驱动在首次使用时才导入。
3. **`crawlo/http/`**：`_encoding.py`（新 `EncodingDetector`：BOM → header → meta → utf-8 → chardet（仅 text-like content-type）→ 默认；单一内容检测函数；"gb18030 安全阀"仅在 chardet 给出单字节西欧编码时生效）；`Response.encoding` 改为惰性缓存属性（显式设置仍可覆盖）。`_helpers.py` 接收 `response_helper`。`Request.to_dict/from_dict(data, spider=None)` 成为唯一序列化格式（增加 `dont_filter/priority/cookies/...`，回调按 `_callback_info` 方法名恢复）；`utils.request.request_to_dict/from_dict` 与 `RequestSerializer` 变为委托它的 shim（读取时兼容旧 `_callback` 字段格式）。
4. **`crawlo/utils/request/fingerprint.py`**：保留；`FingerprintGenerator.request_fingerprint` 增加 `include_headers`；数据指纹稳定化放在开关 `ITEM_FINGERPRINT_V2`（默认 False，2.0 翻转）后。
5. **错误处理**：只保留 `crawlo/errors.py`。`ErrorHandler/handle_exception` 弃用（1.8 `handle_exception` 至少改为 `raise ... from e`）；框架 6 个内部调用改为 `logger.error/exception`；删除 DI 注册与 `_get_global_error_handler`。
6. **并发**：`AsyncRLock` 保留（修 None-task 分支）；`AsyncLock/AsyncSemaphore/AsyncEvent/AsyncCondition` 弃用（`AsyncCondition` 补 `__aenter__`）。`process_utils` 三个类迁出到 crawler/spider/settings，旧路径 re-export。`apply_windows_patches` 从 import 时移到进程入口，保留函数。
7. **batch**：整体弃用（`batch_processor.py` 直接删除或 1 版本 shim），2.0 删除。
8. 结果：本切片的 import-linter 例外从 7 条降到 0；`utils/` 内这 7 个子包从 6.4k 行降到约 2.5k（大头是 encoding −450、batch −500、db 搬走 −2.1k、errors −300、死代码）。

兼容 shim 清单：`crawlo.utils.db.*`、`crawlo.utils.redis.stream_utils`、`crawlo.utils.request.response_helper`、`crawlo.utils.encoding.*`、`crawlo.utils.concurrency.process_utils`、`crawlo.utils.batch.*`、`crawlo.utils.errors.*` —— 全部为 re-export，后者三类附 DeprecationWarning。

---

## 工作项

| ID | 内容 | 涉及文件 | 风险 | 工作量 | 兼容策略 | 验证 |
|---|---|---|---|---|---|---|
| UA-01 | 修 Redis URL 凭据编码/解码 | redis/config.py | 低 | S | 纯 bug 修复 | 单测：含 `@/:#` 的密码往返 |
| UA-02 | 修 Redis 集群：节点解析 + 透传认证/SSL；日志脱敏 | redis/pool.py | 中 | M | 行为修复；非集群路径不变 | 单测 `_parse_cluster_nodes`；fakeredis/真实集群冒烟 |
| UA-03 | 修 `request_from_dict` 回调恢复（按 `_callback_info`/方法名），不修改入参 dict，`_class` 白名单 | request/request.py, checkpoint/manager.py | 中 | S | 读取旧格式兼容 | 用本文 v3 #8 场景写单测；checkpoint 续爬 e2e |
| UA-04 | 修 encoding 安全阀误判 + 删除空操作 GB 再验证 + 删除 w3lib 缺失分支 + 合并两个内容检测函数 | encoding/encoding_detector.py | 中（检测结果会变） | M | 新增 `ENCODING_GB18030_SAFETY_VALVE='legacy'|'strict'` 开关，默认 strict？（需维护者定；若要零行为变化则默认 legacy） | 语料测试：中/日/韩/俄/西欧无声明页面；v2 脚本 |
| UA-05 | `Response.encoding` 惰性化；非 text 类型跳过 chardet | http/response.py, encoding | 低 | S | 属性名不变 | 基准：二进制响应构造耗时；现有 response 测试 |
| UA-06 | MySQL 引用计数修复：Helper 接受注入 pool / `aclose()`；ExistsChecker 缓存池并在 close 释放；get_pool 失败回滚 ref | db/mysql_helper.py, db/mysql_exists_checker.py, db/mysql_connection_pool.py, pipelines/sql/mysql.py | 中 | M | 公开签名不变（新增可选参数） | v3 #10 场景断言 ref 归零；多爬虫共享池测试 |
| UA-07 | MySQL 池 key 加入 user；透传 kwargs 至 asyncmy；Mongo 透传 kwargs、修统计键、脱敏 | db/mysql_connection_pool.py, db/mongo_connection_pool.py, core/resource_scope.py | 中（同库多账号用户会得到独立池） | S | 行为修复 | v3 #11/#12 |
| UA-08 | 修 `MySQLDialect`/`PostgreSQLDialect` upsert 生成；`SQLBuilder` 委托方言；`MYSQL_UPSERT_ALIAS` 开关（默认 True） | db/dialect.py, db/sql_builder.py | 中 | M | 默认输出与 1.7 SQLBuilder 逐字相同（加快照测试） | SQL 快照测试；PG 空 update_cols → DO NOTHING |
| UA-09 | `make_batch` 非 dict 先过滤；format_value 失败抛错 | db/sql_builder.py | 低 | S | — | 单测 |
| UA-10 | 统一池注册表 `PoolRegistry` + `PoolLease`，旧管理器改 shim；`BasePoolManager` 弃用；删 `database_connection_pool.py` | db/*, pipelines/sql/*, pipelines/doc/mongo.py, core/resource_scope.py | 高 | L | 旧类保留为 shim | 全部 db 管道测试 + resource_scope 测试 |
| UA-11 | db 子包迁到 `pipelines/sql/_db/`，`utils.db` re-export，驱动延迟导入 | db/*, pipelines/* | 中 | M | re-export | lint-imports；`python -X importtime` |
| UA-12 | `RedisKeyManager` 键缓存 + 组件表单一来源；修 `extract_spider_name_from_key`/`get_key_info`；校验器与报告函数弃用 | redis/keys.py | 低 | S | 返回值不变 | 现有 keys 测试 + 新增 dedup/stream 键用例 |
| UA-13 | Redis 共享池注册表由 core 注入，删除 `_resolve_runtime_context` 两份副本；`CrawloRedisManager/get_isolated_redis_pool/get_redis_manager/connection_context` 弃用 | redis/pool.py, errors/error_handler.py, core/application.py, core/resource_scope.py | 中 | M | 弃用警告 | lint-imports 例外 -2；多 `asyncio.run` 测试 |
| UA-14 | `stream_utils` 迁到 queue/backends，异常只吞 timeout；删除 `dual_stream_read` 等无人用函数 | redis/stream_utils.py, queue/backends/redis_stream.py | 中（错误现在会上抛） | S | 旧路径 shim | 断开 Redis 时消费者应报错而非空转 |
| UA-15 | 弃用 `ErrorHandler/handle_exception`（`handle_exception` 先改 `from e`）；框架内部 6 处换成 logger；去掉 DI 注册 | errors/*, queue/*, core/scheduling/task_scheduler.py, extensions/monitor/performance_monitor.py, redis/pool.py, core/application.py | 低 | M | DeprecationWarning | lint-imports 例外 -1；grep 无内部使用 |
| UA-16 | `RequestSerializer` 简化（删 MSGPACK_AVAILABLE、去 per-call f-string 日志）；与 `Request.to_dict/from_dict` 合并回调恢复 | request/request_serializer.py, http/request.py | 低 | S | 参数保留 | 队列往返测试 |
| UA-17 | `process_utils` 拆分到 crawler/spider/settings，`ProcessSignalHandler` 改用公开 crawler API，`get_running_loop()` | concurrency/process_utils.py, crawler/_process.py, spider/resolver.py | 中 | M | re-export | lint-imports 例外 -2；Ctrl+C e2e |
| UA-18 | `AsyncRLock` 修 None-task；`AsyncCondition` 补 `__aenter__`；其余包装弃用；（交给 core/filters owner）删除无 await 临界区的锁 | concurrency/async_lock.py (+ processor/memory_filter/component_registry) | 低 | S | — | v3 #9；吞吐基准 |
| UA-19 | `apply_windows_patches` 移到进程入口并幂等 | concurrency/asyncio_utils.py, crawlo/__init__.py, crawler/_process.py, commands/run.py | 低 | S | 函数保留 | Windows CI |
| UA-20 | batch 子包弃用；`batch_processor.py` 删除；去掉 `import aioredis` | batch/* | 低 | S | DeprecationWarning | 导入不再触发 aioredis |
| UA-21 | 数据指纹稳定化（嵌套结构 sort_keys）放开关后；`FingerprintGenerator.request_fingerprint` 加 `include_headers` | request/fingerprint.py | 中（指纹值变化） | S | `ITEM_FINGERPRINT_V2` 默认关 | 单测 |
| UA-22 | 统一 MySQL 默认值（库名/池大小只从 settings 读） | db/*, pipelines/sql/mysql.py | 低 | S | 仅影响未提供 settings 的独立用法；记 CHANGELOG | 单测 |

推荐顺序：先修 bug（UA-01/02/03/06/07/08/09/04），再瘦身（UA-05/12/14/15/16/18/20），最后结构迁移（UA-10/11/13/17/19）。

---

## 发现的 bug

| # | 位置 | 现象与失败场景 | 复现 |
|---|---|---|---|
| B1 | `utils/request/request.py:274-309` | `request_from_dict` 对任何 spider 方法回调都抛 ValueError（存 `mod.Class.method`，取时把 `mod.Class` 当模块导入）；即使能解析，`spider_method is func` 也永远 False，返回未绑定函数。checkpoint 恢复因此总是落入 `checkpoint/manager.py:407-408` 的手工兜底 | **已复现**（v3 #8） |
| B2 | `utils/request/request.py:229-249` | `request_from_dict` 对入参 dict 执行 `pop`，调用方重试/复用该 dict 时丢失 `_class/_callback/body` | **已复现**（v3 #8b） |
| B3 | `utils/redis/config.py:173-221,122-170` | 密码含 `@ / : #` 时 `generate_redis_url` 生成错误 URL（`p@ss/w:rd` → 密码 `p`、host `ss`）；`from_url` 不 unquote → `%40` 原样作为密码。框架经 `RedisConfig(...).to_url()` 建连（filters/aioredis_filter.py、pipelines/dedup/redis.py）→ 认证失败或连错主机 | **已复现**（v1 #4/#4b） |
| B4 | `utils/redis/pool.py:100-124,144-154` | 集群：URL 中的 `:pw@` 进入 host，`/db` 使最后节点被丢弃，`redis-cluster://` 不剥离；且集群客户端完全不带密码/用户名/SSL → 带认证集群无法连接 | **已复现**（v1 #7/#7b/#7c，未连真实集群） |
| B5 | `utils/encoding/encoding_detector.py:479-490,535-545` | 无 charset 声明的韩文(EUC-KR/CP949)、日文(Shift_JIS)页面被判为 `gb18030`（乱码），因为"GB 安全阀"覆盖了 chardet 的正确结果；俄文 cp1251 被判为 cp1252 | **已复现**（v2） |
| B6 | `utils/db/mysql_exists_checker.py:81-85` | 每次 `exists()/count()/batch_exists()` 都 `get_mysql_pool` → 引用计数 +1，`close()` 不释放；共享池永远不会按引用计数关闭 | **已复现**（v3 #10，伪造池） |
| B7 | `utils/db/mysql_helper.py:55-73` + `pipelines/sql/mysql.py:43,65,87` | MySQLPipeline 中 helper 再 acquire 一次共享池却从不释放 → 管道 release 后 ref 仍为 1，池仅靠强制关闭回收 | **已复现**（v3 #10b，ref 计数层面） |
| B8 | `utils/db/mysql_connection_pool.py:113-114` | 共享池 key 不含 user/password：同主机同库两个不同账号拿到同一个池，第二方以第一方身份执行 SQL（权限/审计错误） | **已复现**（v3 #11） |
| B9 | `utils/db/mysql_connection_pool.py:132,211-220`；`mongo_connection_pool.py:90,112-118` | 用户传入的额外连接参数（charset、ssl、replicaSet 等）被保存但从不传给驱动 | 已验证（阅读） |
| B10 | `utils/db/dialect.py:82-85,123-132` | `MySQLDialect.build_upsert` 生成 `ON DUPLICATE KEY UPDATE \`b\` = EXCLUDED.\`b\``（MySQL 非法） | **已复现**（v1 #1，未在 MySQL 执行） |
| B11 | `utils/db/dialect.py:82-86` + `pipelines/sql/postgresql.py:126-131` | PG 配了 `PG_CONFLICT_COLUMNS` 但未配 `PG_UPDATE_COLUMNS`（默认 `()`）且未开 insert_ignore → 生成 `... DO UPDATE SET `（非法 SQL），每次插入失败 | **已复现** SQL 生成（v1 #1b），未在 PG 执行 |
| B12 | `utils/db/sql_builder.py:194,202` | `make_batch` 含非 dict 元素时在 `.keys()` 处 AttributeError，"跳过非字典"分支是死代码 | **已复现**（v1 #3） |
| B13 | `utils/db/mongo_connection_pool.py:153` vs `core/resource_scope.py:175-176` | 统计返回 `total_pools`，resource_scope 读 `total_clients` → Mongo 池/客户端数永远报 0 | **已复现**（v3 #12） |
| B14 | `utils/redis/pool.py:174,186-189`；`utils/db/mongo_connection_pool.py:49,93-96` | 含密码的完整 Redis URL / Mongo URI 写入 INFO/WARNING 日志 | 已验证（阅读） |
| B15 | `utils/redis/keys.py:144`、`:260` | `extract_spider_name_from_key('crawlo:P:dedup:request')` 返回 `'dedup'`；`get_key_info` 把 stream 键的 spider 当成 component | **已复现**（v1 #5/#5b） |
| B16 | `utils/errors/error_handler.py:259-265,288-294` | `handle_exception` 把原异常替换成 `DetailedException` 且无 `__cause__` → 调用方 `except KeyError` 失效、原始 traceback 丢失 | **已复现**（v3 #13） |
| B17 | `utils/concurrency/async_lock.py:246-289` | `AsyncCondition` 不支持 `async with condition:`（docstring 用法）→ TypeError | **已复现**（v3 #9） |
| B18 | `utils/batch/batch_manager.py:279-281` | `process_in_batches(items, f, extra)` 的额外位置参数被当作 `batch_size` → TypeError；`process_batch` 把失败变成 `None` 留在结果中 | **已复现**（v3 #14/#14b） |
| B19 | `utils/redis/stream_utils.py:151-174` | `stream_read` 吞掉 ConnectionError/NOGROUP 等所有异常并返回 None，Redis 故障表现为"队列空" | 已验证吞异常（阅读）；"导致提前完成"为推测 |
| B20 | `utils/request/request_serializer.py:11-14` | `MSGPACK_AVAILABLE` 的 try 块里没有 import，恒为 True | **已复现**（v3 #15），影响小 |
| B21 | `utils/db/sql_builder.py:126,223` | 默认 `AS \`excluded\`` 别名语法需要 MySQL ≥ 8.0.19；MySQL 5.7/MariaDB 用户配置 `MYSQL_UPDATE_COLUMNS` 即语法错误，无开关 | 推测（未连数据库；语法版本要求为已知事实） |
| B22 | `utils/request/fingerprint.py:44-47` | 嵌套 dict 键顺序不同 → 同一数据项指纹不同 → item 去重漏判 | **已复现**（v4） |
| B23 | `utils/concurrency/async_lock.py:64-69` | `current_task()` 为 None 且锁空闲时，跳过底层锁直接计数"重入" | 推测（仅在非 Task 回调中调用时出现） |
| B24 | `utils/db/mysql_connection_pool.py:62` 等类级 `asyncio.Lock()` | 跨多个 `asyncio.run` 且发生争用时可能抛 "bound to a different event loop" | 推测 |
