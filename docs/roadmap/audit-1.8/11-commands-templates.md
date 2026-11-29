# 命令行与项目模板 审计

范围：`crawlo/cli.py`、`crawlo/commands/` 全部 22 个文件、`crawlo/templates/` 全部模板。
验证方式：通读全部源码；在临时目录用 `.venv/bin/crawlo` 对 6 种模板各生成一个项目，对其运行 genspider / list / check / run / schedule / stats / release，并起本地 http.server 做真实抓取；对 trigger / shell_core / check.auto_fix / initialize_framework 写小脚本直接复现。文中标 **[已复现]** 的是跑过的，**[读码]** 是通读代码路径得出，**[推测]** 是未验证的。

## 包职责与现状概览

| 组 | 文件 | LOC |
|---|---|---|
| 入口 | cli.py 76、commands/__init__.py 37 | 113 |
| 项目脚手架 | startproject 437、genspider 186、utils 190 | 813 |
| 项目内命令 | run 375、check 613、list 152、stats 173、help 162 | 1475 |
| 交互式终端 | shell 124、shell_core 580 | 704 |
| 定时调度运行时 | schedule 29、scheduler 373、job 74、job_executor 186、trigger 219、registry 73、cleanup 109 | 1063 |
| Redis 运维 | cluster 223、dead_letter 265、migrate_queue 261 | 749 |
| 维护者工具 | release 133 | 133 |
| 模板 | 6 个 settings 模板（247/253/133/94/127/128）+ items/middlewares/pipelines/__init__/spiders/__init__/spider/run.py/crawlo.cfg/spiders_init | 1216 |

结构：`crawlo.cli:main`（console_scripts `crawlo`，setup.cfg:120）用 argparse `parse_known_args` 只解析 `-h/-v/command`，其余 token 原样作为 `list[str]` 交给 `commands/<x>.main(args)`；每个命令自己按下标/`in args` 手搓解析。命令注册表是 `commands/__init__.py:17` 的 `_commands` 字典（`get_commands()` 在 api-surface §18 为 frozen）。

总体判断：
1. 参数解析没有统一机制，13 个命令 13 种写法，文档（help.py、api-surface.md）与实现多处不一致。
2. 1.7.5 修的 `--no-stats` 其实把问题放大了：`crawlo run` 只要带 `--no-stats/--log-level/--concurrency` 任意一个，就会**整份丢掉项目 settings**（见 bug B1）——这是本切片最严重的问题。
3. "找项目根 → 改 sys.path → 读 crawlo.cfg → import 包 → 初始化 settings" 复制了 5 份，且各自行为不同。
4. Redis 运维命令手写 key 字符串，已经和真实 key 漂移（cluster state/reset 读写错 key）。
5. 定时调度是一个独立的 cron 运行时，cron 解析有多处错误；`crawlo schedule` 命令本身永远报"未启用"。
6. 模板能跑起来（spider/pipeline/middleware 生成即可运行，已验证），但 `high-performance` 模板从未被使用过（文件名不匹配），`run.py` 生成即失败，`--modules` 只会删掉 pipelines.py。

## 逐文件审计

### crawlo/cli.py (76 行)
- 职责：顶层分发，`-h/-v`，按名字 `__import__` 命令模块并 `sys.exit(module.main(unknown))`。
- 结论：**重写**（保留 `main()` 签名和 console_scripts 入口）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `main()` | 11 | 是（entry point，api-surface §18 `crawlo.cli` frozen） | ① `-h/--help/-v` 定义在顶层 parser 上，`parse_known_args` 会从**任何位置**把它们吃掉：`crawlo run --help`、`crawlo cluster --help` 都只显示全局帮助 [已复现]；子命令自带的 `--help` 分支（cluster.py:34、migrate_queue.py:252）永远到不了。② argparse 默认 `allow_abbrev=True`，`--he`/`--ver` 这类前缀也会被顶层拦截 [读码]。③ 异常只打印 `str(e)`，无 traceback、无 debug 开关（:71-73）。④ 返回 `None` 的命令（cluster/dead_letter 的用法分支）退出码为 0。⑤ 每次启动都 import `EnvConfigManager` 取版本（:13），哪怕只是分发。 | 只看 `argv[0]`：若是 `-h/--help/-v/--version` 或空则处理，否则 `argv[0]` 作命令名、其余原样交给命令自己的 argparse parser（见目标设计）。 |

- 调用方：setup.cfg console_scripts；tests 4 个文件（含 `test_root_scripts_optimizations.py:90` 用 `inspect.getsource(cli)` 断言源码文本）。

### crawlo/commands/__init__.py (37 行)
- 职责：命令名 → 模块路径的注册表。
- 结论：**保留**，补充每个命令的一行说明（供 help 免 import 展示）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `_commands` | 17 | 否 | docstring（:5-14）缺 dead-letter/cluster/release/migrate-queue；`help.py` 另维护一份描述表，两者不同步 | 改为 `name -> (module, summary)`，help 直接读 |
| `get_commands()` | 33 | 是（frozen，"插件可读取"） | 返回可变内部 dict；实际上没有插件注册入口（无 entry_points 组） | 保持返回 `dict[str,str]`（兼容）；如要插件，用 `crawlo.commands` entry-point 组，2.0 再说 |

- 调用方：cli.py、help.py。

### crawlo/commands/utils.py (190 行)
- 职责：项目根查找、项目环境校验、rich 面板、名称/域名校验。
- 结论：**重写**为 `_project.py`（项目上下文）+ `_output.py`（输出），删除死函数。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `console` | 17 | 否 | 模块级 `Console()`，stdout | 统一 Reporter |
| `MAX_SEARCH_DEPTH` | 20 | 否 | 与 check.py:27、stats.py:34 的硬编码 10 重复 | 只用 `crawlo.project._find_project_root` |
| `get_project_root()` | 23 | 否 | 与 check.py:33、stats.py:28、`crawlo.project._find_project_root` 四份实现 | 删除，改调 project 层 |
| `validate_project_environment()` | 41 | 否 | 不加载 settings、不读 SPIDER_MODULES；与 run.py:157-202、check.py:366-420 是同一段逻辑的第三份拷贝 | `ProjectContext.load()` |
| `show_error_panel()` | 78 | 否 | `Text.from_markup(f"...{message}...")`：message 里带 `[/x]` 会抛 `MarkupError`，带 `[word]` 会被吞掉 [已复现，见 B9] | `rich.markup.escape()` 插值 |
| `show_success_panel()` | 98 | 否 | 全仓无调用方（grep crawlo/tests/examples/docs） | 删除 |
| `validate_spider_name()` | 122 | 否 | 返回 `re.Match | False`，标注为 bool；先剥离控制字符再校验，但随后用的是原始 `spider_name` 写文件名（genspider:138）→ 校验和使用的不是同一个字符串 | 返回 bool，拒绝含控制字符的输入而不是剥离 |
| `format_file_size()` | 139 | 否 | 无调用方 | 删除 |
| `truncate_text()` | 156 | 否 | 无调用方（stats.py:78 自己又写了一份 `format_value`） | 删除 |
| `is_valid_domain()` | 172 | 否 | 同上的剥离问题；不接受 `host:port` | 保留，接受端口 |

- 调用方：genspider、list、startproject（仅 `show_error_panel`）。

### crawlo/commands/run.py (375 行)
- 职责：`crawlo run <spider>|all|schedule`。
- 结论：**重写**（argparse + ProjectContext）。
- 选项对照（文档来源：run.py:90 docstring、:99 用法、help.py:100、api-surface.md:412）：

| 选项 | 文档出处 | 实现 | 实际效果 |
|---|---|---|---|
| `--json` | docstring/help | :124 | 有效 |
| `--no-stats` | docstring/help | :125,211 | 设 `STATS_DUMP=False`，但触发 B1，**丢失全部项目配置**；且 `logs/stats/*.json` 仍会写（:217-219 无条件设置 `STATS_RECORD_DIR`）[已复现] |
| `--log-level L` | docstring/help | :129-135 | 触发 B1 |
| `--concurrency N` | docstring/help | :143-149 | 触发 B1；非法值、`0` 静默忽略 |
| `--config C` | help.py:100 | :138 只打印"已忽略" | 无效（help 仍在宣传） |
| `--fresh` / `--no-resume` / `--clean-checkpoint` | 仅 api-surface 提 `--fresh/--clean-checkpoint` | :152-154,222-230 | 三者行为完全相同（都清检查点），`--no-resume` 未文档化；对 `all` 不生效；在爬虫名校验前就用用户输入构造 `CheckpointManager` |
| `-L` / `-s` / `-a` / `--mode` | api-surface.md:412（frozen 表） | **无** | 静默忽略；`-s KEY=V`、`-a k=v` 用户会以为生效 |
| `schedule` 位置参数 | docstring/help | :111-123 | 有效；异常时仍返回 0 |

- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `logger()` | 31 | 否 | 惰性 logger 包装，shell.py 又写一份 | 直接 `get_logger(__name__)`（logging 已支持延迟配置，注释自述） |
| `console` | 40 | 否 | — | Reporter |
| `check_redis_connection(settings)` | 43 | 否（tests/unit/test_cli_arguments.py 用） | ① URL 来源 `CRAWLO_REDIS_URL > settings.REDIS_URL`，与 `utils/redis_cli.resolve_redis_url` 的四级回退不同（不看 `REDIS_URL` 环境变量）；② 打印的是 `REDIS_HOST:REDIS_PORT`，实际连的是 URL，两者可不一致；③ `QUEUE_TYPE='auto'` 不检查（正确），但 `redis_stream` 也不检查（只比较 `== 'redis'`）；④ 自建 `asyncio.run`，与后续 `run_with_cleanup` 各开一个 loop；⑤ 用了已弃用的 `r.close()` | 用 `resolve_redis_url(settings=...)`；`queue_type in ('redis','redis_stream')`；或干脆删除，交给 QueueManager 启动时报错 |
| `main(args)` | 86 | 是（frozen 命令） | 见上表；:97 `len(args)<1` 后直接 `args[0]` 作爬虫名，`crawlo run --json x` 会把 `--json` 当爬虫名；:157-202 与 check.py 逐行重复；:214 `initialize_framework(custom_settings)` 是 B1 根因；:219 注释承认"可能返回 dict"；:243 CrawlerProcess 用 `SPIDER_MODULES`，而 list/check 硬编码 `<pkg>.spiders`；:247-249 取注册表后未使用；:283-289 rich Progress spinner 与框架日志同时写终端，日志行会和 spinner 交错（transient） | 见目标设计 |

- 调用方：cli；tests/unit/test_cli_arguments.py（**mock 掉了 `initialize_framework`**，所以 B1 没被测到）、另 1 个测试。

### crawlo/commands/startproject.py (437 行)
- 职责：生成项目目录。
- 结论：**重写**（≈150 行可完成）。
- 选项：`<name>`、`[template]` 位置参数、`--modules a,b` / `--modules=a,b`。help.py:128 只写 `<project_name>`，api-surface 写"模板：default / simple / minimal"。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| rich 可选导入 / 假 `Console` | 14-42 | 否 | rich 是 install_requires 硬依赖（setup.cfg），fallback 是死代码；且 :397-398 无条件用 `Text`/`Panel`，真缺 rich 时 NameError | 删除 fallback |
| `UTILS_AVAILABLE` 双重导入 | 23-32 | 否 | 死代码，`UTILS_AVAILABLE` 未被读取 | 直接 import |
| `TEMPLATE_TYPES` | 47 | 否 | key `high-performance` 与文件 `settings_high_performance.py.tmpl` 不匹配 → B4 | key→文件名显式映射 |
| `OPTIONAL_MODULES` | 57 | 否 | 9 个"模块"在 templates 下**没有任何对应文件**；纯展示 | 删除 `--modules`（弃用期：接受并警告） |
| `_render_template()` | 70 | 否 | 与 genspider.py:27 重复（后者不支持 `|title` 过滤器）；未知占位符原样保留（如默认模板注释里的 `{{timestamp}}`） | 用 `string.Template` 或共享一个渲染函数 |
| `_copytree_with_templates()` | 103 | 否 | `run.py.tmpl` 特判（:115,155）是死分支（该文件不在 project/ 下）；静默回退默认模板（:139-140） | 显式文件清单 |
| `_should_include_file()` | 167 | 否 | `basic_files` 漏了 `pipelines.py.tmpl` → 只要传 `--modules`，生成的项目就**没有 pipelines.py** [已复现] | 同上 |
| `validate_project_name()` | 215 | 否 | 拒绝以数字结尾的名字（`spider2`）没有技术理由；与 `validate_spider_name` 规则不一致；手写关键字表而非 `keyword.iskeyword` | 放宽并用 `keyword` |
| `show_template_options()` / `show_module_options()` | 260/277 | 否 | 双分支（rich / print）冗余 | 一个分支 |
| `main(args)` | 294 | 是 | 未知的第二个位置参数被静默忽略并使用 default（`crawlo startproject x nosuch` 成功）[已复现]；:325 的模板校验永远为真（因为只有合法值才会赋值） | argparse `choices` |

- 调用方：cli；1 个测试。

### crawlo/commands/genspider.py (186 行)
- 职责：在 `<pkg>/spiders/` 生成爬虫文件。
- 结论：**保留**，小改。
- 选项：`<name> <domain>` 均必填；help.py:66/135 写成 `[domain]`（可选）——文档错。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `_render_template` | 27 | 否 | 重复实现 | 共享 |
| `generate_class_name` | 36 | 否 | `genspider spider x.com` → 类名 `Spider`，遮蔽 `from crawlo.spider import Spider`（能运行但易误解） | 结果为 `Spider` 时改 `MainSpider` 之类 |
| `main` | 69 | 是 | 通过 import 用户 `items` 模块来猜 Item 类（执行用户代码）；取 `item_classes[0]`（字典顺序）；:107 再次查找项目根（validate_project_environment 已查过） | 用 ProjectContext；可接受 `--item` |

- 调用方：cli；1 个测试。

### crawlo/commands/check.py (613 行)
- 职责：静态/实例化检查爬虫；`--fix` 自动修改源文件；`--watch` 监听。
- 结论：**重写**：检查逻辑保留并精简；`--fix` 删除（弃用期：接受参数、打印"已不支持"）；watch 可保留。
- 选项：`[spider]`、`--fix/-f`、`--ci`、`--json`、`--watch` 全部"有实现"，但 `--fix` 实际从不生效（B5）。help.py:119 未写 `[spider]`。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `MAX_SEARCH_DEPTH`/`get_project_root` | 27/33 | 否 | 第 3 份项目根查找 | ProjectContext |
| `auto_fix_spider_file` | 48 | 否 | ① 新建的 AST 节点没有 `lineno`，`ast.unparse` 前没 `fix_missing_locations` → 直接异常"'Assign' object has no attribute 'lineno'" [已复现]；② 即使修好，`ast.unparse` 会**删除用户文件全部注释与格式**[已复现]；③ 会无条件插入 `start_requests`（只看类体，不看继承来的 `Spider.start_requests`），生成的循环体是 `self.make_request(url)` 表达式语句、**没有 yield** → 修复后的爬虫不发任何请求 [读码]；④ 自动加 `custom_settings = {}`、空 `parse` 并不是"修复" | 删除自动改源码；`--fix` 改为打印建议 diff |
| `SpiderChangeHandler` | 231 | 否 | 每次变更新建 CrawlerProcess，但 Python 模块缓存不会重载，检查的是旧类 [推测]；用文件名 stem 当爬虫名 | 用 `importlib.reload` 或子进程跑 `crawlo check <name>` |
| `SpiderChangeHandler.on_modified` | 240 | 否 | `"spiders" in event.src_path` 字符串判断 | 已限定目录，可删条件 |
| `SpiderChangeHandler.check_and_fix_spider` | 249 | 否 | 与 main 中检查逻辑重复一份（且更少检查项）；`Path(cls.__file__)` 同 B5 | 抽 `check_spider(cls) -> list[str]` 复用 |
| `watch_spiders` | 295 | 否 | `time.sleep` 循环可接受；🛑 emoji 在 GBK 控制台可能编码失败 [推测] | 去 emoji |
| `main` | 334 | 是 | :366-420 与 run.py 重复；:423 硬编码 `<pkg>.spiders` 而非 `SPIDER_MODULES`；:498 `cls.create_instance(None)` 传 None crawler；:507 `Path(cls.__file__)` 类没有 `__file__` → `--fix` 恒失败 [已复现]；:523 JSON 报告里 `file` 恒为 `"unknown"` | 见目标设计 |

- 调用方：cli；无单测。

### crawlo/commands/list.py (152 行)
- 职责：列出爬虫（表格 / `--json`）。
- 结论：**保留**，改用 ProjectContext。
- 选项：`--json` 有效；任何其它 `--xxx` 被静默接受（:31 只拒绝位置参数）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `main` | 23 | 是 | :51 `CrawlerProcess(spider_modules=[f"{pkg}.spiders"])` 不传 settings、忽略 `SPIDER_MODULES`；`len(start_urls)` 对 `start_urls=None` 会抛 | ProjectContext.spider_modules |

- 调用方：cli；无单测。

