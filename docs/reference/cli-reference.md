# 命令行工具 (CLI) 参考

Crawlo 安装后提供两个命令：`crawlo`（项目管理、运行、运维）与 `crawlo-mcp`（MCP Server）。

各命令的完整参数以 `crawlo <command> -h`（或 `crawlo help <command>`）为准，本文与其保持一致。
公开状态（frozen / deprecated）见 [API 面](api-surface.md) 第 18 节。

## 全局

```bash
crawlo -h | --help          # 列出全部命令
crawlo -v | --version       # 打印版本（-v 只能作为第一个参数）
crawlo help <command>       # 等价于 crawlo <command> -h
```

无法识别的参数在 1.8 中打印警告后忽略，2.0 起报错；缺少值的选项（如结尾的 `--log-level`）由参数解析报错。

| 命令 | 用途 |
|---|---|
| [`startproject`](#crawlo-startproject) | 创建项目 |
| [`genspider`](#crawlo-genspider) | 生成爬虫模板 |
| [`run`](#crawlo-run) | 运行一个 / 全部爬虫，或启动定时调度器 |
| [`list`](#crawlo-list) | 列出爬虫 |
| [`check`](#crawlo-check) | 检查爬虫定义是否合规 |
| [`stats`](#crawlo-stats) | 查看历次运行的统计 |
| [`shell`](#crawlo-shell) | 交互式抓取终端 |
| [`schedule`](#crawlo-schedule) | 定时任务守护进程 |
| [`dead-letter`](#crawlo-dead-letter) | 死信队列管理（分布式） |
| [`cluster`](#crawlo-cluster) | 集群控制（分布式） |
| [`migrate-queue`](#crawlo-migrate-queue) | 旧版 pickle 队列数据迁移 |
| [`release`](#7-crawlo-release已弃用) | 已弃用 |
| [`help`](#全局) | 帮助 |

---

## 1. 项目管理

### `crawlo startproject`

```bash
crawlo startproject [name] [template] [--modules M1,M2]
```

- `name`：项目名称。
- `template`：模板类型，默认 `default`；可选 `default`、`simple`、`minimal`、`distributed`、`high-performance`、`gentle`。未知模板报错。
- `--modules M1,M2`：可选模块组件，逗号分隔（也可写作 `--modules=M1,M2`）。

```bash
crawlo startproject my_project
crawlo startproject news_crawler simple
crawlo startproject shop distributed --modules mysql,proxy
```

### `crawlo genspider`

在当前项目中生成爬虫模板。

```bash
crawlo genspider [name] [domain]
crawlo genspider news_spider news.example.com
```

---

## 2. 运行

### `crawlo run`

```bash
crawlo run <spider>|all|schedule [--json] [--no-stats] [-L LEVEL] [--concurrency NUM]
           [-s KEY=VALUE ...] [-a KEY=VALUE ...] [--mode standalone|distributed|auto]
           [--fresh] [--no-resume] [--clean-checkpoint]
```

位置参数：

- `<spider>`：运行指定爬虫；
- `all`：运行项目中的全部爬虫；
- `schedule`：启动定时任务调度器（与 [`crawlo schedule`](#crawlo-schedule) 相同，区别是需要在含 `crawlo.cfg` 的项目目录或其子目录中运行，找不到时以 1 退出）。

| 选项 | 说明 |
|---|---|
| `--json` | 以 JSON 输出运行结果（stdout 只有一个 JSON 对象，进度与失败原因写 stderr） |
| `--no-stats` | 不输出统计信息（`STATS_DUMP=False`） |
| `-L LEVEL`, `--log-level LEVEL` | 日志级别（DEBUG / INFO / WARNING / ERROR） |
| `--concurrency NUM` | 并发数（正整数，覆盖 settings.py 的 `CONCURRENCY`；爬虫 `custom_settings` 中的同名键优先） |
| `-s KEY=VALUE`, `--set KEY=VALUE` | 覆盖项目配置项，可重复（与 `-L` / `--concurrency` 等快捷选项冲突时以 `-s` 为准）。值按 Python 字面量解析（`1` / `1.5` / `True` / `None` / `[1, 2]` / `{"a": 1}`），其余按字符串；需要字符串形式的数字时加引号：`-s 'REDIS_PASSWORD="123"'` |
| `-a KEY=VALUE` | 爬虫参数，可重复；值始终为字符串，运行前设置为爬虫类属性。只对单个爬虫生效（`run all` 时忽略并提示），不能覆盖 `name` |
| `--mode {standalone,distributed,auto}` | 覆盖 `RUN_MODE`，并同步对应的队列 / 去重配置：`standalone` 内存队列与内存去重；`distributed` Redis Stream 队列、Redis 去重与集群组件；`auto` 启动时探测 Redis，可用则用 Redis 队列与去重，否则退回内存（不启用集群组件） |
| `--fresh` | 删除该爬虫的检查点后从头开始（仅单个爬虫） |
| `--no-resume` | 同 `--fresh`（兼容别名） |
| `--clean-checkpoint` | 删除检查点并打印提示（仅单个爬虫） |

> **优先级**：命令行覆盖项（`-L` / `--concurrency` / `--no-stats` / `-s` / `--mode`）作用于项目配置层——覆盖 settings.py，但**低于爬虫的 `custom_settings`**（与 1.7 一致）。需要从命令行调整的配置项，不要写进 `custom_settings`。完整层级见 [配置指南 · 来源与优先级](../guides/configuration/index.md#来源与优先级)。

```bash
crawlo run baidu
crawlo run all --json --no-stats
crawlo run schedule
crawlo run baidu -L DEBUG --concurrency 32
crawlo run baidu -s DOWNLOAD_DELAY=1.5 -s LOG_LEVEL=DEBUG
crawlo run baidu -a category=books -a page=2
crawlo run baidu --mode distributed
```

**退出码**：

| 退出码 | 情况 |
|---|---|
| `0` | 关闭原因不是 `error`：正常结束（`finished` 等），或被中断（`shutdown`：SIGINT / SIGTERM、`crawlo cluster shutdown`）且检查点未启用或已保存；`run all` 时没有爬虫属于下面的情况 |
| `1` | 关闭原因为 `error`（关键错误、`start_requests` / 种子生成失败、爬取抛异常）；关闭时检查点保存失败（目录不可写、磁盘满等，1.8.1 起）；`run all` 任一爬虫属于上述情况；参数错误、不在项目目录、爬虫不存在、Redis 连接检查失败、项目 settings 模块导入失败等 |

被中断仍以 0 退出，避免按非 0 自动重启的进程管理器（systemd `Restart=on-failure`、Docker `on-failure` 等）把主动停止的 worker 再拉起来；
需要区分"爬完"与"被中断"时读取 `--json` 的 `success` / `reason`。

**`--json` 输出**：

单个爬虫：

```json
{"spider": "baidu", "success": true, "reason": "finished", "stats": {"...": "..."}}
```

- `success`：爬虫是否爬完——关闭原因不是 `error` / `shutdown`，且检查点没有保存失败。1.8.1 起被中断（`shutdown`）时为 `false`（1.8.0 为 `true`）；
- `reason`：关闭原因（`finished` / `shutdown` / `error` / `closespider_*` 等）；
- `checkpoint_saved`（1.8.1 起，可选）：本次关闭尝试保存检查点时出现（`CHECKPOINT_ENABLED = True`、`CHECKPOINT_SAVE_ON_SIGNAL = True` 且关闭原因为 `shutdown`），
  `true` 为已保存，`false` 为保存失败（此时 `success` 为 `false`、退出码 1，日志中有 `Checkpoint NOT saved` ERROR）；未尝试保存时不出现该字段；
- `stats`：最终统计；爬取抛出异常时为 `null`，并多一个 `error` 字段（`"<异常类型>: <消息>"`）。

`crawlo run all`：

```json
{"success": false, "spiders": ["a", "b"], "results": [
  {"spider": "a", "success": true, "reason": "finished", "stats": {}},
  {"spider": "b", "success": false, "reason": "error", "stats": {}}
]}
```

运行前失败（如 Redis 连接检查失败、项目错误）时输出 `{"success": false, "error": "<原因>"}`，退出码 1。

**检查点**：检查点默认关闭。在 `settings.py` 中设置 `CHECKPOINT_ENABLED = True` 后，启动时自动恢复；
收到 SIGINT（Ctrl+C）或 SIGTERM 时保存还需要 `CHECKPOINT_SAVE_ON_SIGNAL = True`；保存失败时以退出码 1 结束，`--json` 中 `checkpoint_saved` 为 `false`。
`--fresh` / `--no-resume` / `--clean-checkpoint` 都会**删除**检查点。详见[检查点持久化](../concepts/checkpoint-guide.md)。

> `--fresh` 只删除检查点，不清除去重指纹；Redis 去重（distributed / auto 模式）的指纹跨运行保留。

---

## 3. 信息查询

### `crawlo list`

列出当前项目中的所有爬虫。

```bash
crawlo list [--json]
```

### `crawlo check`

检查爬虫定义是否合规（name、回调、start_urls 等），不检查 Redis / Playwright 等外部依赖的连通性。

```bash
crawlo check [spider] [-f/--fix] [--ci] [--json] [--watch]
```

| 选项 | 说明 |
|---|---|
| `spider` | 只检查指定爬虫（省略则检查全部） |
| `-f`, `--fix` | 尝试自动修复 |
| `--ci` | CI 模式（纯文本输出） |
| `--json` | 以 JSON 输出 |
| `--watch` | 监听文件变化持续检查（需 `crawlo[cli]` 的 watchdog） |

### `crawlo stats`

查看已完成运行的统计记录（`crawlo run` 在 `<项目>/logs/stats` 中保存每次运行的结果）。

```bash
crawlo stats [spider] [-a/--all]
crawlo stats                 # 每个爬虫最近一次运行
crawlo stats myspider        # 指定爬虫最近一次运行
crawlo stats myspider --all  # 指定爬虫的全部历史记录
```

---

## 4. 交互式终端

### `crawlo shell`

```bash
crawlo shell [url] [--curl CMD]
```

```bash
crawlo shell                                                    # 启动空 Shell
crawlo shell https://example.com                                # 启动并预抓取 URL
crawlo shell --curl 'curl https://example.com -H "Key: val"'    # 用 curl 命令预抓取
```

Shell 中可直接调用 `from_curl('curl ...')`。详见 [curl 命令转换](../migration/curl-conversion.md) 与 [Shell 交互式终端](../guides/shell-guide.md)。

---

## 5. 定时任务

### `crawlo schedule`

启动定时任务守护进程（`crawlo run schedule` 行为相同，但要求在含 `crawlo.cfg` 的项目目录或其子目录中运行）。需要在项目配置中设置 `CRON_ENABLED = True`（任务列表见 `CRON_JOBS`），否则打印提示并以 1 退出（两种写法相同）。收到 SIGINT / SIGTERM 后等待运行中的任务（最多 `SCHEDULER_GRACEFUL_SHUTDOWN_TIMEOUT` 秒）再以 0 退出，再次发送信号立即以 1 退出，详见[定时任务调度器](../guides/scheduling/scheduler.md#停止与信号)。

```bash
crawlo schedule
```

---

## 6. 分布式运维

以下命令都接受公共选项 `--redis-url URL`（可写在任一位置）。Redis 地址优先级：`--redis-url` > 环境变量 `CRAWLO_REDIS_URL` > `REDIS_URL` > 默认 `redis://127.0.0.1:6379/0`。

### `crawlo dead-letter`

```bash
crawlo dead-letter list   [project] [spider] [--limit N]                 # 查看死信（默认 20 条）
crawlo dead-letter retry  [project] [spider] [--count N]                 # 单轮重新入队（默认上限 100）
crawlo dead-letter replay [project] [spider] [--max-per-round N] [--interval S] [--rounds N]
crawlo dead-letter stats  [project] [spider]                             # 查看统计
```

- `replay`：定时重放。`--max-per-round` 每轮上限（默认 100）；`--interval` 轮间隔秒（默认 0 = 单轮）；`--rounds` 轮数上限（默认无限，需配合 `--interval`；后台自动化建议用 cron）。
- 省略 `project` / `spider` 时按 `default` 处理并打印提示（1.8 已弃用，2.0 起必填）。

```bash
crawlo dead-letter list my_project my_spider --limit 50
crawlo dead-letter replay my_project my_spider --max-per-round 100 --interval 60
```

### `crawlo cluster`

```bash
crawlo cluster state    <project> <spider>                   # 查看 control:state 与 worker 注册表摘要
crawlo cluster pause    <project> <spider>                   # 持久化暂停所有 worker
crawlo cluster resume   <project> <spider>                   # 恢复所有 worker
crawlo cluster shutdown <project> <spider>   [--no-cleanup]  # 通知所有 worker 停止
crawlo cluster reset    <project> <spider>                   # 清除 control:state 与 leader 锁（兜底）
```

- `project` / `spider` 必填（与 `dead-letter` 不同，缺省时报错退出），对应 `PROJECT_NAME` 与爬虫名；Redis 地址默认读 `CRAWLO_REDIS_URL` 等环境变量，不读项目 settings，用 `--redis-url` 指定。
- `pause` / `resume` / `shutdown` 写入 `control:state` 并发布 Pub/Sub 消息，在线 worker 立即生效，错过消息的 worker 最迟在 `CLUSTER_CONTROL_POLL_INTERVAL`（默认 5 秒）后由轮询生效。
- `shutdown` 默认删除 leader 锁，`control:state` 保持 `shutdown`；`--no-cleanup` 不删除 leader 锁。下次启动由 `CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START` 清除，或执行 `crawlo cluster reset`。

```bash
crawlo cluster state my_project my_spider
crawlo cluster reset my_project my_spider --redis-url redis://host:6379/2
```

### `crawlo migrate-queue`

把旧版 pickle 队列数据迁移为新格式（`--format` 需与 `QUEUE_SERIALIZATION_FORMAT` 一致）。

```bash
crawlo migrate-queue [project] [spider] [--dry-run] [--format msgpack|json] [--redis-url URL]
crawlo migrate-queue my_project my_spider --dry-run
crawlo migrate-queue my_project my_spider --format json --redis-url redis://host:6379/0
```

- `--dry-run`：只预览，不写入；
- `--format`：新格式，默认 `msgpack`。

---

## 7. `crawlo release`（已弃用）

1.8 起弃用，计划 2.0 删除，不在 `crawlo --help` 中列出。发布就绪检查已迁到仓库脚本：

```bash
python scripts/release_check.py [--dry-run]
```

`crawlo release [--dry-run]` 只在 Crawlo 源码仓库内转调该脚本并提示；通过 pip 安装的包中运行时打印提示并以 1 退出。

---

## 8. `crawlo-mcp`

启动 MCP Server，供 Claude / Cursor 等 AI 工具调用 Crawlo 的抓取能力（需 `crawlo[mcp]`）。

```bash
crawlo-mcp [--transport {stdio,sse,streamable-http}] [--host HOST] [--port PORT]
```

| 选项 | 说明 |
|---|---|
| `--transport` | 传输方式，默认 `stdio`；`sse` / `streamable-http` 监听 `--host` / `--port` |
| `--host` | HTTP 传输的监听地址，默认 `127.0.0.1`（stdio 下忽略） |
| `--port` | HTTP 传输的监听端口，默认 `8000`（stdio 下忽略） |

```bash
crawlo-mcp
crawlo-mcp --transport streamable-http --host 127.0.0.1 --port 8000
```

`--host 0.0.0.0` 时 MCP 框架默认开启 DNS rebinding 防护，只接受 localhost Host 头，远程客户端需经反向代理改写 Host。
