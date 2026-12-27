# Crawlo Changelog

本项目遵循 [Semantic Versioning](https://semver.org/lang/zh-CN/)。

格式基于 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)：
每个版本必须包含 `## [x.y.z] - YYYY-MM-DD` 条目；未发布的变更放在 `## [Unreleased]`。

## [Unreleased]

### Documentation

- 配置文档重构：配置参考（`docs/reference/settings.md`，由 `scripts/gen_settings_doc.py` 生成）新增顶部"常用配置"索引（31 项，正文加粗标出）和逐项锚点（`settings.md#<配置名小写>`）；`DOWNLOADER`、`FILTER_CLASS`、`DEFAULT_DEDUP_PIPELINE`、`QUEUE_TYPE`、`STATS_BACKEND`、`HYBRID_DEFAULT_*_DOWNLOADER` 等配置在"约束 / 可选值"列显示由框架注册表生成的内置可选值；已弃用与不生效的配置移到页末附录并给出替代写法。配置指南（`docs/guides/configuration/index.md`，444 → 142 行）改写为"配置怎么生效"（优先级、环境变量、`CrawloConfig` 工厂、`SETTINGS_VALIDATION`、查看生效配置）加"按需求速查"表，与专题指南重复的段落改为链接。schema 新增只用于文档的元数据字段 `common` / `options_from` / `options`，`default_settings.py` 不变。

## [1.8.2] - 2026-12-27

1.8 的分布式性能版本：种子按批背压与批量入队、种子 worker 参与消费、Stream 消费端批量读取，每请求 Redis 命令数约 17.6 → 4.2；单机吞吐恢复到 1.8.0 水平。只做兼容改动，不新增配置项。发布说明见 [v1.8.2](docs/releases/v1.8.2.md)。

### Performance

- **分布式种子生成**（PERF-01～03）：新运行时 SeedFeeder 不再每个种子查询一次队列长度，改为缓存并本地累加（每 256 个种子或接近水位时重新查询，`SEED_QUEUE_WATERMARK` 语义不变）；Redis 去重 + Redis Stream / ZSET 队列下，种子每批最多 64 个，占位、写入、登记各合并为一次 pipeline（"先占位、入队成功后再登记"、Redis 不可达时暂存重试、优先级与 `ENQUEUE_FULL_POLICY` 语义不变；启用检查点时仍逐个入队）；持种子锁的 worker 生成种子的同时参与消费。单 worker 种子入队速率约 950 → 24000 个/秒。
- **Stream 消费端批量读取**（PERF-04）：一次 `XREADGROUP` 的条数按就绪窗口空位计算，多读到的放本地缓冲，单个 worker 的 PEL 仍不超过 2×CONCURRENCY；下载槽全满时等空出一半并发再读；队列读空后直接转入阻塞读取，不再空轮询；回调产出的子请求入队时 Stream 队列长度改为抽查（只用于超限告警）。本地缓冲中未处理的消息在 worker 退出时不确认，由回收机制重新投递。ACK / NACK、failover 回收、协调退出、暂停 / 动态限速、空闲判断语义不变；现有引擎行为不变。
- dist_bench（3 worker × 并发 32，3000 页）：纯种子约 675 → 3500 页/秒、种子 + 子请求约 1570 → 3270 页/秒，每请求客户端 Redis 命令数约 17.6 → 4.2，各 worker 页数分布从 [1500, 1500, 0] 变为基本均衡。
- **单机吞吐恢复到 1.8.0 水平**：aiohttp 下载器的重定向守卫 TraceConfig 不再挂在主 session 上（aiohttp 对挂了 TraceConfig 的 session 每个请求都创建 Trace 并发送 6 个信号），只有 OffsiteMiddleware 登记了守卫、跟随重定向的请求才改用挂 TraceConfig 的 session（共用连接池与 CookieJar），逐跳检查行为不变；去掉绝对超时的一层多余协程，`DOWNLOAD_STATS` 在下载器打开时读取一次。throughput_bench 新运行时 4228 → 4326 页/秒、现有引擎 3676 → 3768 页/秒（1.8.0 为 4328 / 3764）。

### Added

- `scripts/dist_bench.py`：「种子 + 子请求」模式（`--children K`、`--modes`）、JSON 输出（`--json-out`）、两种每请求命令数口径（客户端发出的命令：`EVALSHA` 计 1、pipeline 内每条计 1；以及 `INFO commandstats` 原值，含 Lua 脚本内部命令）、各 worker 页数与 PEL 峰值、`--baseline` 对比；CI integration job 记录两种模式到 job summary，吞吐低于基线 95% 或客户端命令数超过 6 时标注（不让 CI 失败）。

## [1.8.1] - 2026-12-27

1.8 的第一个稳定性修复版本：修复一批会丢数据或静默失败的问题（STAB-01～16）与定时任务守护进程问题（CRON-01～06），只修缺陷、不新增配置项。发布说明见 [v1.8.1](docs/releases/v1.8.1.md)。

### Fixed

- **Redis 故障时丢请求**（STAB-01，SCN-C-01）：Redis 队列不可达时，入队失败的请求留在 worker 中等待 Redis 恢复后重新入队，父请求在此之后才 ACK；放弃入队（Redis 可达但写入失败，或等待中爬虫停止）时撤销其去重指纹，撤销失败记 ERROR 并计入 `queue/dedup_discard_failed`。Redis 卡住超过 `socket_timeout` 时去重 SADD 不再由 redis-py 自动重发，修复重发返回 0 导致请求被误判为重复而丢失。
- **Redis 卡住时 worker 带着积压提前退出**（STAB-02）：读队列失败或卡住期间不计入空闲，本 worker 有在途请求时也不计空闲，取到请求即重新计时。
- **SQL 管道写入失败静默丢数据**（STAB-03）：MySQL / PostgreSQL / SQLite / ClickHouse 管道写入失败时记 ERROR（含表名与异常，不含数据内容），失败条数计入 `<前缀>/failed`；批内个别行出错时改为逐条写入，不再整批丢弃；SQLite 管道不再误称会自动建表。
- **kill -9 时文件管道丢失已确认的数据**（STAB-04）：JSON Lines / CSV 管道在每条数据写入文件（flush 到操作系统）后才返回，同时到达的数据合并写入；`CSV_USE_BUFFER` / `CSV_BATCH_SIZE` 不再推迟写入。单机吞吐不降反升。
- **关闭结果不可见**（STAB-05）：检查点保存失败时 `crawlo run` 记 ERROR 并以 1 退出，`--json` 新增 `checkpoint_saved` 字段（`Crawler.checkpoint_saved`）；SIGINT / SIGTERM 中断时 `--json` 的 `success` 为 false（退出码仍为 0）。
- **同进程多次爬取时 Redis 去重失效**（STAB-06，SCN-B-01）：进程级共享 Redis 连接池按事件循环区分，爬取结束时释放。
- **大量域名时文件描述符耗尽**（STAB-07，SCN-C-08）：aiohttp 下载器（及默认的 HybridDownloader）的空闲 keep-alive 连接按进程 FD 上限封顶，超出时关闭最久未用的连接。
- **现有引擎分布式下 worker 囤积 Stream 消息**（STAB-08）：`LEGACY_ENGINE=True` 分布式出队按"在途 + 已出队等待并发槽 ≤ 2×CONCURRENCY"限额，与新运行时一致。
- **去重配置不一致**（STAB-09，SCN-C-10）：只设 `DEFAULT_DEDUP_PIPELINE = None` 即可关闭数据项去重；`crawlo run --mode standalone -s QUEUE_TYPE=redis` 与在 settings.py 中写同样配置得到相同的去重组件；`--mode distributed` 不再误报"in-memory kept as configured"；Redis 不可用回退为内存队列时，Redis 去重组件换成内存组件并告警。显式写出的去重组件按配置保留（1.8.0 的调度器在 `QUEUE_TYPE='redis'` 且过滤器写成完整模块路径的内存版时会改用 Redis 去重，写成短路径则不会；现统一为保留）。
- **通知只读项目配置**（STAB-10）：爬虫 `custom_settings`（及 `crawl(settings=...)`）中的通知配置生效，同进程多个爬虫各按自己的配置发送；已用代码配置的渠道优先，且不再阻止其他渠道从 settings 加载。
- **下载与重试**（STAB-11）：重定向跳到 `allowed_domains` 之外时在跟随前拦截并交给 errback（SCN-A-04）；证书校验失败、重定向环、URL 无主机等确定性错误不再重试（SCN-A-09）；429 / 503 的 `Retry-After` 作为重试等待下限，最长 60 秒（SCN-A-02）；`DOWNLOAD_TIMEOUT` 按浮点数读取（SCN-A-01）；aiohttp / httpx 读取超时由 `DOWNLOAD_TIMEOUT` 的 50% 改为完整超时，协议库自身的超时不再被误报为"绝对超时 / 代理连接可能死锁"，`DownloadError` 保留 `__cause__` / `.original`（SCN-A-11）。
- **统计口径**（STAB-12）：响应缺少 `Content-Length` 时按响应体长度累加 `response_total_bytes`（EXT-API-05）；新运行时 `max_concurrent_seen` 按下载槽位统计，不超过 `CONCURRENCY`，`concurrency_utilization` ≤ 100%（EXT-API-06，SCN-B-02）；引擎关闭前刷新 `queue_size` / `queue/backlog`；HealthCheck 的 `total_requests` 计入重试。

- **kill -9 后重抓的数据被当作重复丢弃**（STAB-13）：数据项去重管道（Redis / Memory / Bloom / MySQL）改为先检查、数据通过整条管道链（写入完成）后才登记指纹；被下游丢弃、写入出错或处理中进程被 kill -9 时不登记（此前在写入前即登记，分布式 worker 被杀后回收重抓的同内容数据被当作重复丢弃）。同一进程内并发到达的同内容数据仍只写入一份；跨 worker 几乎同时处理同内容数据时可能各写一份（至少一次，下游需幂等）。直接调用去重管道 `process_item` 的行为不变。
- **种子 worker 中途退出后剩余种子漏抓**（STAB-15）：生成种子的 worker 在 `start_requests` 尚未执行完时被杀（kill -9 / 崩溃）或被停止，剩余种子此前无人生成，其他 worker 消费完队列即以 finished 退出（实测 600 页漏 293 页，两种引擎）。现在其他在线 worker 在种子锁失效（持有者心跳超时，或锁已释放 / 过期）后接手，重新运行 `start_requests`，已入队 / 已抓过的种子由 Redis 请求去重过滤（`dont_filter=True` 的种子会再处理一次）。种子 worker 跑完 `start_requests` 后写入集群级标记 `{ns}:seed:done`，写入前其他 worker 不按空闲退出，leader 也不发起协调退出；种子 worker 健在、只是生成慢时不会被接手。
- **进程在去重与入队之间被杀时请求漏抓**（STAB-16）：Redis 去重下，worker 在请求去重之后、写入队列之前被 kill -9，指纹已登记却不在队列中，父请求被回收重抓或种子被接手重跑时被当作重复过滤（日志无异常）。现在 `AioRedisFilter` 先在 Redis 中占位（worker 之间互斥，带 1～15 秒租期，按心跳超时与 PEL 回收时延推算），请求入队成功后才登记指纹：入队前被杀时占位到期失效、重放的请求照常入队；入队与登记之间被杀时该请求再入队一次（至少一次）。并发产出的同一请求仍只入队一次。每个新请求的去重为 2 次 Redis 往返（原 1 次），新增内部键 `{ns}:dedup:request:claim:{指纹}`。
- **定时任务守护进程**（CRON-01～06，1.8.1 补测发现）：任务运行过之后 SIGTERM / SIGINT 仍能停止守护进程（定时任务触发的爬虫不再安装自己的信号处理器，由守护进程统一处理）；收到信号后不再调度新任务，等待运行中的任务至多 `SCHEDULER_GRACEFUL_SHUTDOWN_TIMEOUT` 秒（默认 60，此前标为不生效，现改为生效），超时后爬虫以 shutdown 结束（按配置保存检查点），随后清理连接池并以 0 退出，再次发送信号立即以 1 退出；`CRON_JOB_TIMEOUT` / 任务 `timeout` 到期后爬虫真正停止（以 shutdown 结束并取消在途请求，15 秒内未结束再取消），重试同样受超时约束（此前 4 秒超时实跑 67 秒）；任务运行后不再丢失项目的 `LOG_LEVEL` 等日志配置；interval 写错或非正数、没有触发器、永远匹配不到的 cron 报错并跳过该任务，守护进程不再启动即崩溃；同一爬虫可以配置多个任务（此前只保留最后一个且无提示），同一爬虫的任务不会同时运行；`crawlo run schedule` 在未启用或出错时与 `crawlo schedule` 一致以 1 退出。
- 关闭原因为 shutdown（第一次 Ctrl+C / SIGTERM、定时任务超时或停止）时，两种引擎都取消在途请求再关闭（被取消的请求不 ACK，启用检查点时写回检查点）；此前 `LEGACY_ENGINE=True` 会等在途请求下载完、并可能卡在下载重试中。
- 文档：分布式部署指南中"现有引擎请求可能先于数据被确认"的说法有误（经核实现有引擎同样在数据经过管道后才 ACK），已更正并以回归测试锁定（STAB-14）。

### Added

- 统计键 `queue/dedup_discard_failed`、`queue/backend_unavailable`；`crawlo run --json` 的 `checkpoint_saved` 字段与 `Crawler.checkpoint_saved` 属性。

## [1.8.0] - 2026-12-26

1.8 正式版，首次发布到 PyPI。功能与修复内容以 [1.8.0rc3] 为准（rc1 / rc2 / rc3 的逐项变更见下方各版本条目），本版另完成文档站结构重组。

### Fixed

- 承接 1.8.0rc3 的全部阻断问题修复：同进程多爬虫共用配置导致请求串队列与丢失、通知系统各渠道无法发出消息、代理凭据明文进日志、`crawlo[all]` 依赖声明错误与依赖下限过低、检查点续爬偶发漏抓、CI 测试互相污染。其余修复见 [1.8.0rc3]、[1.8.0rc2]、[1.8.0rc1] 条目。

### Documentation

- 文档站导航重组：新增"编写爬虫""配置与运行""分布式""进阶专题""开发者文档"栏目；发布说明加入 1.8.0a1–rc3 与稳定性报告，1.7→1.8 升级指南置于"升级与发布说明"首位；1.8 开发方案移入"开发者文档"。
- 新增使用文档：Spider 编写指南、Item 与管道（含内置管道清单与所需 extras）、去重与队列用法、分布式部署指南（多 worker、`crawlo cluster`、`crawlo dead-letter`），示例均对本地站点实测。
- 内部审计报告 `docs/roadmap/audit-1.8/` 不再发布到文档站（链接改为指向 GitHub）。
- `deployment.md` 精简为生产部署概览，与 deployment/ 各篇及分布式部署指南去重；`architecture-overview.md` 与分布式架构文档去重；基础示例、教程系列并入"实战案例"，原页面保留为跳转页。
- 修复 README 中"调度指南"链接 404；修正部署文档中 `--fresh` 的说明（删除检查点，而非忽略）；命令行参考中 `crawlo cluster` 的 `project` / `spider` 改为必填并说明 Redis 地址来源。

## [1.8.0rc3] - 2026-12-26

### Fixed

- **同一进程运行多个爬虫时请求串到别的爬虫并丢失**（`crawlo run all` / `CrawlerProcess().crawl([...])`，Redis 队列）：没有 `custom_settings` 的爬虫共用进程级配置对象，调度器写入的 `SPIDER_NAME` 被后启动的爬虫覆盖，Redis 队列键与去重键取到别的爬虫名，请求被别的爬虫处理或当作重复丢弃（3 个爬虫各 30 个 URL：6 / 21 / 33 条，旧引擎丢 30 条；1.7.5 无此问题）。现在每个 Crawler 持有独立的配置副本，`AioRedisFilter` 也优先使用本爬虫名。
- **通知系统发不出任何消息**：从 SettingManager 读取配置时只拿到类常量，`DINGTALK_WEBHOOK` / `FEISHU_WEBHOOK` / `WECOM_WEBHOOK` 从未加载，所有渠道返回"Webhook URL 未配置"。同时修复钉钉加签 `sign` 未做 URL 编码、飞书签名算法与字段位置不符合官方要求（改为放在请求体中）。`ofweek_standalone` 示例不再对同步函数使用 `await`。
- **代理凭据明文写入日志**：httpx 下载器在 INFO 级别输出含密码的代理地址，RetryMiddleware 的 DEBUG 日志、aiohttp / curl_cffi / Playwright / Camoufox / CloakBrowser 下载器与 ProxyMiddleware 中也有明文代理或代理 API 地址，现在统一脱敏。`redact_url` 新增查询参数凭据（`?password=` / `?token=` 等）、密码中未编码 `@`、字典形式代理配置的脱敏。
- **依赖声明**：`pip install "crawlo[all]"` 无法解析（`all` 中的 `redis-py-cluster` 要求 `redis<4`），`all` 改为其他各 extras 的并集，移除没有代码使用的 `redis-py-cluster`、`PyExecJS`、`bitarray`，补上 `bloom`。依赖下限按代码实际需要上调：`redis>=5.0.1`（低版本缺 `aclose()`，分布式模式误报连不上 Redis）、`curl-cffi>=0.11.1`（低版本不支持 chrome136，所有请求失败）、`lxml>=6.0.1`、`mcp>=1.22.0`、`markdownify>=0.14.1`、`prometheus-client>=0.20.0`、`happybase>=1.3.0`、`pybloom-live>=2.1.0`。
- **检查点续爬偶发漏抓**（SCN-B-06 后续，Redis 队列）：启用 `CHECKPOINT_ENABLED` 时，关闭信号可能在两处打断请求，造成指纹已登记、请求却丢失，续爬时被去重过滤：出队中途（Redis ZSET 已弹出，请求还没交给引擎）与入队中途（去重已执行，请求还没写入队列，常见于种子生成被取消时）。现在出队与入队对取消屏蔽：出队取得的请求登记后在保存检查点时放回队列，已通过去重的请求完成入队（正在等待队列容量时改为不阻塞入队，关闭不会卡住）。新运行时与 `LEGACY_ENGINE` 均已修复；未启用检查点时无额外开销。
- 扩展的钩子是同步方法时整个扩展管理器创建失败，LogStats / LogInterval / HealthCheck 等默认扩展全部失效；现在只跳过该扩展，以 ERROR 指出扩展类名与钩子名。
- 未安装 prometheus-client 时 `STATS_BACKEND='prometheus'` 因类型注解求值抛 NameError、爬虫启动失败；现在按文档回退到 memory 后端并告警。
- Python 3.14 下 `task_manager` 在 finally 中 return 引发 SyntaxWarning（PEP 765）。
- `crawlo check`：spiders 目录下文件导入失败（ImportError / SyntaxError 等）计为错误，`--ci` / `--json` 下以 1 退出，JSON 新增 `import_errors`；`crawlo list --json` 同样给出 `import_errors`（退出码不变）。爬虫包中出现非 ImportError 异常时不再中断其余模块的注册。
- `crawlo run --json`：`--concurrency` 非法值等提示改写到 stderr，stdout 只输出一个 JSON 对象；缺少爬虫名时输出 JSON 错误。`crawlo run <不存在的爬虫>` 的报错面板不再显示 `[cyan]` 等标记原文。
- 分布式节点把 worker_id 追加进日志文件名时反复叠加（`crawlo.<w1>.<w2>.log`），现在基于原始路径，节点停止时还原。
- `scripts/release_check.py` 不加 `--dry-run` 时改为运行与 CI test job 相同的测试集（此前开发版本跳过测试，发布版本跑 `tests/` 全量、需要外网与浏览器），由 arch 测试保证与 `test.yml` 同步。
- 测试：进程级日志配置、自适应选择器类属性、通知处理器单例在用例之间自动还原，消除测试结果随执行顺序变化（CI 有 Redis 时 `test_http06` 因此失败）。