### crawlo/commands/stats.py (173 行)
- 职责：读 `logs/stats/*.json` 展示。
- 结论：**保留**，改用 ProjectContext 与 `STATS_RECORD_DIR`。
- 选项：`[spider] [--all|-a]`。`crawlo stats --all` 把 `--all` 当爬虫名 → "未找到爬虫 '--all'" [已复现]。无 `--json`（与 run/list/check 不一致）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `STATS_DIR` / `get_stats_dir` | 25/28 | 否 | 第 4 份项目根查找；不读项目配置的 `STATS_RECORD_DIR`，项目自定义目录后 `crawlo stats` 找不到 | 读 settings |
| `record_stats(crawler)` | 43 | 否 | 全仓无调用方（run 已改为 STATS_RECORD_DIR） | 删除 |
| `load_all_stats` | 55 | 否 | 每次读全部文件；`data['timestamp']`/`data['stats']` 缺键直接 KeyError（:145,147） | `.get` |
| `format_value` | 78 | 否 | 与 utils.truncate_text 重复 | 合并 |
| `display_stats_table` | 88 | 否 | 键名未 escape | escape |
| `main` | 100 | 是 | 见上 | argparse |

- 调用方：cli。

### crawlo/commands/help.py (162 行)
- 职责：全局帮助。
- 结论：**重写**为由注册表 + 各命令 parser 生成。
- 问题：命令表（:64-74）缺 dead-letter / cluster / release / migrate-queue；`run` 宣传不支持的 `--config`（:100）；`check` 缺 `[spider]`；`genspider` 把必填 domain 写成可选；`startproject` 缺模板与 `--modules`；`stats` 缺 `--all`；`crawlo help run` 报"无效参数"（:29）。`VERSION` 在 import 时计算（:17）。
- 符号：`main`(22)、`show_help`(39)：同上，均非独立公开 API（命令本身 frozen）。
- 调用方：cli；2 个测试。

### crawlo/commands/shell.py (124 行) + shell_core.py (580 行)
- 职责：`crawlo shell [url] [--curl CMD]`；提供 `fetch/from_curl/view/request/response/settings/Request`，IPython 优先，否则 `code.InteractiveConsole`。
- 支持范围：只走 `AioHttpDownloader.download()`（绕过 `open()` 与全部中间件），回退纯 aiohttp `_SimpleFetcher`。**不**支持 Hybrid/浏览器下载器、代理中间件、默认请求头中间件、重试、cookies 中间件。
- 结论：**重写** shell_core 的执行模型；下载部分与 `crawlo.mcp.quick_fetcher.QuickFetcher` 合并为一个"无引擎抓取器"。
- 符号（shell.py）：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `logger()` | 20 | 否 | 重复的惰性 logger | — |
| `_load_project_settings` | 28 | 否 | 第 5 份项目加载；所有异常静默降级为"standalone" | ProjectContext(require=False) |
| `main` | 52 | 是 | 未知参数静默忽略；`asyncio.run` 调用 3 次（start、close 各一个新 loop）→ close 时 session 属于已关闭的 loop | 单一 loop（见下） |

- 符号（shell_core.py）：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `_MockCrawler` | 23 | 否 | 把 dict 塞进 `sm.attributes` 绕过 API；`stats=None` 若下载器访问会崩 | 无引擎抓取器不需要 crawler |
| `_MockSpider` | 62 | 否 | 无问题 | — |
| `CrawloShell.__init__` | 80 | 否（tests 用） | 每个实例 `atexit.register`，实例不会被回收 | close 中清理即可 |
| `fetch` | 105 | 否 | 无问题（单 loop 下可用） | — |
| `sync_fetch` | 145 | 否 | **B6**：console/IPython 都是在 `asyncio.run(shell.start())` 的协程里同步阻塞运行，loop 处于 running → `_run_async` 每次新开线程 + 新 loop；aiohttp session 绑定首个 loop → 第二次 `fetch()` 起全部失败（"attached to a different loop"）[已复现] | 后台线程常驻一个 loop，`run_coroutine_threadsafe`；控制台在主线程同步运行，不放进协程 |
| `from_curl` / `sync_from_curl` | 158/212 | 否 | 同 B6；`ImportError` 提示 `pip install crawlo[curl]`，但 setup.cfg 无 `curl` extra | 修提示 |
| `view` | 216 | 否 | `getattr(resp,'text', getattr(resp,'body'))` 求值顺序：默认值总会先求值，无害 | 无问题 |
| `get_namespace` / `update_namespace` | 253/276 | 否 | `update_namespace` 仅测试调用 | 无问题 |
| `start` | 284 | 否 | 横幅宣称"Dynamic rendering (if HybridDownloader is used): fetch(url, meta={'use_dynamic_loader': True})"——shell 从不用 Hybrid，提示误导；IPython `embed()` 在运行中的事件循环里阻塞 | 去掉误导提示；见上 |
| `_start_basic_console` / `_get_banner` | 322/332 | 否 | 无问题 | — |
| `_get_downloader` | 367 | 否 | 依赖 AioHttpDownloader 私有约定（`session`、`max_download_size==0` 表示未 open） | 共享 QuickFetcher 风格的独立实现 |
| `_run_async` | 402 | 否 | B6 根因；线程里异常时 `new_loop` 可能未定义 | 删除 |
| `close` / `_cleanup_temp_files` | 441/454 | 否 | 无问题 | — |
| `_DownloaderAdapter` | 465 | 否 | `_ensure_session` 用 `getattr(settings,'CONCURRENT_REQUESTS'/'DOWNLOAD_TIMEOUT'/'DOWNLOAD_MAXSIZE')`——settings 是 dict/SettingManager，`getattr` 恒取默认值；且 `CONCURRENT_REQUESTS` 不是 Crawlo 的键（应为 `CONCURRENCY`）[读码] | `settings.get(...)` |
| `_SimpleFetcher` | 541 | 否 | 每次请求新建 ClientSession；`except ImportError` 不可达（aiohttp 顶部已 import） | 合并 |

- 调用方：cli；tests 3 个（test_shell.py、test_shell_fixes.py、test_curl_checkpoint.py）。

### crawlo/commands/schedule.py (29 行)
- 职责：`crawlo schedule` 启动调度器。
- 结论：**合并**到 `run schedule` 的同一实现（保留命令名）。
- 符号：`main`(9)：**B3**——用裸 `SettingManager()`（只含默认值，不加载项目 settings）判断 `SCHEDULER_ENABLED`，所以项目里设了 `SCHEDULER_ENABLED=True` 依旧打印"定时任务未启用"并返回 1 [已复现]；即使通过，`start_scheduler()` 也不传项目根；`sys.exit(1)` 与 `return` 混用。
- 调用方：cli。

### crawlo/commands/scheduler.py (373 行)
- 职责：`SchedulerDaemon`（主循环、信号、资源监控、统计）与 `start_scheduler()`。
- 结论：**保留位置，精简**（见"目标设计·调度"）。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `SchedulerDaemon.__init__` | 23 | 否（examples 5 处 import `start_scheduler`，tests 2） | 自建 `JobRegistry()`，**不用** `get_job_registry()` → 全局 JobRegistry/RegistryContext.job_registry/容器绑定在生产路径中无用 | 删全局注册表（见 registry.py） |
| `_load_jobs_from_settings` | 57 | 否 | 忽略模板里的 `kwargs` 键；`args` 实际作为 **settings 覆盖** 传入（job_executor:91,119），而不是爬虫参数——模板注释 `'args': {'daily': True}` 会变成一个叫 `daily` 的 setting [读码]；interval 显示为 `每 {dict}s` | 文档化为 `settings`，新增 `spider_kwargs`；或把 `args` 传给 spider |
| `start` | 110 | 否 | `signal.signal` + 在信号处理器里 `asyncio.create_task`——可工作但非推荐；覆盖了 SIGINT 后 Ctrl-C 不再抛 KeyboardInterrupt | `loop.add_signal_handler` |
| `_run_scheduler` | 148 | 否 | 无问题（按最近任务 sleep） | — |
| `_get_min_next_execution_time` / `_check_and_execute_jobs` | 172/178 | 否 | 无问题 | — |
| `_monitor_resources` | 192 | 否 | `psutil` 未在任何 extra 中声明；`cpu_percent(interval=1)` 在事件循环里**阻塞 1 秒**；每轮强制 `gc.collect()`；`traceback.print_exc()` 直写 stderr | 删除或改为可选扩展 |
| `stop` | 247 | 否 | 无问题 | — |
| `jobs` / `running_tasks` / `get_stats` | 264/270/314 | 否 | 无问题 | — |
| `_ensure_executor_ready` / `_semaphore` property+setter | 274/289/302 | 否 | 纯为兼容旧测试直接改私有 `_semaphore` 而存在的 shadow 机制，40 行 | 测试改为注入 executor，删 shadow |
| `start_scheduler(project_root)` | 319 | 否（examples/run.py.tmpl 用） | 先 `get_settings()` 配日志，再 chdir 到项目，再 `get_settings()`——第一次在错误目录；未启用时 `return` 静默；函数内重复 import os/sys/time/asyncio/datetime | 接收 ProjectContext |

- 调用方：run.py:113、schedule.py:20、templates/run.py.tmpl:17、`checkpoint/manager.py:24`（仅 TYPE_CHECKING，且**类型标错**，见跨文件问题 X6）；examples 5；tests 2。

