# 工具包 B（其余 utils）审计

范围：`crawlo/utils/` 下 `__init__.py`、`misc.py`、`time_utils.py`、`file_downloader.py`、`resource_manager.py`、`func_tools.py`、`ring_buffer.py`、`decorators.py`、`redis_cli.py`，以及子包 `adaptive_selector/`、`parsing/`、`text/`、`_compat/`。所有文件均已完整阅读。
标注说明：**[已验证]** 表示读过代码路径或跑过片段（片段在 本地验证脚本（未入库）、`_adp/probe.py`、`_lo/` 下，都在仓库外）；**[疑似]** 表示只靠读代码推断。

## 包职责与现状概览

| 文件 | LOC | 实际定位 | 框架内调用方 | api-surface |
|---|---|---|---|---|
| `__init__.py` | 81 | 再导出 request/encoding/middleware.priority；懒导出 batch/RequestSerializer | 全包 import | frozen（§16 L361） |
| `misc.py` | 385 | 配置读取辅助（safe_get_*、get_browser_config*、ConfigUtils）+ load_object + 2 个死函数 | ~45 个文件，`safe_get_config` 196 处，`get_browser_config*` 63 处，`load_object` 23 处 | **未列出**（只有 docs/reference/api/index.md:640 提到 safe_get_config） |
| `time_utils.py` | 368 | 面向用户的时间工具（pytz/dateutil/dateparser） | 只有 `extensions/log_stats.py:10` | frozen（L38） |
| `file_downloader.py` | 421 | 面向用户的独立附件下载器 | **框架内无调用**（只出现在文档） | 未列出（文档 helpers-reference.md:50 有） |
| `resource_manager.py` | 519 | 按对象做清理登记表 | Crawler、BasePipeline 及其子类、Engine、scheduler | 未列出 |
| `func_tools.py` | 52 | `transform()`：把回调输出包成统一的 async gen | 只有 `core/engine_helpers.py:21` | 未列出 |
| `ring_buffer.py` | 123 | 环形缓冲 + 百分位 | aiohttp_downloader、eventloop_lag、generic_sql | 未列出 |
| `decorators.py` | 27 | `memoize_method_noargs` | **0 调用方** | 未列出 |
| `redis_cli.py` | 66 | CLI 用的 Redis URL 解析 | commands/cluster、migrate_queue、dead_letter | 未列出 |
| `adaptive_selector/` | 1000 | 自愈选择器（指纹 + 相似度 + sqlite/redis 存储） | 只有 `http/response_adaptive.py` | frozen（L368） |
| `parsing/` | 572 | curl 解析（shell）、浏览器页面动作（3 个浏览器下载器）、时间格式化（commands） | 见下文 | frozen（L364） |
| `text/` | 334 | 文本清洗 | **框架内 0 调用**（只有 tests 和文档） | frozen（L362-363） |
| `_compat/` | 84 | “3.14 兼容”工具 | 只有 `core/scheduling/task_manager.py:36` 用 `get_task_info` | internal（L372） |

总计约 4032 LOC，其中**框架自身真正依赖**的只有：misc 的配置辅助和 load_object、resource_manager、func_tools、ring_buffer、redis_cli、parsing.page_utils 和 time_format、_compat.get_task_info，约 1300 LOC。其余约 2700 LOC 是面向用户的工具或死代码。

import-linter 中与本切片相关的例外（pyproject.toml）：`crawlo.utils -> crawlo.middleware.priority`、`crawlo.utils.func_tools -> crawlo`、`crawlo.utils.misc -> crawlo.plugin`、`crawlo.utils.misc -> crawlo.spider`、`crawlo.utils.resource_manager -> crawlo.core.application`，共 5 条。parsing/curl_parser 还会导入 `crawlo.http.request`（http 不在 layers 中，所以 linter 不报）。ruff 对 `crawlo/utils/__init__.py` 有 F401 豁免（pyproject.toml:32）。

## 逐文件审计

### crawlo/utils/__init__.py (81 行)
- 职责：再导出 response_helper、fingerprint、encoding、middleware.priority；`__getattr__` 懒导出 RequestSerializer 和 batch 的 4 个符号。
- 结论：**重写**（保持导出面不变，修 bug，去掉 utils→middleware 反向依赖）。
- 符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | 顶层 eager 再导出（response_helper/fingerprint/encoding） | 10-25 | 是 | `import crawlo.utils` 实测 14ms，并拉入 w3lib；任何 `crawlo.utils.xxx` 子模块导入都要付这份成本 | 全部改成 `__getattr__` 懒导出（PEP 562 映射表），子模块导入不再连带 |
  | middleware.priority 再导出 | 28-33 | 是（frozen，api-surface L178） | 下层 utils 反向导入上层 middleware，需要一条 linter 例外，并顺带导入 `crawlo.middleware` 包 | 改成懒导出；或把 `priority.py` 下沉到 `crawlo/settings/priorities.py`，middleware 和 utils 都从那里导入 |
  | `__getattr__` | 36-53 | — | **BUG**：在函数内 `from .batch import ...` 绑定的是局部变量，`globals().get(name)` 返回 None。`crawlo.utils.BatchProcessor` 和 `from crawlo.utils import BatchProcessor` 都得到 None **[已验证]**。docstring 还引用了已不存在的 `crawlo.network` | 映射表 `{name: (module, attr)}` + `importlib.import_module` + `getattr`，结果写回 `globals()` 缓存 |
  | `__all__` | 56-81 | — | 无问题 | 加一个测试，逐个断言 `getattr(crawlo.utils, n) is not None` |
- F401 豁免：只是因为再导出。改成映射表懒导出后不再有未使用的 import，可以删掉豁免。
- 调用方：全局。仓库内没有任何地方通过 `crawlo.utils` 顶层取 batch 符号（grep 为空），所以这个 bug 没人发现。