### Changed

- 包元数据：classifiers 增加 Python 3.10–3.14、Development Status 5 - Production/Stable、Framework :: AsyncIO、Typing :: Typed 等；增加 `project_urls`（Documentation / Changelog / Issues / Source）；许可证改为 PEP 639 `License-Expression: BSD-3-Clause`，构建依赖提升为 `setuptools>=77.0.3`。`requirements.txt` 中 `rich` 移入核心依赖。
- 文档 / `run -h` 更正配置优先级：命令行覆盖项（`-s` / `--concurrency` / `-L` 等）覆盖 settings.py，但低于爬虫的 `custom_settings`（与 1.7 一致），此前误称命令行优先级最高。

### Documentation

- 安装说明统一为 `pip install crawlo` / `pip install "crawlo[...]"`，预发布安装方式只在安装指南保留；README 的相对链接改为绝对 URL（用作 PyPI 长描述）；修复 mkdocs 不改写的目录链接等死链。
- 迁移指南补充：1.7.5 模板项目应把 Redis 参数移进 `CrawloConfig.auto()`（否则 Redis 不在默认地址时失去跨运行去重）；1.7.5 的 run.py 不可用；扩展钩子必须 `async def`；`CRAWLO_SETTINGS_MODULE` 不能代替 crawlo.cfg；回滚到 1.7.5 的注意事项；1.7 检查点可能缺在途请求；更正退出码说明（回调异常、下载失败仍以 0 退出）、`BACKPRESSURE_*` / `VERSION` 的替代写法、`STREAM_CONSUMER_IDLE_TIMEOUT` 的单位变化。
- 运行统计字段说明按实测更正（日志与 `--json` 的差异、`p99_response_ms` 仅 AioHttpDownloader、`avg_response_time_ms` 新运行时不产出），补充状态码、忽略与异常类字段；修正 UA 轮换、自适应选择器子选择器用法、MySQL 8 `caching_sha2_password` 报 2061 的处理、快速上手的项目结构。
- 示例：ofweek_distributed 的 Redis 参数改为传给 `CrawloConfig.distributed()`（此前写在前面的 `REDIS_*` 被覆盖）；示例中的数据库 / Redis 密码改为从环境变量读取；`CONCURRENT_REQUESTS` 改为 `CONCURRENCY`；plugin_hello_world 显式调用 `register_plugins()`；mcp_quickstart 退出方式与 simple_quickstart 日志文件名注释更正。

## [1.8.0rc2] - 2026-12-25

### Fixed

- **Redis 连接池耗尽后静默丢数据（SCN-C-07）**：Stream 队列与共享连接池原为固定 50 的非阻塞池，高并发时报 "Too many connections"，XADD 失败丢子请求，ACK 失败消息卡在 PEL，worker 仍以 finished 结束（单 worker 5000 页：并发 128 丢 17%～27%，1000 丢约 70%）。现在改为阻塞连接池，连接不够时排队等待（最多 20 秒）；XADD / ACK 出错时重试，最终失败分别计入新统计 `queue/put_failed` 与 `scheduler/ack_failure_count`（此前 ACK 失败被吞掉、不计数）。分布式全局限速在 Redis 出错时不再降级放行，改为退避后重试；同一 worker 同一域名的取令牌串行执行。启动突发因此消失：任意 1 秒内的请求数不超过速率 + 桶容量。
- **分布式 worker 把 Stream 消息读进自己的 PEL 囤积（SCN-C-02，新运行时）**：空闲阻塞出队绕过就绪窗口，3 worker × 600 种子时两个 worker 各持有约 290 条 pending，导致 `crawlo cluster pause` 后仍持续抓取、运行中 `set_rate_limit` / `remove_rate_limit` 基本不生效、种子 worker 与后加入的 worker 拿不到活、kill -9 后大量消息要等心跳超时才回收。现在分布式出队按"在途 + 已出队未派发 ≤ 2×CONCURRENCY"限额，没有余量时不出队，每个 worker 的 PEL 不超过就绪窗口；分布式全局限速在等待令牌期间按最新速率取令牌，运行中调整 / 撤销立即生效。
- **检查点续爬丢请求（SCN-B-06）**：SIGINT / SIGTERM 保存检查点时，已出队但未完成的请求（在途、新运行时派发器预取、现有引擎整批出队的剩余）不在检查点的待处理请求里，指纹却已在去重集合中，续爬时永久丢失。现在保存前把它们放回队列、写入检查点（被取消的在途请求续爬时重新下载一次，数量不超过并发数）。start_requests 尚未耗尽时检查点记录 `seeds_pending`，续爬恢复后仍执行 start_requests，已处理的种子由恢复的指纹过滤。Redis 等持久化队列续爬时不再把仍在队列中的检查点请求重复入队。检查点格式向后兼容（新增可选字段 `seeds_pending`）。
- **重试时清空显式代理导致直连（SCN-A-08）**：`Request(proxy=...)` 显式设置的代理遇网络错误重试时被 `RetryMiddleware` 清空，未启用代理中间件时重试直连目标站、暴露本机出口 IP。现在只有 ProxyMiddleware 分配的代理在重试时清空并重新分配（代理池轮换不变）；显式代理在重试中保留，ProxyMiddleware 也不再把显式代理降级为直连。
- **examples**：`ofweek_standalone` 的 `of_week_with_notifications` 用 `Request(err_back=...)` 构造详情页请求（应为 `errback`），所有详情页请求创建失败；`of_week_with_db` 调用已弃用的 `get_mysql_helper()`，改为 `MySQLHelper.get_instance(self.crawler.settings)`。新增 `examples/ofweek_standalone/schema.sql`（`MySQLPipeline` 不自动建表），README 与 settings 注释指向它。冒烟测试对 `of_week_with_notifications`、`of_week_adaptive` 也实际运行（此前只随 `SPIDER_MODULES` 导入）。

## [1.8.0rc1] - 2026-12-15

### Fixed

- **`crawlo run` 在爬虫失败时仍以 0 退出**：关闭原因为 `error`（关键错误、种子生成失败、爬取异常）时现在以 1 退出，`crawlo run all` 任一爬虫失败即以 1 退出；`--json` 输出增加 `reason`（关闭原因）与 `stats`（最终统计），`success` 按关闭原因判定（此前恒为 true），`run all` 另给出每个爬虫的 `results`。Crawler 在 cleanup 后保留 `close_reason` 与 `final_stats` 两个只读结果。
- **长跑压测脚本自身内存线性增长，被误读为框架泄漏**（rc1 24 小时长跑）：`scripts/stress_run.py` 把每 0.1 秒一个的事件循环延迟样本与每轮快照全部留在内存里，RSS 约增长 2.5–3 KB/轮（约 1.6 MB/h）。现在延迟按 3 位有效数字计入直方图，快照最多保留 500 条等间隔点（报告新增 `snapshot_stride`）。经 tracemalloc 与 a2 / b1 / 当前版本（两种引擎）各 400–1000 轮对照，框架在同一进程内重复运行不增长内存。
- **项目模板缺陷**：新生成项目（default / distributed）在 settings.py 中修改 `REDIS_HOST` / `REDIS_PORT` 等不生效（`REDIS_URL` 已由工厂生成且优先），改为在 `CrawloConfig.auto()` / `distributed()` 中传 `redis_host` / `redis_port` / `redis_password` / `redis_db`，auto 模式按所填地址探测（`CrawloConfig.auto()` 也接受 `redis_username`）；生成的 `run.py` 把项目名当爬虫名、运行即报 Spider not found，改为 `python run.py <spider>`（CLI-B10）；`crawlo startproject --modules` 生成的项目缺 `pipelines.py`（CLI-B11）；模板中的错误或无效配置键 `DYNAMIC_RENDER_DOMAIN_PATTERNS`、`OUTPUT_DIR`、CRON_JOBS 示例的 `kwargs`（CLI-B17），minimal 模板关闭 `MYSQL_INSERT_IGNORE`（CLI-B16）。
- `start_urls` 带端口时被 `allowed_domains` 误判为不允许（`Spider._is_allowed_domain` 改为比较主机名，与 OffsiteMiddleware 一致）。
- `crawlo run --json` 在 Redis 模式下 stdout 混入连接检查信息，输出不是合法 JSON；`crawlo run` 的 Redis 连接检查在 redis-py 5.0.1+ 上触发 `close()` 弃用告警；`crawlo check` 调用已弃用的 `Spider.create_instance()`。
- **设置了 `REDIS_URL` 时部分组件仍连默认 Redis**（rc1 长跑发现）：`RedisDedupPipeline`、auto 模式启动时的 Redis 可用性探测（`RUN_MODE='auto'` 与 `CrawloConfig.auto()`）、自适应选择器的 Redis 存储后端此前只按 `REDIS_HOST` / `REDIS_PORT` 等分项连接，设置了 `REDIS_URL` 的项目会把 item 指纹写到（或探测）默认的 127.0.0.1:6379。现在与队列、去重过滤器、统计后端一样以 `REDIS_URL` 为准，未设置时由分项拼出。
- **`crawlo cluster shutdown` 默认（不加 `--no-cleanup`）不生效**：清理不再把刚写入的 `control:state=shutdown` 改回 `running`，只删除 leader 锁；命令行同时发布 Pub/Sub，在线 worker 即时停止。经 Pub/Sub 收到的人工 shutdown 关闭原因记为 `shutdown`，与轮询路径一致；leader 协调退出的广播带 `reason: finished`，仍按 `finished` 关闭。shutdown 后 `control:state` 保持 `shutdown`，下次启动由 `CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START` 清除或执行 `crawlo cluster reset`。
- 项目 settings 模块导入失败（包括 `-W error` 把弃用告警变成异常）时直接报错：`crawlo run` 非零退出，API 抛出异常，不再记一条 ERROR 后改用默认配置继续爬取。
- 重试（requeue）、中间件重新调度、检查点恢复等重新入队不再重复按深度扣减优先级（只在首次入队时按 `DEPTH_PRIORITY` 调整）。
- `examples/real_world_catalog` 的 `--distributed` 改用 `CrawloConfig.distributed()`，启用 ACK、种子锁与协调退出；`QUEUE_TYPE='redis_stream'` 搭配非 distributed 的 `RUN_MODE` 时启动告警（集群组件不启用）。
- `STREAM_CONSUMER_IDLE_TIMEOUT`（空闲回收阈值实际为 `DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE`）与 `QUEUE_MAX_RETRIES`（只用于框架从不调用的 `RedisPriorityQueue.fail()`）标为不生效，不再生成到 `default_settings.py`；Stream 连接日志不再以 "XAUTOCLAIM: yes" 暗示自动回收。配置参考中 Redis 键名、`LEGACY_STREAM_TRIM_UNACKED`、`CLUSTER_CONTROL_POLL_INTERVAL` 的说明修正。
- MCP：`python -m crawlo.mcp.server` 不再发出 RuntimeWarning；服务器退出时在原事件循环中关闭 Fetcher，不再出现 "Unclosed client session / Unclosed connector"。
- **分布式动态配置下发不完整**：`DynamicConfig.set_rate_limit` 写入 `config:rate_limits` 的域名速率，现在在 worker 加入集群时加载（此前只有收到 Pub/Sub 时在线的 worker 生效）；worker 应用 `rate_limit` 消息中的 `capacity`，并处理 `rate_limit_remove`（`remove_rate_limit`）与 `concurrency`（`set_concurrency`）消息——新运行时调整该 worker 的 Limiter 全局并发与就绪窗口，现有引擎（`LEGACY_ENGINE=True`）不支持运行中调整并发，记录告警并忽略。
- **被分布式限速的热点域名堵住其他域名**（新运行时）：等待分布式令牌的请求按"等待延迟"计，不再占用 2×CONCURRENCY 就绪窗口，并计入域名饱和判断。
- **`crawlo cluster pause` / `resume` 实际不发布消息**：此前只写 `control:state`、输出却称已发布，worker 要等 `CLUSTER_CONTROL_POLL_INTERVAL` 轮询；现在同时发出 Pub/Sub，在线 worker 立即暂停 / 恢复，恢复后暂停期间不计入空闲超时。

### Changed

- 项目模板：MySQL 示例改为注释、密码留空；注释示例中的类名改为项目实际生成的 Pipeline / Middleware；多段 `MIDDLEWARES` 示例合并为一个；删除与默认值相同或在默认下载器下不生效的显式键（`CURL_*` 等）；新增 JsonLinesPipeline / `JSON_FILE` 示例；生成的 pipeline / middleware 每条 item、每个请求的日志降为 DEBUG；删除未使用的 `templates/spiders_init.py.tmpl`。
- spider 模板：不再重写 `start_requests`（保留基类的允许域名过滤与 `meta['spider_name']`）；`async def parse` 加上 `response.follow` 翻页与 errback 示例；选择器示例改为注释。default 模板与 genspider 提示说明 auto 模式在 Redis 可用时去重跨运行保留，重新抓取用 `crawlo run <spider> --mode standalone`（`--fresh` 只清检查点，不清去重指纹）。

### Removed

- 精简 `examples/`：删除 `eastmoney_fin_report_crawler`（业务型财经数据抓取项目）、`infoq_dynamic_test`（测试脚本集合，浏览器下载器用法见下载器指南）、`scrapy_ofweek`（Scrapy 项目，对照基准在 `tests/scrapy_comparison`）、`ofweek_spider`（与 `simple_quickstart` 重复）；保留 `simple_quickstart`、`real_world_catalog`、`ofweek_standalone`、`ofweek_distributed`、`mcp_quickstart`、`plugin_hello_world`。依赖已删示例的浏览器集成测试 `tests/integration/test_cloakbrowser_full.py` 一并删除。

## [1.8.0b1] - 2026-12-13

1.8 的第一个 beta（不发布到 PyPI，从 Git tag `v1.8.0b1` 安装）：**新运行时成为默认引擎**（`LEGACY_ENGINE` 默认 False），分布式协调改为 ClusterNode（故障回收、全局限速、协调退出），引入 `Application` 运行上下文，配置命名空间收敛；**公开 API 自本版冻结**，此后到 1.8.0 只修缺陷。升级说明见 [docs/migration/1.7-to-1.8.md](docs/migration/1.7-to-1.8.md)，发布说明见 [docs/releases/v1.8.0b1.md](docs/releases/v1.8.0b1.md)。

### Added