### crawlo/commands/job.py (74 行)
- 职责：`ScheduledJob` 状态。
- 结论：**保留**。
- 符号：`__init__`(13) 无问题；`should_execute`(38) 无问题；`mark_execution_started`(45) 防漂移逻辑正确；`mark_execution_finished`(61) 在 job_executor 中被调用两次（:87 finally 与 :151），无害；`get_next_execution_time`(65)、`reset_retries`(69，仅测试用)、`__repr__`(73) 无问题。
- 调用方：scheduler、job_executor、registry；tests 5。

### crawlo/commands/job_executor.py (186 行)
- 职责：执行单个任务（超时、重试、统计）。
- 结论：**保留**，修 bug。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `__init__` | 30 | 否 | 无问题 | — |
| `execute_job` | 37 | 否 | 无问题（超时后取消） | — |
| `_run_spider_job` | 89 | 否 | 每个任务**清空 root logger 的全部 handler** 再 `configure_logging`；`SCHEDULER_MAX_CONCURRENT=3` 时并发任务互相覆盖日志配置 [推测]；`finally: pass` 无意义 | 进程启动时配一次日志 |
| `_handle_job_failure` | 124 | 否 | 重试路径**不受超时控制**（直接 `_run_spider_job`）；重试 sleep 期间占着信号量；递归实现 | 循环 + 复用超时包装 |
| `_log_task_completion` | 154 | 否 | 用 `get_next_time(now)` 重算，与 job 已算好的 `next_execution_time` 可能不同 | 用 `job.next_execution_time` |
| `init_concurrency` / `execute_with_semaphore` / `running_tasks` / `add_task` | 168-186 | 否 | 无问题 | — |

- 调用方：scheduler；tests 3。

### crawlo/commands/trigger.py (219 行)
- 职责：手写 cron 解析与下次时间计算。
- 结论：**重写**（≈60 行：每个字段先展开成整数集合，再匹配）。
- 问题（全部 [已复现]，脚本见验证说明）：
  1. 逗号列表中含范围只看第一个范围：`0 1-5,10 * * *` 在 10:00 不匹配（:95-100 一旦含 `-` 就只按第一个范围返回）。
  2. 范围步长被忽略：`1-10/2` 在 2 点匹配（应为 1,3,5…）。
  3. `N/M`（如 `5/10`）通过校验但永不匹配 → `next = inf`，任务永不执行且无报错。
  4. 越界值通过校验：分钟 `99`、星期 `7` 被接受，`next = inf`，静默不执行（标准 cron 中 7=周日）。
  5. 日与星期是 AND，标准 cron 两者都受限时是 OR：`0 0 1 * 1` 在周一不触发。
  6. `*/15,7` 中的 `7` 不匹配。
  7. 不支持 `MON`/`JAN` 名称（会报错，属合理限制，但应文档化）。
- 符号：`__init__`(13)、`_parse_cron`(21)、`CRON_FIELD_RE`(39)、`_validate_cron_field`(42) 校验不查取值范围；`_match_cron`(53)；`_match_cron_field`(89) 上述 1/2/3/6 的根因；`_calculate_next_interval_time`(129) 无问题；`_calculate_next_cron_time`(151) 最多扫 367 天，内层逐秒循环可接受；`get_next_time`(203)、`__repr__`(213) 无问题。
- 调用方：job.py；tests 4。

### crawlo/commands/registry.py (73 行)
- 职责：`JobRegistry` + 全局 `get_job_registry()`（容器优先）。
- 结论：`JobRegistry` **保留**（并入 job.py 亦可）；`get_job_registry`/`_resolve_registry_context` **删除（需弃用期：是）**。
- 符号：`JobRegistry`(10) 及其 5 个方法无问题（`unregister_job/get_job` 仅测试用）；`_resolve_registry_context`(38)、`get_job_registry`(51)：生产代码无调用方（仅 tests/unit/test_phase8_step83_registry_group_migration.py），却迫使 `core/application.py:38,288` 反向 import commands（import-linter 例外 `crawlo.core.application -> crawlo.commands.registry`，pyproject.toml:101）。
- 调用方：scheduler、core/application；tests 3。

### crawlo/commands/cleanup.py (109 行)
- 职责：调度器停止时清理。
- 结论：**合并**进 scheduler.py（一个 40 行函数即可）。
- 符号：`ResourceCleanup.__init__`(16)、`cleanup_all`(19)、`_stop_monitor_task`(46)、`_wait_for_tasks`(56)、`_cleanup_resources`(72) 无问题；`_cleanup_monitor_manager`(80) 依赖全局 `monitor_manager` 单例；`_cleanup_databases`(89) 三个池在一个 try 里，MySQL 关闭失败则 Redis/Mongo 不再关闭；且该清理只在调度器里有，`crawlo run` 走 `run_with_cleanup` 另一套。
- 调用方：scheduler；无测试。

### crawlo/commands/cluster.py (223 行)
- 职责：`crawlo cluster state|reset|pause|resume|shutdown <project> <spider> [--no-cleanup] [--redis-url]`。
- 结论：**重写**（argparse 子命令 + 用 cluster 模块的 key 常量）。
- 选项：全部有实现；`--redis-url` 写着"任一位置可加"，但项目/爬虫按固定下标取（:43-44），`crawlo cluster state --redis-url X p s` 会把 `--redis-url` 当项目名 [读码]。`--help` 被 cli 拦截。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `main` | 24 | 是 | 1.7.5 的 `['_'] + args` 补位修复可用但脆弱；用法错误返回 None→退出码 0 | argparse |
| `_print_usage` / `_extract_redis_url` | 64/78 | 否 | 无问题 | — |
| `_show_state` | 87 | 否 | **B7**：`workers_key = f"crawlo:{ns}:registry:workers"` 而 `ns` 已是 `crawlo:p:s` → 读 `crawlo:crawlo:p:s:registry:*`，真实 key 是 `crawlo:p:s:registry:*`（cluster/registry.py:66-67）→ workers/alive 恒为 0；`stream:tasks_high` 真实为 `stream:tasks:high`（queue/backends/redis_stream.py:133）；`leader` 读 `cluster:leader`，真实 leader 锁是 `crawlo:p:s:lock:leader`（coordinator_lifecycle.py:136 + cluster/lock.py:65）；:107 对 bytes 做 `len(leader) > 32` 在 decode 之后，混用 [读码] | 从 `RedisKeyManager`/后端常量取 key |
| `_reset` | 137 | 否 | **B7**：删除的是不存在的 `cluster:leader`，真实锁不清；heartbeats 读错 key 恒为 0 → 永远打印"无活跃 Worker，reset 安全"——这是误导性的安全提示；`input()` 在非 TTY 下 EOFError | 同上；加 `--yes` |
| `_pause` / `_resume` / `_shutdown` | 180/195/210 | 否 | 通过 `DynamicConfig`，key 正确；但 `DynamicConfig.shutdown_cluster(cleanup)` 同样删 `cluster:leader`（cluster/config.py:131，不在本切片） | — |

- 调用方：cli；无测试。

### crawlo/commands/dead_letter.py (265 行)
- 职责：`crawlo dead-letter list|retry|replay|stats <project> <spider> [...]`。
- 结论：**重写**参数部分；合并 retry/replay。
- 选项对照：`list --limit N` ✓（:171，非数字时 ValueError 未捕获）、`retry --count N` ✓、`replay --max-per-round/--interval/--rounds` ✓、`stats` ✓、`--redis-url` ✓（同样有位置问题）。api-surface.md:418 只写 list/retry/stats，缺 replay。
- 符号：

| 符号 | 行 | 公开API | 问题 | 更好的方案 |
|---|---|---|---|---|
| `main` | 33 | 是 | 缺 project/spider 时**静默**用 `"default"`（:43-44）；未知 action 打印用法但退出码 0 | 必填，或警告 |
| `_arg_int` / `_arg_float` | 65/76 | 否 | 与 migrate_queue `_arg_value`、redis_cli `_parse_flag` 三份 flag 解析 | argparse |
| `_print_usage` / `_dead_keys` | 87/100 | 否 | 无问题 | — |
| `_replay_round` | 107 | 否 | XADD 与 XDEL 非原子，崩溃时重复入队；按 `xrevrange` 最新优先 | pipeline(transaction) |
| `_replay_dead_letters` | 125 | 否 | 无问题 | — |
| `_list_dead_letters` | 168 | 否 | 自己再解析一次 `--limit` | — |
| `_retry_dead_letters` | 207 | 否 | 与 `_replay_round` 逐行重复 | retry = replay 单轮 |
| `_show_stats` | 243 | 否 | 消费组不存在时 XPENDING 报 NOGROUP → "操作失败" | 捕获 |

- 调用方：cli；tests/test_dead_letter_replay.py。