### crawlo/utils/misc.py (385 行)
- 职责：模块遍历、`load_object`、配置读取辅助。
- 结论：**拆分**。`load_object` 迁到 `crawlo/plugin.py`（或不依赖 spider 的 `utils/importing.py`）；配置辅助并入 `settings/`（见目标设计）；`walk_modules` 和 `iter_spider_classes` 删除（不需要弃用期：0 调用方，也不在 api-surface）；misc.py 保留为 re-export 加 DeprecationWarning 的薄 shim，2.0 再删。
- 符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `walk_modules` | 15 | 否 | crawlo/tests/examples/docs 中 0 调用 **[已验证 grep]**；会吞掉子模块的 ImportError | 删除（spider/loader 有自己的实现） |
  | `iter_spider_classes` | 48 | 否 | 0 调用；它是顶层 `from crawlo.spider import Spider`（L12）的唯一原因，导致 `import crawlo.utils.misc` 冷启动 86ms 并拉入 spider 包 **[已验证]**，还占一条 linter 例外 | 删除，L12 的 import 随之消失 |
  | `load_object` | 67 | 半公开（docs/guides/plugin-development.md、api-surface L154 提到） | (1) api-surface L154 写“路径优先”，代码是**插件注册表优先**（L79-82），文档和代码矛盾；(2) **BUG**：点路径分支 L97 `except (ImportError, AttributeError): pass` 丢掉了真实原因。模块存在但内部依赖缺失时，只报“既不是有效路径也不是已注册插件” **[已验证 `_lo/pkgx/broken.py`]**，用户无法知道缺的是哪个包；(3) L98 注释“回退到插件注册表”与实际顺序不符 | 迁到 plugin.py；先尝试 import，失败后再查注册表，最后 `raise ImportError(...) from last_exc` 保留原因；按照文档统一成“路径优先”，或者修改文档（行为变化需要配置开关，建议修文档，并只把异常链修好） |
  | `safe_get_config` + 6 个 overload | 108-170 | 半公开（docs api/index.md:640） | (1) `value_type` 只处理 int/float/bool；str/list/dict 被**静默忽略**，返回原值（`value_type=str` 返回 int **[已验证]**）。crawlo 中 7 处用 str、1 处 list、1 处 dict；(2) 转换失败静默返回 default（`'abc'`→default），配置写错没有任何提示；(3) bool 语义：不在 `0/false/no/off/''` 集合中的任意字符串都算 True；(4) overload 声明不准确（`default: None` 时返回 `bool` 等） | 迁成 `settings.get_as(key, type, default)`（见目标设计）；shim 保留原语义 |
  | `safe_get_path` | 173 | 否 | 逻辑正确；与 safe_get_config 重复了取值三分支 | 并入 `SettingsView.get_path` |
  | `_SENTINEL` | 214 | 否 | 定义了但**未使用** | 删除 |
  | `get_browser_config` | 216 | 否 | 假定 `settings.get` 存在（传 dict 能用，传 None 会崩）；值为 None 和“未设置”无法区分 | `settings.get_layered(key, prefixes=(PREFIX, 'BROWSER'), default)` |
  | `get_browser_config_int` | 250 | 否 | 无问题 | 同上，加类型参数 |
  | `get_browser_config_bool` | 259 | 否 | bool 只认 `'1'/'true'`：`'yes'` 在这里是 False，在 safe_get_config 里是 True **[已验证]** | 统一用 `_to_bool` |
  | `get_browser_config_list` | 271 | 否 | 与 `SettingManager.get_list` 重复（setting_manager.py:379） | 复用 |
  | `ConfigUtils.get_config_value` | 288 | 否 | 只被 `core/initialization/built_in.py` 用（L85-94、203、210）；又是第 4 套 bool 语义（`1/true/yes/on`） | 并入 SettingsView；built_in 直接用 SettingManager |
  | `ConfigUtils.has_config_prefix` | 336 | 否 | built_in.py:71,82 | `SettingsView.has_prefix` |
  | `ConfigUtils.merge_config_sources` | 356 | 否 | built_in.py:124；与 SettingManager.set_settings(module) 功能重复 | 删除，改用 SettingManager |
- 调用方：`safe_get_config` 主要集中在 cluster/coordinator_lifecycle(29)、queue_backpressure(25)、queue/config(22)、core/engine(22)、queue_manager(16)、aioredis_filter(13)，以及各 downloader；tests 40 处、examples 2 处。`get_browser_config*` 只在 playwright/cloakbrowser/camoufox/drissionpage 下载器中使用。
- “约 250 次”核对：crawlo 中 safe_get_config 196 + get_browser_config* 63 + safe_get_path 14 + ConfigUtils 12 ≈ 285 处。四种 bool 解析各不相同：safe_get_config（宽松，未知值为 True）、get_browser_config_bool（只认 1/true）、ConfigUtils（1/true/yes/on）、`SettingManager.get_bool`（setting_manager.py:362，遇到未知值直接 raise）。

### crawlo/utils/time_utils.py (368 行)
- 职责：面向用户的时间解析、格式化和时区工具。
- 结论：**重写内部实现**，公开签名保留（frozen）。用 stdlib `zoneinfo` 替换 pytz，用 `calendar` 加手写月份加法替换 relativedelta，dateparser 改为懒导入。框架自身（log_stats）不再使用本模块。
- 依赖成本 **[已验证]**：冷启动 `import crawlo.utils.time_utils` 35ms（dateparser 约 12ms，其余来自连带的 crawlo.utils 包），第一次 `time_diff` 又要 36ms（dateparser 首次解析时加载语言数据），合计约 71ms（本机，Python 3.12）。brief 中的 160ms 可能是较慢机器或含其他启动开销的数据，量级吻合。`import crawlo` 本身不加载 dateparser/pytz/dateutil（已验证）；但只要启用 LogStats 扩展就会加载。
- 符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | 模块级 `import pytz` / `dateutil` / `dateparser` | 9-18 | — | pytz 和 dateutil 是硬依赖，stdlib 已能替代；dateparser 是 import 时加载 | `zoneinfo.ZoneInfo`；`dateparser` 在 `parse()` 内部懒导入 |
  | `TimezoneType` | 25 | 是（类型别名） | 引用了 pytz 类型 | `Union[str, tzinfo]` |
  | `COMMON_FORMATS` | 28 | 否 | 无问题；可以先试 `datetime.fromisoformat`（3.11+ 支持完整 ISO） | 加 fromisoformat 快速路径 |
  | `TimeUtils._try_strptime` | 57 | 否 | 无问题 | — |
  | `TimeUtils.parse` | 67 | 是 | 先用 dateparser 再用 strptime，标准格式也要付 dateparser 的成本；`'01/02/2025'` 被解析成 1 月 2 日（dateparser 默认 MDY），与 COMMON_FORMATS 中的 `%d/%m/%Y` 顺序矛盾 | 先 fromisoformat，再 strptime，最后才用 dateparser（可选）。顺序变化属于行为变化，需要开关 `TIME_PARSE_PREFER_DATEPARSER=True` 保持旧行为 |
  | `format` | 101 | 是 | 无问题 | — |
  | `to_timestamp` | 118 | 是 | naive 时间按本地时区解释，未在文档中说明 | 补文档 |
  | `from_timestamp` | 129 | 是 | 无问题 | — |
  | `time_diff` | 137 | 是 | aware 与 naive 混合时抛 TypeError，被 `except` 之外的路径直接抛出 **[已验证]**：`time_diff("2025-01-01T00:00:00Z","2025-01-01 00:00:00")` 抛 TypeError，与“失败返回 None”的契约不符 | 捕获后返回 None，或统一转成 aware |
  | `add` | 155 | 是 | 依赖 relativedelta | 手写月份加法（clamp 到月末） |
  | `now` | 174 | 是 | 无问题 | — |
  | `iso_format` | 187 | 是 | 无问题 | — |
  | `to_timezone` | 195 | 是 | 用 pytz 时 `astimezone` 是正确的 | zoneinfo |
  | `to_utc` | 208 | 是 | 无问题 | `timezone.utc` |
  | `to_local` | 213 | 是 | “本地”被硬编码成 `Asia/Shanghai` | 改为系统本地时区（`astimezone()`）属于行为变化，需开关；至少在文档中写明 |
  | `from_timestamp_with_tz` | 218 | 是 | **BUG**：pytz 时区配合 `replace(tzinfo=...)` 得到 LMT 偏移 `+08:06`；而且是先按本地时间构造再替换 tz，结果时刻错误 **[已验证]**：`from_timestamp_with_tz(0,'Asia/Shanghai')` 得到 `1970-01-01 08:00:00+08:06` | `datetime.fromtimestamp(ts, tz=ZoneInfo(tz))` |
  | `date_range` | 231 | 否（未在 api-surface 列出） | 无问题 | — |
  | `is_recent` | 254 | 否 | 未来时间返回 True **[已验证]**；aware 输入抛 TypeError **[已验证]** | `0 <= delta < days` |
  | `truncate` | 269 | 否 | 与 `text.truncate` 同名，含义不同 | 保留，补文档 |
  | 模块级函数 `parse_time` … `truncate` | 292-350 | 是（L38 所列） | 无问题（只是转发） | — |