- `MYSQL_UPSERT_ALIAS`（默认 True，与原行为相同）：设为 False 改用 `ON DUPLICATE KEY UPDATE col=VALUES(col)`，适用于 MySQL 5.7 / MariaDB；`MySQLHelper.insert()` / `insert_many()` 新增 `prefer_alias` 参数。`LEGACY_RUN_MODE_OVERRIDES`、`LEGACY_SQL_MISSING_AS_EMPTY`（默认 False，计划 2.0 删除）。`crawlo.queue.exceptions.QueueBackendUnavailable`。
- **发布 `py.typed`**（PEP 561，1.8.0b1 退出标准）：wheel 中包含 `crawlo/py.typed`，下游项目的 mypy / pyright 直接使用 crawlo 自带注解。CI mypy 检查扩到全部必须集：core / queue / cluster / http / middleware / settings 与 downloader 协议部分（aiohttp / httpx / cffi / hybrid 及公共模块），均 0 错；浏览器下载器与其余包仍在 TEST-07（1.8.x）。注解修正：`DownloaderBase.download()` / `HttpXDownloader.download()` 返回类型改为 `Optional[Response]`（与实际行为及其他下载器一致），`SettingManager.get_enum()` 的 `default` / 返回值标为 `Optional`，`default_settings.py` 中空列表 / 字典默认值带 `list` / `dict` 标注（由生成脚本输出）。
- 下载器能力表（DOC-06）：`scripts/gen_downloader_doc.py` 由各下载器类的 `capabilities` 声明生成 `docs/reference/downloaders.md`（HTTP/2、TLS 指纹、JavaScript 支持与安装方式），arch 测试校验与源码一致。
- examples 冒烟测试（DOC-05）：`tests/examples_smoke/test_examples_smoke.py` 为 `examples/` 下每个示例登记一条用例（新增示例未登记时测试失败），在子进程中以 `-W error::DeprecationWarning`（并设置 `PYTHONWARNINGS`）运行示例入口，目标站点全部指向本地 aiohttp mock 站，断言退出码 0、输出无弃用告警且产出数据。完整运行：simple_quickstart、real_world_catalog、ofweek_spider、ofweek_standalone（MySQL 管道换成 JSONL）、ofweek_distributed（redis_stream 单 Worker，CI 用 Redis service，本地用 fakeredis）、eastmoney_fin_report_crawler（6 个爬虫）、mcp_quickstart（stdio 拉起 `crawlo-mcp`）、plugin_hello_world（短名称启用插件跑最小爬虫）；仅加载：infoq_dynamic_test（需要浏览器）；仅语法检查：scrapy_ofweek（Scrapy 对照示例）。新增 pytest marker `examples`，并入 CI test job（各 Python 版本，约 20 秒）。示例为此增加的覆盖点均为环境变量：`OFWEEK_BASE_URL` / `OFWEEK_MAX_PAGES`（ofweek 三个示例，与 simple_quickstart 一致）、`EASTMONEY_API_BASE` / `EASTMONEY_STOCKS`、`MCP_EXAMPLE_URL`。顺带修正示例问题：plugin_hello_world 的扩展钩子 `spider_opened(self, spider)` 与框架的事件参数不符，每次都执行失败（改为 `spider_opened(self)` / `spider_closed(self, reason)`）；mcp_quickstart 拉起的服务器子进程不继承 `PYTHONPATH`，按 README 用 `PYTHONPATH` 方式运行时服务器导入不到 crawlo；ofweek_standalone 的 settings 中写死的钉钉 Webhook、加签密钥与手机号改为从环境变量读取（未配置时不启用通知），删除框架从未读取的 `DINGDING_WARNING_*`。
- 混合版本集群测试（TEST-13）：`tests/integration/mixed_version/` 以子进程同时运行 crawlo 1.7.5 worker 与当前分支 worker（`QUEUE_SERIALIZATION_COMPAT='v1'`），共用真实 Redis 队列；Stream / ZSET 两种队列 × 种子由旧版或新版写入，断言无丢失、无重复、回调与 `cb_kwargs` 不错配、POST 请求体完整、双方都消费对方入队的请求，另有对照组证明默认 `'v2'` 下 1.7.5 会丢回调。新增 pytest marker `mixed_version`（需环境变量 `CRAWLO_MIXED_PY175`、`CRAWLO_MIXED_REDIS_URL`，否则 skip）与 CI job `mixed-version`（PyPI 的 1.7.5 装在单独 venv，新运行时与旧引擎各跑一遍）。结论：1.7 → 1.8 分布式滚动升级可行，迁移指南"分布式升级步骤"补充了注意事项（含 Stream 双流分流规则不同导致的调度偏斜）。

### Fixed

- `crawlo --help` 的"可用命令"表漏列 `dead-letter` / `cluster` / `migrate-queue`（命令本身可用）。现在列出命令注册表中除弃用桩 `release` 外的全部命令，测试守护帮助表与 api-surface.md §18 不再漏项。
- **运行模式预设覆盖用户配置**（BOOT-B8）：`RUN_MODE = 'standalone'` / `'distributed'` 不再覆盖 settings.py 中显式写出的 `QUEUE_TYPE` / `FILTER_CLASS` / `DEFAULT_DEDUP_PIPELINE`，与 `auto` 一致；未写的键仍取模式预设，去重组件按实际生效的 `QUEUE_TYPE` 推导。`LEGACY_RUN_MODE_OVERRIDES = True` 恢复 1.7 的无条件覆盖。项目模板中这三行改为注释示例。
- **运行时传入的 `RUN_MODE` 不套用预设**（BOOT-B19）：`crawl(settings={'RUN_MODE': 'distributed'})` 与 `Spider.custom_settings` 中写 `RUN_MODE` 时，此前静默使用 ZSET 队列与单机组件（至多一次投递、集群控制无效），现在套用该模式的预设（Redis Stream 队列、Redis 去重、集群组件）。
- **SQL 批量写入丢列**（PIPE-B13）：SQLite / ClickHouse 管道批量写入以第一行的列为准，其余行多出的列被静默丢弃、缺失列写 `''`。现在取整批列的并集，缺失列写 NULL；`LEGACY_SQL_MISSING_AS_EMPTY = True` 恢复旧行为。MySQL / PostgreSQL 管道不受影响。
- **Redis 故障被当作队列空**（UTILA-B19）：Redis Stream 出队吞掉所有异常并返回 None，分布式 worker 会累计空闲并提前退出、留下未处理的请求。现在只有读超时视为无消息；连接类错误时 `RedisStreamQueue.get()` / `get_blocking()` / `get_with_receipt()` 抛 `QueueBackendUnavailable`，worker 告警并退避重试（≤ 30 秒，统计 `queue/backend_unavailable`），故障期间不计入 `DISTRIBUTED_WORKER_IDLE_TIMEOUT`；消费组丢失（NOGROUP）时自动重建。
- **MySQL 5.7 / MariaDB 上 upsert 语法错误**（UTILA-B21）：配置 `MYSQL_UPDATE_COLUMNS` 时总是生成 ``AS `excluded` `` 别名写法且无法关闭，见新增配置 `MYSQL_UPSERT_ALIAS`。
- 一组小缺陷（b1 收尾）：`request_serializer.MSGPACK_AVAILABLE` 恒为 True（UTILA-B20）；资源快照读取 Mongo 连接池统计键名不一致，`mongo_pools` 恒为 0（UTILA-B13）；`AsyncRLock` 在无当前任务时误判重入、跳过底层锁（UTILA-B23）；Python 3.14 的 `InterpreterPoolExecutor` 导入路径错误，子解释器支持始终不生效（UTILB-A16）；MySQL / Mongo / 连接池管理器的类级 `asyncio.Lock` 在同一进程第二次 `asyncio.run` 时报 "bound to a different event loop"，改为按事件循环惰性创建（UTILA-B24）；Redis Stream 消息解码在 json / msgpack 之间互相兜底（QUE-B29）；内存 / 磁盘队列的 `QueueManager.get_blocking(timeout)` 按 timeout 阻塞等待，不再退化为 10ms 的非阻塞 get（QUE-B33）；自适应背压的动态阈值增加上限，`base_delay=0` 时不再 ZeroDivisionError（QUE-B22）；新增 `QUEUE_TYPE='redis'` 单机运行无未关闭资源的回归测试（QUE-B27，当前版本已不复现）。
- **浏览器下载器并发缺陷**（DL-B10 / DL-B12 / DL-B13，最小修复；完整重构 DL-05/06/07 在 1.8.x）：PlaywrightDownloader 与 CloakBrowserDownloader 在代理切换重建 context 时新建页面信号量并清空占用集合，页面池占满时排在旧信号量上的请求永久挂起，现在沿用原信号量并按清空前的占用数归还名额；DrissionPageDownloader 所有请求共用一个标签页却没有并发控制，并发请求的响应会串到别的请求上，现在用 `asyncio.Lock` 串行执行下载（该下载器不再并发）；CamoufoxDownloader 在 `asyncio.to_thread` 的随机线程里创建和使用 Playwright 同步 API 对象，违反线程亲和性，现在浏览器的创建、下载、关闭都在一个专用单线程 executor 中执行。
- `CloudflareBypassMiddleware` 绕过次数或降级链用尽时 `process_response` 返回 None，被中间件管理器判为 `InvalidOutputError`（"must return Request or Response"），请求以异常结束。现在用尽时放行原响应，交给后续中间件 / callback 处理。
- 浏览器下载器缺少依赖时的安装提示指向不存在的 extras（`crawlo[playwright]` / `crawlo[camoufox]` / `crawlo[drission]` / `crawlo[cloakbrowser]`）：改为 setup.cfg 中实际的 `crawlo[render]`（Playwright / Camoufox / DrissionPage）与 `crawlo[stealth]`（CloakBrowser）。
- **分布式下有意放弃的请求被反复重投**：Stream 失败确认此前按异常名与消息文本分类，认不出的一律重投，Offsite 过滤、`HttpError`（`LEGACY_RESPONSE_PASSTHROUGH=False` 时的 403 等）与所有 callback 异常都会被重新投递到 `STREAM_DELIVERY_COUNT_LIMIT`（默认 5）次后才进死信，每次重新下载并再调 errback。现在 `IgnoreRequestError` 及其子类、以及新运行时中 callback / 输出处理抛出的异常直接确认，不再重投；下载异常的分类不变。
- **协调退出时其他 worker 延迟约 30 秒才退出**：收到停止信号（leader 自身、Pub/Sub 控制消息）时只结束主循环，不打断正在进行的空闲阻塞出队（每次最长 30 秒）。现在停止信号立即中断空闲等待；未启用 Pub/Sub 时空闲等待不超过 `CLUSTER_CONTROL_POLL_INTERVAL`，靠轮询读到退出信号的 worker 最长约 2 个轮询间隔后退出。
- 分布式全局限速首次生效（CLU-07，修 [08 B19]）：`DISTRIBUTED_RATE_LIMIT_ENABLED=True` 此前完全无效（限流器创建后从未被调用）。现在 `DistributedRateLimiter` 经新增的 `DistributedTokenSource` 接入新运行时的 Limiter，请求占用并发槽之前先向 Redis 令牌桶取令牌，所有 worker 共享域名配额（两进程压测合计速率误差 < 10%）；令牌桶改用 Redis `TIME`（不依赖各 worker 本机时钟）、令牌数与时间戳合并为单个 HASH 并设置 TTL。仅新运行时生效（现有引擎不接入）。
- 分布式心跳与默认组件（CLU-06，[08 B8][08 C9]）：心跳上报的 `tasks_processing` 此前恒为 0（统计源 TaskTracker 的属性名不匹配且计数从未更新），leader 协调退出时"其他 worker 均空闲"的检查形同虚设；现在上报真实在途请求数与暂停状态。`ProgressAggregator` / `ClusterMonitor` 不再默认创建（框架不读取其结果，由命令行或用户代码按需创建）；`DistributedRateLimiter` 只在 `DISTRIBUTED_RATE_LIMIT_ENABLED=True` 时创建。
- 分布式主循环每轮 GET control:state（CLU-04，[08 C8]）：暂停 / 恢复 / 停止本已由 pubsub 推送即时生效，主循环仍每一轮查询一次 Redis。现在启动时查询一次，之后按新配置 `CLUSTER_CONTROL_POLL_INTERVAL`（默认 5 秒）兜底轮询；设为 0 恢复每轮查询。
- **failover 回收活着的慢 worker 的任务**（CLU-05，[08 B2/B4/B5/B9][08 C2/C3]）：failover 用 XAUTOCLAIM 回收所有 consumer 中 idle 超过 `consumer_idle_timeout` 的消息，单任务处理较慢（如浏览器渲染 >60s）但仍在心跳的 worker 的任务会被重新入队、重复执行；空闲时的主动扫描（`DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE`，默认 120s）也是如此。现在 worker 注册时记录自己的 Stream consumer 名，failover 只用 XPENDING 列出死亡 worker 自己 consumer 的 PEL 再逐条回收（旧版 worker 的注册信息没有该字段时，按 `worker-{host}-{pid}-` 命名规则匹配）；主动扫描跳过仍在心跳的 worker 的 consumer，注册表查询失败时本轮不扫描。failover、主动扫描与启动时的孤儿回收改为同一实现 `RedisStreamQueue.recover_pending`：每条消息在一个 Lua 中完成 XCLAIM（带 min-idle）+ XACK/XDEL + 重新入队，超过 `delivery_count_limit` 进死信；此前 failover 在 Python 侧分多步执行，中途崩溃会丢消息或重复入队。注册表同时修正：`update_status` 不再刷新心跳（此前 failover 标 suspect 时会刷新死节点的心跳，确认死亡多等一个 `CLUSTER_WORKER_TIMEOUT`，实际约 3-3.5 分钟）；`get_active_workers` 不再顺带删除过期心跳（此前 leader / monitor 调用后 failover 再也检测不到这些死节点），改为一次 HMGET；被标 suspect 的 worker 恢复心跳时回到 running（此前一直停在 suspect，之后只要错过一次心跳就跳过观察期被立即回收）；确认死亡前再读一次心跳，期间已恢复的不回收。failover 检测与 leader 协调退出合并为一个维护循环、共用 leader 锁（`lock:leader`）：持锁者按 `CLUSTER_FAILOVER_CHECK_INTERVAL` 做 failover 检测、每 10 秒检查一次协调退出条件，不再另取 `lock:failover`；`FailoverManager.check_and_recover()` 单独调用时仍自取故障检测锁。
- 自适应选择器（HTTP-06 收尾）：存储、匹配器与配置此前是 `Response` 的类属性（进程级全局），同一进程运行两个 crawler 时后启动的覆盖先启动的；每次命中都在事件循环中同步查询并写入 SQLite。现在每个 crawler 一份 `AdaptiveSelectorService`（`crawlo.http.adaptive_service`），经 ContextVar 绑定到该 crawler 的任务树；指纹保存在后台线程执行，同一键本次运行只提交一次；关闭时等待写入完成。未绑定服务时（crawler 之外构造 Response、`configure_adaptive()`）沿用类级配置。`ADAPTIVE_SQLITE_PATH` 默认改为留空，即 `~/.crawlo/adaptive/<PROJECT_NAME>.db`（此前写在当前工作目录；当前目录已有旧的 `adaptive_fingerprints.db` 时继续使用它）。
- **CrawlerProcess 配置互相改写**（BOOT-03，修 [02 BUG-12]）：在项目目录中，所有无参 `CrawlerProcess()` 此前拿到 `initialize_framework()` 缓存的同一个 SettingManager 对象，改一个进程的配置（如 `CONCURRENCY`）会同时改掉其他进程以及框架全局配置。现在每个 `CrawlerProcess` 创建并持有一个 `Application`（`process.app`），未显式传 settings 时使用全局配置的独立副本；显式传入的 settings 对象仍原样使用。`LEGACY_SHARED_SETTINGS=True`（新增，默认 False，2.0 删除）恢复共享。构造任意 `ApplicationContext()` 不再改写全局 DI 容器（[02 BUG-4]），`reset_global_context()` 后容器不再残留旧注册（[02 BUG-3]）。

### Changed

