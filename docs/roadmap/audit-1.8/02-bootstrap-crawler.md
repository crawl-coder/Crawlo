# 启动、注册与进程层 审计

> 范围: `crawlo/core/application.py`, `core/initialization/*`, `core/config/*`, `core/factories.py`, `core/component_{registry,utils,base}.py`, `core/singleton.py`, `core/interfaces.py`, `core/resource_scope.py`, `core/__init__.py`, `crawlo/crawler/*`, 顶层 `project.py plugin.py __init__.py cli.py constants.py crawler.py framework.py crawler_process.py container.py __version__.py`。
> 所有文件均已完整阅读。复现脚本在 本地验证脚本（未入库），测试项目在 本地验证脚本（未入库）（crawlo.cfg + settings.py，设了 `PROJECT_NAME=myproj, CONCURRENCY=5, LOG_LEVEL=WARNING, FILTER_CLASS=myproj.custom.MyFilter`）。标注说明:【已验证】= 读过代码路径并/或跑过脚本;【推测】= 只读过代码。

## 包职责与现状概览

LOC 合计 6164（slice 内）。主要部分:

| 区块 | 文件 | LOC | 实际做的事 |
|---|---|---|---|
| 全局状态 | core/application.py | 771 | `ApplicationContext`（3 个子上下文、约 30 个字段）+ 模块级单例 `_global_context` + DI `Container`/`default_container`/`@inject` + 23 个 initialization 符号的懒 re-export |
| 初始化 | core/initialization/ (7 文件) | 1171 | `CoreInitializer`（SingletonMeta）按 6 个"阶段"运行 5 个 initializer，**每个阶段起一个线程**并带超时；实际有用的只有 2 件事: 配置日志 + 调 `project._load_project_settings` |
| 配置 | core/config/ (6 文件) | 719 | `CrawloConfig` 字典构建器（standalone/distributed/auto/from_env）+ `ConfigValidator` + 6 个兼容函数；`_old_factories.py` 导入即报错 |
| 组件注册 | core/factories.py, component_{registry,utils,base}.py | 613 | 基于字符串名字的 `ComponentRegistry`，只登记 5 个组件（engine/scheduler/stats/subscriber/extension_manager），由 `Crawler` 调用 `registry.create('engine', crawler=self)` |
| 工具 | singleton.py, interfaces.py, resource_scope.py | 720 | 单例元类；未使用的 `IScheduler`；ResourceScope（只有 `WeakBound` 被使用） |
| 进程层 | crawler/_crawler.py, _process.py, _framework.py, __init__.py | 1121 | `Crawler`（单爬虫生命周期）、`CrawlerProcess`（多爬虫 + 信号处理）、`CrawloFramework`（门面 + 全局单例）|
| 项目加载 | project.py | 446 | 找项目根目录、读 crawlo.cfg、加载 settings 模块、套用 RUN_MODE、合并运行时配置；另外混进了 `common_call`/`merge_settings`/`load_class` 这些无关工具 |
| 插件 | plugin.py | 155 | 3 个模块级 dict（middleware/pipeline/extension 短名 → 类）|
| 兼容 shim | crawler.py, framework.py, crawler_process.py, container.py | 122 | 旧路径重定向 |
| 其它 | __init__.py, cli.py, constants.py, __version__.py | 238 | 懒导出、argparse 分发、常量 |

### 初始化入口一览【已验证】

真正会触发 `CoreInitializer().initialize()` 的调用点（`grep "initialize_framework(" crawlo`）:

1. `crawlo/__init__.py:91-94` `crawlo.initialize_framework(custom_settings)` —— 把 dict **按位置**传给 `settings` 参数（见 BUG-1）
2. `crawlo/core/initialization/__init__.py:55` / `core/application.py` 懒导出（同一个函数）
3. `crawlo/project.py:428-446` `get_settings(custom_settings)` —— 同样按位置传 dict（BUG-1）
4. `crawlo/crawler/_framework.py:47` `CrawloFramework.__init__` → `initialize_framework(config)`，dict 按位置传（BUG-1/BUG-2）
5. `crawlo/crawler/_process.py:37` `CrawlerProcess.__init__` → `settings or initialize_framework()`
6. `crawlo/crawler/_crawler.py:128` `Crawler._ensure_framework_ready` → `initialize_framework(settings, **custom)`
7. `crawlo/commands/run.py:214`、`commands/shell.py:44`
8. 间接: `extensions/notifications/core/handlers.py:40`、`notifications/utils/config_loader.py:186`、`commands/scheduler.py:336,354` 调 `project.get_settings()`

另外还有 **3 套独立的"找项目根目录 + import settings"实现**，它们不经过 initialize_framework:
- `project._find_project_root` (project.py:165) —— 先 `os.walk` 向**下**遍历整个 cwd 子树，再向上找
- `CrawloFramework._find_project_root/_load_project_config` (_framework.py:58-100) —— 只向上找
- `LoggingInitializer._load_project_config` (built_in.py:105-136) —— 只向上找，再 import 一次 settings 模块
- 还有 `commands/run.py:158-194` 自己读 cfg、自己改 sys.path、自己 import 项目包

### `CrawlerProcess().crawl(Spider)` 的执行顺序【已验证】

```
import crawlo                       → 只做 Windows 补丁 + PEP 562 懒导出（无 ctx）
CrawlerProcess()                    (_process.py:31)
 ├─ initialize_framework()          (_process.py:37)
 │   └─ CoreInitializer()  [SingletonMeta, 首次:]
 │        validate_phase_dependencies(); register_built_in_initializers()
 │          └─ get_global_registry() → _resolve_registry_context() → get_global_context()
 │               → 首次创建 ApplicationContext → __post_init__ → _bind_to_container()
 │               → _notify_context_ready → _SpiderRegistryProxy 把 import 期 fallback 并入 ctx
 │   └─ initialize():  若 _is_ready 直接返回缓存的 settings（忽略本次参数）
 │        对 PHASE_DEFINITIONS 中每个已注册阶段: 起 daemon 线程执行, join(timeout)
 │          LOGGING      : 读 custom/settings/再 import 一次项目 settings → configure_logging
 │          SETTINGS     : project._load_project_settings(custom)
 │                           _find_project_root (os.walk 下行 + 上行) → crawlo.cfg → sys.path.insert
 │                           SettingManager().set_settings(module)
 │                           RUN_MODE → CrawloConfig.{standalone|distributed|auto}()（auto 会同步 ping Redis 1.5s）
 │                           _update_queue_related_settings（auto 再同步 ping 一次 Redis 2s）
 │                           覆盖 QUEUE_TYPE/FILTER_CLASS/DEFAULT_DEDUP_PIPELINE（无视用户值）, 其余仅补缺
 │                           update_attributes(custom)
 │          CORE_COMPONENTS : 什么都不做（只打一条 debug）
 │          EXTENSIONS   : 对 EXTENSIONS 中每个类 cls() 无参实例化 → 全部 TypeError → 记 warning 丢弃
 │          FRAMEWORK_STARTUP_LOG : 再 configure_logging(settings) 一次, 打 "Crawlo Framework Started"
 │        失败 → _fallback_initialization: 原样返回传入的 settings（可能是 dict）
 ├─ MAX_RUNNING_SPIDERS → asyncio.Semaphore; ProcessSignalHandler(); Windows 补丁
 └─ SPIDER_MODULES → SpiderDiscoveryUtils.register_spider_modules（import + 目录扫描）
await process.crawl(Spider)         (_process.py:141)
 ├─ setup_signal_handlers()  → loop.add_signal_handler / signal.signal（进程全局）
 └─ _crawl_single
     ├─ SpiderResolver.resolve_spider_class
     ├─ _merge_settings: 进程 settings < Spider.custom_settings < crawl(settings=)
     │     SettingsUtils.merge_settings → 新 SettingManager（没有 custom 时直接复用进程那份同一对象）
     ├─ Crawler(spider_cls, merged)
     │     ResourceManager(); _ensure_framework_ready()（已 ready 则跳过）; validate_settings()
     ├─ async with semaphore: create_task(crawler.crawl()) 与 shutdown_event.wait() 竞速
     │     crawler.crawl → _lifecycle_manager → _initialize_components:
     │         get_component_registry()（core/factories 版本: 首次 register_crawler_components）
     │         registry.create('subscriber') / Spider() / create('engine') / create('stats') / create('extension_manager')
     │       → _run_crawler → engine.start_spider(spider)
     │       → finally _cleanup: ResourceManager.cleanup_all（engine.close）→ stats.close_spider → STATS_RECORD_DIR 落盘
     │                           → notify(SPIDER_CLOSED) → 把所有字段置 None
     ├─ _graceful_shutdown()  ← 对 self._crawlers 中所有"非关闭态"爬虫调用 _cleanup('shutdown')（BUG-5）
     └─ _cleanup_crawler（crawler 不会从 _crawlers 移除，BUG-6）
```

### `crawlo run <name>` 的执行顺序【已验证】

`cli.main` (cli.py:11) → `commands/run.main(args)`:
1. 手工解析 `--json/--no-stats/--log-level/--concurrency/--fresh...`（run.py:124-154）
2. `_find_project_root()`，`sys.path.insert`，`read_crawlo_cfg`，`import_module(project_package)`（run.py:158-202）
3. `initialize_framework(custom_settings or None)`（run.py:214）——**带任何 CLI 参数时会走 BUG-1，项目 settings 全部丢失**
4. `settings['STATS_RECORD_DIR'] = ...`（直接改全局缓存的那份 settings）
5. CheckpointManager 清理、`check_redis_connection`（又一次 `asyncio.run`）
6. `CrawlerProcess(settings=settings, spider_modules=...)` → 同上
7. `run_with_cleanup(process.crawl(name))`

## 逐文件审计

### crawlo/core/application.py (771 行)
- 职责: 全局 `ApplicationContext` 单例 + DI 容器 + initialization 懒 re-export。
- 结论: **重写**（拆分为 `Application`（显式传递）+ 删除 DI 容器；旧名字保留为转发 shim 直到 2.0）。理由: 同一份状态同时存在 `_global_context` 和 `default_container` 两处，二者会不一致（BUG-3/BUG-4）；`@inject` 在整个仓库没有生产使用者；约 30 个字段里大部分是 notifications 扩展的私有懒单例，不属于核心。
- 逐个类/函数/方法:

| 符号 | 行 | 是否公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| 模块 docstring | 1-19 | - | 声称"所有旧字段名通过 @property 委托"——实际上一个委托 property 都没有（grep `ctx\.notifier`、`ctx\.spider_registry` 在 crawlo/ 只有 `nctx.`/`registries.` 形式）| 修正文档 |
| `_INITIALIZATION_RE_EXPORTS` / `__getattr__` | 78-118 | 是（`from crawlo.core.application import initialize_framework` 在 run.py、_crawler.py、_process.py、_framework.py 中使用）| 让 core.application 同时是两个包的门面；`globals()[name]=value` 缓存会改变 `_bind_to_container` 里裸名查找的行为（见 BUG-7）| 保留 re-export 作为兼容；新代码从 `crawlo.core.initialization` 导入 |
| `RegistryContext` | 121-130 | 半公开（tests 用）| `spider_registry` / `component_registry` / `initializer_registry` / `job_registry` / `framework` / `components_registered` 共 6 个字段，其中 `components_registered` 是 factories 的私有标志 | 并入 `Application`：`spiders`、`components`；去掉 `framework` 和标志位 |
| `NotificationContext` | 133-150 | 否 | 15 个字段全是 notifications 扩展的懒单例 + 3 把 threading.Lock | 移到 `crawlo.extensions.notifications` 自己的模块级 state（或挂在 extension 实例上）；core 不应知道 DingTalk/飞书 |
| `RuntimeContext` | 153-170 | 否 | 混合 error handler、monitor、MCP fetcher、redis manager、pool、resources、crawlers、initializer；`crawlers` 字段 grep 无写入者（只在 cleanup 中 clear）| 只保留真正进程级的资源（redis/db pool 注册表），其余移走 |
| `ApplicationContext` | 173-184 | 是（api-surface §3.2 frozen）| 只是 3 个子 dataclass 的组合 | 保留类名，内部改为新 `Application` 的兼容视图 |
| `ApplicationContext.__post_init__` | 186-197 | - | **构造即副作用**: 每构造一个 ctx 就把它注册进全局 `default_container`，覆盖前一个（BUG-4，已验证）| 构造函数无副作用 |
| `_bind_to_container` | 199-291 | - | 约 90 行 try/import/register；构造时大部分字段为 None，所以实际只注册 4 个子上下文；第 269、283 行裸名 `CoreInitializer`/`InitializerRegistry` 只在 TYPE_CHECKING 中导入，会 NameError 并被吞（BUG-7）| 删除 |
| `_rebind_channel` | 297-315 | - | 只被 `_bind_to_container` 调用，且构造时 channel 总是 None → 实际不执行 | 删除 |
| `_unbind_from_container` | 317-319 | - | 只清 REQUEST bucket；没有任何东西注册过 REQUEST 作用域（grep `register_request_factory` 只在 tests）| 删除 |
| `register_spider/get_spider/unregister_spider` | 323-338 | 是（frozen）| 与 `crawlo.spider.registry` 的 proxy 是两套入口写同一 dict；`register_spider` 重名抛 ValueError，而 SpiderMeta 路径是覆盖 + warning，语义不一致 | 保留签名，转发到 `crawlo.spider.registry`（统一语义）|
| `add_resource/remove_resource` | 342-351 | 是（frozen）| 无问题（`remove_resource` 先 `in` 再 `discard` 冗余）| 保留 |
| `cleanup` | 353-386 | 是（frozen）| CancelledError 时 `break` 会跳过剩余资源；duck-typing close/cleanup 可以接受 | 保留；CancelledError 后继续清剩余再 re-raise |
| `_global_context` / `_context_lock` | 391-392 | 否 | 进程级单例，阻碍多实例（见跨文件问题）| 由 `Application` 实例取代；保留 `get_global_context()` 返回"默认 Application" |
| `register_context_ready_callback` / `_notify_context_ready` | 400-428 | 否（唯一使用方 spider/registry.py:63）| 只为了把 import 期 spider fallback 同步到 ctx；回调列表永不清理 | spider 注册表改为进程级 dict（类注册本来就是进程级），删除回调机制 |
| `get_global_context` | 431-453 | 是（27 个 crawlo 文件使用）| 无锁快速路径 OK；`create_if_missing` 参数只为 spider proxy 存在 | 保留为兼容入口，返回默认 Application 的兼容视图 |
| `reset_global_context` | 456-476 | 测试用 | **不清 `default_container`** → 旧 ComponentRegistry 存活且被重复注册 factory（BUG-3，已验证）；调用 `CoreInitializer().reset()` 但不清 initializer registry | 1.8: 同时 `default_container.clear()`；之后由"新建 Application"取代 |
| `set_global_context` | 479-485 | 测试用 | 同上，container 中绑定的是"最后构造的 ctx"而不是被 set 的 ctx（若 ctx 是之前构造的）| 同上 |
| `create_context` | 488-492 | 是（__all__）| `async def` 却没有 await；crawlo/ 内无调用方（grep 命中的是 playwright 的同名方法）| 弃用 |
| `Scope` | 502-507 | 是（__all__ + 经 crawlo.container 导出）| REQUEST 作用域无人使用 | 弃用 |
| `_Registration` | 510-519 | 否 | - | 随 Container 删除 |
| `ContainerResolutionError` | 522-541 | 是（__all__）| 每次构造都 `traceback.format_stack()`；当前只会在显式 resolve 未注册类型时出现 | 随 Container 弃用 |
| `Container` 及其 `register_instance/register_singleton/register_transient/register_request_factory/resolve/is_registered/registered_types/clear/diagnostic_snapshot` | 544-687 | 是（__all__；docs 视 `crawlo.container` 为 deprecated）| 自研 DI 容器，生产代码只用 `register_instance`/`is_registered`/`resolve` 来当一个"类型→实例"的全局 dict；与 ctx 字段形成双写 | 1.8 弃用（保留可用），新代码不再写入；2.0 删除 |
| `default_container` | 694 | 是 | 25 个文件通过它"优先解析"，失败再回退 ctx —— 双数据源 | 同上 |
| `inject` | 701-748 | 是（__all__）| crawlo/ 内无 `@inject` 使用（grep 只有 docstring 和 tests）；`bound.apply_defaults()` 后带默认值的参数永远不会被注入 | 弃用 |
| `_safe_type_hints` | 758-771 | 否 | - | 随 inject 删除 |
- 调用方: `get_global_context`/`default_container` 被 27/25 个 crawlo 文件使用（extensions/notifications ×12、monitor ×2、mcp ×2、utils/redis/pool、utils/resource_manager、utils/errors/error_handler、queue/backends/redis_priority、spider/registry、commands/registry、core/* 4 个），tests 6 个文件。import-linter 存量例外中有 **17 条**是 `* -> crawlo.core.application`（pyproject.toml 91-160 段）——这是"零 import-linter 例外"目标里最大的一块。

### crawlo/core/initialization/__init__.py (106 行)
- 职责: re-export + `initialize_framework/is_framework_ready/get_framework_context`。
- 结论: **保留**（作为兼容门面），实现改为委托给新的 `bootstrap.load_settings()` / `Application`。
| 符号 | 行 | 公开 | 问题 | 更好的方案 |
|---|---|---|---|---|
| `initialize_framework` | 55-57 | 是（frozen）| 签名 `(settings=None, **kwargs)`，而 `crawlo.initialize_framework(custom_settings)`、`project.get_settings(custom_settings)`、`run.py`、`CrawloFramework` 都把 **custom dict 按位置**传进来（BUG-1）| 1.8: 第一个参数若是 `dict`（非 SettingManager）就当作 custom_settings 处理（修复 BUG-1，无破坏）；内部转发到 `load_settings()` |
| `is_framework_ready` | 60-62 | 是 | 唯一调用方 `_crawler.py:116` | 保留 |
| `get_framework_context` | 65-67 | 是 | 返回 InitializationContext；crawlo/ 内无调用方 | 保留（返回只读结果）|
- 调用方: 见"初始化入口一览"。

### crawlo/core/initialization/built_in.py (335 行)
- 职责: 5 个内置 initializer。
- 结论: **重写**为两个普通函数 `configure_logging_from(settings)` + `load_settings(...)`；类名保留（api-surface 标 internal，可以直接改内部）。
| 符号 | 行 | 公开 | 问题 | 更好的方案 |
|---|---|---|---|---|
| `LoggingInitializer.initialize` | 32-61 | internal | 在 SETTINGS 之前配置日志，所以要**再 import 一次项目 settings**（`_load_project_config`）；之后 FrameworkStartupLogger 又配置一次 | settings 加载完后只配置一次日志 |
| `LoggingInitializer._get_log_config` | 63-76 | internal | 来源顺序 custom > settings > project；只要某来源里有任一 `LOG_` 键就整份用它（例如 custom 只有 `LOG_LEVEL` 时项目的 `LOG_FILE` 被忽略）【推测】| 从合并后的 settings 读 |
| `LoggingInitializer._create_log_config_from_source` | 78-103 | internal | 无问题（LOG_FILE 非 str 过滤合理）| 移到 logging 包 |
| `LoggingInitializer._load_project_config` | 105-136 | internal | 第 3 套项目根查找；吞掉全部异常 | 删除 |
| `SettingsInitializer.initialize` | 145-172 | internal | `context.settings` 若是 dict → `settings.update_attributes` AttributeError（BUG-1 根因, built_in.py:154）；若是 SettingManager → 用项目配置**覆盖**调用方传入对象（调用方的值反而低于项目值，除非也作为 kwargs 传）| `load_settings(base: SettingManager|dict|None, overrides)` 清晰定义优先级 |
| `CoreComponentsInitializer.initialize` | 181-200 | internal | 空操作（只打一条 debug）| 删除阶段 |
| `CoreComponentsInitializer._get_spider_module_initializer_config` / `_get_custom_downloader_path` | 202-217 | internal | 无调用方（grep）| 删除 |
| `ExtensionsInitializer.initialize/_initialize_extensions` | 226-268 | internal | 对 EXTENSIONS 中每个类 `cls()` **无参实例化**——内置扩展都需要 crawler，**全部失败**并记 warning，结果 `shared_data['extensions']` 永远为空且无人读取【已验证: T1 输出 `ext shared: []` 与 3 条 TypeError warning】；另外 EXTENSIONS 是 dict 时迭代 key 而已 | 删除阶段（扩展由 ExtensionManager 按 crawler 创建）|
| `FrameworkStartupLogger.initialize` | 277-309 | internal | 异常时返回 `success=True`（306 行）；第二次 `configure_logging` + `LoggerFactory.clear_cache()`；与 `CrawloFramework.__init__` 打印重复的 "Crawlo Framework Started" | 合并到 bootstrap 一处 |
| `FrameworkStartupLogger._get_framework_version` | 311-316 | internal | 无问题 | - |
| `register_built_in_initializers` | 319-325 | internal | 在 `CoreInitializer.__init__` 中调用；若全局 registry 已有就会 `ValueError already registered`（reset ctx 后不会，因为 registry 也跟着新 ctx 走……但 container 里旧的 InitializerRegistry 仍在——见 BUG-3 同类问题）| 随重写删除 |
- 调用方: 仅 `core/initialization/core.py`、`__init__.py`、`application.py` re-export。

### crawlo/core/initialization/context.py (116 行)
- 职责: `InitializationContext` dataclass。
- 结论: **保留（简化）**——frozen API；内部只需 settings、errors、warnings、各阶段耗时。
| 符号 | 行 | 公开 | 问题 | 更好的方案 |
|---|---|---|---|---|
| `InitializationContext` 字段 | 18-33 | 是 | `RLock` 仅因为阶段在别的线程跑才需要 | 去掉线程后锁可删 |
| `set_current_phase/mark_phase_completed/add_shared_data/get_shared_data/add_error/add_warning/is_phase_completed/is_phase_failed/get_phase_result/get_total_duration/get_phase_durations/get_success_rate/finish/to_dict` | 35-113 | 是 | 无问题（只是给阶段机制服务）| 保留 |
- 调用方: initialization 内部；tests 无直接引用。

### crawlo/core/initialization/core.py (202 行)
- 职责: `CoreInitializer` 编排阶段。
- 结论: **重写**（保留类名与 `initialize/is_ready/context/reset`）。
| 符号 | 行 | 公开 | 问题 | 更好的方案 |
|---|---|---|---|---|
| `CoreInitializer`（SingletonMeta）| 26 | 是 | 进程级单例 + `_is_ready` 缓存: 第一次初始化后所有调用都返回**同一个 SettingManager 对象**，忽略新参数【已验证 B2: `initialize_framework(None, CONCURRENCY=99)` 返回同一对象, CONCURRENCY 仍为 5；两个 `CrawlerProcess()` 共享同一 settings 对象】| 每个 `Application`/`CrawlerProcess` 拥有自己的 settings；`initialize_framework()` 仍可缓存"默认 Application" |
| `__init__` | 29-38 | - | 每次 reset 后不会重建（单例），只清 `_context` | - |
| `context` / `is_ready` | 40-46 | 是 | 无问题 | - |
| `initialize` | 48-83 | 是 | 已 ready 的短路忽略参数（见上）；失败时 `_fallback_initialization` 静默返回调用方原对象（可能是 dict，无默认值），只在 context.errors 里留一条，无日志【已验证 T2】| 失败要么抛出，要么至少 `logger.error`；不要返回 dict |
| `_execute_initialization_phases` | 85-128 | - | 失败的阶段被 `mark_phase_completed` 两次（112 行记一次, 115 行抛出后 125 行又记一次）【已验证: T2 `failed` 列表中 settings 出现两次】| 随重写消失 |
| `_execute_phase_with_timeout` | 130-163 | - | **每个阶段新开一个 daemon 线程**并 join(timeout)；超时后线程继续运行并改写共享 context/全局 logging；settings 模块 import 在非主线程执行（可能触发 signal 相关代码报错）；5 个线程/每次启动 | 同步顺序执行；没有超时需求（只是 import + 字典合并）|
| `_check_dependencies` / `_is_phase_optional` | 165-179 | - | 依赖图是静态常量，无运行时价值 | 删除 |
| `_fallback_initialization` | 181-194 | - | 见上 | 删除 |
| `reset` | 196-199 | 是（tests 用）| 不清 initializer registry、不清 container | 保留 |
- 调用方: `initialization/__init__.py`、`core/__init__.py:65`、`_framework.py:211`、`application.py:470`；tests: test_critical1_singleton_lock.py、test_queue_type.py。

### crawlo/core/initialization/phases.py (203 行)
- 职责: 阶段枚举、定义、依赖校验（DFS 三色）。
- 结论: **保留（冻结，不再扩展）**——全部是 frozen API，但运行时价值为零：`PHASE_DEFINITIONS` 是常量，每次启动都对一个 7 节点常量图做环检测。
| 符号 | 行 | 公开 | 问题 | 更好的方案 |
|---|---|---|---|---|
| `InitializationPhase` | 18-28 | 是 | `PREPARING/COMPLETED/ERROR` 没有 initializer | 保留 |
| `PhaseResult` / `PhaseDefinition` | 31-57 | 是 | 无问题 | 保留 |
| `PHASE_DEFINITIONS` | 60-114 | 是 | timeout 字段驱动线程超时（见 core.py）| 保留数据，忽略 timeout |
| `get_phase_definition/get_execution_order/validate_dependencies/detect_circular_dependencies/validate_phase_dependencies` | 117-190 | 是 | 对常量图做运行时校验 | 保留函数，移出启动路径（改为单测断言）|
- 调用方: initialization 内部。

### crawlo/core/initialization/registry.py (167 行)
- 职责: `Initializer` 基类 + `InitializerRegistry` + 全局解析。
- 结论: **保留（简化）**——`register_initializer/register_phase_function` 是 frozen "插件扩展点"，但 crawlo/、tests/、examples/ 中除内置外**零使用者**（grep `register_initializer|register_phase_function` 只有 initialization 自身与 docs 1 处）。每个阶段只能有一个 initializer（`register` 重复抛 ValueError），所以用户其实无法"追加"初始化逻辑，只能抢占一个未注册阶段（PREPARING/COMPLETED，而 COMPLETED 依赖 CORE_COMPONENTS…）。
| 符号 | 行 | 公开 | 问题 | 更好的方案 |
|---|---|---|---|---|
| `Initializer` / `BaseInitializer` | 19-47 | 是 | 两层基类无差别 | 保留 |
| `InitializerRegistry.register/register_function/get_initializer/get_all_phases/has_initializer/clear/execute_phase` | 50-113 | 是 | 每阶段只允许一个；`register_function` 每次定义一个内部类 | 1.8 保持；文档注明"阶段钩子"语义；2.0 改为 `Application.on_startup` 回调列表 |
| `_resolve_registry_context` | 116-125 | 否 | 与 component_registry.py:138、_framework.py:188、commands/registry.py:38 **逐字重复 4 份** | 删除 |
| `get_global_registry` | 128-146 | 是 | container 优先 + ctx 回退的双数据源（同 BUG-3）| 挂到 Application |
| `register_initializer` / `register_phase_function` | 149-157 | 是 | 见上 | 保留 |

### crawlo/core/initialization/utils.py (42 行)
- 结论: **保留**（frozen，小）。`create_initialization_result` 无问题；`InitializationTimer` crawlo/ 内无使用者（grep 只有 re-export），保留不动。

### crawlo/core/config/__init__.py (26 行)
- 结论: **保留**。`__all__` 里导出了下划线符号 `_make_*`（api-surface 标 internal），无害。

### crawlo/core/config/base.py (57 行)
- 职责: `RunMode`、`BASE_CONFIG`、`MODE_CONFIG_MAP`。
- 结论: **保留，但让 `BASE_CONFIG` 从 `default_settings` 派生**。
| 符号 | 行 | 公开 | 问题 | 更好的方案 |
|---|---|---|---|---|
| `RunMode` | 14-18 | 是 | 声明了但代码里全用字符串比较（project.py:240-245）| 在 project 加载中使用 |
| `BASE_CONFIG` | 22-31 | 是 | 手工复制 default_settings 的 8 个值（注释自己承认"保持一致"）——第 4 套默认值来源 | `{k: default_settings.K for k in ...}` 派生 |
| `MODE_CONFIG_MAP` | 34-54 | 是 | `distributed` 中的 `CONCURRENCY:16`、`MAX_RUNNING_SPIDERS:10`、`STREAM_*`、`CLUSTER_*` 在项目加载路径下**永远不生效**: project.py:413 只在"键不在 settings.attributes 中"时才套用，而 `SettingManager()` 已载入 default_settings，这些键总是存在【已验证 B5: 默认 attributes 包含 CONCURRENCY / MAX_RUNNING_SPIDERS / STREAM_DELIVERY_COUNT_LIMIT】。只在用户直接 `CrawloConfig.distributed()` 时生效 → 两条路径同一个 RUN_MODE 得到不同配置 | 决定一种语义（建议: mode 预设 < 用户 settings.py，用"用户是否显式设置"判断，需要 SettingManager 记录来源）|

### crawlo/core/config/compat.py (74 行)
- 结论: **保留**（frozen；6 个薄包装，成本很低）。`create_config/standalone_mode/...` 在 crawlo/ 内只被 `spider/spider.py` 命中（实为同名字符串，需人工复核），tests 8 个文件使用。无问题。

### crawlo/core/config/factories.py (288 行)
- 职责: `CrawloConfig` 及 `_make_*` 工厂。
- 结论: **保留（修小问题）**。
| 符号 | 行 | 公开 | 问题 | 更好的方案 |
|---|---|---|---|---|
| `_make_standalone` | 22-30 | internal | 无问题 | - |
| `_make_distributed` | 33-81 | internal | 大写/小写 redis 参数两套别名；无大问题 | - |
| `_make_auto` | 84-129 | internal | **构造配置对象时同步 ping Redis**（1.5s 超时）；被 project._get_mode_settings 调用后 `_update_queue_related_settings` 又 ping 一次（2s）→ auto 模式 Redis 不可用时启动阻塞约 3.5s，在 CoreInitializer 的阶段线程里 | 配置对象只描述意图；探测留到 QueueManager（已有动态切换）|
| `_make_from_env` | 132-161 | internal | 把 `mode` 也放进 kwargs → 最终配置里多出一个 `MODE` 键【已验证 B6: `{'MODE': 'standalone', ...}`】；standalone 模式下 `REDIS_HOST/REDIS_DB` 也被塞入 | 先 `pop('mode')` |
| `CrawloConfig.__init__/_validate_settings` | 172-197 | 是 | 每次 `set()`/`update()` 都全量校验 | 无大问题 |
| `get/set/update/enable_debug/set_concurrency/to_dict/validate` | 201-248 | 是 | 无问题 | - |
| `standalone/distributed/auto/from_env` | 252-274 | 是 | 见上 | - |
| `print_summary` | 276-285 | 是 | 用 `print` | 无问题（交互用）|
- 调用方: project.py:235、settings/default_settings.py、notifications/config_loader.py；tests 9、examples 7、docs 8。

### crawlo/core/config/validator.py (104 行)
- 结论: **合并到 `crawlo.settings.validation`**（保留类作为薄包装）。它与 1.7.5 新增的 `settings/validation.py`（Crawler 每次构造都会跑）是两套校验器，规则不同（例如 QUEUE_TYPE 合法值列表 validator.py:77 只有 4 个）。`ConfigValidator` 是有状态对象（`self.errors`），并发使用会串。各 `_validate_*` 方法本身无问题。
- 调用方: config 内部 + tests 1。

### crawlo/core/config/_old_factories.py (170 行)
- 结论: **删除（无需弃用期）**。导入即 `ModuleNotFoundError: No module named 'crawlo.core.config_base'`【已验证】；内容与 factories.py 前 160 行逐字重复。grep: crawlo/ 内无引用，tests 1 处（需确认是否为"不可导入"断言），docs 1 处（roadmap）。

### crawlo/core/factories.py (215 行)
- 职责: Crawler 组件工厂 + 懒注册 + 弃用 re-export。
- 结论: **重写/合并**: 5 个组件直接在 `Crawler` 里构造（或 settings 键 `ENGINE_CLASS` 等），删除字符串注册表这一层；文件保留为兼容 shim（api-surface 标 experimental，可以在 1.8 发弃用警告）。
| 符号 | 行 | 公开 | 问题 | 更好的方案 |
|---|---|---|---|---|
| `_MIGRATED_SYMBOLS` / `__getattr__` | 43-96 | experimental | 告警文案写"将在 v3.1 移除"，与 DEPRECATION 政策（2.0）不一致；`sys.modules[new_module]` 假设已导入（本模块顶层确实导入了，OK）| 文案改为 2.0 |
| `CrawlerComponentFactory` / `create` / `supports` | 104-126 | experimental | **从未被选中**: `register_component` 把字符串 `component_type` 变成一个新造的动态类型（component_utils.py:48-50），`supports()` 的 `issubclass(动态类型, (Engine,...))` 恒为 False → 永远走 `DefaultComponentFactory`【已验证 T6: engine 的 factory 为 DefaultComponentFactory；缺 crawler 时报的是 `create_engine() missing ... 'crawler'` 而不是本类的 ValueError】；且每次 `supports` 都 import 5 个模块 | 删除 |
| `create_engine/create_scheduler/create_stats/create_subscriber/create_extension_manager` | 129-151 | experimental | `create_scheduler` 注册了但 Crawler 不用（Engine 自己建 Scheduler）| 直接内联到 Crawler |
| `register_crawler_components` | 154-167 | experimental | 每次调用都 `register_factory(CrawlerComponentFactory())` 追加，不去重 → reset ctx 后重复【已验证 T4: factories 1→2】| 删除 |
| `_components_registered_triggered` | 175 | 否 | 只写不读（grep）| 删除 |
| `_ensure_components_registered` | 178-197 | 否 | 标志位在 ctx 上、registry 在 container 上 → 二者可失步（BUG-3）| 删除 |
| `get_component_registry` | 200-203 | experimental | 与 `component_registry.get_component_registry` **同名不同行为**（这个会自动注册组件，那个不会）| 只保留一个 |
| `get_component` / `create_component` | 206-215 | experimental | crawlo/、tests 零使用者（grep）| 弃用 |
- 调用方: `crawler/_crawler.py:20`（唯一生产调用方）；tests 4 个文件。

### crawlo/core/component_registry.py (179 行)
- 结论: **删除（需弃用期: 否→experimental，但仍给 1.8 一个 DeprecationWarning）**。
| 符号 | 行 | 公开 | 问题 | 更好的方案 |
|---|---|---|---|---|
| `ComponentRegistry.__init__` | 43-47 | experimental | `AsyncRLock` 只保护 *_async 方法，同步方法不加锁——锁形同虚设 | - |
| `register_async/register_factory_async/get_spec_async/get_factory_async/list_components_async` | 49-75 | experimental | crawlo/ 零调用方（grep，仅 tests 1）| 删除 |
| `register/register_factory/get_spec/get_factory/create/get/list_components/clear` | 77-135 | experimental | `register_factory`/`get_spec` 标 deprecated 却是唯一实际使用的方法 | - |
| `_resolve_registry_context` | 138-148 | 否 | 4 份重复之一 | 删除 |
| `get_component_registry` | 151-179 | experimental | 见 factories 同名函数 | - |
- 调用方: core/factories.py、component_utils.py；tests 4。

### crawlo/core/component_utils.py (144 行)
- 结论: **删除（随注册表）**。`register_component` 的字符串→动态类型转换是 CrawlerComponentFactory 失效的根因；`create_component_factory` / `create_crawler_component_factory` 在 crawlo/、tests 零使用者（grep 只命中定义与 factories 的 re-export 表）。

### crawlo/core/component_base.py (75 行)
- 结论: **删除（随注册表）**。`ComponentSpec.config_key` 无人读；`DefaultComponentFactory` 的 singleton 缓存没有组件用 `singleton=True`。代码本身无问题。

### crawlo/core/singleton.py (53 行)
- 结论: **保留 SingletonMeta 直到 CoreInitializer 去单例；`singleton` 装饰器弃用**。
| 符号 | 行 | 公开 | 问题 | 更好的方案 |
|---|---|---|---|---|
| `SingletonMeta` / `__call__` / `_reset_instance` | 12-35 | 否（不在 api-surface）| `_instances` 是元类上的共享 dict；使用者: `CoreInitializer`、`logging/manager.py`（后者造成 `logging -> core.singleton` 例外，pyproject 例外清单）| 迁到 `crawlo.utils`（或 logging 自带），消除 logging→core 例外 |
| `singleton` | 38-50 | 否 | 返回函数而非类；crawlo/ 零使用（grep），tests 1 | 删除 |

### crawlo/core/interfaces.py (96 行)
- 结论: **删除（需弃用期: 是，api-surface §3.7 列为 experimental）**。与 brief 不同: 它**可以导入**【已验证: `import crawlo.core.interfaces` OK】，只是零引用（grep `IScheduler|core.interfaces` 只有自身）。它造成 import-linter 例外 `crawlo.core.interfaces -> crawlo.crawler`（虽然只在 TYPE_CHECKING 中）。`Protocol` + `@abstractmethod` + `@classmethod` 混用本身也不正确。1.8 加模块级 DeprecationWarning，2.0 删除。

### crawlo/core/resource_scope.py (571 行)
- 职责: 对象计数、连接池快照、RSS、ResourceScope、WeakBound。
- 结论: **拆分**: `WeakBound`(+`_MissingSettings`) 移到 `crawlo/utils/weak.py`（消除 `extensions.monitor.base -> core.resource_scope` 例外）；其余部分弃用（v1.7.3 发布说明里宣传过 `shared_resource_scope`，所以需要弃用期）。
| 符号 | 行 | 公开 | 问题 | 更好的方案 |
|---|---|---|---|---|
| `ObjectCounter` (+snapshot/set_baseline/delta/linear_slopes) | 76-126 | 否 | 每次 snapshot 遍历 `gc.get_objects()`（全堆）；docstring "15 个以上点" 与代码 `< 4` 不符 | 作为诊断工具移到 `crawlo/utils/diagnostics`，或弃用 |
| `PoolSnapshot.__sub__` | 134-153 | 否 | `extra` 相减取的是 self 的值，不是差 | 同上 |
| `capture_pool_snapshot` | 156-179 | 否 | 依赖 `utils.redis.pool._resolve_runtime_context` 私有函数 | 同上 |
| `rss_mb` | 187-192 | 否 | `import os` 放在函数定义之后（195 行）——能工作但别扭 | - |
| `ResourceScope.__init__` | 234-267 | 否 | `assert` 做参数校验（-O 下失效）| - |
| `on_iteration_end_hook/acquire_all/release_all/_force_close_all_pools/start/on_iteration_end` | 271-441 | 否 | `on_iteration_end` 每轮 4 次 gc.collect + 全堆遍历；crawlo/ 与 tests 零使用者（grep `ResourceScope|shared_resource_scope|get_scheduler_resource_scope`: crawlo 只有本文件，tests 0）| 弃用 |
| `close` | 443-449 | 否 | if/else 两个分支完全相同 | - |
| `_MissingSettings` / `WeakBound` | 458-515 | 否 | 无问题（唯一被使用的部分: extensions/monitor/base.py）| 移到 utils |
| `shared_resource_scope` | 523-542 | 否（但在 v1.7.3 release notes 中宣传）| docstring 示例里的 `scope.crawl('a')` 方法根本不存在（模块 docstring 30-34 行）| 弃用 |
| `get_scheduler_resource_scope` | 549-559 | 否 | 又一个模块级单例，无 reset | 弃用 |

### crawlo/core/__init__.py (88 行)
- 结论: **保留（修 get_framework_initializer）**。
| 符号 | 行 | 公开 | 问题 | 更好的方案 |
|---|---|---|---|---|
| `__getattr__` | 11-24 | 是 | 无问题 | - |
| `_FRAMEWORK_INITIALIZER_OVERRIDE` / `_override_framework_initializer` | 27-38 | 测试钩子 | tests 1 处使用 | 由 Application 注入取代 |
| `get_framework_initializer` | 41-72 | 是（**frozen**，`crawlo.get_framework_initializer` 也转发到这里）| 全新解释器中调用直接 `RuntimeError`（ctx 未创建）【已验证】。docstring 称"v2.0 不再回退"——在 1.x 是破坏性变更，违反 semver（frozen API 不应在 1.x 抛新异常）| ctx 不存在就创建（`get_global_context()`），恢复 1.x 行为 |
| `get_framework_logger` | 75-78 | 是 | 无问题 | - |

### crawlo/crawler/__init__.py (39 行)
- 结论: **保留**。re-export `initialize_framework/is_framework_ready/get_logger` 是历史包袱但属于 frozen 的 14 个符号，保持。

### crawlo/crawler/_crawler.py (452 行)
- 职责: 单爬虫生命周期。
- 结论: **保留（重构）**: 去掉组件注册表间接层、去掉"构造时初始化全局框架"、settings 必须是 SettingManager。
| 符号 | 行 | 公开 | 问题 | 更好的方案 |
|---|---|---|---|---|
| `CrawlerState` | 33-41 | 是（14 符号之一）| 无问题；但 `ProcessSignalHandler` 用字符串比较它（process_utils.py:103-106）| 直接用枚举 |
| `CrawlerMetrics` / `get_total_duration` / `get_success_rate` | 44-62 | 是 | `request_count/success_count/error_count` 除 `error_count` 外**从未被递增**（grep 全 crawlo 无写入）→ `CrawlerProcess.get_metrics()` 的 total_requests/total_success/average_success_rate 恒为 0【已验证 grep】| 从 StatsCollector 读取，或在 close 时从 stats 回填 |
| `Crawler.__init__` | 76-103 | 是 | 在构造函数里创建 `asyncio.Lock`（3.10+ 可接受）；调用 `_ensure_framework_ready`（全局副作用）；settings=None 且框架已就绪时 `self._settings=None` → `_validate_settings` 直接 `AttributeError: 'NoneType' object has no attribute 'get'`【已验证 B3: `Crawler(S)`】| settings 缺省时从 Application 取；不在构造时做全局初始化 |
| `_validate_settings` | 105-112 | - | 每个 Crawler 都跑一遍 358 键校验（可接受）| - |
| `_ensure_framework_ready` | 114-136 | - | 把 settings 的全部 attributes 当 custom kwargs 再加载一次项目配置；dict 输入走 BUG-1；`except Exception` 吞掉初始化失败后只在 settings 为空时兜底 | 删除；由 CrawlerProcess/Application 保证 |
| `state/spider/stats/metrics/settings/engine/subscriber/extension` 属性 | 138-175 | 是 | `metrics` 在 close 后返回新空对象（metrics 丢失）| close 时不置 None |
| `_create_extension` | 177-188 | - | 无大问题 | 直接 `ExtensionManager.create_instance(self)` |
| `close` | 190-191 | 是 | 无问题 | - |
| `crawl` | 193-207 | 是 | finally 无论成败都打 INFO "Crawl task completed" | - |
| `_lifecycle_manager` | 209-229 | - | 错误时 SPIDER_CLOSED 的 reason 仍是 'finished'（_cleanup 默认参数）| 出错时传 reason='error' |
| `_initialize_components` | 231-268 | - | 字符串注册表间接层；把任何异常包成 `RuntimeError(f"...{e}")`（无 `from e`，类型信息丢失）| 直接构造；`raise ... from e` |
| `_create_spider` | 270-278 | - | `hasattr(spider,'crawler')` 才赋值——Spider 基类有该属性，OK | - |
| `_run_crawler` | 280-299 | - | 同样包成 RuntimeError | `from e` |
| `_handle_error` | 301-305 | - | 无问题 | - |
| `_cleanup` | 307-383 | - | 约 80 行，含"破环"逻辑；`_cleanup_engine_sync` 只是置 None；任何异常时用 `object.__setattr__` 逐字段置 None | 简化: 依赖 ResourceManager 关闭引擎，然后一次性清字段 |
| `_cleanup_engine_sync` | 385-390 | - | 名不副实 | 删除 |
| `_cleanup_engine` | 392-404 | - | **死代码**（grep `_cleanup_engine(` 仅定义处）| 删除 |
| `_cleanup_stats` / `_record_stats` | 406-434 | - | 无问题 | - |
| `_close_logger_handlers` | 436-446 | - | 关闭 `crawler.<Spider>` logger 上的 handler——通常没有 handler，no-op | 可删 |
- 调用方: _process.py、_framework.py；`crawlo.crawler.Crawler` 被大量 interfaces 以 TYPE_CHECKING 引用（downloader/extensions/middleware/filters/spider 共 7 条 import-linter 例外 `* -> crawlo.crawler`）。

### crawlo/crawler/_process.py (379 行)
- 职责: 多爬虫进程管理。
- 结论: **保留（重构）**。
| 符号 | 行 | 公开 | 问题 | 更好的方案 |
|---|---|---|---|---|
| `CrawlerProcess.__init__` | 31-67 | 是（frozen）| `settings or initialize_framework()` → 所有无参 CrawlerProcess 共享同一 SettingManager 对象（B2）；`spider_modules` 导入在构造期执行（同步 IO）；`max_spiders: int = None` 类型注解错 | 每个实例拥有独立 settings（`settings.copy()`）|
| `_setup_signal_handlers` | 69-70 | - | 名字说"setup"实际只 set_crawlers | 删除 |
| `_shutdown_requested` | 72-74 | - | 无问题 | - |
| `_apply_windows_asyncio_fix` | 76-117 | - | 与 `crawlo/__init__.py:10-12` 的 `apply_windows_patches()` **重复打同一补丁**；每个 CrawlerProcess 实例都再 monkeypatch 一次（链式包裹）；末尾又安装信号处理 | 删除，依赖 `crawlo/__init__` 的一次性补丁 |
| `_graceful_shutdown` | 119-121 | - | 见 BUG-5 | - |
| `_register_spider_modules/_auto_discover_spider_modules` | 123-127 | - | 后者无调用方（grep）| 删后者 |
| `is_spider_registered/get_spider_class/get_spider_names` | 129-139 | 是 | 每次调用 `get_global_spider_registry()` 复制整个 dict | 直接用 registry API |
| `crawl` | 141-171 | 是（frozen）| 在已运行的 loop 里 `set_event_loop_policy`（windows，无效果）；每次 crawl 重新安装进程级信号处理器 | 信号处理在 `run()`/CLI 层安装一次 |
| `_crawl_single` | 173-230 | - | 成功结束后调用 `_graceful_shutdown()` 会关闭**同一进程中其他仍在运行的爬虫**（BUG-5）；crawler 不从 `_crawlers` 移除（BUG-6）；`crawler._process = self` 只在 single 路径设置（multiple 没有）| 删除这次 `_graceful_shutdown`；finally 中移除 crawler |
| `_crawl_multiple` | 232-272 | - | `successful` 用 `isinstance(r, Exception)` 而 gather 可返回 `BaseException`（CancelledError）| `BaseException` |
| `_cleanup_crawler/_cleanup_all_crawlers/_cleanup_single_crawler` | 274-309 | - | 兜底二次 cleanup_all 合理 | - |
| `_shutdown_loop_transports` | 311-334 | - | 访问 `loop._transports` 私有属性（windows）| 保留但隔离 |
| `_run_with_semaphore` | 336-339 | - | 无问题 | - |
| `_resolve_spider_class` | 341-346 | - | 无问题 | - |
| `_merge_settings` | 348-359 | - | 合并逻辑正确，但 spider 的 `custom_settings` 里写 `RUN_MODE`/`QUEUE_TYPE` 不会重跑 mode 推导【推测】；没有额外配置时返回共享对象（之后 run.py 对它的修改会污染）| 总是 copy；mode 推导在合并后做 |
| `get_metrics` | 361-376 | 是 | 恒为 0（见 CrawlerMetrics）| - |

### crawlo/crawler/_framework.py (251 行)
- 职责: `CrawloFramework` 门面 + 全局单例便捷函数。
- 结论: **重写内部**（签名全部 frozen）: `CrawloFramework` 变为 `CrawlerProcess` 的薄包装，配置加载统一走 `load_settings()`。
| 符号 | 行 | 公开 | 问题 | 更好的方案 |
|---|---|---|---|---|
| `CrawloFramework.__init__` | 33-56 | 是 | 传入 SettingManager 时取 `settings.__dict__`（得到 `{'attributes':..., ...}` 这类内部字段，而不是配置）；无参时自己加载项目配置成 dict 再**按位置**传给 initialize_framework → BUG-1 → `self._settings` 是**没有任何默认值的原始 dict**【已验证 B4: `type=dict`, `DOWNLOAD_TIMEOUT=None`】；重复打印启动日志 | `self._settings = load_settings(settings, overrides=kwargs)` |
| `_load_project_config` | 58-85 | - | 第 2 套项目加载；`settings_module_path.split(".")[0]` 是无效语句（72 行）| 删除 |
| `_find_project_root` | 87-100 | - | 第 3 套根查找 | 删除 |
| `settings` / `logger` | 102-108 | 是 | 无问题 | - |
| `run` | 110-116 | 是 | 无问题 | - |
| `run_multiple` | 118-129 | 是 | 结束时 `close_all_pools()`——但 `run` 不关；同一 framework 再跑会面对已关闭的池【推测】| 统一由 Application.close() 负责 |
| `create_crawler` | 131-133 | 是 | 走 `_merge_settings`（见下）| - |
| `_merge_settings` | 135-146 | - | `self._settings.__dict__`: 对 SettingManager 得到内部字段；对 dict（BUG-1 场景）直接 `AttributeError`【已验证 B4】| 用 `SettingsUtils.merge_settings`（已有正确实现）|
| `get_metrics` | 148-149 | 是 | 恒为 0 | - |
| `_cleanup_global_resources` | 151-157 | - | 只关 redis 池 | - |
| `_framework_lock` / `get_framework` | 163-185 | 是 | container 与 ctx 双写；第一次之后 `settings/kwargs` 被静默忽略（`run_spider(S, settings={...})` 第二次调用不生效）| 参数不同时 warning |
| `_resolve_registry_context` | 188-198 | 否 | 4 份重复之一 | 删除 |
| `reset_framework` | 201-214 | 是 | 直接改 `default_container._registrations` 私有字段 | - |
| `run_spider/run_spiders/create_crawler/configure_framework` | 220-238 | 是 | 都依赖全局 framework 单例；`run_spider` 不把 settings 传给 `run` | 保持签名 |
- 调用方: `crawlo/__init__.py` 懒导出；tests 6，examples 2（run_spider）。

### crawlo/project.py (446 行)
- 职责: 项目发现 + settings 加载 + 若干无关工具。
- 结论: **拆分**: 配置加载逻辑移到 `crawlo/settings/loader.py`（settings 层，消除 `project -> core.application`、`project -> core.config` 两条例外；mode 预设数据也下沉到 settings 层）；`common_call` → `crawlo/utils/asyncio.py`；`merge_settings/load_class` 弃用；`project.py` 保留为 re-export shim。
| 符号 | 行 | 公开 | 问题 | 更好的方案 |
|---|---|---|---|---|
| `load_class` | 14-26 | 否（未在 api-surface）| `load_object` 的别名，crawlo/ 零调用方（grep 只有定义, tests 1）| 弃用 |
| `merge_settings(spider, settings)` | 29-55 | 否 | crawlo/ 零调用方（grep 命中的都是别的同名 `_merge_settings`/`SettingsUtils.merge_settings`），tests 2；dict 分支创建了新对象却不返回（调用方拿不到结果）| 弃用 |
| `common_call` | 58-73 | 否 | 被 engine、task_scheduler、middleware_manager、pipelines/manager 使用，导致 3 条 `* -> crawlo.project` import-linter 例外；`iscoroutinefunction` 对返回 awaitable 的普通函数/partial 失效 | 移到 `crawlo.utils`，用 `inspect.isawaitable(result)` |
| `read_crawlo_cfg` | 76-103 | 否（但 docstring 声称统一入口）| 无问题 | 移到 loader |
| `_get_settings_module_from_cfg` | 106-112 | 否 | 无问题 | - |
| `_search_project_in_path` | 115-162 | 否 | 找到 `settings.py + __init__.py` 的目录（一个包）就当作项目根并插入 sys.path——此时 `<pkg>.settings` 无法导入（推断的 module 名是 `basename.settings`，而 sys.path 指向包自身）【推测】| - |
| `_find_project_root` | 165-221 | 否（run.py、check.py、scheduler.py 等使用）| **先 `os.walk` 遍历 cwd 整个子树**再向上找: 在 `$HOME` 或 monorepo 根运行会遍历全部文件（可能几分钟），且有多个项目时选中的是 walk 顺序第一个（不确定）【已验证代码路径；从 本地验证脚本（未入库） 运行会选中子目录 proj】；`script_path` 在第一 try 失败时未定义（被第二个 except 吞掉）| 只向上查找（Scrapy 行为）；可选 `CRAWLO_SETTINGS_MODULE` 环境变量 |
| `_get_mode_settings` | 224-254 | 否 | 字符串比较而不用 RunMode；auto 模式会 ping Redis | - |
| `_update_queue_related_settings` | 257-302 | 否 | redis/memory 分支**无条件覆盖**用户的 `FILTER_CLASS`/`DEFAULT_DEDUP_PIPELINE`（只有 auto 分支尊重用户值）→ BUG-8 | 只在用户未显式设置时覆盖 |
| `_is_redis_available` | 305-342 | 否 | 同步 ping（2s）在 settings 加载期间 | 移出加载路径 |
| `_load_project_settings` | 345-425 | 否（但事实上的核心）| 优先级: default < settings.py < mode（仅 3 个 priority key 强制覆盖，其余补缺）< custom；无项目时直接 RuntimeError（因此脚本式用法 `CrawlerProcess()` 在非项目目录下走 fallback → 无日志、无 mode 处理）| 迁到 `settings/loader.py` 的 `load_settings()`，非项目目录返回 default settings 而不是抛错 |
| `get_settings` | 428-446 | 否（notifications/scheduler 使用）| 按位置传 dict → BUG-1【已验证 T3: 返回 dict】| 转发到 `load_settings(overrides=custom)` |

### crawlo/plugin.py (155 行)
- 职责: middleware/pipeline/extension 短名注册表。
- 结论: **保留（修解析规则）**——API 简单、frozen；但与其它注册表并不统一。
| 符号 | 行 | 公开 | 问题 | 更好的方案 |
|---|---|---|---|---|
| `_get_logger` | 24-30 | 否 | 无问题 | - |
| `PREFIX_*` | 33-35 | 是 | 无问题 | - |
| `_MIDDLEWARE_REGISTRY/_PIPELINE_REGISTRY/_EXTENSION_REGISTRY` | 38-40 | 否 | 模块级 dict（进程全局，测试间泄漏）；`downloader` 的注册表在 `crawlo.spider`（`register_downloader`, api-surface §5.1）——第 4 个独立的插件表；spider 注册表在 ctx 里；组件注册表在 container 里 | 合并为一个 `PluginRegistry(kind→name→cls)`，`register_downloader` 也走它；进程级即可（类注册天然进程级）|
| `_validate` | 43-49 | 否 | 无问题 | - |
| `register_*/unregister_*` | 52-100 | 是 | 重复注册静默覆盖（与 ApplicationContext.register_spider 抛错不一致）；注册时打 INFO | 覆盖时 warning |
| `resolve_plugin` | 103-131 | 是 | 对 `module.path:Obj` 这样的**正常路径**也会按 `:` 拆分，kind 不是前缀时退化为用 `Obj` 查短名 → 若恰有同名插件则返回插件而不是路径对象（BUG-9）【已验证 B7: 注册 pipeline 'OrderedDict' 后 `load_object('collections:OrderedDict')` 返回 Fake 类】| 只有 kind ∈ 前缀集合才拆分；含 `.` 的名字不查短名表 |
| `get_registered_names` | 134-140 | 是 | 无问题 | - |
- 一致性: 模块 docstring 与 api-surface §5.2 都说"路径优先、注册表兜底"，而 `utils/misc.py:78-82 load_object` 实际是**注册表优先**——文档与实现相反。且 `utils.misc -> crawlo.plugin` 是 import-linter 例外（plugin 在顶层、utils 在底层）。把 plugin 注册表下沉到 `crawlo/utils/plugins.py`（或 settings 层），`crawlo.plugin` 变 re-export 即可消除。
- 调用方: utils/misc.py；middleware/pipelines/extensions 的 `__init__` 同步导出；tests 1、examples 1（plugin_hello_world）、docs 4。

### crawlo/__init__.py (119 行)
- 结论: **保留**（修 `initialize_framework` 转发）。
| 符号 | 行 | 公开 | 问题 | 更好的方案 |
|---|---|---|---|---|
| Windows 补丁 | 9-12 | - | 与 `_process.py:76` 重复 | 只保留这里 |
| `_lazy_import` / `__getattr__` | 16-78 | 是 | if/elif 链；`cleaners`/`helpers` 返回整个 `crawlo.utils`（别名）——frozen，保持 | 改为查表 dict，行为不变 |
| `get_framework_initializer` | 81-88 | 是（frozen）| 全新解释器中抛 RuntimeError（见 core/__init__）| 同上修复 |
| `initialize_framework(custom_settings=None)` | 91-94 | 是（frozen）| 签名语义是"custom settings"，但转发时按位置传给 `settings` 参数 → BUG-1 | `_initialize_framework(None, **(custom_settings or {}))` |
| `__version__` | 98-105 | 是 | 无问题 | - |
| `__all__` | 108-119 | 是 | 没有 `Failure`、`initialize_framework`，而 `__getattr__`/api-surface 提供了它们（`from crawlo import *` 拿不到）| 补齐 |

### crawlo/cli.py (76 行)
- 结论: **保留**。小问题: `parse_known_args` 会吞掉子命令的 `-h/-v`（`crawlo run -h` 显示的是全局帮助而不是 run 的帮助）【推测，读 cli.py:26-44】；`import logging` 放在文件头注释之前。无其它问题。
- 调用方: pyproject console_scripts。

### crawlo/constants.py (42 行)
- 结论: **保留**，无问题。被 8 个 downloader/queue 文件使用。

### crawlo/crawler.py (55 行)
- 结论: **删除（无需弃用期）**——被 `crawlo/crawler/` 包遮蔽，永远无法被导入【已验证: `import crawlo.crawler` 解析到 `crawler/__init__.py`】。api-surface §19 把它列为 deprecated shim，需同步修文档（它从来没生效过，删除不改变任何行为）。

### crawlo/framework.py / crawlo/crawler_process.py (各 23 行)
- 结论: **保留到 2.0**（api-surface §19 deprecated，tests/arch/test_deprecation_shims.py 守护）。实现正确，成本仅为一个文件。小问题: 它们把 `sys.modules['crawlo.framework']` 指向整个 `crawlo.crawler` 包，因此 `crawlo.framework.Crawler` 等也可访问（多暴露，无害）。

### crawlo/container.py (21 行)
- 结论: **保留到 2.0**（deprecated shim）。注意 api-surface 写"新路径 = ApplicationContext"，但实际重定向到整个 `crawlo.core.application`（`Container`/`inject` 等）。若 1.8 弃用 Container，此 shim 的语义也随之变成"弃用中的弃用"——保持可导入即可。

### crawlo/__version__.py (1 行)
- 结论: **保留**，无问题。

## 跨文件问题

1. **双数据源（container vs ctx）**: `get_component_registry`（component_registry.py:162-179）、`get_global_registry`（initialization/registry.py:128-146）、`get_framework`（_framework.py:166-185）、`_ensure_components_registered`（factories.py:178-197）以及 notifications/monitor/redis 等 21 个 `_resolve_*_context` 都是"先查 `default_container`，再回退 `get_global_context()`，创建后两边都写"。`reset_global_context()` 只换 ctx 不清 container → 两边失步（BUG-3）。`ApplicationContext()` 构造即改写 container（BUG-4）。
2. **`_resolve_registry_context` / `_resolve_runtime_context` / `_resolve_notification_context` 被复制 22 份**（grep `def _resolve_[a-z_]*context`: registry ×4、runtime ×7、notification ×11）。
3. **5 个注册表 + 1 个容器**: spider（ctx + 进程级 fallback proxy, spider/registry.py:24-169）、component（container/ctx）、initializer（container/ctx）、job（commands/registry.py，container/ctx）、plugin（3 个模块级 dict, plugin.py:38-40）、downloader（`crawlo.spider.register_downloader`）、加上 `default_container` 自身、`SingletonMeta._instances`、`_global_scheduler_scope`（resource_scope.py:546）。
4. **4 套默认值 / 3 套项目根查找 / 3 次 settings 模块导入**: default_settings.py、`BASE_CONFIG`（config/base.py:22）、`MODE_CONFIG_MAP`、各 `settings.get(key, default)` 的就地默认值；根查找见概览；一次 `crawlo run` 中 settings 模块被 import/读取于 run.py:194（包）、LoggingInitializer、SettingsInitializer（第二、三次命中 sys.modules 缓存，但 `ConfigUtils.merge_config_sources` 会再遍历一次）。
5. **配置合并实现 4 份**: `SettingsUtils.merge_settings`（正确，process_utils.py:266）、`CrawloFramework._merge_settings`（错误，_framework.py:135）、`project.merge_settings`（死代码）、`SettingsInitializer` 内联合并（built_in.py:151-156）。
6. **阻碍同一解释器中多个 CrawlerProcess / 测试隔离的全局状态**:
   - `CoreInitializer` SingletonMeta + `_is_ready` 缓存 → 所有 CrawlerProcess 共享同一 SettingManager 对象（B2 已验证）；`run.py:219` 对它的写入影响所有后续进程。
   - `_global_context` + `default_container`（application.py:391, 694）。
   - 信号处理器: `ProcessSignalHandler.setup_signal_handlers`（process_utils.py:34-82）用 `loop.add_signal_handler`/`signal.signal` 安装进程级处理器，后创建的 CrawlerProcess 覆盖前一个 → Ctrl+C 只通知最后一个进程的 crawlers【推测】。
   - Windows 补丁每个实例重复 monkeypatch（_process.py:84-104）。
   - plugin 模块级 dict、spider `_SPIDER_CONFLICTS`、`_context_ready_callbacks`（永不清理）、`_global_scheduler_scope`、`SingletonMeta._instances`（logging manager）。
   - 同一 CrawlerProcess 并发 `crawl()` 会互相关闭（BUG-5）。
7. **分层违规（import-linter 例外）由本切片引起或可由本切片消除的**: `* -> crawlo.core.application` 17 条；`crawlo -> crawlo.core.application`；`core.application -> commands.registry / crawler._framework / mcp.quick_fetcher`（只是 TYPE_CHECKING 类型注解）；`core.interfaces -> crawlo.crawler`；`extensions.monitor.base -> core.resource_scope`；`logging.manager -> core.singleton`；`project -> core.application / core.config`；`middleware.middleware_manager / pipelines.manager / core... -> crawlo.project`（common_call）；`notifications.config_loader -> core.config / project`；`utils.misc -> crawlo.plugin`；7 条 `* -> crawlo.crawler`（TYPE_CHECKING 引用 Crawler，可用 `crawlo.utils`/settings 层的 `CrawlerProtocol` 消除）。合计约 35 条，占 66 条的一半以上。
8. **兼容 shim 清单与成本**:
   | shim | 位置 | 成本 | 建议 |
   |---|---|---|---|
   | `crawlo.crawler_process` / `crawlo.framework` | 23 行 ×2 | 几乎为 0 | 保留到 2.0 |
   | `crawlo.container` | 21 行 | 让 Container 无法在 1.x 删除 | 保留到 2.0 |
   | `crawlo/crawler.py` | 55 行 | 永不生效、误导 | 立即删 |
   | `core.application.__getattr__` re-export 23 个初始化符号 | 40 行 | 导致 BUG-7 类的裸名陷阱 | 保留 |
   | `core.factories.__getattr__` 弃用 re-export 7 个符号 | 55 行 | 低 | 保留，文案改 2.0 |
   | `core/config/compat.py` 6 个函数 | 74 行 | 低 | 保留 |
   | `core/config/_old_factories.py` | 170 行 | 不可导入 | 立即删 |
   | `BaseInitializer`（"retained for backward compatibility"）| 15 行 | 低 | 保留 |
   | `project.get_settings`（"向后兼容入口"）| 19 行 | 有 BUG-1 | 修复后保留 |
   | `ComponentRegistry.register_factory/get_spec` 标 deprecated 却是唯一在用的方法 | - | 标注误导 | 随注册表一起弃用 |
   | `crawler/__init__` 再导出 `initialize_framework/is_framework_ready/get_logger` | - | 低 | 保留 |
9. **静默失败**: `CoreInitializer.initialize` 失败只写 `context.errors`，不打日志、返回原始输入（core.py:79-83）；`FrameworkStartupLogger` 异常仍 success（built_in.py:306）；`ExtensionsInitializer` 每次启动产生 N 条无人看的 warning（只写进 context.warnings）。这就是 BUG-1/BUG-2 长期无人发现的原因。

## 目标设计

原则: 一个显式的 `Application`（进程/运行级上下文对象），一条初始化路径，一个插件注册表，settings 加载放在 settings 层。不引入 DI 容器。

### 模块
```
crawlo/settings/loader.py      # 新: find_project_root() (只向上), read_crawlo_cfg(), load_settings(base=None, overrides=None, *, project_dir=None) -> SettingManager
                               #     顺序: default_settings < settings.py < RUN_MODE 预设(仅补未显式设置的键) < spider.custom_settings < overrides
                               #     MODE 预设数据 (原 MODE_CONFIG_MAP) 移到 settings 层；不 ping Redis