- 调用方：框架内只有 `extensions/log_stats.py:22,32,33`：先把 `now()` 格式化成字符串，再交给 `time_diff()` 用 dateparser 解析回来。字符串往返完全没有必要，启用 LogStats 就会在 spider close 时付出 dateparser 的加载和解析成本。应改用 `time.monotonic()` 记时长、`datetime.now()` 记时间戳（字符串格式不变，统计输出不变）。`crawlo/__init__.py:55-69` 懒导出 TimeUtils 等符号。tests：test_date_tools.py、test_v2_deletion_checklist.py。

### crawlo/utils/file_downloader.py (421 行)
- 职责：独立的 aiohttp 附件下载器，面向用户，不走框架。
- 结论：**保留，修 bug，并与 FileMiddleware 共享文件名和类型校验逻辑**（抽出 `utils/files.py`）。它绕过了下载器、中间件、代理池和限速，文档要写明这一点。
- 符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | 常量 `DEFAULT_MAX_FILE_SIZE/DEFAULT_TIMEOUT/CHUNK_SIZE` | 25-27 | 否 | 定义了却没用：`__init__` 默认值和 L199 `8192` 是硬编码 | 使用这些常量 |
  | `FileDownloader.__init__` | 44 | 是（文档） | 构造时就 mkdir（有副作用）；文档 helpers-reference.md:56 写的是 `FileDownloader(save_dir=...)`，实际参数名是 `download_dir`，按文档调用会得到 TypeError；docs/guides/index.md:46 宣称支持“断点续传”，实际没有实现 | 修文档；mkdir 推迟到首次下载 |
  | `download` | 96 | 是 | (1) 每个文件的每次重试都新建 `ClientSession` 和 `TCPConnector`（L146-148），batch 下载时没有连接复用；(2) 大小上限只在**下载完成后**检查（L212），没有先看 Content-Length，也没有流式中断，下载 10GB 也会全部写盘；(3) 流式写入中途异常时**残留半截文件**，下一次重试因为 `rename_duplicates` 写到 `name_1.ext`，脏文件留在目录里 **[疑似，读 L190/L198-239 得出]**；(4) 404 也会重试；(5) `downloaded_size` 在非 200 的重试路径上不清零（但此时本来就是 0，无影响） | session 在实例级复用（`async with FileDownloader()`）；先查 Content-Length，流式累计超过上限立即中断；先写 `.part` 临时文件，成功后 rename，失败时删除；只对 5xx 和网络错误重试 |
  | `download_batch` | 255 | 是 | 无问题 | — |
  | `_generate_filename` | 292 | 否 | Content-Disposition 正则不支持 RFC 5987 `filename*=` | 与 FileMiddleware 共用实现 |
  | `_sanitize_filename` | 337 | 否 | 与 `middleware/file_middleware.py:202` 重复；未处理 `..`、空名和控制字符 | 共用 `files.sanitize_filename` |
  | `_handle_duplicate_filename` | 362 | 否 | 与 file_middleware.py:242 重复；存在 TOCTOU（检查与写入之间可能被抢先） | 共用，用 `open(..., 'xb')` 原子创建 |
  | `_is_allowed_content_type` | 386 | 否 | 与 file_middleware.py:264 重复 | 共用 |
- 调用方：crawlo/tests/examples 中**均无**（只有 docs 和 arch 测试中出现的旧路径字符串）。

### crawlo/utils/resource_manager.py (519 行)
- 职责：登记 `(resource, cleanup_func)`，按顺序容错清理，统计，泄漏检测。
- 结论：**重写成约 80 行的 `CleanupStack`**（语义类似 `contextlib.AsyncExitStack`，容错、LIFO），放到 `crawlo/core/`。删除依赖拓扑和优先级（框架内 0 处使用 `depends_on`/`priority` **[已验证 grep]**）。`ResourceType` 保留为兼容枚举，因为它出现在 `BasePipeline.register_resource` 的签名里（base_pipeline.py:389），用户 pipeline 可能会导入。
- 与 `core/resource_scope.py`（571 行）的关系：**确实是两套资源系统**，但职责不重叠。ResourceManager 负责单个 Crawler/Pipeline 的析构清单；ResourceScope 负责跨爬虫连接池引用计数、每轮泄漏快照和对象计数。实际情况是 ResourceScope 中**只有 `WeakBound` 被使用**（extensions/monitor/base.py:13），`ResourceScope`、`shared_resource_scope`、`get_scheduler_resource_scope` 在 crawlo/tests 中 0 调用方 **[已验证 grep]**。建议：1.8 把 WeakBound 移到 `core/weakref_utils.py`，ResourceScope 其余部分标记实验性或弃用（由 core 切片决定）；资源清理统一只用 CleanupStack 一套。
- 符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `ResourceType` | 22 | 否（但出现在 BasePipeline 签名中） | 与 `downloader/wait_strategies.py:37` 的 `ResourceType` 同名，含义不同 | 保留枚举，只作为标签使用 |
  | `ResourceStatus` | 36 | 否 | 无问题 | 简化为 bool |
  | `ManagedResource.__init__/cleanup/get_lifetime` | 47/64/88 | 否 | `cleanup` 中 `raise e` 改写了 traceback 起点（小问题）；`iscoroutinefunction` 判断加上返回值是否为协程的判断是冗余的 | 统一 `r = fn(res); if inspect.isawaitable(r): await r` |
  | `ResourceManager.__init__` | 106 | 否 | 构造时创建 `asyncio.Lock()`（3.10+ 安全） | — |
  | `register` | 121 | 否 | 无问题 | — |
  | `register_with_dependencies` | 178 | 否 | 0 调用方（只出现在自身 docstring 中） | 删除 |
  | `cleanup_all` | 225 | 否 | (1) docstring 和模块头写的是 LIFO，`reverse` 参数却被**忽略**，无依赖时实际是 **FIFO** **[已验证]**：a,b,c 的清理顺序是 a,b,c。Crawler 先注册 engine（_crawler.py:248），engine 后注册 downloader（engine.py:253），所以先关 engine、再关 downloader，而 engine.close_spider 本身也会关 downloader（engine.py:607）→ downloader.close **被调用两次** [疑似，依赖各下载器 close 幂等]；(2) 失败时 `active_resources` 不减，`cleaned_resources` 也把失败项算进去，统计漂移 **[已验证]**；(3) 空列表时返回的字典缺少 `cleaned_resources` 键（与非空时形状不一致）**[已验证]** | LIFO（`reversed`）；统计用一个计数器；返回值用 dataclass |
  | `_compute_cleanup_order` | 307 | 否 | **BUG**：选中节点 X 之后，应该递减 **X 所依赖**的节点的入度，代码却递减了**依赖 X** 的节点（L349-352）。链式依赖 C→B→A 的结果是：误报 “Circular dependency detected”，顺序为 C,A,B，A（被依赖的池）先于 B 关闭 **[已验证 _rm_probe.py]**。框架内目前没人用 depends_on，属于潜伏 bug | 随拓扑功能一起删除 |
  | `cleanup_by_type` | 356 | 否 | 0 调用方 | 删除 |
  | `get_active_resources` | 386 | 否 | 只有 tests 使用 | 保留 |
  | `get_resources_by_type` | 390 | 否 | 0 调用方 | 删除 |
  | `detect_leaks` | 394 | 否 | 只有 scheduler.py:209 使用，而 scheduler 的 `ResourceManager("scheduler_daemon")`（scheduler.py:34）**从未 register 过任何东西**，所以泄漏检测永远为空 **[已验证 grep]** | 删除 scheduler 中这段死监控，改用 ResourceScope/ObjectCounter，或直接删除 |
  | `get_stats` | 419 | 否 | scheduler 用，结果永远为 0 | 同上 |
  | `clear` | 427 | 否 | 3 个 try/except 包着不可能失败的 `list.clear()` | 一行 |
  | `_get_active_by_type/_get_cleanup_stats` | 448/457 | 否 | 见上 | — |
  | `__aenter__/__aexit__` | 466/470 | 否 | 无问题 | 保留 |
  | `_resolve_runtime_context` | 476 | 否 | utils 反向导入 core.application（linter 例外） | 删除 |
  | `get_resource_manager` / `cleanup_all_managers` | 489/506 | 否 | crawlo 内 **0 调用方**，只有 tests（test_file_handle_leak/thread_leak/circular_reference_leak/phase8_step84）使用；`RuntimeContext.resource_managers`（core/application.py:159）只为它们存在 | 弃用：tests 改为直接构造实例；1.8 加 DeprecationWarning |