- 概念文档按 1.8 新运行时重写（DOC-04）：新增[并发与限流模型](docs/concepts/concurrency.md)（Limiter 唯一限流点、槽外域名间隔、预取预算与按域名出队、Redis 队列头阻塞的已知局限、分布式下 `DOWNLOAD_DELAY` 按 worker 生效与 `DISTRIBUTED_RATE_LIMIT_ENABLED` 全局限速）与[队列后端与投递语义](docs/concepts/queues.md)（内存 / ZSET 至多一次 / Stream 至少一次，ACK/NACK 分类、死信与三条回收路径，种子水位与 `SCHEDULER_MAX_QUEUE_SIZE`，`QUEUE_SERIALIZATION_COMPAT`）；按代码重写请求生命周期（RequestSink 入队来源、中间件返回值语义、callback/errback 路由表、`RETRY_QUEUE_MODE`）、爬虫生命周期（此前文档写的 `open_spider` / `close_spider(reason)` 爬虫钩子并不存在，实际为 `spider_opened()` / `spider_closed()`）、错误处理、分布式 Worker 生命周期与可靠性（ClusterNode、leader 维护循环、按 consumer 回收，删除已不存在的 Mixin / DistributedCoordinator 描述）；只适用于现有引擎的行为标注"仅 `LEGACY_ENGINE=True`"。
- **告警出口协议 `AlertSink`**（EXT-08，[07 E15][08 C11]）：Worker 心跳丢失、队列积压、事件循环延迟三处内置告警此前各自导入通知系统并固定发到钉钉。现在只依赖 `crawlo.utils.alerting`（`AlertSink` 协议 + `send_alert()`），通知系统导入时注册实现（未注册时首次发送自动加载；用户可用 `register_alert_sink()` 换成自己的出口）；渠道由新配置 `NOTIFICATION_ALERT_CHANNELS` 决定（默认 `['dingtalk']`，与此前一致）。是否真正发出仍由 `NOTIFICATION_ENABLED` 等通知配置决定。
- **配置命名空间收敛**（SET-09，依据审计 12 default_settings 逐项审计）：`default_settings.py` 只保留有效配置（385 → 321 个），弃用与无效配置只留在 schema 中（文档标注"已弃用" / "不生效"），schema 新增 `deprecated` / `alias` 字段。改名的旧名作为别名继续生效（值由 SettingManager 转交给新名，读取旧名得到新名的值，设置时 DeprecationWarning 并在日志中提示一次，2.0 删除）：`INTERVAL` → `LOG_INTERVAL`；定时任务 `SCHEDULER_ENABLED` / `SCHEDULER_JOBS` / `SCHEDULER_CHECK_INTERVAL` / `SCHEDULER_MAX_CONCURRENT` / `SCHEDULER_JOB_TIMEOUT` / `SCHEDULER_RESOURCE_*` → `CRON_*`；`MEMORY_/REDIS_SCHEDULER_MAX_QUEUE_SIZE` → `SCHEDULER_MAX_QUEUE_SIZE`（**Redis 队列默认上限 100000 → 50000**）；`DB_DEDUP_TABLE` → `MYSQL_DEDUP_TABLE`；`REDIS_USERNAME` → `REDIS_USER`。弃用（显式设置时仍按旧行为生效）：监控开关 `MEMORY_/MYSQL_/REDIS_MONITOR_ENABLED`、`HEALTH_CHECK_ENABLED`、`EVENTLOOP_LAG_PROBE_ENABLED` 并入 `EXTENSIONS`（列入即启用）；MySQLDedupPipeline 默认复用 `MYSQL_*`，`DB_HOST` 等只在显式设置时优先；`LOG_RETENTION_DAYS`（未设置时不再按天清理日志，保留只由 `LOG_FILE_BACKUP_COUNT` 决定）；背压 18 个键与受控生成 3 个键只在现有引擎 / `LEGACY_QUEUE_BACKPRESSURE=True` 下读取；`VERSION`。读了不用的 `CLICKHOUSE_UPSERT_MODE`、`CLOUDFLARE_BYPASS_DOWNLOADER`、`CAMOUFOX_SOLVE_CLOUDFLARE`、`DYNAMIC_RENDER_CACHE_ENABLED` 标为无效配置。`REDIS_URL` 为主配置（默认 None）：未设置时由 `REDIS_HOST` 等分项拼出，优先级只在 `crawlo.utils.redis.config.redis_url_from_settings` 定义，队列、去重过滤器、统计后端、集群初始化与命令行共用（集群初始化不再要求显式 `REDIS_URL`）。**默认组件变化**：`PIPELINES` 不再含 `ConsolePipeline`，`MIDDLEWARES` 不再含 `CloudflareBypassMiddleware`，`EXTENSIONS` 只列默认运行的 5 个扩展（内存 / MySQL / Redis 监控需加入），`FILTER_DEBUG` 默认 False。改名表与恢复旧行为的写法见迁移指南。
- **分布式协调改为 ClusterNode**（CLU-03）：`ClusterMixin` 的 4 个子 Mixin（seed / lifecycle / leader / messaging）、`DistributedCoordinator` 与引擎内联的种子锁代码合并为 `crawlo.core.cluster_node.ClusterNode`，Engine / RuntimeEngine 以组合方式持有（`engine._cluster_node`），双方只经 `EngineHooks` 交互，Engine 不再继承 `ClusterMixin`。兼容（2.0 删除）：`ClusterMixin` / `ClusterState` / `_ack_message` 仍可从原路径导入，`ClusterMixin` 的方法委托 `self._cluster_node` 并发 DeprecationWarning；Engine 上旧的集群下划线方法与属性（`_init_cluster`、`_shutdown_cluster`、`_check_control_state`、`_handle_distributed_idle`、`_cluster_state`、`_seed_lock_key`、`_idle_since` 等，完整映射见 `crawlo.cluster.coordinator.LEGACY_METHODS` / `LEGACY_ATTRS`）经 `__getattr__` 转发到 ClusterNode 并发 DeprecationWarning（只读：给这些名字赋值不再影响集群行为）；`DistributedCoordinator` 构造时发 DeprecationWarning，经 `Engine(distributed=...)` / `ENGINE_DISTRIBUTED_CLASS` 注入的协调器若实现了旧方法，ClusterNode 仍优先调用。集群层不再导入 queue / extensions，清除 4 条越层导入例外（44 → 40）。
- **引入 `Application`**（BOOT-03，[02 B-10]）：`crawlo.core.application.Application` 是一次运行的上下文，持有 `settings` 与需统一释放的资源（`add_resource()` / `async close()`；进程默认实例的 `close()` 另外清理默认上下文并强制关闭 MySQL / Redis / Mongo 共享池）。`Application.default()` 为进程默认实例，`get_global_context()` / `initialize_framework()` 成为它的兼容视图（行为不变）。DI 容器 `default_container` / `Container` / `inject` / `Scope` / `create_context` 弃用：访问时发出 DeprecationWarning（2.0 删除），框架内部 20 个模块不再读写容器，改为直接读写默认上下文的子上下文；用户代码访问 `default_container` 时仍会把默认上下文同步进去，旧的 `default_container.resolve(RuntimeContext)` 写法可用。
- **扩展 / 通知 / 监控 / MCP / Redis 池 / 爬虫注册表不再反向依赖 `core.application`**（BOOT-05，[02 B-12][07 E12][09 UA-13][08 M1]）：三个子上下文 `RegistryContext` / `NotificationContext` / `RuntimeContext` 及其组合 `AppState` 迁到 `crawlo.utils.app_state`，各模块经 `registry_state()` / `notification_state()` / `runtime_state()` 取默认 Application 的子状态，删除 20 份 `_resolve_*_context()`；状态仍由默认 Application 持有，`reset_global_context()` / `set_global_context()` 的隔离语义不变。`ApplicationContext` 改为继承 `AppState`，字段名与构造签名不变，三个子上下文类仍可从 `crawlo.core.application` 导入；`crawlo.project.get_settings()` 经 `app_state.framework_settings()` 转发到 `initialize_framework()`。爬虫注册表 proxy 在默认上下文创建前写入 app_state 的待接管状态，不再注册 ctx 就绪回调。清除 20 条越层导入例外（40 → 20）。
- 分布式空闲判断与关闭 drain（CLU-03，[01 B4]）：leader 协调退出时"本 Worker 无在途"与关闭前 drain 此前看 `engine._background_tasks`（派发包装任务 + 事件通知任务）加 `task_manager.current_task`；现在只看真实在途请求——已登记的请求任务加上已派发、正在等并发槽 / 派发窗口的请求（`hooks.inflight_count()`）。尚未完成的事件通知任务不再推迟 leader 的协调退出；drain 只等待请求任务。
- `PROGRESS_REPORT_INTERVAL` 标为无效配置（SET-07，[08 S8]）：`ProgressAggregator.report()` 无调用者，该配置从未生效；不再生成到 `default_settings.py`，设置时配置校验提示"不生效"。arch 测试新增"未使用键"检查（schema 中登记、未标不生效 / 弃用但源码无读取点的键），1.8.0b1 起为 0。
- 弃用记录与 API 清单定稿（1.8.0b1 退出核对）：`docs/reference/DEPRECATION.md` 按模块分组，每项写弃用版本 / 替代 / 计划删除 / 守护测试，补登此前漏登但已发警告的弃用项（`ClusterMixin` 与 Engine 集群下划线名、`DistributedCoordinator`、DI 容器、`DownloaderBase.idle` 覆盖、`MemoryFilter` 同步方法、`get_mysql_helper` / `check_exists` / `request_fingerprint`），新增 `LEGACY_*` 开关表；`tests/arch/test_deprecation_registry.py` 守护每个发 DeprecationWarning 的位置都已登记。`docs/reference/api-surface.md` 更新新运行时状态、`Application` / `app_state`、`TaskManager` 角色、新增公开符号、设置键数（323）与 CLI。
- **默认引擎改为新运行时**（1.8.0b1）：`LEGACY_ENGINE` 默认值由 True 改为 False，新运行时（`crawlo.core.runtime`）成为默认引擎；设 `LEGACY_ENGINE = True` 回到现有引擎（2.0 删除）。CI 另以 `CRAWLO_TEST_LEGACY_ENGINE=1` 在旧引擎上跑一遍 unit / 集成测试；基准脚本显式指定引擎，`ci_bench.py` 与基线的比较改用默认引擎。

### Deprecated

- **补齐方案第 5 节的弃用警告**（1.8.0b1 退出核对）：以下旧接口照常可用、签名与行为不变，使用时发出 `DeprecationWarning`（计划 2.0 删除，替代写法见 `docs/reference/DEPRECATION.md` 第 1 节）。核心：`crawlo.core.engine` 的 `RequestGenerationMixin` / `RequestDispatcher` / `DistributedCoordinator` / `EngineBackpressureAdapter` / `GenerationStats` / `safe_queue_size` / `has_pending_enqueues`（现有引擎内部组件，随 `LEGACY_ENGINE` 删除）、`Engine(dispatcher=...)` / `Engine(distributed=...)` 参数（仍生效）、`crawlo.core.resource_scope`、`RegistryContext.job_registry`。爬虫 / 中间件 / 管道：`Spider.create_instance()` / `apply_pending_settings()`、`SpiderStatsTracker`、`crawlo.middleware.interfaces`、`crawlo.pipelines.interfaces.IPipeline`、`BasePipeline.create_instance()`、`process_item_batched()`、`get_dedup_pipeline_classes`。扩展与通知：`RedisMonitorExtension`（从未生效）、`PerformanceMonitor`、`SmsChannel.send()` / `get_sms_channel()`（短信从未实现）。工具库：`AsyncLock` / `AsyncSemaphore` / `AsyncEvent` / `AsyncCondition`、`CrawloRedisManager` / `get_isolated_redis_pool` / `get_redis_manager` / `RedisConnectionPool.connection_context`、`RedisKeyValidator` / `validate_redis_key_naming` / `validate_multiple_redis_keys` / `print_validation_report`、`RedisConfig.get_instance` / `create_redis_config` / `redis_url_to_config`（仍返回缓存实例）、`crawlo.utils.redis.stream_utils`、`BasePoolManager`（定义子类时）、`crawlo.utils.db.database_connection_pool`、`crawlo.utils.errors` 包级的 `ErrorHandler` / `_get_global_error_handler`、`crawlo.utils.misc` 的 `ConfigUtils` / `walk_modules` / `iter_spider_classes`、`crawlo.utils.func_tools.transform`、`get_resource_manager` / `cleanup_all_managers`。命令行：`crawlo dead-letter` 省略 `<project> <spider>` 时在 stderr 提示（2.0 起必填）。框架内部不再经这些公开名访问，默认配置下不会触发警告。`DynamicSemaphore` 不单独告警，随 `LEGACY_ENGINE` 在 2.0 删除；`configure_notifications(settings)` 与 `NotificationContext` 只读视图移到 1.9（随 EXT-06）；方案中已过时的条目（`PLAYWRIGHT_SCROLL_COUNT`、`PIPELINE_BATCH_SIZE` / `PIPELINE_USE_BATCH`、`startproject --modules`、`check --fix` 实际有效）不弃用，见路线图 8.5 节"b1 退出核对"。

## [1.8.0a2] - 2026-12-12

1.8 的第二个预发布版本（不发布到 PyPI，从 Git tag `v1.8.0a2` 安装）：新运行时全部组件就位（`LEGACY_ENGINE=False` 启用，a2 默认仍为现有引擎），队列可靠性、下载器、配置 schema、扩展与管道生命周期等支线完成。升级说明见 [docs/migration/1.7-to-1.8.md](docs/migration/1.7-to-1.8.md)，发布说明见 [docs/releases/v1.8.0a2.md](docs/releases/v1.8.0a2.md)。

### Fixed

- auto 模式启动阻塞（TEST-15 长跑发现）：`CrawloConfig.auto` 加载配置时同步探测 Redis 是否可用，redis-py 6+ 默认对连接失败重试 3 次并退避，Redis 不可用时每次启动爬虫都阻塞事件循环约 4 秒（长跑中事件循环延迟 P99 因此达到 3.5 秒）。现在探测关闭连接重试（不可用时立即返回），结果按 (host, port, db) 缓存 30 秒。
- Cloudflare 绕过的浏览器降级链：`CloudflareBypassMiddleware` 按 `CLOUDFLARE_BYPASS_DOWNLOADER_CHAIN` 逐级更换浏览器时写入 `meta['dynamic_downloader_type']`，但 HybridDownloader 此前从不读取，重试始终使用默认动态下载器，降级链实际不生效。现在按该 meta 选用对应的动态下载器（按名称缓存实例）；该下载器不可用时回退到默认动态下载器。
- Redis 统计后端（STAT-02）：`RedisStatsBackend.inc_value` 此前每次计数都同步 `HINCRBY` 一次，阻塞事件循环（每个请求有多次计数，[06 P0-5]）。现在在本地 `Counter` 中累计，由 `flush()` 以一个 pipeline 批量写入——关闭时、以及距上次写入超过 `STATS_REDIS_FLUSH_INTERVAL`（新增，默认 5 秒；0 = 只在关闭时写入）时；读取返回 Redis 中的值加上尚未写入的增量；写入失败时增量保留、下次重试。类名与原有构造参数不变。
- 周期性扩展（EXT-03）：LogInterval 与全部监控扩展（HealthCheck / EventloopLag / Memory / MySQL / Redis）此前经进程级 `MonitorManager` 去重，同一进程中只有第一个 crawler 的在运行；调度器模式下实例保持注册而 `crawler` / `logger` 被置 None，第二个及以后的 job 中全部不运行（[07 BUG-4]）；HealthCheck 关闭时的最终报告被安排成后台任务，执行时 logger 已被置 None，从不输出（[07 BUG-3]）。现在由 `crawlo.extensions.base.PeriodicExtension` 实现：每个 crawler 一个实例、普通强引用，关闭时取消并等待任务后同步执行 `final_tick()`。`BaseMonitorExtension` 保留为其别名（`_monitor_loop()` 写法继续可用）；`MonitorManager` / `get_monitor_manager()` 弃用（DeprecationWarning，2.0 删除）；清除 `extensions.monitor.base → core.resource_scope` 越层导入例外（45 → 44）。
- 扩展管理器（EXT-02）：此前只按方法名订阅 5 个钩子，不含 `spider_opened`；钩子签名与事件参数不符时通知失败（如 `spider_closed(self)` 收到 `reason=`）；`enabled=False` 的实例仍被登记和订阅；只认 `create_instance`；没有关闭步骤。现在 `spider_opened` 也按方法名订阅，钩子只需声明用到的参数；同名同步方法在加载时报错（此前静默不调用，内置 `CustomLoggerExtension.spider_opened` 已改为 async）；跳过 `enabled=False`；支持 `from_crawler`；订阅幂等；新增 `ExtensionManager.close()`（取消订阅并调用各扩展的 `close()`，Crawler 关闭时在 `spider_closed` 之后调用）。
- 编码检测（HTTP-02）：无 charset 声明的繁中、日文、韩文页面此前被"GB18030 安全阀"覆盖 chardet 的正确结果判成 gb18030，德语 / 西班牙语页面在 chardet 置信度低时被东亚编码兜底判成 gb18030（[09 B5]；14 份多语言无声明语料旧判定错 7 份，现在全部正确）。安全阀改为只在 chardet 给出单字节西欧编码、且中段采样能严格按 GB2312 解码并以汉字为主时才改判 gb18030；chardet 只看前 64KB。实现移至 `crawlo.http._encoding`（删除 w3lib 缺失时的内置解析与无效的 GB 再验证），`crawlo.utils.encoding` 仍可导入。`LEGACY_ENCODING_GB18030_VALVE=True` 恢复旧判定。
- 动态渲染路由（MW-06）：`DynamicRenderMiddleware` 此前把"URL 模式命中"按域名缓存，同域其他 URL 随后都被带到同一通道（[04 B8][05 B15]）；且它与 `HybridDownloader` 各读一套配置（`DYNAMIC_RENDER_*` / `HYBRID_*`）、各自匹配，同一 URL 可能被判成不同通道。两者现在共用 `crawlo.http.routing.RouteRules`，结果只取决于 URL；`HYBRID_DYNAMIC_URL_PATTERNS` / `HYBRID_PROTOCOL_URL_PATTERNS` / `HYBRID_DYNAMIC_DOMAINS` / `HYBRID_PROTOCOL_DOMAINS` 作为 `DYNAMIC_RENDER_URL_PATTERNS` / `DYNAMIC_RENDER_STATIC_PATTERNS` / `DYNAMIC_RENDER_DOMAINS` / `DYNAMIC_RENDER_STATIC_DOMAINS` 的别名合并，设置时发 DeprecationWarning。`DYNAMIC_RENDER_CACHE_ENABLED` 不再有作用。
- 检查点（CKPT-02）：保存检查点时此前把内存队列中的请求逐个取出、序列化后再放回——放回失败即丢请求，且与仍在运行的派发循环竞争。现在队列与去重过滤器以 `snapshot()` / `restore()` 导出与恢复（队列后端可选能力 `SupportsSnapshot`、`QueueManager.pending_requests()`、`BaseFilter.snapshot()/restore()`），不支持的第三方后端仍走旧方式。请求只以 `Request.to_dict()` 格式保存（删除手写序列化与按字符串解析回调的回退路径），旧检查点文件仍可读取；`SchedulerLike` 协议替代此前指向 commands 层的错误注解。新增 `CHECKPOINT_RESTORE_STATS`（默认 False），开启后续爬时把计数类统计累加回本次统计。
- 出队不再轮询（QUE-10）：新运行时出队改为不等待（`QueueManager.try_get()`，后端可选能力 `SupportsTryGet`，三个内置后端均已实现），队列为空时由派发循环等待唤醒事件；此前每次出队以 `timeout=0.01` 进行——内存队列空等 10ms、ZSET 每 1ms 一次 ZPOPMIN、Stream 以 BLOCK 10ms 读取。ZSET 的 `get(timeout)` 空队列时改为 5ms→50ms 退避（等待 0.3 秒的 Redis 往返从约 300 次降到不超过 12 次）。同时修复新运行时退出时的丢失唤醒：请求任务结束时在移出在途集合之前唤醒主循环，主循环可能因此多等 1 秒兜底间隔才退出（此前被出队的 10ms 等待掩盖）。现有引擎的 `QueueManager.get()` 行为不变。
- 队列入队路径（QUE-04）：`QueueManager.put` 此前叠加三层容量控制——硬上限等待、内存队列 `Semaphore(max_queue_size)`、队列超过 `BACKPRESSURE_RATIO` 后每次入队 sleep 的背压延迟（[03 W5]）。后者让队列远未满时入队就被逐个拖慢（本地内存队列上限 2000、阈值 0.5 时入队 1500 个请求 10.1 秒，现在 0.003 秒）。现在只保留硬上限与种子水位；新增 `put(..., wait=False)`（`block=False` 的别名，供子请求使用）。容量判断由 Scheduler 负责：先按 `ENQUEUE_FULL_POLICY` 调用新增的 `QueueManager.wait_for_capacity()` 等待或丢弃，再以 `wait=False` 入队（`QueueManager.put(block=True)` 对外行为不变）。`LEGACY_QUEUE_BACKPRESSURE=True` 恢复旧行为。
- 分布式 / Redis ZSET 队列（QUE-07）：member 此前为 `hash(url) & 0x7FFFFFFF`——同 URL 不同 method/body 的请求被合并（后写入的覆盖前者载荷）、31 位哈希可能碰撞、各进程 `PYTHONHASHSEED` 不同使 `fail()` 的重试计数错乱（[03 B3]）。现在 member = 请求指纹 + 唯一后缀（去重仍由去重过滤器负责），读取兼容 1.7 写入的旧 member；`LEGACY_REDIS_PRIORITY_MEMBER_HASH=True` 时新写入仍用旧 member。出队的 ZPOPMIN + HGET + HDEL 合为一个 Lua（EVALSHA，一次往返，中途退出不再留下孤儿载荷），并去掉每次操作前的 PING。
- 分布式 / Redis Stream 队列（QUE-05）：重试的 Lua 执行失败时此前退回 ACK、任务丢失，现在保持未确认、由 XCLAIM 回收（[03 B21]）；进死信时"摘除 + 写入死信流"此前分两步（中间崩溃即丢消息），非 Cluster 模式下现在在同一个 Lua 中完成；默认 `DEPTH_PRIORITY=1` 使所有请求都进高优流、双流形同虚设，现在按用户优先级 `>= STREAM_HIGH_PRIORITY_THRESHOLD`（新配置，默认 100 = `RequestPriority.HIGH`，与文档一致）分流（[03 B10]）；高优流为空时此前每次出队都阻塞 10ms，现在先不阻塞地查高优流、为空再两流合读阻塞等待（本地 20 次出队 ≥ 0.2 秒 → < 0.15 秒）。Lua 脚本改用 EVALSHA；经 QueueManager 取得的回执带流名，跨进程 / 重启后也能 ack 到正确的流（`RedisStreamQueue.get_with_receipt()` 默认仍返回纯消息 ID）。
- 分布式 / Redis Stream 队列（QUE-06）：主 Stream 入队、重试重新入队、孤儿回收此前都带 `XADD MAXLEN ~ STREAM_MAX_LENGTH`，而主 Stream 中的消息在 ACK 时已逐条删除，被裁掉的只会是未投递或未确认的任务——生产快于消费时任务静默丢失（[03 B20]，本地 `STREAM_MAX_LENGTH=10` 入队 300 个未消费任务只剩 17 个）。现在主 Stream 默认不裁剪，队列长度由 `REDIS_SCHEDULER_MAX_QUEUE_SIZE` 与种子水位控制；死信流仍按上限裁剪。`LEGACY_STREAM_TRIM_UNACKED=True` 恢复旧行为。
- 性能（a2 剖析）：`Response.css()` 此前每次调用新建 CSS 翻译器、重新翻译选择器（parsel 的翻译缓存在共享翻译器实例上），改用 `parsel.csstranslator.css2xpath`（2000 次翻译 22ms → 0.2ms，两种引擎均受益）；`AioHttpDownloader.close()` 此前无条件等待 0.25 秒，现在只在发起过 HTTPS 请求时等待（aiohttp 建议的 SSL 优雅关闭）；新运行时的 SeedFeeder 此前每个种子都让出一次事件循环，队列几乎一直为空，并发 32 时平均只有约 4 个请求在下载，改为每 64 个种子让出一次。本地基准（3000 页、并发 32）：新运行时 3127 → 4290 页/秒（占裸 aiohttp + parsel 上限 43% → 60%），现有引擎 2944 → 3912 页/秒，1.7.5 为 2444。
- 现有引擎关闭时的竞态：关闭信号直接调用 `close_spider()` 时主循环仍在派发，排队等槽的请求会被派给已关闭的下载器，报 "Downloader is closed" 并计为下载失败（此前被 aiohttp 关闭时的 0.25 秒等待掩盖）。现在关闭开始即停止派发，尚未开始下载的请求按"未完成"交还（Stream 队列 NACK 重投）。这也是 CORE-B15（Python 3.10 上关闭时在途请求被记为下载失败）的根因，3.10 上同样不再复现。
- 协议下载器（DL-03，aiohttp / httpx / curl_cffi 一致）：`Request(timeout=)` / `meta['download_timeout']` 此前被忽略、只用 `DOWNLOAD_TIMEOUT`（DL-B7）；一个响应里的多个 `Set-Cookie` 此前被合并成一个，`get_cookies()` 只读到第一个或读不到（DL-B14）；无 `Content-Length` 的分块响应此前不受 `DOWNLOAD_MAXSIZE` 限制、被完整读入内存（aiohttp / httpx，DL-B22）；curl_cffi 超时此前原样抛出库自己的异常，不在可重试异常中、超时不重试（DL-B23）。四项均已修复，TEST-05 三个下载器全部用例通过。重试请求不再每次新建临时 session（aiohttp / curl_cffi），连接与 Cookie 复用主 session。
- `DownloadDelayMiddleware`（MW-05）：同一域名的并发请求此前同时计算等待时间、同时醒来一起发出，`DOWNLOAD_DELAY` 只对第一个请求生效（[05 B14]，本地 6 个并发请求中后 5 个在几毫秒内发出）；现在先预约开始时间再等待，依次按间隔排开。`DOWNLOAD_DELAY_OVERRIDES` 的 `*.example.com` 不再误匹配 `badexample.com`（[05 B13]）。延迟规则与新运行时的 Limiter 共用 `crawlo.utils.request.delay.DelayPolicy`；"域名"改为与 Limiter 一致：`meta['download_slot']`（若设置）否则主机名（不含端口）。