### crawlo/commands/migrate_queue.py (261 行)
- 职责：把 1.7.3 前的 pickle 队列数据迁移为 msgpack/json。
- 结论：**保留**（逻辑清楚，是本包写得最好的文件），只换 argparse。
- 选项：`<project> <spider> [--dry-run] [--format msgpack|json] [--redis-url]` 全部实现。help.py/api-surface 均未列出该命令。
- 符号：`MigrationReport`(44)/`merge`(49)、`_decode`(55)、`migrate_priority_queue`(63)、`_stream_keys`(125，手写 key，与 redis_stream.py 当前一致)、`_rewrite_stream`(136)、`migrate_stream_queue`(175)、`migrate`(203)、`_print_usage`(215)、`_run`(227) 无问题；`_arg_value`(219) 重复实现；`main`(244) 用"值从位置参数里移除"的方式推断位置参数，若项目名恰好等于 flag 值会误删 [读码]。
- 调用方：cli；tests/test_legacy_pickle_queue.py。

### crawlo/commands/release.py (133 行)
- 职责：维护者发布检查（semver、CHANGELOG、docs/releases、git tag、跑 pytest）。
- 结论：**移出发行包**（`scripts/release_check.py`），`crawlo release` 在 1.8 保留为弃用桩（api-surface §18 标 frozen，不能在 1.8 删）。删除需弃用期：是。
- 理由：`ROOT = Path(__file__).resolve().parents[2]`（:28）在 wheel 安装后是 `site-packages/`，`CHANGELOG.md`/`docs/releases` 不存在 → 用户执行恒失败；非 `--dry-run` 时在 `site-packages` 里跑 `python -m pytest tests/`（:104-108）。只在源码 checkout 中有意义（本仓 `crawlo release --dry-run` 输出 OK [已复现]，因为是 editable 安装）。
- 符号：`get_current_version`(40)、`check_release_readiness`(49)、`main`(115) 逻辑本身无问题。
- 调用方：cli；tests/test_release_discipline.py；CI。

### templates/crawlo.cfg.tmpl (5 行)
- 结论：保留。无问题。

### templates/run.py.tmpl (32 行)
- 结论：**重写**。
- 问题：`CrawlerProcess().crawl('{{project_name}}')` 爬的是与**项目同名**的爬虫，而 `startproject` 后提示用户 `genspider example`，生成的 `run.py` 直接失败："Spider 'p_simpx' not found in registry" [已复现]；`--schedule` 分支依赖 `crawlo.commands.scheduler`（把内部模块变成了事实 API）；❌ emoji 在 GBK 控制台有编码风险 [推测]。
- 建议：`run.py` 读 `sys.argv[1]` 作爬虫名，缺省列出可用爬虫；schedule 分支改调 `crawlo.commands.run.main(['schedule'])` 或公开入口。

### templates/spiders_init.py.tmpl (4 行)
- 结论：**删除**（无需弃用）：startproject 不引用它（grep 无结果），实际使用的是 `project/spiders/__init__.py.tmpl`。

### templates/project/__init__.py.tmpl (1 行)、spiders/__init__.py.tmpl (9 行)
- 结论：保留。spiders/__init__ 注释"自动导入所有爬虫以确保它们被注册 / 示例 from .YourSpider import YourSpider"已过时——框架会自动扫描（list 在不 import 的情况下找到了 example 爬虫 [已复现]）。

### templates/project/items.py.tmpl (17 行)
- 结论：保留。演示 6 种 Field 参数；`author = Field(nullable=False)` 但生成的爬虫从不赋值 author，运行时也未报错 [已复现]——要么 nullable 只在显式赋 None 时检查（属 items 切片），要么示例误导。建议示例与 spider 模板产出的字段一致。

### templates/project/middlewares.py.tmpl (62 行) / pipelines.py.tmpl (45 行)
- 结论：保留。在生成项目中注册后**可直接运行**，`open_spider/process_request/process_response/process_item/close_spider` 均被调用 [已复现]。
- 小问题：`create_instance`/`from_crawler` 返回 `cls()` 并忽略 crawler，教会用户拿不到 settings；`process_request` 每个请求打 INFO 日志。建议示例 `cls(crawler.settings)`，日志降为 DEBUG。

### templates/spider/spider.py.tmpl (59 行)
- 结论：保留，精简。生成即可运行 [已复现]。
- 问题：`parse()` 里 14 行"选择器用法示例"是**真实执行**的代码（每个响应都跑一遍 get/getall/attr/re…），白耗 CPU 且变量互相覆盖；应改成注释或 docstring。`start_requests` 重写与基类默认行为相同，可省略。

### templates/project/settings*.py.tmpl（6 个）
逐键核对方法：提取模板中所有 `KEY =`（含注释掉的），与 `default_settings.py` 比对并 grep 读取点（包括 `f'{prefix}_XXX'` 与 `get_browser_config(prefix, key)` 的间接读取）。`collect_issues()`（settings/validation.py:183）对 6 个生成的 settings 模块都返回 0 条问题 [已复现]——说明校验器对下面这些问题无感知。

**无效 / 未定义 / 有误导的键**

| 键 | 出现模板 | 情况 | 证据 |
|---|---|---|---|
| `OUTPUT_DIR` | default:247、distributed:253、simple:133 | 未在 default_settings 定义，**全仓无读取点**；validation 也不报 | grep 仅命中 `REQUEST_RECORDER_OUTPUT_DIR`（extensions/request_recorder.py:25） |
| `DYNAMIC_RENDER_DOMAIN_PATTERNS` | default:164、distributed:166（注释） | 键名错误，真实键为 `DYNAMIC_RENDER_DOMAINS` | middleware/dynamic_render_middleware.py:106；default_settings.py:614 |
| SCHEDULER_JOBS 中 `'kwargs'` | 全部 6 个 | scheduler 从不读取 | scheduler.py:66-75 |
| SCHEDULER_JOBS 中 `'args'` | 全部 6 个 | 被当作 **settings 覆盖**，不是爬虫参数；`{'daily': True}` 变成名为 `daily` 的 setting | job_executor.py:91,119 |
| `CURL_BROWSER_TYPE` / `CURL_BROWSER_VERSION_MAP` | simple/gentle/high-perf/distributed | 只有 CurlCffi 下载器读取；这三个模板固定 `DOWNLOADER=AioHttpDownloader`，distributed 的 `HYBRID_DEFAULT_PROTOCOL_DOWNLOADER="curl_cffi"` 是注释 → 均无效；且值与默认相同 | downloader/cffi_downloader.py |
| `REDIS_HOST/PORT/PASSWORD/USER/DB` | simple/gentle | `QUEUE_TYPE='memory'` + MemoryFilter 下无任何组件使用 | — |
| `PROXY_LIST=[]` / `PROXY_API_URL=""` | simple/gentle/high-perf | 与默认值相同；且 ProxyMiddleware 默认未启用 | middleware/proxy.py |
| `RUN_MODE='standalone'` | 4 个非 CrawloConfig 模板 | validation.py:54 注释为"框架初始化过程中写入的运行时配置" | — |
| `CLOAKBROWSER_PROXY` | default:129、distributed:122 | 放在"通用配置（所有浏览器下载器共用）"下，实际仅 CloakBrowser 读取 | cloakbrowser_downloader.py |
| `BROWSER_STEALTH_LEVEL` | default:136 等（注释） | 只有 playwright/drissionpage 读取，camoufox/cloakbrowser 不读 | `get_browser_config(...,"STEALTH_LEVEL")` 仅 2 处 |
| `MYSQL_INSERT_IGNORE = False` | minimal:64 | 把默认的 `True`（default_settings.py:406"最安全的默认行为"）关掉，且 `UPDATE_COLUMNS=()`、`AUTO_UPDATE=False` → 退化为普通 INSERT，主键冲突即报错；minimal 模板却未配置任何 MySQL 连接 | generic_sql.py:130-132 |
| `MYSQL_PASSWORD = '123456'` | 5 个模板 | 硬编码示例密码，会被直接提交进用户仓库 | — |
| `MYSQL_*`（BATCH_SIZE/USE_BATCH/TABLE…） | 多个 | **有效**（通过 `f'{prefix}_XXX'` 读取，generic_sql.py:116-132），但仅在启用 MySQLPipeline 时 | 注意：简单 grep 会误判为无效 |
| `BROWSER_*`（注释） | default/distributed | **有效**，经 `get_browser_config` 读取（utils/misc.py:216） | — |

**过时 / 错误注释**
- default:60 `f'logs/{{project_name}}_{{timestamp}}.log'`：渲染时 `timestamp` 不在 context，`{{timestamp}}` 原样保留，用户取消注释后得到字面量 `{timestamp}` 文件名。
- default:19 "max_running_spiders 默认3，分布式模式默认10"——未在模板中体现，且与 simple 等的 `MAX_RUNNING_SPIDERS=1` 不一致。
- distributed:20 与 :22 重复的 `concurrency` 注释行。
- distributed:180 "每 60 秒上报 Worker 健康状态"——`HEALTH_CHECK_INTERVAL` 由 `extensions/health_check.py` 读取，是本地健康检查（是否"上报"未核实，[推测]）。
- spiders/__init__.py "需手动 import 才注册"——已过时。
- high-performance:27-29 `QUEUE_TYPE='auto'` + `RUN_MODE='standalone'` + `FILTER_CLASS=AioRedisFilter` 组合：Redis 不可用时队列退回内存而过滤器仍是 Redis，行为未定义 [推测]；但该模板目前根本不会被渲染（B4）。