- 调用方：`crawler/_crawler.py:25,93,248,316,354`、`crawler/_process.py:289`、`core/engine.py:251-257`、`pipelines/base_pipeline.py:61,203,287,370,385-401,612`、generic_sql/hbase/elasticsearch/dedup(mysql、redis)/file(csv、json)、`pipelines/manager.py:255-259`、`commands/scheduler.py:24-34,204,209,257`、`commands/cleanup.py:72-75`。

### crawlo/utils/func_tools.py (52 行)
- 职责：`transform(gen, response)` 把同步或异步生成器统一成异步生成器，并把异常 yield 出去。
- 结论：**合并到 `core/engine_helpers.py`**（唯一调用方，engine_helpers.py:21,436-483），同时消除 `crawlo.utils.func_tools -> crawlo` 这条 linter 例外（它导入 Response/Request/Item 只是为了一个类型别名）。原路径保留 re-export shim。
- 符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `T` | 8 | 否 | 只为类型而导入 crawlo 顶层 | `TYPE_CHECKING` |
  | `transform` | 11 | 否 | `response` 参数未使用；engine_helpers 已经用 `_coerce_async/_coerce_sync`（L509-518）包过一层，等于每个 item 多走一层 async gen。热路径上多一次 `__anext__` 调用 | 把 “异常→yield” 合并进 `_coerce_*`，省掉一层生成器；CancelledError 处理保持原样（正确） |
- 调用方：只有 core/engine_helpers.py。

### crawlo/utils/ring_buffer.py (123 行)
- 职责：定长 deque + 百分位。
- 结论：**保留**（纯函数、零依赖、位置合理）。
- 符号：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `percentile` | 28 | 否 | 无问题（线性插值，与 numpy 一致） | — |
  | `percentiles` | 56 | 否 | 无问题 | — |
  | `RingBuffer` 及其所有方法（`__init__`、capacity、`__len__`、clear、append、extend、sum、mean、max、min、percentile、percentiles、snapshot） | 62-123 | 否 | 无问题；每次求百分位都 O(n log n) 排序，n ≤ 1000，指标采集频率低，可以接受 | — |
- 调用方：downloader/aiohttp_downloader.py、extensions/eventloop_lag.py、pipelines/generic_sql.py、tests/unit/test_eventloop_lag.py。

### crawlo/utils/decorators.py (27 行)
- 结论：**删除**（不需要弃用期：0 调用方 **[已验证 grep crawlo/tests/examples/docs]**，也不在 api-surface）。
- | `memoize_method_noargs` | 10 | 否 | 0 调用；缺 `functools.wraps` | 需要时用 `functools.cached_property` |

### crawlo/utils/redis_cli.py (66 行)
- 职责：CLI 中 Redis URL 的 5 级回退。
- 结论：**移到 `crawlo/commands/_redis_url.py`**（调用方全在 commands 中），原路径留 shim；逻辑保留。
- | `DEFAULT_REDIS_URL` | 26 | 否 | 无问题 | — |
  | `_parse_flag` | 29 | 否 | 不支持 `--redis-url=xxx` 写法 | 一起支持 |
  | `resolve_redis_url` | 37 | 否 | docstring 写“四级”，实际是五级；`settings: Optional[dict]` 类型标注过窄（实际会传 SettingManager） | 修正文档和类型 |
- 调用方：commands/cluster.py:79、migrate_queue.py:36、dead_letter.py:28,45,134,177,211,247；tests/unit/test_redis_cli_url.py。

### crawlo/utils/adaptive_selector/ (__init__ 40 + element_fingerprint 225 + similarity_matcher 380 + storage 355 行)
- 职责：`response.css/xpath(..., adaptive=True)` 命中时保存元素指纹（标签、文本、属性、DOM 路径、父节点、兄弟、子节点）；选择器失效时扫描同标签元素，用 SequenceMatcher 加权评分，重新定位元素。指纹按 domain + identifier@path_hash 存进 sqlite（默认 CWD 下的 `adaptive_fingerprints.db`，WAL）或 redis hash，外层再加 128 条的 LRU。
- **未使用时的成本** **[已验证]**：`import crawlo` 后 `crawlo.utils.adaptive_selector` 和 `sqlite3` 都不在 sys.modules 中；`Response.xpath` 只多一次 `if adaptive:` 判断。运行时成本约等于 0，唯一的常驻代价是 Response 的 mixin 继承和类属性。不需要做成 extra（依赖只有 stdlib 和本来就有的 lxml/parsel，redis 可选）。
- **与 `http/response_adaptive.py` 的耦合**：mixin 用类级全局状态（`_adaptive_storage` 等）加 `atexit`，被同进程所有 crawler 共享；sqlite 和 redis 都是**同步 I/O，直接在事件循环里执行**（每次命中都要 retrieve + 可能的 save + commit）；settings 从未被传入（见 bug A2）。
- 结论：**保留功能，迁出 utils**。新位置是 `crawlo/http/adaptive/`（或 `crawlo/extensions/adaptive_selector/`），原路径保留 re-export shim（frozen）。用 crawler 级的 `AdaptiveSelectorService`（在 crawler open 时根据 settings 构建、close 时关闭）替换类级全局状态；Response 通过 `request.meta`/crawler 上下文拿到这个服务。`configure_adaptive` 保留，用于独立使用场景。存储调用用 `asyncio.to_thread`，或者至少保证不在热路径上 commit。
- element_fingerprint.py：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `_FORBIDDEN_ATTRS` | 28 | 否 | 列表太短（没有 `data-v-*`、`nonce`、csrf 等） | 可配置 |
  | `ElementFingerprint.__init__/from_element/to_dict/from_dict/__repr__` | 40/63/107/126/156 | 是 | `from_element` 每个候选都递归求路径（O(depth)），还要遍历兄弟节点（O(siblings)）；在 5000 个候选的大列表上近似平方复杂度 | 在 matcher 中缓存父节点的路径和兄弟列表 |
  | `_clean_attributes` | 166 | 否 | 无问题 | — |
  | `_get_element_path` | 185 | 否 | 递归实现，深层 DOM 有栈深风险（lxml 一般在 255 层内，低风险） | 改迭代 `iterancestors()` |
  | `extract_domain_from_url` | 202 | 否 | IPv6 netloc 按 `:` 切分出错 | `urlparse(url).hostname` |