### Added

- HTTP/2 入口（DL-12）：下载器以 `capabilities` 声明能力（`http2` / `tls_fingerprint` / `javascript`）；新配置 `DOWNLOAD_HTTP2`（默认 False）与请求级 `meta['http2']`，为真时 HybridDownloader 把协议请求路由到 `HYBRID_HTTP2_DOWNLOADERS` 中第一个支持 HTTP/2 的下载器（默认 httpx，其次 curl_cffi），没有可用实现时启动报错。默认行为不变（aiohttp，HTTP/1.1）。HttpXDownloader 未安装 h2 时不再因 `http2=True` 无法创建客户端。下载器文档新增能力表。
- `HttpDownloaderBase`（DL-03，`crawlo.downloader._http_base`）：三个协议下载器共用按请求超时、分块读取体积上限、多值响应头、异常包装；新运行时下并发由 Limiter 统一控制，协议下载器不再创建自己的 `Semaphore(CONCURRENCY)`。新增 `Response.get_header_list(name)`（读取同名响应头的全部取值）。**行为变化**：协议下载器的网络异常（aiohttp / httpx / curl_cffi 的连接、超时等异常及 `OSError`）统一包装为 `DownloadError`，原异常在 `__cause__` 与 `.original`；errback 中按库异常类型判断的代码需改为检查 `failure.value.original`。
- 重试方式（MW-04）：新增 `RETRY_QUEUE_MODE`——`'inline'`（1.8 默认）在原任务内退避后重新下载；`'requeue'` 把重试副本写入 `_not_before`（退避结束时间）后以 `dont_filter=True` 重新入队，`RETRY_PRIORITY` 真正生效、退避期间不占并发槽（需新运行时；现有引擎下告警并按 inline 执行），2.0 默认 `'requeue'`。新运行时的 inline 重试也先释放并发槽再退避（此前在槽内 sleep，并发 1 时退避期间整个爬虫停顿）。退避只由 RetryMiddleware 计算（上限 30 秒），MiddlewareManager 不再另算一遍。重试深度上限由固定 5 改为 `max(5, MAX_RETRY_TIMES + 1)`：此前 `MAX_RETRY_TIMES > 5` 时第 6 次重试直接失败（[05 B3]）。
- 下载器生命周期（DL-11）：新增 `DownloaderBase.aopen()`（默认调用 `open()`，需要异步初始化的下载器覆盖它；新运行时优先调用）；子类的 `close()` 自动包装为模板方法——只执行一次并置 `_closed`，子类不必调用 `super().close()`，重复关闭不再报错；`idle()` 统一由基类按整个 `fetch()`（含中间件阶段）判断，删除 aiohttp / httpx 只看下载阶段的覆盖（[04 X6]），第三方子类覆盖 `idle()` 时 DeprecationWarning；新增 `DOWNLOADER_CLOSE_TIMEOUT`（默认 30 秒）取代现有引擎写死的 5 秒（浏览器下载器来不及关闭会留下孤儿进程）。
- 新运行时的限流（CORE-04，`LEGACY_ENGINE=False` 时生效）：新增唯一限流点 `crawlo.core.runtime.limiter.Limiter`——全局 `CONCURRENCY` + 新配置 `CONCURRENCY_PER_DOMAIN` + 域名延迟（`DOWNLOAD_DELAY` / `DOWNLOAD_DELAY_OVERRIDES` / `RANDOMNESS`，语义不变）。等待域名延迟的请求不再占用并发槽：本地 20 个域名、`DOWNLOAD_DELAY=0.5`、并发 8 的测试中约 44 req/s（现有引擎约 16）；每请求一个任务（现有引擎 2 个），不再有自适应并发与派发在途上限，`DownloadDelayMiddleware` 在新运行时下直接放行。`DOWNLOAD_DELAY_OVERRIDES` 的 `*.example.com` 通配不再误匹配 `badexample.com`（新运行时）。新增 `LIMITER_MAX_WAITING`（默认 1000）；`TaskManager.create_task` 新增仅限关键字参数 `acquire`（默认 True）。`scripts/throughput_bench.py` 新增 `--engine {legacy,runtime}`，CI 基准增加新运行时一行。
- 响应与忽略请求的路由（MW-03，方案 3.3 表）：新增 `crawlo.http.exceptions.HttpError`（`IgnoreRequestError` 子类，带 `.response`），ResponseFilterMiddleware 过滤响应时抛出它，并支持 `Spider.handle_httpstatus_list`、`meta['handle_httpstatus_list']`、`meta['handle_httpstatus_all']`。新增 `LEGACY_RESPONSE_PASSTHROUGH`（1.8 默认 True：被过滤的响应仍进 callback，每个状态码 WARNING 一次；False：交给 errback，2.0 默认）。其他中间件在 `process_response` 中忽略请求时改为交给 errback（此前被吞掉、照样进 callback，[05 W9]）；`process_exception` 返回非 Request 的真值时请求静默结束（此前走 errback，[05 B20]）；Offsite 过滤、每次重试、代理分配的日志降为 DEBUG（[05 X8]）。新运行时下忽略 / 过滤不再记 ERROR、不计下载异常，callback 异常计入 `spider_exceptions/<类型>`。
- 新运行时的组合根与生命周期（BOOT-13、CORE-08、MW-02，`LEGACY_ENGINE=False` 时生效）：组件只在 `RuntimeBuilder` 中按依赖顺序构造并打开（调度器 → 下载器 → 管道 → 中间件），由 `LifecycleStack` 后进先出关闭（中间件 → 管道 → 下载器 → 集群 → 调度器），每步独立超时（新配置 `DOWNLOADER_CLOSE_TIMEOUT`，默认 5 秒）与异常隔离；中间件的 `close` 钩子此前从未被调用（[04 B21]），现在会调用。单请求执行移入 `RequestRunner`。新运行时收到关闭信号时由信号处理器直接调用 `engine.request_stop('shutdown')`，不再读取 CrawlerProcess 的私有标志。
- 唯一的 MiddlewareManager（MW-02，两种引擎均生效）：`DownloaderBase.open()` 只在未注入时创建中间件管理器；HybridDownloader 把自己的实例注入子下载器。此前每个子下载器都各自实例化全部中间件（从未被使用，却重复订阅事件）。
- 新运行时的退出状态机（CORE-07，`LEGACY_ENGINE=False` 时生效）：主循环事件驱动（入队成功、请求结束、种子耗尽、`request_stop()`、Limiter 状态变化时唤醒），单机结束条件为"种子已耗尽、在途为 0、调度器空闲"，状态 `RUNNING → DRAINING → STOPPED`；取代现有引擎的"5 个组件空闲 + 二次确认 + 0.1s/0.5s 轮询"。本地测得最后一个请求处理完到主循环退出约 9ms（现有引擎约 665ms）。分布式模式的空闲 / 退出仍沿用现有协调逻辑；分布式空闲回收取到的请求在新运行时下也经 Limiter 派发。内存队列 `get(timeout, saturated=...)` 传入 `saturated` 时不再在空队列上等待（立即返回 None），否则随后入队的已饱和域名请求会被直接返回、使跳过失效。
- 新运行时的输出处理（CORE-06，`LEGACY_ENGINE=False` 时生效）：回调 / errback 的输出在请求任务内当场处理——子请求经 RequestSink 以 `child` 入队、Item 直接交给管道，不再经过 Processor 的共享队列与每条输出 4 次锁；现有引擎两份输出归一化合为一个 `iter_outputs`（接受的返回形态与此前逐一相同）。单个输出入队或进管道出错只记录、继续处理后续输出，与现有引擎一致。`Processor` 的公开方法不变。
- 入队端口 RequestSink（CORE-12）：新增 `crawlo.utils.request.sink`，框架内部组件（Processor 的子请求、MiddlewareManager 的重新调度、SeedFeeder）统一经 `request_sink_of(crawler).enqueue(request, origin=...)` 入队，不再直接调用 `crawler.engine.enqueue_request`。新运行时按 origin 集中决定策略：`seed` 去重并遵守队列上限与 `ENQUEUE_FULL_POLICY`（公开的 `engine.enqueue_request()` 即此类）；`child` 去重、不阻塞；`reschedule` / `retry` 强制 `dont_filter`、不阻塞，`retry` 可用 `delay` 写入 `_not_before`。现有引擎经适配器原样转调 `engine.enqueue_request`，行为不变。`meta['_not_before']` 统一为墙钟时间（`time.time()`），可随请求经 Redis 跨进程传递。
- 新运行时的种子供给与入队（CORE-05，`LEGACY_ENGINE=False` 时生效）：新增 `SeedFeeder`，生成侧背压只留一处——队列长度低于 `队列上限 × SEED_QUEUE_WATERMARK`（新配置，默认 0.5）时才拉取下一个种子，取代传统生成模式自带的高低水位、受控生成模式与 `EngineBackpressureAdapter`；回调产出的子请求与中间件的重新调度改为非阻塞入队（超过 2 倍上限时 WARNING 一次），消除现有引擎"队列满时子请求阻塞入队 → 消费者停顿"的活锁（[01 B6]）：本地 `SCHEDULER_MAX_QUEUE_SIZE=20`、10 个列表页各产出 50 个子请求，新运行时 500 个全部完成。`BACKPRESSURE_STRATEGY` / `ENABLE_CONTROLLED_REQUEST_GENERATION` / `REQUEST_GENERATION_BATCH_SIZE` / `REQUEST_GENERATION_INTERVAL` 在新运行时下不生效，设置了非默认值时发出 DeprecationWarning。`QueueManager.put` 与 `Scheduler.enqueue_request` 新增仅限关键字参数 `block`（默认 True）。
- 按域名感知出队（QUE-16、CORE-11）：内存队列 `SpiderPriorityQueue` 改为"每域名子堆 + 全局队头堆"，新增 `get(timeout, saturated=...)` 跳过指定域名（不传时出队顺序与此前完全相同）；新运行时出队时把等待数已达 `CONCURRENCY_PER_DOMAIN + 1` 的域名传入，同一域名的请求成片排列时不再堵住预取窗口（本地 20 域名 × 10 个子请求成片排列、`CONCURRENCY_PER_DOMAIN=1`：43 req/s，不跳过时 15 req/s）。Redis ZSET / Stream 无法跳读，是已知局限。`QueueManager.get` 与 `Scheduler.next_request` 新增仅限关键字参数 `saturated`。
- 队列后端协议（QUE-02）：新增 `crawlo.queue.protocol`（`QueueBackend` 与可选能力协议，后端无需继承基类），`QueueManager` 按能力适配后端、不再按后端类名分支；新增公开方法 `get_with_receipt` / `ack` / `nack` / `recover_stale` / `pending_count` / `snapshot` / `size_nowait` 与只读属性 `backend`。调度器、分布式协调、集群初始化与 LogInterval 改用这些方法，不再访问 `QueueManager._queue`（`_queue` 保留）。经 `register_queue_backend` 注册的后端只需实现 put / get / size / close。

- 新增 `LEGACY_ENGINE`（默认 True）与新运行时入口 `crawlo.core.runtime`（CORE-13）：1.8 的引擎重写放在新运行时中，与现有引擎并存、由开关选择，对外接口相同、切换不需要修改用户代码。1.8.0a2 中新运行时全部组件就位（限流、派发、输出、种子、退出状态机、组合根，见本版其他条目），1.8.0b1 起默认 False，2.0 删除旧引擎与开关。退出 / 关闭行为基线在两种取值下各跑一遍。

### Changed