crawlo/utils/plugins.py        # 新: PluginRegistry(kind -> name -> cls)，kind ∈ {middleware,pipeline,extension,downloader}
                               #     进程级单例即可（类注册本质是进程级）；resolve(name) 只认 "kind:name" 和不含 "." 的短名
crawlo/utils/asyncio.py        # common_call（改用 isawaitable）
crawlo/utils/weak.py           # WeakBound
crawlo/core/application.py     # 新 Application 类 + 旧 ApplicationContext/Container/get_global_context 兼容层
crawlo/crawler/_process.py     # CrawlerProcess 持有一个 Application
```

### 关键类
```python
class Application:
    """一次运行的上下文；CrawlerProcess 创建并持有，Crawler 通过 crawler.app 访问。"""
    settings: SettingManager                 # 本实例私有（load_settings 结果）
    resources: ResourceRegistry              # redis/db 连接池等共享资源，close() 时统一释放
    def close(self) -> Awaitable[None]: ...
    @classmethod
    def default(cls) -> "Application": ...   # 兼容层: get_global_context()/initialize_framework() 使用的惰性默认实例
```
- `Crawler(spider_cls, settings=None, *, app=None)`: 直接构造 `Subscriber()`、`spider_cls()`、`Engine(self)`、`StatsCollector(self)`、`ExtensionManager.create_instance(self)`；不调用 `initialize_framework`；settings 缺省时取 `app.settings` 或 `Application.default().settings`；要求 SettingManager（dict 自动包装一次）。
- `CrawlerProcess(settings=None, ...)`: `self.app = Application(load_settings(settings))`；信号处理只在 `start()`/CLI 层安装一次；`_crawl_single` 不再调用 `_graceful_shutdown`；crawler 结束后从列表移除。
- 扩展私有单例（notifications 的 channel/dedup/template、monitor manager、MCP fetcher）回到各自模块的模块级变量（或 extension 实例），不再进 core。
- spider 类注册表: 进程级 dict（类定义即注册，本来就是进程级），去掉 ctx proxy 与 ready 回调。
- 初始化阶段机制（`CoreInitializer`/`InitializerRegistry`/phases）保留为 frozen 外壳: `CoreInitializer.initialize()` 内部变为"同步: load_settings → configure_logging → 依次调用用户用 register_initializer 注册的阶段函数（若有）"，不再起线程、不再 SingletonMeta 缓存语义变更需要开关（见工作项）。

### 数据流
```
CLI/用户 → CrawlerProcess(settings?) → load_settings() → Application(settings)
        → configure_logging(settings)  (一次)
        → crawl(spider) → merged = settings.copy() + spider.custom_settings + crawl(settings=)
        → Crawler(spider, merged, app) → Engine ...
        → finally Crawler.close(); 最后一个 crawler 结束 & 进程 close → app.close() 释放共享池