- similarity_matcher.py：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `DEFAULT_WEIGHTS` / `__init__` | 39/49 | 是 | `weights or DEFAULT_WEIGHTS` 直接共享类字典，实例修改会污染全局 | `dict(...)` 复制一份 |
  | `calculate_similarity` | 72 | 是 | 无问题 | — |
  | `find_best_matches` | 178 | 是 | L202-206 if/else 两个分支完全相同，注释说“按深度±1缩小范围”但没有实现 | 删掉死分支，或者真正实现 |
  | `_calculate_dict_diff` | 254 | 否 | L285、L289 判断冗余 | 简化 |
  | `find_similar_elements` | 298 | 是 | L324-332 的两个分支相同；“跳过第一个 100% 匹配”的前提是它就是参照元素本身，参照元素已经变化时会误跳过一个真实兄弟元素 [疑似] | 传入参照元素本身，用 `is` 排除 |
- storage.py：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `StorageBackend` | 29 | 否 | 无问题 | 改成 Protocol |
  | `SqliteStorage.__init__/_ensure_connection/_create_connection/_setup_database/save/retrieve/close/__enter__/__exit__/__del__` | 70-176 | 是 | 同步阻塞；每次 save 都 commit；`_create_connection` 中 WAL 切换最多重试 100 次并 `time.sleep`（阻塞事件循环）；默认相对路径 = CWD（仓库根目录和 examples/real_world_catalog 下都已有残留的 `adaptive_fingerprints.db` 文件，就是证据） | 路径默认放到项目的 `.crawlo/` 目录；I/O 用 to_thread |
  | `RedisStorage.__init__/_make_key/_make_hash_key/save/retrieve/close` | 185-231 | 是 | 在异步框架里使用**同步** redis 客户端，阻塞事件循环 | 用 redis.asyncio，或 to_thread |
  | `FingerprintStorage.__init__` | 242 | 是 | 用 host/port/password 拼 URL 时没有对密码做 URL 编码（含 `@`、`/` 的密码会出错）[疑似]；忽略 `REDIS_URL` 设置 | `urllib.parse.quote`；优先用 REDIS_URL |
  | `_make_identifier/save/retrieve/clear_cache/close` | 290-355 | 是 | `retrieve` 未命中时回查旧 key，每次 miss 打 2 次后端 | 可以接受（兼容旧数据） |
- 调用方：只有 `http/response_adaptive.py:71,128,160,197,304`；tests：test_adaptive_*（5 个文件）、test_storage_backends、test_shell。

### crawlo/utils/parsing/ (__init__ 26 + curl_parser 324 + page_utils 158 + time_format 64 行)
- 结论：整体 frozen，路径保留。内部**拆分**：`page_utils` 移到 `crawlo/downloader/browser/actions.py`（3 个浏览器下载器共用）；`time_format` 移到 `crawlo/commands/_fmt.py`；`curl_parser` 留在原处或移到 `crawlo/http/curl.py`（它依赖 http.Request，留在 utils 层不合理）。原路径都留 shim。
- curl_parser.py：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `_VALUE_OPTIONS` | 20 | 否 | **未使用**；缺 `-x` | 删除，或真正用于解析 |
  | `_FLAG_OPTIONS` | 37 | 否 | 无问题 | — |
  | `CurlParser.parse` | 51 | 是 | (1) **BUG**：L73-74 在 shlex 之前把所有连续空格压成一个，**引号内的 body 被篡改**（`'a  b    c'`→`'a b c'`）**[已验证]**；(2) JSON/form 的判断依赖 `-H Content-Type` 出现在 `-d` **之前**，Chrome 复制的命令里顺序通常是 `-H … --data-raw`，问题不大，但反过来时 body 不会被解析成 json_body **[已验证]**；(3) 多个 `-d` 会互相覆盖（curl 的行为是用 `&` 拼接）；`--json`、`--data-urlencode`、`-F` 被当成未知选项静默丢弃；(4) 不处理 Windows cmd 的 `^` 转义 | 删掉空白压缩（shlex 本身就能处理）；先收集全部参数，最后再根据 Content-Type 解析 body；支持 `--json` 和多个 `-d` |
  | `CurlParser.to_request` | 263 | 是 | 无问题（已验证 auth/verify/allow_redirects/timeout 都被 Request 接受） | — |
  | `_ensure_value/_parse_form_data/_parse_cookies` | 278/284/303 | 否 | `_parse_cookies` 与 `utils/request/response_helper.parse_cookies` 重复 | 复用 |
  - 调用方：commands/shell_core.py:176-184。shell_core 提示“pip install crawlo[curl]”，但 CurlParser 只用 stdlib，这个 extra 是误导。
- page_utils.py：
  | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `SelectorConverter.detect_selector_type` | 22 | 是 | **BUG**：正则 `/\w+` 会匹配 CSS 属性值中的斜杠，`a[href="/path"]` 被判成 xpath **[已验证]**，导致浏览器动作用 xpath 引擎执行 CSS 选择器并失败；`startswith('//')` 已被 `startswith('/')` 覆盖，是冗余判断 | 只看前缀：`/`、`(`、`./`、`xpath=`；其他一律当 CSS。属于行为变化，但旧行为本身是误判，建议作为 bugfix 处理并在 release note 中说明 |
  | `normalize_selector` | 58 | 是 | 无问题 | — |
  | `xpath_to_css` | 84 | 是 | 只被 tests 使用 | 保留 |
  | `PageActionHandler.get_actions_from_request` | 127 | 是 | 无问题 | — |
  | `extract_selector` | 145 | 是 | 无问题 | — |
  | `update_selector` | 153 | 是 | 0 调用方 | 保留（frozen） |
  - 调用方：downloader/drissionpage_downloader.py:28、cloakbrowser_downloader.py:37、playwright_actions.py:12；tests/unit/test_page_action_handler.py。