- Hybrid 默认动态下载器（决策 11）：`HYBRID_DEFAULT_DYNAMIC_DOWNLOADER` 默认值由 `cloakbrowser` 改为 `playwright`，与代码回退值统一（此前两处不一致；cloakbrowser 属 `stealth` extra，默认安装下不可用）。需要反检测时显式设为 `'cloakbrowser'`。
- 管道生命周期（PIPE-03）：新增 `PipelineManager.open()`，统一调用各管道的 `open_spider`（只执行一次；此前现有引擎的 Processor 与新运行时各自遍历）；`close()` 幂等，依次 `close_spider` → `_close_pipeline()`（刷新批量数据 / `_cleanup_resources` / ResourceManager）。关闭后不再"破环"（把各管道的 crawler / spider / 连接池等引用置 None），删除为此兜底的 `_Stub*` 空对象，crawler 结束后照常被回收。`ResourceManagedPipeline._on_spider_closed()` 弃用（DeprecationWarning，2.0 删除）。
- 文档守护（DOC-02）：新增 `tests/arch/test_docs_guard.py`——文档中以配置形式出现的每个大写键必须在配置 schema 中（此前只检查 `PROXY_*`），文档代码块里的 `from crawlo... import` 必须可导入。现存 58 个文档幻影键（如 `BACKPRESSURE_*`、`RETRY_ENABLED`、`STATS_ENABLED`）已全部清理：改为真实配置（如 `RETRY_TIMES` → `MAX_RETRY_TIMES`、`ITEM_PIPELINES` → `PIPELINES`），或按代码重写不存在的功能描述（背压指南重写为 1.8 模型）。
- 依赖（DEP-01）：移除 5 个直接依赖——`pydantic`（框架代码未使用，MCP 由 `crawlo[mcp]` 的 `mcp` 包自带）、`cssselect`（由 parsel 提供）、`anyio` / `httpcore`（由 httpx 提供，retry 中为可选导入）、`yarl`（由 aiohttp 提供）。核心依赖 19 → 14。用户代码直接使用这些包时需自行声明依赖。
- 开关矩阵（TEST-11）：配置 schema 的 `Setting` 新增 `group` 字段，11 个 `LEGACY_*` 开关标 `group='legacy'`、9 个带行为含义的新配置项（`RETRY_QUEUE_MODE`、`CONCURRENCY_PER_DOMAIN`、`FILTER_FSYNC`、`LIMITER_MAX_WAITING`、`DOWNLOAD_HTTP2`、`DOWNLOADER_CLOSE_TIMEOUT`、`STREAM_HIGH_PRIORITY_THRESHOLD`、`QUEUE_SERIALIZATION_COMPAT`、`CHECKPOINT_RESTORE_STATS`）标 `group='behavior'`；新增 `tests/legacy/`，每个开关（及环境变量 `CRAWLO_LEGACY_PROJECT_ROOT_SEARCH`）一个文件，两种取值各至少一条行为用例。架构测试 `test_switch_matrix.py`：上述键须有 `tests/legacy/test_<键名小写>.py` 且至少两个测试函数，任何 `LEGACY_*` 键未标 `group='legacy'` 即失败。CI 单元测试步骤纳入 `tests/legacy`。
- 管道分层（PIPE-08）：`Spider` 注解改为管道层的 `SpiderLike` 协议（`crawlo.pipelines.interfaces`），清除 `pipelines → spider` 3 条越层导入例外（48 → 45）；用户管道收到的仍是完整的 Spider。
- 下载器分层（DL-10）：中间件管理器改由引擎创建并注入（下载器 `open()` 只在未注入时按路径加载，单独使用下载器的代码不受影响），`Crawler` 注解改为下载器层的 `CrawlerLike` 协议，清除 4 条越层导入例外（52 → 48）；`crawlo.downloader.MiddlewareManager` 仍可访问。
- 分层（QUE-14）：消除 queue / filters 的 3 处越层导入（`aioredis_filter -> crawler`、`queue_manager -> crawlo`、`redis_priority` 运行时 `from crawlo import Request`），import-linter 例外 54 → 52。
- 配置 schema（SET-04 / SET-05 / TEST-10）：新增 `crawlo/settings/schema.py` 作为配置项的唯一来源（默认值、类型、说明、分组、`choices` / `min` / `max`、引入版本、无效配置）；`default_settings.py` 改由 `scripts/gen_default_settings.py` 生成（383 个模块属性与迁移前逐键相等），新增由 `scripts/gen_settings_doc.py` 生成的配置参考 `docs/reference/settings.md`，二者未漂移由架构测试校验。`validation.INEFFECTIVE_SETTINGS` / `EXTRA_KNOWN_SETTINGS` 改由 schema 派生，配置校验新增取值检查（如 `LOG_LEVEL`、`RUN_MODE`、`ENQUEUE_FULL_POLICY`、`FILTER_FSYNC`、`CONCURRENCY >= 1`、`REDIS_PORT` 范围），按 `SETTINGS_VALIDATION` 告警或报错。删除 `SettingManager` 的第二张内置默认值表：`get(key)` 在键不存在时回退到 schema 默认值；80 余处与默认值不一致的 `get('KEY', <字面量>)` 回退改为与 schema 一致或去掉字面量（经 `SettingManager` 读取时运行时值不变）。架构测试 `test_settings_schema.py` 取代 `test_settings_validation_registry.py`：源码读取的每个配置键都须登记在 schema 中，且回退字面量须与 schema 默认值一致。

## [1.8.0a1] - 2026-12-11

1.8 的第一个预发布版本（不发布到 PyPI，从 Git tag `v1.8.0a1` 安装）：测试护栏与行为基线、无争议的独立改进与缺陷修复，**引擎主流程未改动**。升级说明见 [docs/migration/1.7-to-1.8.md](docs/migration/1.7-to-1.8.md)，发布说明见 [docs/releases/v1.8.0a1.md](docs/releases/v1.8.0a1.md)。

### Fixed

- 定义爬虫类时若日志系统出错（如尚未初始化），`SpiderMeta` 在异常处理里再次调用同一个 `get_logger`，把异常重新抛出，导致类定义失败；现在忽略日志错误，照常注册。

- `Spider.spider_closed` 写成同步方法时，关闭阶段 `await None` 抛 TypeError 并记为钩子失败；现在同步、异步写法都正常调用。
- `load_object`：注册了与路径末段同名的插件时，`'pkg.mod:Name'` 会被误解析为该插件（[02 BUG-9]）；模块存在但其依赖缺失时，报错丢失真正缺少的包（[10 A7]）。两者均已修复，统一由 `crawlo.utils.plugins` 解析。
- `Response.xpath()` / `css()` 此前提交到 4 线程的共享线程池、以 `future.result()` 阻塞事件循环等待，超时（默认 5 秒）还会静默返回空列表（[05 B21]）；现在直接执行（HTTP-01）。本地基准吞吐约 +5%。
- `common_call` 改用 `inspect.isawaitable` 判断，`functools.partial` 包装的协程函数、带 `async __call__` 的对象不再返回未执行的协程。

- callback / 下载中出现 `MemoryError`、`RecursionError`、`SystemError` 等关键错误时，此前错误被抛进无人等待的后台任务、爬虫照常以 `finished` 结束；现在停止爬取，关闭原因记为 `error`。
- `start_requests` 抛错时此前以 `finished` 结束并清除检查点；现在关闭原因为 `error`、保留检查点，已入队的请求照常处理完。

- 分布式：只剩一个 worker 时，运行中收到的 `crawlo cluster shutdown` 会被"清除上次残留 shutdown"的逻辑重置为 running，worker 不停止；现在该清除只在启动时的首次检查中进行（CLU-B20）。
- 分布式：通过控制通道 shutdown 后关闭原因记为 `shutdown`（此前为 `finished`，CLU-B21）。

- 分布式 / Redis 队列：阻塞出队的单次阻塞时长可能长于 Redis 客户端的 `socket_timeout`（redis-py 8 默认 5 秒），客户端超时放弃后服务端投递的消息无人接收：Stream 队列表现为消息长期挂在 pending、被反复回收、worker 无法空闲退出；ZSET 队列（`BZPOPMIN`）会直接丢失请求。现在 Stream 客户端显式设置 `socket_timeout=35` 且单次阻塞不超过 30 秒，`BZPOPMIN` 单次不超过 25 秒（QUE-B28）。

- 分布式（Redis Stream 队列）：`QueueManager.size()` 此前恒返回 0，`REDIS_SCHEDULER_MAX_QUEUE_SIZE` 硬上限、队列背压与种子生成背压全部失效；现在返回未被取走的消息数（QUE-B32）。

- `crawlo shell`：`fetch()` 只能成功一次（session 绑定第一个事件循环）并泄漏 session（CLI-B6）；现在下载在后台线程中常驻的事件循环里执行，控制台在主线程运行，可连续 `fetch()`，回退抓取器在多次请求间复用 session（Cookie 保留）。shell 现在读取项目的 `DOWNLOAD_TIMEOUT` / `DOWNLOAD_MAXSIZE` / `VERIFY_SSL`（此前恒用默认值，[11 B18]）。
- `crawlo startproject x high-performance` 此前生成 default 模板的 settings；default 模板注释中残留未渲染的 `{{timestamp}}`。均已修复（TEST-03 发现）。
- 命令行输出中的动态内容（爬虫名、异常信息、用户输入）不再被当作 rich 标记解析，含 `[...]` 时不再报 MarkupError 或被吞掉。

- 队列优先级（QUE-03）：PriorityCalculator 默认关闭，此前它把用户优先级再加一遍并按域名访问次数调整，使"降低优先级"实为提高（QUE-B4）；内存队列同优先级不保证入队顺序（QUE-B5）。`LEGACY_QUEUE_PRIORITY_CALCULATOR=True` 恢复旧行为。

### Deprecated

- `crawlo.project.load_class`、`crawlo.project.merge_settings`（计划 2.0 删除）。
- `crawlo.core.factories`、`component_registry`、`component_utils`、`component_base`、`interfaces`：组件注册表已移除，Crawler 直接构造组件（BOOT-04），计划 2.0 删除。
- `Response.xpath()` / `css()` 的 `timeout` 参数（已被忽略，计划 2.0 删除）。
- `crawlo.utils.batch` 子包及 `crawlo.utils` 顶层 `BatchProcessor` / `RedisBatchProcessor` / `batch_process` / `process_in_batches`：请改用 `asyncio.gather` + `asyncio.Semaphore`，Redis 批量操作用 redis-py `pipeline()`，计划 2.0 删除（UTIL-05）。
- `crawlo release`：发布检查迁至仓库脚本 `python scripts/release_check.py [--dry-run]`，命令保留为弃用桩，wheel 安装下提示"仅源码仓库可用"，计划 2.0 删除（CLI-07）。
- `crawlo.commands.registry.get_job_registry()`：改用 `default_job_registry()`；定时任务注册表不再存放在 ApplicationContext / DI 容器中（CLI-09）。
- `crawlo.utils.errors.handle_exception`：请直接 try/except 并用 logger 记录，计划 2.0 删除；`pipeline_utils.ErrorClassifier` 更名为 `MySQLErrorClassifier`（旧名保留为别名）（UTIL-04）。
- `crawlo.utils.decorators`、`crawlo.utils._compat`（框架内不再使用）与 `crawlo.utils.redis_cli`（迁至 `crawlo.commands._redis_url`），计划 2.0 删除（UTIL-11）。
- `crawlo.stats.interfaces.IStatsCollector`：改用 `crawlo.stats.backends.StatsBackend`，计划 2.0 删除。
- 队列与过滤器旧接口（QUE-12，访问时 DeprecationWarning，返回原类）：`crawlo.queue.interfaces.IQueue` / `BackpressureableQueueMixin` / `IRequestQueue`、`queue_types.QueuePriority`、`backends.memory.MemoryQueue` / `DomainAwareQueue`、`queue_helper`、"智能背压"三件套 `BackpressureMetricsCollector` / `IntelligentBackpressureCalculator` / `BackpressureMonitor`（及 `QueueMetrics`）、`crawlo.filters.interfaces.IFilter`，计划 2.0 删除。
- `Subscriber(max_concurrency=...)`：该限制从未生效（订阅者任务创建即开始运行），计划 2.0 删除。

### Removed

- 内部死代码（QUE-12）：`RedisPriorityQueue._execute_with_cluster_support`、`AioRedisFilter._execute_with_cluster_support`、`RedisStreamQueue._read_with_priority` / `_resolve_stats`、`crawlo.utils.redis.stream_utils.dual_stream_read`（1.7 起已告警）、`redis_priority.get_module_error_handler`。
- `crawlo/crawler.py` 扁平模块（被同名包遮蔽、从未能被导入，删除无可观察变化）。

### Changed