```

### 保持公开（frozen 不变）
`Crawler`/`CrawlerProcess`/`CrawloFramework` 及其方法签名、`run_spider/...`、`initialize_framework/is_framework_ready/get_framework_context/get_framework_initializer`、整个 `crawlo.core.initialization` 符号集、`ApplicationContext` 及其 6 个方法、`CrawloConfig` 全家、`crawlo.plugin` 全部符号、4 个 deprecated shim（crawler.py 除外）。

### 兼容 shim
- `get_global_context()` → 返回 `Application.default()` 的 `ApplicationContext` 视图（字段保留，读写转发）。
- `default_container`/`Container`/`inject`/`Scope`/`create_context`: 1.8 访问时 DeprecationWarning（PEP 562），对象仍可用；框架内部不再写入。
- `core.factories`/`component_registry`/`component_utils`/`component_base`/`interfaces`/`resource_scope`（除 WeakBound re-export）: 1.8 模块级 DeprecationWarning（experimental，可在 2.0 删）。
- `project.py`: re-export loader 函数 + `common_call`；`merge_settings/load_class` DeprecationWarning。
- 行为切换开关: `CRAWLO_SHARED_SETTINGS=1`（或 setting `LEGACY_SHARED_SETTINGS=True`）恢复"所有 CrawlerProcess 共享同一 settings 对象"的旧行为；`PROJECT_ROOT_SEARCH_DOWNWARD=True` 恢复向下遍历。

## 工作项

| ID | 内容 | 文件 | 风险 | 工作量 | 兼容策略 | 验证 |
|---|---|---|---|---|---|---|
| B-01 | 修 BUG-1: `initialize_framework` 第一个参数为 plain dict 时视作 overrides；`crawlo.initialize_framework`、`project.get_settings`、`CrawloFramework.__init__` 改为按关键字传 | initialization/__init__.py, core.py, crawlo/__init__.py, project.py, _framework.py | 低 | S | 纯修复 | 新增测试: 在临时项目中 `crawlo run x --concurrency 4` 后 crawler.settings 保留 PROJECT_NAME/LOG_LEVEL（复用 scratch r2.py B1）|
| B-02 | 修 BUG-5/6: `_crawl_single` 去掉成功路径的 `_graceful_shutdown()`；crawler 结束后从 `_crawlers` 移除 | crawler/_process.py | 低 | S | 纯修复 | r3.py: 兄弟爬虫不再被 cleanup；两次 crawl 后列表长度 0 |
| B-03 | 修 BUG-8: redis/memory 分支仅在用户未显式设置时覆盖 FILTER_CLASS/DEFAULT_DEDUP_PIPELINE（需要 SettingManager 记录"显式设置的键"——用 settings 模块 `dir()` 的大写键集合即可）| project.py | 中（用户可能依赖被覆盖后的值）| S | setting `RUN_MODE_FORCE_COMPONENTS=True` 恢复旧行为 | 测试: 自定义 FILTER_CLASS 被保留 |
| B-04 | 修 BUG-9: `resolve_plugin` 只对已知前缀拆 `:`；含 `.` 的名字不查短名；文档与 `load_object` 顺序对齐（改为路径优先或改文档）| plugin.py, utils/misc.py, docs | 低 | S | 纯修复 | B7 用例 |
| B-05 | 修 `get_framework_initializer` 在无 ctx 时抛错（frozen API）| core/__init__.py | 低 | S | 恢复 1.x 行为 | 新解释器调用返回 CoreInitializer |
| B-06 | 修 `CrawloFramework._merge_settings`/`__init__` 的 `__dict__` 用法，改用 `SettingsUtils.merge_settings`/`load_settings` | _framework.py | 低 | S | 纯修复 | B4 用例 |
| B-07 | 修 `Crawler(spider)` 无 settings 崩溃；`reset_global_context` 同时清 container；`_make_from_env` pop `mode`；失败阶段重复记录；`FrameworkStartupLogger` 返回值；BUG-7 | _crawler.py, application.py, config/factories.py, initialization/* | 低 | S | 纯修复 | 各自单测 |
| B-08 | 删除死代码: `_old_factories.py`、`crawlo/crawler.py`、`Crawler._cleanup_engine`、`CoreComponentsInitializer` 两个私有方法、`_components_registered_triggered`、`CrawlerProcess._auto_discover_spider_modules`、`_setup_signal_handlers`；api-surface §19 去掉 crawler.py 行 | 多处 | 低 | S | 无行为变化 | 全量测试 + lint-imports |
| B-09 | 新建 `settings/loader.py`（只向上找根、`CRAWLO_SETTINGS_MODULE` 环境变量、非项目目录返回默认 settings、不 ping Redis）；`project.py` 与 3 套重复查找全部转发过来；`CoreInitializer` 改为同步执行（去线程）；日志只配置一次；删除 ExtensionsInitializer 的无参实例化 | settings/loader.py, project.py, initialization/*, _framework.py, commands/run.py | 中 | M | `PROJECT_ROOT_SEARCH_DOWNWARD` 开关；阶段 API 外壳不变 | 启动时间对比；`crawlo run` 在 $HOME 下不再遍历；init 期间线程数为 0 新增 |
| B-10 | 引入 `Application`；CrawlerProcess 每实例独立 settings（`copy()`）；`get_global_context()`/`initialize_framework()` 变为默认 Application 的兼容视图 | core/application.py, crawler/* | 中-高 | M | `LEGACY_SHARED_SETTINGS` 开关 | 新测试: 同一解释器两个 CrawlerProcess 不同 CONCURRENCY 互不影响；pytest-xdist/随机顺序无 reset |
| B-11 | 去掉组件注册表: Crawler 直接构造 5 个组件；`core.factories`/`component_*`/`interfaces` 加模块级 DeprecationWarning | _crawler.py, core/factories.py, component_*.py, interfaces.py | 低 | S | experimental 模块，保留可导入 | tests/arch shim 测试 |
| B-12 | 扩展私有状态迁出 core: notifications/monitor/mcp/redis pool/error handler 不再读写 `ApplicationContext` 子上下文，改为各自模块级状态（或 Application.resources）；删掉 22 份 `_resolve_*_context`；`default_container` 弃用 | 约 25 个文件 | 中 | M-L | `ApplicationContext` 字段保留为转发 property | lint-imports 例外减少约 17 条 |
| B-13 | 合并插件注册表: `utils/plugins.py` 统一 middleware/pipeline/extension/downloader；`crawlo.plugin` 与 `crawlo.spider.register_downloader` 转发 | plugin.py, spider/*, utils/misc.py | 低 | S | 公开函数不变 | 例外 `utils.misc -> crawlo.plugin` 消失 |
| B-14 | 信号处理一次性安装于 `CrawlerProcess.start()`/`run_with_cleanup`；删除每实例 Windows 补丁 | _process.py, utils/concurrency/process_utils.py | 中（Windows 行为）| S | - | Windows CI / 手动 Ctrl+C |
| B-15 | `CrawlerMetrics` 在 close 时从 stats 回填 request/success/error（或文档化为 deprecated 字段）| _crawler.py | 低 | S | 字段不变 | get_metrics 非零 |
| B-16 | `resource_scope`: WeakBound 移到 `utils/weak.py`（re-export），其余加 DeprecationWarning；`singleton.py` 移到 utils（re-export），`singleton` 装饰器弃用；`common_call` 移 utils | core/resource_scope.py, core/singleton.py, project.py, logging/manager.py | 低 | S | re-export | 例外 monitor.base/logging.manager/`-> crawlo.project` 消失 |
| B-17 | `BASE_CONFIG` 从 default_settings 派生；`ConfigValidator` 转调 `settings.validation`；MODE 预设语义统一（项目路径与 `CrawloConfig.distributed()` 结果一致或文档说明）| core/config/* | 中 | S | 值不变的部分无影响 | 对比测试 |

建议顺序: B-01..B-08（1.7.x 补丁即可发）→ B-09 → B-11 → B-13/B-16 → B-10 → B-12 → B-14/B-15/B-17。

## 发现的 bug

| ID | 位置 | 描述 / 失败场景 | 复现 |
|---|---|---|---|
| BUG-1 | `crawlo/__init__.py:94`, `project.py:446`, `commands/run.py:214`, `_framework.py:47` → `initialization/built_in.py:154` | 把 custom dict **按位置**传给 `initialize_framework(settings=None, **kwargs)`，SETTINGS 阶段对 dict 调 `update_attributes` 失败，`_fallback_initialization` 静默返回原 dict，`is_ready` 仍为 False。**场景: `crawlo run myspider --concurrency 4`（或 `--log-level`、`--no-stats`）**: Crawler 再次初始化仍失败，最终 settings = 框架默认值 + 这 1-3 个键，**项目 settings.py 全部丢失**（PROJECT_NAME=crawlo、LOG_LEVEL=INFO、SPIDER_MODULES=[]、用户 pipelines/中间件/数据库配置全无）。`crawlo.initialize_framework({...})`、`project.get_settings({...})`（notifications、scheduler 用）同样返回 dict | **已复现** r1.py T2/T3、r2.py B1 |
| BUG-2 | `crawler/_framework.py:44-47` | `CrawloFramework()`（以及 `run_spider/get_framework` 首次调用）在项目目录中: 自己读出项目配置 dict → BUG-1 → `framework.settings` 是**不含任何默认值的原始 dict**（`DOWNLOAD_TIMEOUT` 为 None），`create_crawler(..., settings={...})` 在 `_merge_settings` 抛 `AttributeError: 'dict' object has no attribute '__dict__'`；传入 SettingManager 时取 `__dict__` 得到内部字段 | **已复现** r2.py B4 |
| BUG-3 | `core/application.py:456-476` + `component_registry.py:162-179` + `factories.py:178-197` | `reset_global_context()` 不清 `default_container`: 旧 `ComponentRegistry`（以及 InitializerRegistry、CrawloFramework）仍被 resolve；新 ctx 的 `components_registered=False` → 再次 `register_crawler_components` → factory 列表重复追加；`ctx.registries.component_registry` 为 None 与 container 不一致。测试隔离失效 | **已复现** r1.py T4（factories 1→2，同一对象）|
| BUG-4 | `core/application.py:186-210` | 构造任何 `ApplicationContext()`（例如测试中、`create_context()`、或者用户代码）都会把它注册进全局 container，此后所有"container 优先"的解析拿到的是这个新对象而不是 `get_global_context()` | **已复现** r1.py T5 |
| BUG-5 | `crawler/_process.py:228` + `utils/concurrency/process_utils.py:94-131` | `_crawl_single` 正常结束后调用 `_graceful_shutdown()`，它对 `self._crawlers` 中所有非关闭态爬虫取消任务并 `_cleanup(reason='shutdown')`。**场景: `await asyncio.gather(p.crawl('a'), p.crawl('b'))`**（resource_scope.py:533-535 docstring 推荐的写法）: a 先结束 → b 被强制关闭 | **已复现** r3.py（兄弟爬虫被调用 `_cleanup('shutdown')`）|
| BUG-6 | `crawler/_process.py:185-186, 229` | 单爬虫路径从不把 crawler 移出 `_crawlers`，长期运行（调度器反复 `crawl()`）时列表无限增长，保留已关闭 Crawler 对象（ResourceScope 想检测的正是这种泄漏）| **已复现** r3.py（2 次 crawl 后 3 项，含 1 个假对象）|
| BUG-7 | `core/application.py:269, 283` | `_bind_to_container` 使用裸名 `CoreInitializer`/`InitializerRegistry`，它们只在 TYPE_CHECKING 中导入，模块级 `__getattr__` 不参与裸名查找 → NameError 被吞（debug 日志），除非之前有人 `from crawlo.core.application import CoreInitializer` 把它缓存进 globals——行为取决于导入顺序 | **已复现**（新解释器中 `default_container.is_registered(CoreInitializer)` 为 False）；影响低 |
| BUG-8 | `project.py:277-278, 411-414` | RUN_MODE=standalone/distributed 时无条件把 `FILTER_CLASS`/`DEFAULT_DEDUP_PIPELINE` 覆盖为内置值；用户在 settings.py 中设置的自定义过滤器被静默丢弃 | **已复现** r1.py T1（`FILTER_CLASS=myproj.custom.MyFilter` → `crawlo.filters.MemoryFilter`）|
| BUG-9 | `plugin.py:113-131` | `resolve_plugin('pkg.mod:Name')` 把 `pkg.mod` 当 kind、`Name` 当短名查表；若有同名注册插件（任意类型），`load_object('pkg.mod:Name')` 返回插件而非路径对象 | **已复现** r2.py B7 |
| BUG-10 | `core/__init__.py:62-72`, `crawlo/__init__.py:81-88` | frozen API `crawlo.get_framework_initializer()` 在全新解释器中（ctx 未创建）抛 RuntimeError，属于 1.x 内的破坏性行为变更 | **已复现** |
| BUG-11 | `crawler/_crawler.py:78, 101` | 框架已初始化后 `Crawler(SpiderCls)`（不传 settings）在构造期 `AttributeError: 'NoneType' object has no attribute 'get'` | **已复现** r2.py B3 |
| BUG-12 | `core/initialization/core.py:48-52` | 初始化一次后，后续 `initialize_framework(..., **kwargs)` 静默忽略参数并返回同一个 SettingManager；所有无参 `CrawlerProcess()` 共享并可互相改写该对象（run.py:219 就在改写）| **已复现** r2.py B2 |
| BUG-13 | `crawler/_crawler.py:44-62` | `CrawlerMetrics.request_count/success_count` 从不递增，`CrawlerProcess.get_metrics()`/`CrawloFramework.get_metrics()` 的请求数、成功数、成功率恒为 0 | 已验证（grep 无写入者）|
| BUG-14 | `core/config/factories.py:132-161` | `CrawloConfig.from_env()` 结果多出 `MODE` 键（kwargs 中的 `mode` 被大写化写入）| **已复现** r2.py B6；影响低 |
| BUG-15 | `core/initialization/built_in.py:245-263` | ExtensionsInitializer 无参实例化每个扩展，内置扩展全部 TypeError，每次启动白做 N 次 import + 异常 | **已复现** r1.py T1 |
| BUG-16 | `core/initialization/core.py:112-128` | 失败阶段被记两次（failed_phases 中重复）| **已复现** r1.py T2；影响低 |
| BUG-17（推测）| `project.py:189-193` | `_find_project_root` 先对 cwd 做 `os.walk` 全树遍历: 在 `$HOME`/大仓库根目录运行 `crawlo run`/`CrawlerProcess()` 会极慢，多个项目时选中的项目不确定 | 读代码确认路径，未计时 |
| BUG-18（推测）| `utils/concurrency/process_utils.py:34-82` | 多个 CrawlerProcess 时进程级信号处理器后者覆盖前者，Ctrl+C 只关闭最后一个进程的 crawlers | 未复现 |