- time_format.py：`format_datetime`(8)、`format_duration`(20)、`get_time_until_next`(45)：均无问题（只输出中文）。`get_time_until_next` 在 crawlo 中 0 调用方。调用方：commands/job_executor.py:18、scheduler.py:17。

### crawlo/utils/text/ (__init__ 34 + cleaner 300 行)
- 职责：面向用户的文本清洗，框架内 **0 调用方** **[已验证]**。
- 结论：**保留**（frozen），修 bug；docs/guides/helpers-reference.md:27-47 引用的 `TextCleaner.clean/strip_spaces/strip_tags/normalize_whitespace/remove_blank_lines/replace` **都不存在**，需要重写文档。
- | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `TextCleaner.remove_html_tags` | 21 | 是 | 非 str 输入返回 `str(x)`，`None` 变成 `'None'` **[已验证]**；正则剥标签对 `<a title="x>y">` 处理错误 | None 返回 `''`；可选用 lxml 实现 |
  | `decode_html_entities` / `remove_extra_whitespace` / `normalize_unicode` | 39/52/84 | 是 | 无问题 | — |
  | `remove_special_chars` | 67 | 是 | 只保留 `\w`、空白和 CJK，会删掉全角标点（文档没说清） | 补文档 |
  | `clean_text` | 97 | 是 | 无问题 | — |
  | `extract_numbers` / `extract_emails` | 139/154 | 是 | email 正则 `[A-Z|a-z]` 中多了一个字面量 `|` | 修正正则 |
  | `extract_urls` | 169 | 是 | `[$-_@.&+]` 是从 `$` 到 `_` 的**字符区间**，会把引号、尖括号等也吞进 URL | 用 `https?://[^\s<>"']+` |
  | `extract_phones` | 188 | 是 | 中国号码格式写死 | 补文档 |
  | `strip_control_chars` | 208 | 是 | **BUG**：docstring 说只删 `\x00-\x1f`，实际删掉了**所有非 ASCII 且非 CJK 的字符**：`"café naïve こんにちは ，。😀"` → `'caf nave   '` **[已验证]**，会静默破坏非中文文本 | `re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', '', text)`（按 keep 参数调整）。修正属于行为变化，但旧行为与文档相反，按 bugfix 处理 |
  | `truncate` | 221 | 是 | **BUG**：当 `max_len < len(ellipsis)` 时，返回结果比原文还长：`truncate("abcdef",2)` → `'abcde...'` **[已验证]** | `max(0, max_len-len(ellipsis))`，如果 `max_len <= len(ellipsis)` 就直接返回 `ellipsis[:max_len]` |
  | 模块级 13 个转发函数 | 238-300 | 是 | 无问题 | — |
- 调用方：tests/integration/test_cleaners.py、tests/arch/test_v2_deletion_checklist.py:297。

### crawlo/utils/_compat/ (__init__ 11 + py314_compat 73 行)
- 结论：**删除**（api-surface L372 标为 internal、不承诺；建议加一个版本的 DeprecationWarning 作为缓冲，成本很低）。把 `get_task_info` 内联到 `core/scheduling/task_manager.py`（它和 3.14 无关，只用了 3.8 就有的 Task API）。
- | 符号 | 行 | 公开API | 问题 | 更好的方案 |
  |---|---|---|---|---|
  | `HAS_SUBINTERPRETERS` / `InterpreterPoolExecutor` | 16-22 | internal | 3.14 的 `InterpreterPoolExecutor` 在 `concurrent.futures` 中，不在 `concurrent.interpreters`，所以即使在 3.14 上它也永远是 False，回退到 ProcessPoolExecutor [疑似，本机 3.12 无法复现]；0 调用方 | 删除 |
  | `get_executor` | 25 | internal | 0 调用方 | 删除 |
  | `render_template` | 33 | internal | 只是 `str.format`，名字暗示支持 PEP 750，其实没有；0 调用方 | 删除 |
  | `get_task_info` | 44 | internal | 无问题 | 内联到 task_manager |
  | `_compat/__init__` 的 `import *` | 8-11 | — | 需要 F401/F403 豁免 | 删除 |

## 跨文件问题

1. **配置读取有 4 套 bool 语义**：misc.py:159-166（宽松）、misc.py:259-268（只认 1/true）、misc.py:320-323（1/true/yes/on）、setting_manager.py:362-377（严格，未知值 raise）。另外 `response_adaptive.py:49-54` 还有自己的 `_get`。同一个配置值 `'yes'` 因为读取路径不同，可能得到 True、False 或异常 **[已验证]**。
2. **文件下载逻辑重复**：file_downloader.py:292-415 与 middleware/file_middleware.py:157-296 的 `_get_filename/_sanitize_filename/_handle_duplicate_filename/_is_allowed_content_type` 几乎逐行一致，两边各自维护。
3. **utils 层反向依赖上层**（5 条 linter 例外）：`__init__`→middleware.priority、func_tools→crawlo、misc→plugin/spider、resource_manager→core.application；另外 parsing/curl_parser→http.request 没被 linter 抓到（http 不在 layers 中）。按目标设计迁移后，这 5 条例外全部可以删除。
4. **两套资源系统**：utils/resource_manager.py（在用）和 core/resource_scope.py（除 WeakBound 外未使用），另有 `RuntimeContext.resource_managers`（application.py:159）只服务于测试用的全局单例。
5. **两个 `ResourceType`**：utils/resource_manager.py:22 和 downloader/wait_strategies.py:37。
6. **两个 `truncate`**：time_utils.truncate 和 text.truncate（同名，含义不同，都在公开 API 中）。
7. **两个 cookie 解析**：parsing/curl_parser.py:303 和 utils/request/response_helper.parse_cookies。
8. **同步阻塞 I/O 进入事件循环**：adaptive_selector 的 sqlite 和 redis（storage.py:126-153、209-227），在 parse 回调里同步执行。
9. **死代码**：misc.walk_modules/iter_spider_classes/_SENTINEL、decorators.py 整个文件、ResourceManager.register_with_dependencies/cleanup_by_type/get_resources_by_type、`get_resource_manager/cleanup_all_managers`（只有 tests 用）、_compat 中除 get_task_info 外全部、curl_parser._VALUE_OPTIONS、file_downloader 的 3 个常量、similarity_matcher 中两处 if/else 死分支、scheduler 中空 ResourceManager 的监控循环。
10. **文档与代码不一致**：api-surface L154（load_object“路径优先”）、helpers-reference.md（FileDownloader 的 `save_dir` 参数、TextCleaner 中 6 个不存在的方法）、guides/index.md:46（“断点续传”）、configuration/index.md:358（ADAPTIVE_SIMILARITY_THRESHOLD 默认写 0.0，default_settings.py:818 是 30.0，实际生效的又是 0，见 A2）、response_adaptive.py:264 引用了不存在的 `ADAPTIVE_SELECTOR_ENABLED`。

## 目标设计