- `CurlParser` 实现迁至 `crawlo.http.curl`；`crawlo.utils.parsing.CurlParser` 旧路径继续可用。
- 预发布版本（a/b/rc）可从 `develop` 打 tag 发布。
- 事件开销（CORE-03）：新增 `Subscriber.emit_nowait()` / `has_subscribers()`；无订阅者的事件不再创建任务，单订阅者直接 await；本地 50 页基准中每请求创建的任务数 12.4 → 11.4。
- `crawlo cluster` / `dead-letter` / `migrate-queue` 等命令的 `--redis-url` 支持 `--redis-url=URL` 写法（UTIL-11）。
- 反检测脚本（DL-08）：DrissionPage 与 Playwright 共用同一份 navigator 脚本；删除注入脚本中的 `console.log`（页面可借此识别注入）以及主动设置 ChromeDriver 特征变量 `window.cdc_*` 的代码。
- 下载器死代码清理（DL-09）：删除未被调用的 `_handle_download_error`（aiohttp / curl_cffi）、`wait_strategies.ResourceType`、`constants.EXTRA_RESOURCES` 及 httpx 中无效的计时调用。
- Prometheus 统计后端（STAT-03）：`get_stats()` 返回统计镜像（与内存后端同形，含字符串值），收尾报告、统计记录与检查点得到真实数据与速率（此前只有端点等元信息，[06 B17]）；元信息改由 `get_metrics_info()` 提供；构造时不再监听端口，`/metrics` 在 `open()` 或首次写入数值指标时启动；`close()` 真正释放端口；带标签子指标缓存，`inc_value` 约快 3 倍。
- 通知模板（EXT-10）：模板与变量描述改为单一数据源；`ResourceMonitorTemplateManager` 构造时不再写入全局模板管理器，`render_message` / `send_template_notification` 对资源模板名自动回退渲染；`MessageDeduplicator` 改用 OrderedDict，容量很小时也能正确淘汰。
- MCP（MCP-03）：`crawlo-mcp` 新增 `--transport {stdio,sse,streamable-http}`、`--host`、`--port`，新增 `python -m crawlo.mcp` 入口；stealth 模式下的同步浏览器调用改为 `asyncio.to_thread`，不再阻塞事件循环。
- 工具模块（UTIL-05/07/09）：batch 模块不再导入已废弃的 `aioredis`，`BatchProcessor.process_batch` 失败项不再以 None 混入结果；新增数据指纹稳定模式（`LEGACY_ITEM_FINGERPRINT=False` 时嵌套结构递归排序，1.8 默认 True 保持旧算法）与 `FingerprintGenerator.request_fingerprint(include_headers=...)`；`time_utils` 改用标准库 zoneinfo（修 `from_timestamp_with_tz` 的 +08:06 LMT 偏移）、带 / 不带时区混用不再抛 TypeError、`is_recent` 对未来时间返回 False，dateparser 首次解析时才导入；LogStats 用 monotonic 计时。Windows 新增依赖 `tzdata`。
- 配置值转换（SET-03）：`SettingManager.get_bool`、`safe_get_config`、`ConfigUtils`、环境变量读取与配置校验共用一套规则（`crawlo.settings.coerce`）；`get_bool` 现在接受 yes/no、on/off（此前校验认为合法、读取却报错）；`get_int` / `get_float` 遇到 None 回退默认值。旧输入的结果不变。
- 命令行（CLI-03）：每个命令改用 argparse，`crawlo <命令> -h` / `crawlo help <命令>` 显示该命令自己的帮助；选项可写在任意位置（如 `crawlo stats --all`、`crawlo cluster --redis-url URL state p s`）；无法识别的参数打印警告后忽略（2.0 改为报错）；`crawlo startproject` 遇到未知模板时报错（此前静默改用 default）。`crawlo run` 的 `-s/--set`、`-a`、`-L`、`--mode` 真正生效。
- 请求序列化（HTTP-04）：`Request.to_dict()` 统一为 v2 格式：二进制请求体以 base64 保存（此前按 UTF-8 有损解码）、`errback` 可在队列 / 检查点中恢复（此前丢失，MW-B19）、回调方法名不再写入用户 `meta`；`from_dict` 同时读取 v1 / v2。新增 `QUEUE_SERIALIZATION_COMPAT`（默认 `'v2'`，滚动升级期间设为 `'v1'`）。Stream 精简格式保留 priority，读取 1.7 数据时用消息字段回填（QUE-B30）。
- 去重过滤器（QUE-08、QUE-09）：`BaseFilter.requested_async` 提供原子"检查并添加"的默认实现（子类实现 `_add` 即可），去重统计只计一次（修 MemoryFileFilter / 自定义过滤器 `filtered_count` 重复计数）；AioRedisFilter 首次创建指纹集合即带 TTL；MemoryFileFilter 默认最多每秒 fsync 一次（`FILTER_FSYNC`，此前每条指纹同步 fsync 阻塞事件循环）且新请求不再触发 DeprecationWarning；MemoryFilter 去锁，达到容量上限后默认只告警、不再随机删除指纹（`LEGACY_MEMORY_FILTER_EVICT=True` 恢复）；新增统计 `AioRedisFilter/dedup_bypassed_count`（Redis 不可用时放行的请求数）。
- 文件管道（PIPE-05）：CSV / CsvDict / JSON Lines 缓冲后经 `asyncio.to_thread` 批量落盘；JsonArray 改为流式写 `<文件>.part`、关闭时原子替换，不再把全部数据留在内存，单个不可序列化的 item 只丢弃自身（此前关闭时整体失败）；输出字节不变。
- HBase / ClickHouse / 文档管道的同步调用改用 `asyncio.to_thread`（替代 `get_event_loop().run_in_executor`），失败批次落盘时正确关闭文件（PIPE-09）。
- 日志文件轮转（LOG-02）：此前每个 logger 各有一个指向同一文件的轮转 handler，轮转时其余 handler 继续写进已被重命名的备份并误报"重命名失败"，还可能删掉其他备份（[06 B11]）；现在全部 logger 共用一个文件 handler，logger 名称不变。
- 每请求任务数（a1 退出标准）：aiohttp 下载的绝对超时在 Python 3.11+ 改用 `asyncio.timeout`，不再每请求多建一个任务；DynamicSemaphore 只在到期时才创建调整任务。本地 1000 页基准每请求任务数 4.0 → 2.0。副作用：Python 3.11+ 上 SIGINT 等关闭时被取消的在途请求不再被记为下载失败（CORE-B15）。
- 下载器懒加载（DL-02）：`import crawlo.downloader` 不再导入全部实现与 HTTP 库；依赖缺失时访问类抛 `ImportError`（此前为 `None`）；新增 `available_downloaders()`；不再改写下载器类的 `__module__`。
- 项目定位（BOOT-01）：统一由 `crawlo.settings.loader` 实现，只向上查找 `crawlo.cfg`（此前先遍历当前目录整棵子树，大目录下很慢，并可能误用子目录中示例项目的配置）；新增 `CRAWLO_SETTINGS_MODULE`；`CRAWLO_LEGACY_PROJECT_ROOT_SEARCH=1` 恢复旧行为。
- 统计收尾（STAT-04）：速率只在一处计算；被状态码过滤的忽略请求在源头写结构化键 `request_ignore_count/status_code/<码>`（`IgnoreRequestError` 新增可选 `status`），收尾聚合不再从原因文本中解析状态码，`request_ignore_count/reason/*` 原样保留在输出中。
- `filter/duplicate_rps` 改由 LogIntervalExtension 每个日志周期写入（取两次 tick 间的增量），HealthCheckExtension 不再运行每秒一次的采样循环（EXT-04）。
- `Response.encoding` 惰性计算，非文本类型不按内容猜测编码（HTTP-01）。
- 计数下沉（PIPE-10、EXT-04）：`item_successful_count` / `item_discard_count` 由 PipelineManager、`request_scheduler_count` 由 Scheduler 直接累加，LogStats 与 HealthCheck 不再订阅逐请求事件；新增 `item_error_count` 统计与 `ITEM_ERROR` 事件（管道抛出 ItemDiscard 以外的异常时）。计数值不变，本地 50 页基准每请求任务数 11.4 → 4.4。`LEGACY_EVENT_COUNTERS=True` 恢复旧方式（2.0 删除）。
- 框架初始化（BOOT-02）：各阶段在调用线程内同步执行，不再每阶段起一个守护线程、不再有阶段超时；日志只按项目配置配置一次（此前先按不完整配置配一次、再整体重配）；`ExtensionsInitializer` 只校验扩展路径可解析，不再无参实例化扩展（扩展仍由 ExtensionManager 在创建 crawler 时构造）；失败阶段只记录一次；初始化失败改用兜底配置时打 ERROR 日志（此前静默），未找到项目（脚本方式运行）仍静默使用默认配置。
- httpx 下载器（DL-04）：使用代理、`verify=False` 或重试严格超时的请求，按 (proxy, verify, timeout) 复用有上限的 LRU 缓存 AsyncClient（16 个），不再每次新建再关闭；淘汰时等在用的请求结束再关闭，下载器关闭时全部释放。本地 10 个代理请求的连接数 10 → 1。
- 可选依赖按需导入（DEP-02）：curl-cffi、aiofiles、ujson、chardet、httpx 改为用到时才导入，`import crawlo` 与默认 aiohttp 抓取不再加载它们（此前加载 ujson、aiofiles、httpx）；缺 httpx / curl_cffi / aiofiles 时在使用处抛出带安装命令的 `ImportError`，缺 ujson / chardet 时降级为标准库 json 与内置编码兜底。1.8 默认安装内容不变。内置下载器缺依赖时的安装提示改为实际可用的命令（此前提示不存在的 `crawlo[httpx]` / `crawlo[curl]`）。
- 自适应选择器（HTTP-06）：配置变化或调用 `configure_adaptive` 时关闭旧的指纹存储（此前泄漏连接）；存储初始化失败只告警一次，告警不再提到不存在的 `ADAPTIVE_SELECTOR_ENABLED`；非 HTML 页面上 `find_similar` 返回空。id 后缀错位、settings 未传入、`find_similar` AttributeError 三项已于 1.7.5 修复，本次补回归测试。
- 数据项去重管道（PIPE-04）：新增 `DedupPipeline._add_if_absent()`，内置后端一次往返完成"检查并记录"：Redis 每个 item 一条 `SADD`（此前 `SISMEMBER` + `SADD`）、MySQL 一条 `INSERT IGNORE` 按 rowcount 判断；`_check_fingerprint_exists` / `_record_fingerprint` 不再是抽象方法，作为默认实现保留，改写了这两个钩子的子类行为不变。
- `DiskQueue` 加固（QUE-11）：默认序列化改为 msgpack，`serialization='pickle'` 仍可显式使用但发出 `UserWarning`（反序列化可执行任意代码）；默认目录由共享的 `/tmp/crawlo_disk_queue` 改为 `~/.crawlo/disk_queue`（0700）；出队即删除行（修 `ttl=0` 时已处理行永不清理，QUE-B23）；单个长连接 + `asyncio.to_thread`，不再阻塞事件循环；`get(timeout=None)` 无限等待（此前立即返回 None）。旧库可直接打开：遗留的已处理行打开时清理，旧 pickle 数据在默认模式下只隔离、不反序列化。
- 命令行项目上下文（CLI-02）：各命令统一由 `ProjectContext` 定位项目、加载 settings；`crawlo list` / `check` 改为读 `SPIDER_MODULES`，与 `crawlo run` 能运行的爬虫一致（此前自定义 `SPIDER_MODULES` 的爬虫不显示）；`crawlo start_schedule` 不再重复加载 settings。只有包结构、没有 `crawlo.cfg` 的目录，`check` / `list` 的报错由"找不到项目"改为"crawlo.cfg 无效"。
- 新增 `crawlo.downloader.standalone`（`StandaloneFetcher` / `create_session` / `StandaloneConfig`），供 `crawlo shell` 与 MCP `QuickFetcher` basic 模式共用（CLI-04）。
- 模板端到端测试（TEST-03）：6 个项目模板各自 startproject → genspider → 检查 → 导入 → 对本地服务器运行，纳入 CI。
- Redis 键名（CLU-02）：新增 `crawlo.cluster.keys.ClusterKeys`（实现位于 `crawlo.utils.redis.keys`）作为全部键名的唯一来源，队列、去重、集群组件、引擎种子锁与 `crawlo cluster` / `dead-letter` / `migrate-queue` 命令改用它，生成的键名与此前完全一致（快照测试）；`RedisKeyManager` 缓存已生成的键；修 `extract_spider_name_from_key('crawlo:P:dedup:request')` 返回 `'dedup'`、`get_key_info` 把 stream 键的爬虫名当成组件（[09 B15]）。
- 热路径日志（LOG-03）：core / downloader / middleware / filters 的 debug 日志改为 `%s` 惰性格式化，日志级别高于 DEBUG 时不再预先拼接字符串。自定义替换了这些组件 `logger` 的代码需支持 `logger.debug(msg, *args)`。
- 新增 `Request.fingerprint()`：默认去重指纹按 method / url / body 缓存，同一请求多次判重只计算一次；过滤器默认使用它（配置了 `DUPEFILTER_INCLUDE_HEADERS/META` 时仍现算）。

## [1.7.5] - 2026-11-28

修复 1.7.4 发布后发现的问题（其中默认安装下命令行不可用为严重问题，**1.7.4 用户请尽快升级**），
并将默认协议下载器切换为 aiohttp、新增配置校验。

### Behavior changes（1.8 审计 P1 修复带来的、用户可感知的变化）

- 中间件的 `open()` / `close()` 钩子与 `Spider.spider_opened()` 开始被调用（此前从未调用）
- `CRAWLO_CONCURRENCY` / `CRAWLO_MODE` / `CRAWLO_PROJECT_NAME` 环境变量开始生效
- 统计项在最终输出、统计记录与检查点中不再带 `crawlo:` 前缀（依赖旧键名的监控脚本可设
  `LEGACY_STATS_PREFIXED_KEYS = True` 恢复，该开关计划 2.0 删除）；`STATS_BACKEND='redis'` 真正写入
- `LOG_LEVELS` 开始生效；分布式 Worker 不再把第三方库日志写进 crawlo 日志文件
- Redis 有序集合队列开始执行容量上限与背压（`REDIS_SCHEDULER_MAX_QUEUE_SIZE`，默认 100000）；
  出队后清理存储的请求数据
- 协调关闭 / 正常结束时等待在途请求完成后再关闭管道与下载器
- 资源托管型管道（SQL、文件等）上用户自定义的 `close_spider` 开始被调用
- `CsvPipeline` 按表头顺序写行：缺失列写空、多余键丢弃
- `Field(default=[])` / `{}` 不再在 Item 实例间共享
- 中间件重新入队的请求（Cloudflare 绕过、代理降级副本）不再被去重丢弃
- `ADAPTIVE_*` 配置开始生效，相似度阈值默认 30（此前实际为 0）
- 邮件通知发给 `EMAIL_TO`（无收件人时报错，不再发往 `default@example.com`），支持
  `EMAIL_USE_TLS=False` 与 465 端口；短信渠道未实现时报告失败而不是假装成功
- Cron 表达式非法时在创建任务时报错（此前加载成功但永不触发）；`*/N` 在日、月字段从 1 起算；
  星期 7 表示周日；日与星期同时限定时任一匹配即触发
- 分布式种子锁在正常关闭时释放，Worker 重启后立即生成种子；`crawlo cluster state/reset` 使用真实的键

### Security

- **浏览器下载器不再误杀其他进程**：CloakBrowser 启动超时时执行 `pkill -f chrome` /
  `taskkill /IM chrome.exe`，DrissionPage 打开时向所有匹配 `drissionpage` 的进程发 SIGTERM，
  会杀掉用户自己的 Chrome 和同机其他爬虫。现在只清理本进程启动的子孙浏览器进程
- **日志不再输出含密码的连接串**：Redis URL、Mongo URI 中的密码在日志与连接池统计中替换为 `***`
- **MCP 的 Cookie 不再跨站发送**：此前所有站点积累的 Cookie 会随请求发给任意 URL，并以默认权限写入
  `~/.crawlo/mcp_cookies.json`。现按主机名（含父域）隔离，存为 `mcp_cookies_v2.json`（权限 0600）；
  旧文件不再读取

### Fixed

- **1.8 审计 P1 缺陷（48 条，详见 [docs/roadmap/v1.8.md](docs/roadmap/v1.8.md) 第 7 节）**：
  - 队列与核心：Redis 队列长度恒为 0 导致背压失效；有序集合队列数据泄漏；Stream `empty()` 误判；
    Redis 去重竞态与一次失败后永久停用；分布式排空 / 空闲检查漏算在途任务；
    `close_spider` 在 `finished` 时不等在途任务；`spider_opened` 从未调用
  - 下载器：httpx `verify=False` 必然报错、吞掉取消；curl-cffi 忽略 `auth` / `verify`；
    Hybrid 不识别 `cffi` 等别名（每个请求返回空）；浏览器下载器按 UTF-8 重编码后仍保留原
    charset 导致乱码；中间件 `open/close` 从未调用
  - 中间件与启动：中间件重新入队的请求被去重丢弃；`ADAPTIVE_*` 不生效；按 `SPIDER_MODULES`
    注册的爬虫找不到；`Field` 可变默认值共享；`FileMiddleware` 从未保存文件；
    `create_crawler` / `CrawloFramework(SettingManager)` 丢配置；一个爬取结束会强制关闭同进程其他爬取
  - 管道、统计与日志：Elasticsearch 管道无法初始化；`MySQLDedupPipeline` 调用不存在的方法；
    统计键带前缀导致性能指标不计算；SQL / 文档管道缓冲满时死锁；Redis 统计写入全部丢失；
    检查点恢复丢失查询参数、回调并翻转优先级；`LOG_LEVELS` 无效；`set_file_path` 改写第三方 logger；
    用户 `close_spider` 不被调用；CSV 列错位；Mongo 判空错误
  - 扩展与集群：请求记录器关闭时报错且文件未关闭；邮件忽略 `EMAIL_TO` / `EMAIL_USE_TLS`；
    短信假成功；种子锁失效（Worker 重启后无人生成种子）；故障检测先清理再检测导致死 Worker 漏回收；
    集群命令读写错误的键；`CRAWLO_*` 环境变量因循环导入不生效；MCP 响应 Cookie 提取报错
  - 工具与命令行：Redis 密码含 `@ / : #` 时解析错误、集群不传认证信息；不同账号共享 MySQL 连接池；
    PostgreSQL / MySQL upsert 生成非法 SQL；`crawlo.utils.BatchProcessor` 等返回 None；
    自适应选择器多元素定位与 `find_similar` 报错；`crawlo schedule` 不读项目配置；Cron 解析与匹配错误 7 处
- **Redis 5.0–6.1 下孤儿任务从不回收**：手动 XPENDING + XCLAIM 回收路径读取了 redis-py 不返回的
  `idle` 字段（实际为 `time_since_delivered`），恒为 0，崩溃 Worker 留下的未确认任务永远不会被重新投递；
  集群监控中的任务空闲时长与投递次数也因此恒为 0（Redis 6.2+ 走 XAUTOCLAIM，不受影响）
- **默认配置下遇到 Brotli 压缩的站点每个请求都失败**：默认请求头声明 `Accept-Encoding: br`，
  但 Brotli 不是依赖。站点返回 br 内容时，默认下载器 aiohttp 报 `Can not decode content-encoding: br`
  （httpx 则把压缩字节当正文返回）。现在只有安装了 Brotli 解码库时才声明 `br`；需要时 `pip install Brotli`
- **POST 重试发出空请求体**：`Request.copy()` 丢弃原始 `body`，重试、Cloudflare 绕过、代理降级生成的
  副本都变成空请求体（`json_body` / `form_data` 不受影响）
- **Mongo 批量写入静默丢数据**：`MONGO_USE_BATCH=True` 时每批数据在写入前被清空，item 仍计为成功
- **分布式模式回调丢失**：队列接近空时走阻塞取请求路径，跳过回调恢复，请求被交给 `spider.parse`
- **Redis Stream 精简格式丢失请求头与 Cookie**：默认 `STREAM_COMPACT=True` 下，显式设置的
  Authorization、Referer、Cookie 等在分布式传递中被丢弃
- **`Spider.custom_settings` 此前从未生效**：CrawlerProcess 没有合并爬虫类上
  声明的配置，被静默忽略。现按文档优先级合并：项目配置 < `custom_settings`
  < `crawl(settings=...)`。**行为变化**：原先写了但未生效的 `custom_settings`
  （如 `CONCURRENCY`、`DOWNLOAD_DELAY`）升级后会真正生效，请检查取值
- **`CurlCffiDownloader` 每个请求都失败**：读取了 curl-cffi 响应不存在的
  `.status` 字段（应为 `status_code`）
- **默认安装下 CLI 无法使用**：`rich` 被移入 `[cli]` 可选依赖，但
  `crawlo run / help / list / check` 均直接依赖它，`pip install crawlo` 后
  命令行报错。`rich` 恢复为核心依赖；`crawlo check` 改用标准库
  `ast.unparse`（移除 `astor` 依赖），监听模式所需的 `watchdog` 改为按需导入
- **`crawlo run --concurrency / --log-level / --no-stats` 丢失全部项目配置**：
  `initialize_framework(dict)` 把 dict 当作 SettingManager 使用，初始化失败后
  退回原始 dict，爬虫只带框架默认值和命令行参数运行（项目的管道、下载器、
  队列、数据库配置全部丢失）。现在 dict 视为运行时覆盖项，项目 settings.py 照常加载
- **`Request` 的 meta 含不可深拷贝对象时构造失败**：如锁、数据库连接，原本应降级为
  浅拷贝，却因日志函数未导入抛 `NameError`
- **aiohttp 下载器丢失 Cookie**：aiohttp 默认的 CookieJar 会丢弃 IP 地址站点设置的 Cookie，
  重试用的临时会话也不共享 Cookie；默认下载器改为 aiohttp 后与 httpx / curl-cffi 行为不一致。
  现与二者一致
- **`crawlo stats` 永远显示"未找到统计信息"**：统计记录从未被写入。新增
  `STATS_RECORD_DIR`，`crawlo run` 默认写到项目 `logs/stats`
- **`crawlo run --no-stats` 不生效**：现在关闭结束时的统计输出；从未实现的 `--config`
  参数改为明确提示"暂不支持"，并从用法说明中移除
- `ENQUEUE_FULL_POLICY='raise'` 时抛出 `QueueFullTimeout` 本身（此前裸 `raise` 可能变成
  `RuntimeError`）；DrissionPage 下载器清理残留进程失败时不再抛 `NameError`
- 清理下载器中几处无效的残留表达式