**六个模板是否合理**
- 实际只有 5 个能生成（high-performance 回退成 default，从未被用户真正用过 [已复现]），api-surface 只承诺 default/simple/minimal。
- simple / gentle / high-performance 三者只差 4~6 个数值（CONCURRENCY、DOWNLOAD_DELAY、RANDOMNESS、MAX_RUNNING_SPIDERS、HEALTH_CHECK_INTERVAL、MYSQL_USE_BATCH），其余 100+ 行逐字相同；default 与 distributed 也只差 `auto()`→`distributed()` 与少量注释（diff 约 40 行）。
- 两套风格并存：default/distributed 用 `CrawloConfig` + `locals().update(config.to_dict())`，其余 4 个直接写大写常量，教给用户两种互相矛盾的配置方式。
- LOG_FILE 策略不一：default 固定文件名 + 按天轮转；其余 5 个每次启动带时间戳新文件。
- **建议**：保留 `default`（单文件，`CrawloConfig.auto()`）与 `distributed` 两个真实模板；`simple`/`minimal`/`gentle`/`high-performance` 作为别名在 1.8 继续接受，渲染为 default + 一个小的"profile 覆盖段"（几行数值），打印弃用提示；2.0 删除别名。

## 跨文件问题

X1. **项目加载五份实现，行为各异**
- run.py:157-214（找根→sys.path→读 cfg→import 包→initialize_framework）
- check.py:366-420（逐行拷贝，但不加载 settings）
- utils.validate_project_environment:41（genspider、list）
- shell._load_project_settings:28（不 import 包、异常全吞）
- schedule.py:12（裸 SettingManager，不加载项目 → B3）、scheduler.start_scheduler:336-354（两次 get_settings）、job_executor:116（`CrawlerProcess()` 隐式）
- 项目根查找四份：utils:23、check:33、stats:28、`crawlo.project._find_project_root`。

X2. **SPIDER_MODULES 不一致**：run.py:241 读设置；list.py:50、check.py:423、check.py:312 硬编码 `<pkg>.spiders`。自定义 `SPIDER_MODULES` 的项目 `crawlo list` 看不到爬虫而 `crawlo run` 能跑。

X3. **Redis URL 解析两套**：run.check_redis_connection（run.py:52：`CRAWLO_REDIS_URL > settings.REDIS_URL`）对比 `utils/redis_cli.resolve_redis_url`（`--redis-url > CRAWLO_REDIS_URL > REDIS_URL env > settings > 默认`）。运维命令（cluster/dead_letter/migrate）从不读项目 settings，即使在项目目录里执行。

X4. **Redis key 硬编码且已漂移**：cluster.py:96-116、dead_letter.py:100-104,179,213,249-254、migrate_queue.py:125-133 自写 key 字符串；cluster 已与真实 key 不一致（B7）。正确来源：`RedisKeyManager`（utils/redis/keys.py）、`redis_stream.py:131-137`、`cluster/registry.py:66-67`、`cluster/lock.py:65`。

X5. **输出风格三种**：rich（run/check/list/stats/help/genspider/startproject）、`print`（cluster/dead_letter/migrate/release/schedule/shell 横幅）、logger（scheduler）。`--json` 只有 run/list/check 支持。所有 rich 插值都不 escape（B9）。

**rich 在无 TTY 下**：rich 是硬依赖（setup.cfg install_requires），不存在"缺 rich"场景；startproject 的降级分支是死代码。无 TTY 时 rich 自动去色、宽度固定 80 列；`--json` 输出走 stdout、框架日志走 stderr，`crawlo list --json | python -m json.tool` 与 `crawlo check --json` 均可解析 [已复现]。真正的问题是：① 未 escape 的插值（B9）；② 非 JSON 文本在 80 列处硬换行，长路径/URL 被折断；③ `run` 的 Progress spinner（transient）与日志交错；④ `cluster reset` 的 `input()` 在无 TTY（CI/cron）下 EOFError；⑤ ✓/√/🛑/❌ 等字符在 Windows GBK 控制台有 UnicodeEncodeError 风险 [推测]。

X6. **import-linter 例外与本切片相关的两条都可直接消除，无需搬家**
- `crawlo.checkpoint.manager -> crawlo.commands.scheduler`（pyproject.toml:95）：只是 `TYPE_CHECKING` 下的类型注解，而且**标错了类型**——`CheckpointManager.save(scheduler=...)`、`_extract_pending_requests` 访问的是 `scheduler.queue_manager` / `scheduler.request_serializer`（checkpoint/manager.py:199,230），这是 `crawlo.core.scheduling.Scheduler`（请求调度器）的属性，`SchedulerDaemon`（cron 守护进程）根本没有。改为一个两属性的 `Protocol` 或 `Any` 即可删除例外。
- `crawlo.core.application -> crawlo.commands.registry`（pyproject.toml:101）：为了把 `JobRegistry` 放进 `RegistryContext`，但生产代码无人用（SchedulerDaemon 自建 JobRegistry）。删掉 `RegistryContext.job_registry` 字段与容器绑定，`get_job_registry()` 改为模块级惰性单例并弃用。
- `crawlo.cli -> crawlo.commands`（pyproject.toml:96）：cli 与 commands 同层（`crawlo.commands | crawlo.mcp | crawlo.cli`），同层互相 import 被独立性约束禁止。可把 `cli.py` 的分发逻辑放进 `crawlo/commands/__main__.py`/`commands/_dispatch.py`，`crawlo/cli.py` 只剩 `from crawlo.commands._dispatch import main`——仍是一次 import。最干净的做法是把 cli 从 layer 的同层并列中改为位于 commands 之上（`crawlo.cli` 单独一层置顶）。

X7. **dead code**（均 grep 了 crawlo/tests/examples/docs）：utils.show_success_panel/format_file_size/truncate_text、stats.record_stats、startproject 的 rich fallback 与 UTILS_AVAILABLE、`_copytree_with_templates` 的 run.py 分支、OPTIONAL_MODULES、templates/spiders_init.py.tmpl、registry.get_job_registry（仅测试）、shell_core `_SimpleFetcher` 中的 `except ImportError`。

X8. **两个"无引擎抓取器"**：shell_core（AioHttpDownloader 私有接口 + `_SimpleFetcher`）与 `crawlo/mcp/quick_fetcher.py:QuickFetcher`（自管 aiohttp session、cookie 持久化、stealth 模式）。shell 应复用后者的 basic 模式（或二者共用一个 `crawlo.utils` 级的 `StandaloneFetcher`）。

X9. **文档与实现不一致**：api-surface.md:412 写 run 支持 `-L/-s/-a/--mode`（全部未实现）；:410 只列 3 个模板；:418 缺 replay；§18 缺 migrate-queue；help.py 见上。

## 目标设计

**1. 分发（cli.py，≈40 行）**
```
def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in ('-h', '--help', 'help') and len(argv) <= 1: show global help (from registry summaries, no imports)
    if argv[0] in ('-v', '--version'): print version
    name, rest = argv[0], argv[1:]
    if name == 'help' and rest: name, rest = rest[0], ['--help']   # crawlo help run
    module = import_module(get_commands()[name])
    return module.main(rest) or 0
```
- 只看 `argv[0]`，`crawlo run --help` 交给 run 自己的 parser。
- 保持惰性 import（`crawlo -h` 不 import CrawlerProcess/rich）——这是不采用"顶层一次性构建全部 subparsers"的原因：那样需要 import 13 个模块。
- 等价于 subparsers：每个命令模块提供 `build_parser() -> argparse.ArgumentParser(prog=f"crawlo {name}")`，`main(args)` = `run(build_parser().parse_intermixed_args(args))`。`get_commands()` 契约与 `python -m crawlo.commands.run` 不变。
- 有子命令的（cluster、dead-letter）在自己 parser 内 `add_subparsers`；公共 `--redis-url` 用 `parents=[redis_parent]`，任意位置可加（argparse 天然支持，修掉下标问题）。