```
crawlo/settings/
    setting_manager.py   + get_as(key, type, default, *, strict=False)
                         + get_layered(key, prefixes, default, type=None)   # 替代 get_browser_config*
                         + get_path(key, default)                           # 替代 safe_get_path
                         + has_prefix(prefix)
    coerce.py            to_bool / to_int / to_float / to_list / to_dict（唯一一套转换规则）
    view.py              as_settings(obj) -> SettingsLike：None/dict/module/对象 → 只读视图，暴露相同的 get_* API
crawlo/plugin.py         + load_object（路径优先 → 注册表；保留异常链）
crawlo/core/cleanup.py   CleanupStack（LIFO、容错、可选统计；约 80 行）
crawlo/core/engine_helpers.py  吸收 transform
crawlo/http/adaptive/    fingerprint.py / matcher.py / storage.py / service.py（AdaptiveSelectorService，crawler 级）
crawlo/downloader/browser/actions.py   SelectorConverter / PageActionHandler
crawlo/commands/_redis_url.py, _fmt.py
crawlo/utils/
    __init__.py          纯 PEP 562 映射表懒导出（导出面不变）
    ring_buffer.py       保留
    time_utils.py        zoneinfo + 懒加载 dateparser，签名不变
    text/                保留，修 bug
    files.py             sanitize_filename / unique_path / content_type_matches（FileDownloader 与 FileMiddleware 共用）
    file_downloader.py   保留，复用 files.py 和实例级 session
    misc.py, func_tools.py, redis_cli.py, resource_manager.py, parsing/*, adaptive_selector/*  → re-export shim + DeprecationWarning（frozen 路径不发 warning，只转发）
```

**统一的配置读取 API（替代约 285 处 helper 调用）**：
- 所有组件拿到的 settings 都是 `SettingManager`（或 `as_settings()` 包装后的视图）。`safe_get_config(s, k, d, int)` 等价于 `as_settings(s).get_as(k, int, d)`。
- `get_as` 的默认行为与 safe_get_config 一致（转换失败返回 default 并打 debug 日志），`strict=True` 时抛出异常。`coerce.to_bool` 的真值集为 `{1,true,yes,on}`、假值集为 `{0,false,no,off,''}`；未知字符串在 legacy 模式下视为 True（保持 safe_get_config 的行为）。`SettingManager.get_bool` 新增接受 yes/on/no/off（原本这些值会 raise，属于纯扩展，不破坏兼容），未知值仍然 raise。
- `get_browser_config_*(s, P, K, d)` 等价于 `s.get_layered(K, (P, 'BROWSER'), d, type=int)`。
- 1.8 中 misc 的这些 helper 保持可导入，内部委托到新 API，并在调用处逐步迁移（可以写机械化 codemod）。由于它们不在 api-surface 中，可以加 DeprecationWarning，2.0 删除。
- 不建议在 1.8 引入 pydantic 式的强类型 settings 模型（358 个 key，收益不抵成本）。只给热点分组（browser、queue、redis）加 `@dataclass(frozen=True)` 快照，由组件在 `from_crawler` 时一次性读取，以后再也不在热路径上反复调用 `safe_get_config`。

**公开面不变**：time_utils、text、parsing、adaptive_selector、`crawlo.utils` 顶层的符号全部原样可导入（修掉 None bug）。`ResourceType` 保留。

**需要的兼容开关**：`TIME_PARSE_PREFER_DATEPARSER`（默认 True = 旧行为）、`TIME_LOCAL_TZ`（默认 'Asia/Shanghai' = 旧行为）、`ADAPTIVE_LEGACY_GLOBAL_STATE`（默认 False；如有需要可以恢复类级全局状态）。

## 工作项