### Added

- **配置校验**（`crawlo.settings.validation`，新配置项 `SETTINGS_VALIDATION`）：
  启动爬虫时按默认值推断类型逐项校验（兼容环境变量注入的字符串、逗号分隔列表等
  框架本就支持的写法），提示疑似拼写错误（如 `CONCURENCY` → `CONCURRENCY`），
  以及设置了框架从不读取的 22 个配置项（如 `DOWNLOAD_RETRY_TIMES`，提示改用
  `MAX_RETRY_TIMES`）。默认 `warn` 只记录警告；`strict` 时抛出
  `ConfigValidationError`（建议在 CI 中使用）；`off` 关闭。用户自定义的业务配置键
  不会被报告。新增架构测试保证源码读取的配置键都已登记
- 吞吐量基准脚本 `scripts/throughput_bench.py`（本地 mock 站点，`--matrix` 对比下载器与并发）；
  [1.8 重构计划草案](docs/roadmap/v1.8.md)

### Changed

- **弃用政策确定**：公开符号与配置项只在主版本移除，次版本与补丁版本永不移除，
  见 [DEPRECATION.md](docs/reference/DEPRECATION.md)
- **默认协议下载器由 httpx 改为 aiohttp**（`HYBRID_DEFAULT_PROTOCOL_DOWNLOADER`
  默认值，及未配置 `DOWNLOADER` 时引擎的兜底下载器）。本地基准
  （`scripts/throughput_bench.py`，3000 页、并发 32）默认配置从约 508 页/秒提升到
  约 1555 页/秒；httpx 在并发升高后吞吐反而下降（连接池调度开销）。
  **行为变化**：aiohttp 只支持 HTTP/1.1；需要 HTTP/2 或想保持原行为时设
  `HYBRID_DEFAULT_PROTOCOL_DOWNLOADER = "httpx"`
- aiohttp 下载器的连接器不再传入已弃用的 `verify_ssl`（改用 `ssl=False`），
  `enable_cleanup_closed` 仅在当前 Python 需要时开启，消除 DeprecationWarning

## [1.7.4] - 2026-11-28

1.7.x 的最后一个功能版本，此后 1.7.x 只发布 bug 与安全修复（`release/1.7`
分支）。本版本包含两项不兼容变更（下方 Breaking Changes），属 1.7 版本线的
历史决策；自 1.8 起严格遵循语义化版本，见 [CONTRIBUTING.md](CONTRIBUTING.md)。

### Breaking Changes

- 移除 `crawlo.bot` 兼容存根包（含 channels/core/monitoring/templates/utils
  子包）：旧路径 `from crawlo.bot import ...` 将抛 ModuleNotFoundError，
  请迁移到 `crawlo.extensions.notifications.*`。属刻意提前的 breaking change
  （原计划 v2.0 移除）。
- Redis 队列不再读取 pickle 格式数据（见 Security）：分布式部署从 1.7.3 及
  更早版本升级须整群停机升级，并执行 `crawlo migrate-queue` 迁移排队中的请求，
  步骤见 [升级与回滚](docs/deployment/upgrade-rollback.md)

### Security

- **Redis 队列不再使用 pickle 反序列化**：共享 Redis 被写入恶意数据时，
  pickle 反序列化等同远程代码执行。`QUEUE_SERIALIZATION_FORMAT` 默认改为
  `msgpack`（可选 `json`），显式配置 `pickle` 会被归一化为 `msgpack`。
  **升级注意**：旧版本写入、尚未处理的 pickle 队列数据不会被解析或删除，
  而是隔离保留（优先级队列 `queue:requests:legacy`，Stream 队列
  `stream:legacy`），Worker 日志会给出提示。升级后在可信环境执行
  `crawlo migrate-queue <project> <spider>`（可先加 `--dry-run` 预览）即可
  迁移回原队列；迁移使用受限的 Unpickler，只还原纯数据与 crawlo 自身的类，
  含其他对象的条目保留原样并在报告中列出

### Added

- `crawlo migrate-queue <project> <spider> [--dry-run] [--format msgpack|json]`：
  把旧版 pickle 队列数据（含隔离区、失败列表、死信 Stream）迁移为新格式
- 代理动态模式成本控制：新增 `PROXY_API_TTL`（默认 0 保持逐请求拉取）；
  >0 时缓存 API 结果并合并并发拉取（单飞防惊群），失败不缓存，
  缓存代理被拉黑仍走直连降级兜底
- `crawlo dead-letter replay`：死信定时重放子命令
  （`--max-per-round` / `--interval` 循环 / `--rounds` 上限；默认单轮），
  重放回主 Stream、retry_count 归零、剥离死信元数据，不重复入队
- 开源协作规范：`CONTRIBUTING.md`（分支模型、版本与弃用规则、提交规范、
  发布流程）、`SECURITY.md`、`CODE_OF_CONDUCT.md`、Issue / PR 模板
- 发布流水线 `.github/workflows/release.yml`：推送 `v*` tag 后校验 tag 与
  `__version__` 一致且位于 master → 复用 CI 全量门禁 → 构建并 `twine check`
  → PyPI 可信发布 → 创建 GitHub Release（预发布 tag 自动标记 prerelease）
- 稳定性报告模板与短跑实测数据（`docs/releases/stability-report.md`）；
  基准脚本新增 `--distributed` 与 Redis ops/request 指标
  （本地冒烟基线 20.5 ops/request）

### Changed

- `RETRY_PRIORITY` 符号修正（1.7.4 复查发现）：原对已取反内部值做加法，
  默认 -100 实际把 NORMAL 重试升级为等效 HIGH；现作用于**用户优先级标度**
  （负数=降低），并如实注明 legacy 模式下重试内存递归不重新入队、该值暂不被
  队列消费；完整生效路径计划于 1.8.0 `RETRY_QUEUE_MODE=requeue`
  （见 [DEPRECATION.md](docs/reference/DEPRECATION.md)）
- 新增符号语义回归测试（5 项）与 DLQ 重放集成测试（7 项）、
  代理缓存单测（7 项）

### Fixed

- **`Failure` 构造参数顺序**：下载器未就绪 / 返回空值时 `Failure` 的
  `value` 与 `request` 写反，errback 拿不到真实异常
- **下载器返回空值统一走失败路径**（errback + 失败统计 + 分布式 NACK）；
  中间件把新请求重新入队时（如 Cloudflare 绕过）原请求按正常完成处理，
  不产生假失败，也不在分布式模式下被重投导致重复抓取
- **`start_requests` 解析失败不再空跑退出**：此前以 `finished` 结束并清掉
  已有检查点，现在中止启动并保留检查点
- **动态信号量等待中被取消不再泄漏并发槽**；派发循环的在途上限跟随
  动态并发值，并改为事件唤醒（不再 10ms 忙轮询）
- **`get_mysql_helper(spider=...)` 不再抛 `UnboundLocalError`**
- **兼容 w3lib 2.6**：编码检测不再调用已废弃的 `html_to_unicode` 参数；
  BOM 改用内置识别（保留 UTF-32），GB 系列统一按超集 `gb18030` 解码，
  检测结果在 w3lib 2.1–2.6 间保持一致
- 异常定义迁至顶层 `crawlo.errors`（`crawlo.core.errors` 保留为兼容别名），
  解除下层模块对 `crawlo.core` 的依赖
- **`crawlo dead-letter` 与 `crawlo cluster` 子命令参数错位一位**：此前
  action 被当成 project 解析，所有子命令都只打印用法
- **补接 `Spider.spider_closed()` 关闭钩子**：文档承诺"爬虫关闭时调用"，
  但引擎从未实现调用点，用户实现的钩子静默失效。现于 `close_spider`
  中在管道关闭前调用（异常仅告警不中断清理流程）
- **`crawl(settings=dict)` 显式键现在对框架启动配置生效**：原先传入的
  SettingManager 会被项目默认配置整体覆盖，`QUEUE_TYPE` / `RUN_MODE` 等
  框架启动键在 `crawl()` 里显式指定后仍回落默认值（如显式 `memory` 实际
  走 auto 探测）。现以"运行时自定义配置"（最高优先级）参与框架初始化
- **DynamicRenderMiddleware 不再短路 HybridDownloader 自身路由**：原先零配置
  时也无条件给请求打 `use_protocol_loader` 标记，而该标记在 hybrid 路由中
  优先级最高，导致仅配置 `HYBRID_DYNAMIC_URL_PATTERNS` /
  `HYBRID_DYNAMIC_DOMAINS` 的用户规则完全不生效。现改为三态判定：仅
  `DYNAMIC_RENDER_*` 显式配置（patterns/domains 及其缓存）命中才打标；
  默认回退不打标交由 hybrid 路由（默认同为协议下载，纯协议用户行为不变）；
  `DYNAMIC_RENDER_DEFAULT_DYNAMIC=True` 时回退仍视为动态（语义保持）
- Playwright 反检测脚本注入误用 `page.request.meta`（Playwright
  APIRequestContext 无此属性，每次注入报 WARNING）；改为接收 crawlo
  Request，`meta['playwright_stealth_level']` 按请求覆盖 stealth 级别
- 请求去重指纹默认仅 method + 规范化 URL + body（headers/meta 不再参与）：
  修复随机 UA、按请求变化的 Cookie 或 download_slot 不同导致同一 URL
  去重失效（重复抓取 / 翻页死循环）；新增 `DUPEFILTER_INCLUDE_HEADERS` /
  `DUPEFILTER_INCLUDE_META` 可显式纳入指定字段
- Spider 回调直接 `return {...}` / `yield {...}` 统一包装为 `Item`：
  修复 dict 输出被静默丢弃（仅 WARNING）或抛 `OutputError` 的数据丢失问题
- `HttpXDownloader` 改用 Cookie header 合并，消除 httpx 0.28+ per-request
  cookies 废弃警告（DeprecationWarning 全局 error 下会中断爬取）
- `reset_global_context()` 同步重置 CoreInitializer 单例：修复 settings
  缓存跨测试/跨项目泄漏（上一个项目的 SPIDER_MODULES 等配置被后续项目继承）
- `CoreInitializer.initialize()` 增加防御：全局 initializer 注册表被清空
  （如测试替换为空实例）时自动注册内置 initializer，避免阶段执行静默跳过
  导致返回空 settings
- 修复 redis-py 5.x 废弃 `close()` → `aclose()` 迁移（stream/priority/filter/pool/cluster/pipeline）
- `BackpressureableQueueMixin.__init__` 正确初始化 `_stats/_name/_max_size`
  （修复 DiskQueue 实例化报错）
- 调度日志：`Filtered duplicate request` 降为 debug，关闭时打印汇总条数
- Redis Stream 死信升级时不再丢失已投递消息；补回 `_SEED_LOCK_LUA`
- `genspider` 模板修复：item_class 解析过滤导入类、parse 改为 yield Item 对象
  （生成的爬虫可直接运行）

### Fixed（代理中间件 ProxyMiddleware 收口）

- **降级重试不再被去重静默吞掉**：代理失败触发降级时，重试副本携带
  `dont_filter=True` + 防环计数——修复"代理失败自动降级/切换后重试"
  因调度器指纹去重被静默过滤而实际不生效的问题
- **失败代理 TTL 自动恢复**：新增 `PROXY_FAILED_TTL`（默认 300 秒），
  拉黑代理到期自动恢复可选；修复静态池全部拉黑后永久死亡、只能重启的问题
- **动态模式跳过已知失败代理**：API 返回拉黑中的代理时不再"warn 后照用"，
  本轮直连并计入 `proxy/direct_downgrade` 指标
- **失败归因收窄**：仅连接类异常（与 RetryMiddleware 可重试异常同源 +
  OSError）及 403/407/429 响应计入代理失败；目标站故障不再误拉黑健康代理，
  IP 被识别信号不再被当作成功清零计数
- **日志凭据脱敏**：所有代理日志经 mask 输出（`http://***:***@host:port`），
  不再泄漏 user:pass
- **直连降级可观测**：写入 stats `proxy/direct_downgrade`（Prometheus 自动
  映射 `crawlo_proxy_direct_downgrade_total`），纳入监控告警指标清单

### 工程化

- API 面冻结：新增 `docs/reference/api-surface.md`（454 个公共符号 100% 覆盖审计）
- Deprecation 周期治理：`filterwarnings = error::DeprecationWarning` 全局强制；
  框架内部 40+ 处旧路径引用迁移到新路径；修复 `crawlo.bot` 子模块身份分裂
  （旧路径导入的类对象与新路径不一致）
- 兼容性守护扩展：签名守护从 5 个核心类扩展到 57 类 / 471 个方法；
  新增 import-path 兼容矩阵测试（97 个模块路径 + 34 组顶层符号 + shim 迁移等价）
- 发布纪律：新增 `crawlo release --dry-run` 发布就绪检查（semver + CHANGELOG +
  发布说明 + git tag）+ CHANGELOG.md + CI release-check 门禁
- 插件机制（P1）：`crawlo.plugin` 统一注册表——`register_middleware` /
  `register_pipeline` / `register_extension` + 双通道配置（短名称 / 字符串路径）；
  官方示例 `examples/plugin_hello_world/` + 开发指南
- 生产示例（P2）：`examples/real_world_catalog/` 整站抓取 cookbook
  （分页→详情→去重→JSONL/MySQL 存储→监控→分布式）+ 教程 + CI 冒烟测试
- 默认配置友好（P3）：`examples/simple_quickstart/`（23 行 spider +
  12 行管道，与全部示例同网站 ee.ofweek.com）+ `when-to-use.md` 场景决策树
- 稳定性与生产验证（P4）：`scripts/stress_run.py`（长跑压测 + 泄漏斜率）、
  `scripts/redis_ha/`（Sentinel 故障切换演练）、`scripts/failure_inject.py`
  （故障注入）、`docs/deployment/redis-ha.md`（部署与演练指南）
- 可观测性改进：`queue/pending_count` 暴露为 Prometheus 指标
  （`crawlo_queue_pending_count` Gauge），消费积压不再因闲置而消失
- 分布式投递语义文档化：新增 at-least-once 章节
  （重复投递场景 + 幂等保障建议）
- 日志轮转：`LOG_FILE` 默认改为固定文件名（模板），底层切换为
  `TimedRotatingFileHandler`（按天轮转 + `LOG_FILE_BACKUP_COUNT` 限制），
  `LOG_RETENTION_DAYS` 1 → 7；新增 `LOG_FILE_WHEN` / `LOG_FILE_BACKUP_COUNT` /
  `LOG_FILE_UTF8_BACKUP` 配置项；新增 `SafeTimedRotatingFileHandler`
  解决 Windows 下轮转重命名静默失败（告警 + 不崩溃 + flush 不丢日志）；
  新增 `LOG_FILE_WORKER_ID`：分布式集群初始化后自动把 worker_id 追加进
  日志文件名（`LogManager.set_file_path` 动态重建 handler），
  多机/多进程场景各 Worker 日志可区分；**默认开启并跟随运行模式**
  （切 `CrawloConfig.distributed()` 即自动生效，单机无副作用，显式设
  False 可关闭）

### 文档

- 代理配置文档一致性收口（对照源码逐键核查）：删除未实现的
  `PROXY_ENABLED` / `PROXY_WHITELIST` / `PROXY_SWITCH_THRESHOLD` /
  `PROXY_MODE` / `PROXY_API_PARAMS` / `BROWSER_PROXY` 及 jsonpath、
  自定义函数提取器说明；补充"必须在 MIDDLEWARES 注册 ProxyMiddleware"
  前置条件；修正 `meta={'proxy': ...}` 示例为 `Request(proxy=...)`；
  socks5 支持声明收敛为仅 curl-cffi 下载器；项目模板同步清理死配置；
  新增 arch 守护测试（docs 中 PROXY_* 键必须有源码读取点 + 幻影键禁复活）
- 中间件优先级语义修正：文档/注释统一为实际执行序（请求阶段按优先级
  数值降序执行、响应阶段升序），新增执行序契约守护测试锁定
- 请求优先级体系澄清：修正 `Request.__init__` docstring 与
  `RequestPriority` 的档位方向矛盾；补充分布式双档 Stream 映射说明；
  新增中间件插入位置对照表与响应阶段互锁警告
- `RETRY_PRIORITY` 语义修复：原实现对"已取反的内部值"做加法，默认 -100
  实际把 NORMAL 重试升级为等效 HIGH（方向与注释相反）。现改为作用于
  用户优先级标度（负数=降低），并在注释中如实说明：重试默认由
  MiddlewareManager 内存递归重新下载、不重新入队，该值仅在副本被再次
  调度时被队列消费；新增符号语义回归测试

## [1.7.3] - 2026-08-09

### 架构重构

- 包结构重组：`extension/` → `extensions/`、`factories/` → `core/`、
  `scheduling/` → `commands/`、`config/` → `core/config/`、
  `exceptions/interfaces/db/helpers/network/shell` 分散到各领域
- 初始化系统子包化：`application.py` → `core/initialization/`，
  23 个符号通过 PEP 562 延迟 re-export 保持 100% 向后兼容
- 引擎拆分：Engine / Processor / Scheduler 组件化，中间件链统一继承

### 修复

- 分布式模式下多个关键缺陷（死信、协调器、队列）
- SqliteStorage 并发锁竞争

### 兼容性

- 包结构重组部分不保证向后兼容（见 `docs/releases/v1.7.3.md` 迁移指南）
- 初始化系统子包化部分 100% 向后兼容

## [1.7.2] - 2026-07-15

### 新增

- 分布式协调（Worker 注册、心跳、故障转移、进度聚合）
- Redis Stream 队列 + 死信机制
- 自适应选择器与 Cloudflare 绕过中间件

### 修复

- 连接池与资源生命周期管理
- 编码检测与响应解析