**2. 每个命令的兼容映射（所有现有调用保持可用）**
| 命令 | parser |
|---|---|
| run | `spider`（位置；`all`/`schedule` 为特殊值）、`--json`、`--no-stats`、`--log-level`、`--concurrency type=int`、`--fresh`、`--no-resume`（别名）、`--clean-checkpoint`、`--config`（`help=SUPPRESS`，接受并警告）；**新增** `-s/--set KEY=VALUE`（可重复）、`-a KEY=VALUE`（spider 参数）——把 api-surface 承诺的落地；`-L` 作 `--log-level` 别名；`--mode` 映射 `RUN_MODE` |
| startproject | `name`、`template nargs='?' choices=…`（含 `high_performance` 与 `high-performance` 两种拼写）、`--modules`（接受、警告"无效果"） |
| genspider | `name domain` |
| check | `spider nargs='?'`、`--fix/-f`（接受、警告"已移除自动改写"）、`--ci`、`--json`、`--watch` |
| list | `--json` |
| stats | `spider nargs='?'`、`--all/-a`、新增 `--json` |
| shell | `url nargs='?'`、`--curl` |
| schedule | 无参数 |
| dead-letter | 子命令 list/retry/replay/stats；`project spider` 在 1.8 `nargs='?' default='default'` 并警告，2.0 必填 |
| cluster | 子命令 state/reset/pause/resume/shutdown；`--no-cleanup`、新增 `--yes` |
| migrate-queue | `project spider --dry-run --format {msgpack,json}` |
| release | `--dry-run`（弃用桩） |
- 唯一行为差异：原先未知选项被静默忽略，argparse 会报错。1.8 用 `parse_known_intermixed_args` 并对未知项打印警告（配置开关不需要，CLI 本身无 settings），2.0 改为报错。

**3. `commands/_project.py`**
```
@dataclass
class ProjectContext:
    root: Path; package: str; settings: SettingManager; spider_modules: list[str]
    @classmethod
    def load(cls, *, require=True, overrides: dict | None = None) -> 'ProjectContext | None'
```
- 唯一实现：`crawlo.project._find_project_root` + `read_crawlo_cfg` + `sys.path` + `import_module` + `initialize_framework()`（**不传 dict**），然后 `settings.set(k, v)` 应用 CLI 覆盖——同时修复 B1。
- run/check/list/genspider/stats/shell/schedule/start_scheduler 全部改用；`spider_modules` 统一取 `SPIDER_MODULES`。

**4. `commands/_output.py`**：`Reporter(json: bool)`：`error()/success()/table()/emit_json()`；所有插值走 `rich.markup.escape`；诊断信息写 stderr，结果写 stdout；去掉 emoji。

**5. 调度运行时**：留在 `crawlo/commands/`（它只服务 `crawlo run schedule`/`crawlo schedule`，消除 X6 的两处错误 import 后没有任何下层模块需要它；再搬回 `crawlo.scheduling` 只会制造第二轮弃用 shim）。
- 合并：`trigger.py` 重写为字段集合展开（修 7 处 cron 问题，不引第三方依赖）；`registry.JobRegistry` 保留；`cleanup.py` 并入 `scheduler.py`；`_semaphore` shadow 删除。
- 模块路径 `crawlo.commands.scheduler.start_scheduler` 保持（examples、run.py 模板在用）。
- `schedule.py` 与 `run schedule` 共用同一 `_start(ctx)`。
- 定时任务配置：`args` 正式文档化为"settings 覆盖"，新增 `spider_kwargs`；`kwargs` 键在模板中删除。

**6. Redis 运维命令**：key 全部来自 `RedisKeyManager` 与后端模块常量（cluster 需要的 `lock:leader`、`registry:*`、`stream:tasks:high` 建议在 `utils/redis/keys.py` 集中提供）；`resolve_redis_url(args, settings=ctx.settings if 在项目内)`。

**7. shell**：一个后台线程常驻一个事件循环；控制台在主线程同步运行；`fetch()` = `run_coroutine_threadsafe(fetcher.fetch(req), loop).result()`；IPython 下暴露 `fetch_async`。抓取器复用 `QuickFetcher` basic 模式（或抽到 `crawlo/utils/standalone_fetch.py` 由 shell 与 mcp 共用），去掉 `_MockCrawler/_DownloaderAdapter`。

**8. release**：迁到 `scripts/release_check.py`（CI 改调它）；`crawlo release` 1.8 打印 DeprecationWarning，并在找不到 CHANGELOG 时提示"仅在源码仓库中可用"；2.0 删除。

**9. 模板**：`default` + `distributed` 两个真实 settings 模板；其余名称作为 profile 别名（CONCURRENCY/DOWNLOAD_DELAY/RANDOMNESS/MAX_RUNNING_SPIDERS 覆盖段）。删 OUTPUT_DIR、错误键、CURL 冗余键、示例密码（改为 `os.environ.get('MYSQL_PASSWORD', '')`）；`run.py` 接受爬虫名；spider 模板的示例改注释；`spiders_init.py.tmpl` 删除。加一个测试：对每个模板执行 startproject→genspider→`collect_issues`→import，并断言渲染后无 `{{`。

公开面保持：`crawlo.cli.main`、`crawlo.commands.get_commands`、每个命令名及现有选项、`crawlo.commands.<x>.main(args)`、`crawlo.commands.scheduler.start_scheduler`、`crawlo.commands.migrate_queue.migrate`（函数形式）。

## 工作项

| ID | 内容 | 文件 | 风险 | 工作量 | 兼容策略 | 验证 |
|---|---|---|---|---|---|---|
| W1 | 修 B1：`run` 不再把 dict 传给 `initialize_framework`，加载后再 set 覆盖 | run.py | 低 | S | 纯修复 | 新增**不 mock** initialize_framework 的测试：带 `--log-level DEBUG` 时 `PROJECT_NAME/DOWNLOADER` 仍为项目值 |
| W2 | 修 B3：`schedule` 加载项目 settings | schedule.py | 低 | S | 纯修复 | 生成项目设 `SCHEDULER_ENABLED=True` 后 `crawlo schedule` 进入循环 |
| W3 | 修 B7：cluster key 改用集中常量 | cluster.py、utils/redis/keys.py | 中（运维命令） | S | 纯修复 | fakeredis/真实 Redis：起一个 distributed worker 后 `cluster state` 显示 worker 数>0；`reset` 删掉 `lock:leader` |
| W4 | 修 B6：shell 单 loop 后台线程 | shell.py、shell_core.py | 中 | M | `CrawloShell` 公有方法签名不变 | 连续 3 次 `fetch()` 成功；IPython 与 basic 两种 |
| W5 | trigger 重写（字段集合展开、范围校验、日/周 OR 语义、7=周日） | trigger.py | 中（改变匹配语义） | S | 对原本"能匹配"的表达式结果不变；原本静默永不执行的现在报错——属于修复 | 参数化测试覆盖本文列出的 7 例 + 现有 tests 4 个 |
| W6 | `ProjectContext` + `Reporter`，迁移 run/check/list/genspider/stats/shell/schedule | 新增 _project.py、_output.py；改 7 个命令；删 utils 冗余 | 中 | M | 命令行为不变；utils 中函数保留为别名到 2.0（非公开 API，可直接删，但成本低） | 现有 CLI 测试 + 生成项目端到端 |
| W7 | argparse 化（每命令 `build_parser`），cli 只看 argv[0]；未知参数 1.8 警告 | cli.py + 全部命令 | 中 | M | 见"兼容映射"表；`-s/-a/-L/--mode` 落地 | 表驱动测试：列出当前所有调用形式（含 `--modules=`、`-f`、`-a`、任意位置 `--redis-url`）逐一断言解析结果；`crawlo run --help` 显示 run 帮助 |
| W8 | 删除 check `--fix` 自动改写（保留参数、提示已移除）；修 `cls.__file__` → `inspect.getsourcefile` | check.py | 低（功能从未工作过） | S | 参数保留 | `check --json` 的 `file` 字段为真实路径 |
| W9 | 消除 import-linter 例外：checkpoint 类型注解改 Protocol；删 `RegistryContext.job_registry`；cli 层级调整 | checkpoint/manager.py、core/application.py、registry.py、pyproject.toml | 低 | S | `get_job_registry()` 保留并 DeprecationWarning（2.0 删） | `lint-imports` 通过且 ignore_imports 少 3 条 |
| W10 | startproject：修 high-performance 映射与 `--modules` 丢 pipelines；未知模板报错；模板收敛为 default/distributed + profile 别名 | startproject.py、templates/ | 中（生成内容变化） | M | 6 个名字都继续接受；别名打印提示 | 每个模板端到端（startproject→genspider→run 本地 server），断言无 `{{`、`collect_issues` 为空 |
| W11 | 模板内容清理：OUTPUT_DIR、DYNAMIC_RENDER_DOMAINS、kwargs、CURL 冗余、示例密码、timestamp 注释、spider 示例注释化、run.py 接受爬虫名、删 spiders_init.py.tmpl | templates/ | 低 | S | 只影响新生成项目 | 同上 |
| W12 | 调度清理：cleanup 并入、去 `_semaphore` shadow、重试受超时控制、日志只配置一次、`_monitor_resources` 去阻塞 `cpu_percent(interval=1)` | scheduler.py、job_executor.py、cleanup.py | 中 | M | `start_scheduler` 签名不变 | tests/integration/test_scheduling*.py；新增重试超时测试 |
| W13 | dead-letter：retry=replay 单轮；XADD+XDEL 事务；project/spider 缺省警告 | dead_letter.py | 低 | S | 子命令与选项不变 | tests/test_dead_letter_replay.py |
| W14 | release 迁出到 scripts/，命令改弃用桩；CI 改调用 | release.py、scripts/、CI | 低 | S | 2.0 删除 | CI 发布检查仍通过 |
| W15 | 文档同步：api-surface §18、help 由 parser 自动生成 | docs/reference/api-surface.md、help.py | 低 | S | — | `crawlo help <cmd>` 与文档一致 |
| W16 | shell 抓取器与 mcp QuickFetcher 合并 | shell_core.py、mcp/quick_fetcher.py 或 utils | 中 | M | QuickFetcher 公开行为不变 | shell/mcp 现有测试 |