| ID | 内容 | 文件 | 风险 | 工作量 | 兼容策略 | 验证 |
|---|---|---|---|---|---|---|
| UB-1 | 修 `crawlo.utils.__getattr__` 返回 None 的问题，改成映射表懒导出，同时把 middleware.priority 也改为懒导出，删除 linter 例外和 F401 豁免 | utils/__init__.py, pyproject.toml | 低 | S | 导出面不变 | 新测试逐个 getattr 所有 `__all__` 名称且断言非 None；lint-imports 通过 |
| UB-2 | 修 adaptive 的 id 索引错位（A1）和 settings 未传入（A2）；`_handle_adaptive_result` 不再触发重新初始化；删除 ADAPTIVE_SELECTOR_ENABLED 的误导文案 | http/response_adaptive.py | 中 | S | 已保存的旧 key `base` 与 `base_0` 两种都查 | 复跑 `_adp/probe.py`：3 个元素全部重定位；configure_adaptive 后存储路径不变 |
| UB-3 | 新增 settings/coerce.py 和 get_as/get_layered/get_path/has_prefix/as_settings；misc 的 helper 改为委托；get_bool 支持 yes/on/no/off | settings/*, utils/misc.py | 中 | M | 旧 helper 语义保持（legacy 模式）；DeprecationWarning | 参数化测试：4 套旧 helper 在旧输入上输出不变 |
| UB-4 | 用 codemod 把 crawlo 内约 285 处 helper 调用迁到 settings API；browser、queue、redis 改为在 from_crawler 时读取 frozen dataclass 快照 | ~45 个文件 | 中 | L | 纯内部改动 | 全量测试；`grep safe_get_config crawlo` 只剩 shim |
| UB-5 | `load_object` 迁到 plugin.py：路径优先、保留异常链；删除 walk_modules/iter_spider_classes 和 misc→spider/plugin 两条例外 | plugin.py, utils/misc.py | 低 | S | misc.load_object 保留 re-export；修改 api-surface L154 的文字（或调整代码顺序，二选一，建议保持“注册表优先”并改文档，零行为变化） | `_lo/pkgx/broken` 场景下报错信息中包含 `not_installed_dep_zz` |
| UB-6 | ResourceManager 换成 core/cleanup.CleanupStack（LIFO）；删除拓扑排序和死方法；删除 scheduler 的空监控；`get_resource_manager` 加弃用警告；处理 engine/downloader 的重复 close | utils/resource_manager.py, core/cleanup.py, crawler/_crawler.py, core/engine.py, pipelines/base_pipeline.py, commands/scheduler.py | 中（清理顺序从 FIFO 改为 LIFO） | M | 加开关 `RESOURCE_CLEANUP_ORDER='fifo'` 可恢复旧顺序；ResourceType 保留 | 泄漏类测试（thread/file_handle/circular）；断言 downloader.close 只调用一次 |
| UB-7 | transform 合并进 engine_helpers 的 `_coerce_*`，每个 item 少走一层生成器 | utils/func_tools.py, core/engine_helpers.py | 低 | S | func_tools.transform 保留 shim | 回调输出相关测试；微基准 |
| UB-8 | time_utils：zoneinfo 替换 pytz、手写月份加法替换 relativedelta、懒导入 dateparser、修 from_timestamp_with_tz/is_recent/aware-naive；log_stats 改用 monotonic | utils/time_utils.py, extensions/log_stats.py, pyproject.toml | 低-中 | S | 签名不变；两个行为开关；pytz/python-dateutil 从核心依赖移除（如果其他模块不再使用；dateutil 可能被 dateparser 间接依赖） | test_date_tools；`-X importtime` 中 spider close 路径不再出现 dateparser |
| UB-9 | 抽出 utils/files.py；FileDownloader 改为 session 复用、`.part` 原子写入、提前和流式检查大小上限、只对 5xx 和网络错误重试；修文档 | utils/file_downloader.py, middleware/file_middleware.py, docs/guides/helpers-reference.md, index.md | 低 | M | 公开签名不变 | 新测试：中途断流后不残留文件；超过大小上限时提前中断 |
| UB-10 | adaptive 迁到 http/adaptive，引入 AdaptiveSelectorService（crawler 级）、存储 I/O 移出事件循环、默认路径不再是 CWD | utils/adaptive_selector/*, http/response_adaptive.py | 中 | M | 原路径 re-export；configure_adaptive 保留 | 现有 adaptive 测试全部通过；两个 crawler 不同配置互不影响 |
| UB-11 | parsing 修 bug：curl 空白压缩、body 解析顺序、多个 -d、`--json`；SelectorConverter 前缀判定；page_utils 和 time_format 迁出 | utils/parsing/*, downloader/*, commands/* | 低 | S | 原路径 shim | 补充 curl 和 selector 用例 |
| UB-12 | text 修 bug：strip_control_chars、truncate、extract_urls/emails 正则、None 处理；重写 helpers-reference 文档 | utils/text/cleaner.py, docs | 低 | S | 按 bugfix 处理，release note 中说明 | test_cleaners 补用例 |
| UB-13 | 删除 decorators.py；删除 _compat（get_task_info 内联到 task_manager） | utils/decorators.py, utils/_compat/*, core/scheduling/task_manager.py | 低 | S | _compat 为 internal，可保留一个版本的 warning shim | grep 确认 0 引用 |
| UB-14 | redis_cli 移到 commands，支持 `--redis-url=` 写法 | utils/redis_cli.py, commands/* | 低 | S | shim | test_redis_cli_url |
| UB-15 | WeakBound 移出 resource_scope；ResourceScope 其余部分标为实验性或弃用（与 core 切片协同） | core/resource_scope.py, extensions/monitor/base.py | 低 | S | — | lint-imports，删除 `extensions.monitor.base -> core.resource_scope` 例外 |

建议顺序：UB-1、UB-2（真 bug，改动小），然后 UB-5、UB-13、UB-7、UB-14（改动小、能去掉 linter 例外），再 UB-3 → UB-4（配置收敛主线），最后 UB-6、UB-8、UB-9、UB-10、UB-11、UB-12、UB-15。

## 发现的 bug

| # | 位置 | 描述与失败场景 | 复现 |
|---|---|---|---|
| A0 | utils/__init__.py:46-52 | `crawlo.utils.BatchProcessor/RedisBatchProcessor/batch_process/process_in_batches` 返回 **None**（函数内 import 绑定的是局部变量，`globals().get` 拿不到）。这些符号在 api-surface §16 中标为 frozen。用户执行 `from crawlo.utils import BatchProcessor; BatchProcessor(...)` 会得到 `TypeError: 'NoneType' object is not callable` | **已复现** |
| A1 | http/response_adaptive.py:233-249 | 保存时多个结果的 id 是 `base_0..base_n`，读取时第 0 个查的是 `base`（不带后缀），所以选择器失效后**第一个元素永远找不回来**；`find_similar('ps')` 对多结果的 identifier 永远返回空（因为存的是 `ps_0`） | **已复现**（3 个元素只重定位出 2 个；find_similar 结果为 0） |
| A2 | http/response_adaptive.py:230,238,294 → 40-91 | `_is_adaptive_enabled()` 不带 settings 调用，于是 (a) 所有 `ADAPTIVE_*` 设置在生产中**完全不生效**（后端、路径、阈值，都没有调用方传入 settings）；(b) 默认阈值实际为 0，而不是 default_settings.py:818 的 30；(c) `configure_adaptive(storage_file=X, threshold=77)` 之后，第一次 adaptive 查询就会把存储换回 CWD 下的 `adaptive_fingerprints.db`、阈值换回 0，指纹被写到别处 | **已复现**（存储文件路径和阈值都被改掉；临时 CWD 下生成了 .db/.db-wal/.db-shm） |
| A3 | utils/resource_manager.py:349-352 | 拓扑排序递减入度的方向写反：链式依赖 C→B→A 时误报循环依赖，清理顺序为 C,A,B，被依赖的 A 先于依赖它的 B 关闭 | **已复现**（框架内目前无人使用 depends_on，属于潜伏 bug） |
| A4 | utils/resource_manager.py:225-305 | 文档写 LIFO，`reverse` 参数被忽略，实际是 FIFO；失败时统计漂移（active_resources 不减）；空列表时返回值缺少 `cleaned_resources` 键 | **已复现** |
| A5 | core/engine.py:253 + 607 | downloader 既由 engine.close_spider 关闭，又登记在 crawler 的 ResourceManager 中，会再被关闭一次 | 疑似（取决于 close 是否幂等） |
| A6 | commands/scheduler.py:34,204-215 | scheduler 的 ResourceManager 从未 register 任何资源，泄漏检测和统计是空转 | 已验证（grep） |
| A7 | utils/misc.py:92-102 | `load_object` 吞掉真实的 ImportError：模块存在但缺少依赖时，报错变成“既不是有效路径也不是已注册插件” | **已复现** |
| A8 | utils/misc.py:154-166 | `safe_get_config(value_type=str/list/dict)` 静默不转换；4 套 bool 语义不一致（`'yes'` 在不同路径上分别得到 True、False 或 raise） | **已复现** |
| A9 | utils/time_utils.py:218-228 | `from_timestamp_with_tz(0,'Asia/Shanghai')` 得到 `+08:06` LMT 偏移 | **已复现** |
| A10 | utils/time_utils.py:151,265 | aware 与 naive 时间混合时 `time_diff`/`is_recent` 抛 TypeError，违背“失败返回 None”的契约；`is_recent` 对未来时间返回 True | **已复现** |
| A11 | utils/text/cleaner.py:218 | `strip_control_chars` 删掉所有非 ASCII 且非 CJK 的字符（é、ï、假名、全角标点、emoji 都会被删） | **已复现** |
| A12 | utils/text/cleaner.py:232-234 | `truncate("abcdef",2)` 返回 `'abcde...'`，结果比原文还长 | **已复现** |
| A13 | utils/parsing/page_utils.py:43-53 | `a[href="/path"]` 被识别为 xpath，浏览器下载器的动作会用错选择器引擎 | **已复现** |
| A14 | utils/parsing/curl_parser.py:73-74 | 在 shlex 之前压缩空白，篡改了引号内的请求体 | **已复现** |
| A15 | utils/file_downloader.py:190,198-239 | 中途失败后残留半截文件，重试时写到 `_1` 文件名；大小上限在整个文件下载完成后才检查 | 疑似（读代码） |
| A16 | utils/_compat/py314_compat.py:16-22 | 3.14 上 `InterpreterPoolExecutor` 从错误的模块导入，`HAS_SUBINTERPRETERS` 永远为 False | 疑似（本机 3.12 无法复现；无调用方，影响为零） |
| A17 | 文档 | helpers-reference.md:56（`save_dir` 参数会导致 TypeError）、:30-47（TextCleaner 中 6 个不存在的方法）；guides/index.md:46（“断点续传”未实现）；api-surface L154（顺序描述与代码相反）；configuration/index.md:358（默认值写错） | 已验证（对照源码） |