建议顺序：W1、W2、W3、W8（bug，可进 1.7.6）→ W5、W4 → W6、W7 → W9 → W10、W11 → W12–W16。

## 发现的 bug

- **B1 [已复现] `crawlo run` 带 `--no-stats` / `--log-level` / `--concurrency` 时丢失全部项目配置。** run.py:206-214 把 `{'STATS_DUMP': False}` 等 dict 作为位置参数传给 `initialize_framework(settings)`；`SettingsInitializer`（core/initialization/built_in.py:151-154）对传入的 settings 调用 `.update_attributes`，dict 没有该方法 → 阶段失败 → `CoreInitializer._fallback_initialization`（core/initialization/core.py:185-186）**原样返回这个 dict**。实测在 simple 模板项目里：`initialize_framework(None)` → `DOWNLOADER=AioHttpDownloader, QUEUE_TYPE=memory, CONCURRENCY=4`；`initialize_framework({'STATS_DUMP': False})` → `<class 'dict'> {'STATS_DUMP': False}`。随后 `crawlo run example --no-stats` 实际使用 HybridDownloader、`QUEUE_TYPE` auto、启用 CloudflareBypass 等默认值，项目的 DOWNLOADER/QUEUE_TYPE/CONCURRENCY/DOWNLOAD_DELAY/PIPELINES/MIDDLEWARES/REDIS_* 全部失效（只因 run.py:241 的回退值才找到爬虫）。分布式项目带 `--log-level` 会以单机方式运行。tests/unit/test_cli_arguments.py mock 了 `initialize_framework`，所以测试没发现。1.7.5 的 `--no-stats` "修复"让这条路径更常被触发。
- **B2 [已复现] `--no-stats` 仍会写 `logs/stats/*.json`**（run.py:217-219 无条件设置 `STATS_RECORD_DIR`）。是否算 bug 取决于语义；至少与选项名不符。
- **B3 [已复现] `crawlo schedule` 永远报"定时任务未启用"。** schedule.py:12 用 `SettingManager()`（仅默认值，`SCHEDULER_ENABLED=False`）判断；在项目 settings 里设 `True` 后依旧返回 1。（`crawlo run schedule` 可用。）
- **B4 [已复现] `crawlo startproject x high-performance` 生成的是 default 模板。** startproject.py:134 拼出 `settings_high-performance.py.tmpl`，实际文件是 `settings_high_performance.py.tmpl`，:139-140 静默回退。生成文件头为"项目配置文件 / 基于 Crawlo 框架的爬虫项目配置"（default 的 docstring）。
- **B5 [已复现] `crawlo check --fix` 从不生效，且修复逻辑本身也坏。** check.py:507 `Path(cls.__file__)`：类没有 `__file__` → 输出"找不到 bad 的源文件: type object 'BadSpider' has no attribute '__file__'"；直接调用 `auto_fix_spider_file` 时又因新建 AST 节点缺 `lineno` 失败（"'Assign' object has no attribute 'lineno'"）；若两处都修好，`ast.unparse` 会删除用户注释 [已复现]，并插入一个不 yield 的 `start_requests`（check.py:186-201）导致爬虫不发请求 [读码]。check.py:282 watch 模式同样的 `cls.__file__`；:523 JSON 报告 `file` 恒为 `unknown`。
- **B6 [已复现] `crawlo shell` 中 `fetch()` 只能成功一次。** 控制台在 `asyncio.run(shell.start())` 的协程内同步运行，`_run_async`（shell_core.py:402-439）检测到运行中的 loop 后每次新开线程+新 loop，而 aiohttp session 绑定第一次使用的 loop：带 URL 启动时预抓取在主 loop，之后第一次 `fetch()` 即报 "attached to a different loop"；不带 URL 时第一次成功、第二次返回 None 并泄漏 "Unclosed client session"。
- **B7 [读码] `crawlo cluster state/reset` 读写错误的 Redis key。** cluster.py:98-99,165 `f"crawlo:{ns}:registry:…"` 其中 `ns="crawlo:p:s"` → 双前缀（真实：cluster/registry.py:66-67 `crawlo:p:s:registry:*`）；:112 `stream:tasks_high`（真实 `stream:tasks:high`，redis_stream.py:133）；:97,158,160 `cluster:leader`（真实 leader 锁 `crawlo:p:s:lock:leader`，coordinator_lifecycle.py:136 + lock.py:65）。后果：`state` 的 worker/alive/high 计数恒为 0；`reset` 不会释放真正的 leader 锁，并且因心跳计数恒为 0 而总是打印"确认集群当前无活跃 Worker，reset 安全"——在 Worker 仍在运行时给出错误的安全确认。（`cluster/config.py:131` 的 shutdown cleanup 也删 `cluster:leader`，属 cluster 切片。）
- **B8 [已复现] cron 触发器错误**（trigger.py:89-127、:42-51）：`1-5,10` 不匹配 10；`1-10/2` 忽略步长；`5/10`、分钟 `99`、星期 `7` 通过校验但 `next=inf`，任务静默永不执行；日与星期为 AND（标准为 OR）；`*/15,7` 不匹配 7。
- **B9 [已复现] rich 标记注入。** 所有 `console.print(f"[bold red]{msg}[/bold red]")` / `Text.from_markup(f"…{message}…")`（如 run.py:366、utils.py:91、check.py:605）未 escape：异常信息含 `[/tmp]` 之类时，错误处理自身抛 `rich.errors.MarkupError`（被 cli 吞成 "Command 'run' failed: closing tag…"，原始错误丢失）；含 `[spider]` 这类小写方括号词时被静默删除。
- **B10 [已复现] 生成的 `run.py` 直接失败**：templates/run.py.tmpl:24 `crawl('{{project_name}}')`，与 genspider 产出的爬虫名无关 → "Spider 'p_simpx' not found in registry"。
- **B11 [已复现] `startproject … --modules …` 生成的项目缺 `pipelines.py`**（startproject.py:176-183 的 `basic_files` 漏项；并且 9 个"模块"在 templates 中没有对应文件）。
- **B12 [已复现] 参数被误当位置参数**：`crawlo stats --all` → "未找到爬虫 '--all'"；`crawlo startproject x nosuch` 静默用 default 成功；[读码] `crawlo cluster state --redis-url URL p s` 把 `--redis-url` 当项目名（cluster.py:43-44），dead-letter 同理（dead_letter.py:43-44）；`crawlo run --json x` 把 `--json` 当爬虫名（run.py:108）。
- **B13 [已复现] 子命令 `--help` 不可达**：`crawlo run --help`、`crawlo cluster --help` 都显示全局帮助（cli.py:26,39 的顶层 `-h` 被 `parse_known_args` 从任意位置吃掉）。
- **B14 [读码] `release` 在 wheel 安装下恒失败**：release.py:28 `parents[2]` 指向 `site-packages/`，CHANGELOG/docs 不存在；非 dry-run 会在 site-packages 跑 pytest。
- **B15 [读码] 定时任务重试不受超时控制**（job_executor.py:136-139 直接 `await self._run_spider_job(job)`），一次挂死的重试会永久占用一个 `SCHEDULER_MAX_CONCURRENT` 名额；`_monitor_resources` 中 `psutil.Process().cpu_percent(interval=1)`（scheduler.py:221）在事件循环里阻塞 1 秒。
- **B16 [读码] minimal 模板 `MYSQL_INSERT_IGNORE = False`** 关闭了默认的冲突安全策略（default_settings.py:406），启用 MySQLPipeline 后重复主键直接报错。
- **B17 [读码] 模板键名错误**：`DYNAMIC_RENDER_DOMAIN_PATTERNS`（应为 `DYNAMIC_RENDER_DOMAINS`）；`OUTPUT_DIR` 无读取点；SCHEDULER_JOBS 的 `kwargs` 被忽略、`args` 被当作 settings。`collect_issues` 对这些全部静默。
- **B18 [读码] shell `_DownloaderAdapter._ensure_session`** 用 `getattr(settings, 'CONCURRENT_REQUESTS'…)` 读 dict/SettingManager，恒取默认值，项目的 `DOWNLOAD_TIMEOUT`/`DOWNLOAD_MAXSIZE` 不生效（shell_core.py:506-508）。
