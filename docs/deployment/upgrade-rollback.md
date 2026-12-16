# 升级与回滚指南

> 与 [发布纪律](../reference/DEPRECATION.md) 配套的运维侧操作手册：
> 版本升级前怎么检查、升级怎么执行、出问题怎么回滚、数据怎么保兼容。

## 1. 升级前检查（发布就绪度）

> 本节面向 **Crawlo 维护者**（在源码仓库中发版）；通过 pip 安装 Crawlo 的用户可跳到第 2 节。

每个版本发布前，在源码仓库根目录运行检查脚本：

```bash
# 只检查发布就绪度（不跑测试）
python scripts/release_check.py --dry-run

# 检查 + 跑全量测试（正式发版前）
python scripts/release_check.py
```

> `crawlo release [--dry-run]` 在 1.8.0 起弃用（2.0 删除）：在源码仓库内会转调上述脚本并提示，
> wheel 安装下直接以退出码 1 结束，见 [DEPRECATION.md](../reference/DEPRECATION.md#11-顶层启动与注册)。

检查项：

| 检查 | 说明 |
|---|---|
| 版本号 | `crawlo/__version__.py` 必须是 MAJOR.MINOR.PATCH，可带预发布后缀（`1.8.0a1` / `1.8.0b1` / `1.8.0rc1`） |
| CHANGELOG | 必须存在当前版本条目（`## [x.y.z] - YYYY-MM-DD`），且无重复 |
| 发布说明 | `docs/releases/v{version}.md` 必须存在 |
| Git tag | 仅当 HEAD 已打 tag 时校验，期望为 `v{version}` |
| 测试 | 非 dry-run 且以上检查全部通过时，全量测试套件必须通过 |

开发版本（如 develop 分支上的 `1.8.0.dev0`）只检查两项：CHANGELOG 含 `## [Unreleased]` 段，且 HEAD 没有被打 tag。

## 2. 升级决策：Breaking vs 兼容

升级前先读 `docs/releases/v{version}.md` 的 **Breaking Changes** 章节、
[DEPRECATION.md](../reference/DEPRECATION.md) 与对应的迁移指南（1.7 → 1.8 见
[从 1.7 升级到 1.8](../migration/1.7-to-1.8.md)）：

| 情况 | 升级策略 |
|---|---|
| 补丁升级（1.x.y → 1.x.z） | 通常直接升级；仍需看发布说明中的行为修正 |
| 次版本升级（如 1.7 → 1.8） | 不删除公开符号，但可能改变默认值与行为：先按迁移指南逐项核对（1.8 的默认引擎、默认组件、分布式序列化格式都有变化） |
| 涉及 deprecated 符号 | 先按迁移指南改代码（旧路径仍在，带 DeprecationWarning） |
| 涉及 breaking change | 逐个核对迁移映射表，先改后升 |

> Crawlo 的弃用政策：公开符号与配置项**只在主版本（2.0、3.0……）删除**，次版本与补丁版本永不删除，
> 且删除距宣布弃用至少隔一个次版本发布；弃用期间调用会发出 `DeprecationWarning`。
> 例外是 `crawlo.bot`：1.7.4 起已直接移除（刻意提前的 breaking change，见
> [v1.7.3 发布说明](../releases/v1.7.3.md)），升级前务必检查代码里是否还有 `from crawlo.bot import ...`。

## 3. 升级步骤

### 3.1 静态代理 / 单机模式

```bash
# 1. 备份当前依赖锁定
pip freeze > requirements-backup.txt

# 2. 升级 Crawlo
pip install --upgrade crawlo   # PyPI 稳定版（目前 1.7.x）
# 1.8 预发布版尚未上 PyPI，从 GitHub tag 安装（extras 写成 "crawlo[render] @ git+...@v1.8.0rc1"）：
# pip install "crawlo @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1"

# 3. 验证导入：把 DeprecationWarning 升级为错误，并导入项目自己的 settings
#    （DeprecationWarning 默认不显示；只 import crawlo 触发不到项目代码中的弃用用法）
python -c "import crawlo; print(crawlo.__version__)"
python -W error::DeprecationWarning -c "import myproject.settings"

# 4. 跑一次冒烟爬虫（小范围）
crawlo run myspider
```

### 3.2 分布式模式

```bash
# 0. 从 1.7 滚动升级到 1.8：先在所有节点（含尚未升级的 1.7 节点）设置
#    QUEUE_SERIALIZATION_COMPAT = 'v1'，否则 1.7 worker 取到 1.8 写入的请求会丢失回调；
#    全部升级到 1.8 后删除该设置（恢复默认 'v2'）并逐台重启。详见迁移指南"分布式升级步骤"。

# 1. 滚动升级：先升级一半 Worker，观察队列健康
# 注意：同队列中混用版本可能导致序列化不兼容
# （QUEUE_SERIALIZATION_FORMAT 变更时务必整群升级；从 1.7.3 及更早版本
#  升级必须整群停机，见 3.3）

# 2. 全部 Worker 升级后，验证：
# - Redis 队列无积压异常（crawlo_queue_size）
# - 无 XCLAIM 风暴（Stream Pending 数稳定）
# - 死信队列无误报
```

### 3.3 从 1.7.3 及更早版本升级分布式队列（pickle → msgpack）

1.7.4 起 Redis 队列不再使用 pickle（安全原因），新旧版本 Worker 互相读不懂对方写入的数据，
**不能滚动升级**，需整群停机升级：

```bash
# 1. 停掉所有旧版本 Worker（未处理的请求留在 Redis 中）
# 2. 所有节点升级到新版本
pip install --upgrade crawlo

# 3. 在可信环境预览、再执行迁移（只需在一台机器上执行一次）
crawlo migrate-queue <project> <spider> --dry-run --redis-url redis://...
crawlo migrate-queue <project> <spider> --redis-url redis://...

# 4. 启动 Worker
```

- 跳过第 3 步也不会丢任务：Worker 读到旧数据时只隔离、不解析、不删除
  （优先级队列移入 `crawlo:<project>:<spider>:queue:requests:legacy`，Stream 队列移入
  `crawlo:<project>:<spider>:stream:legacy`），日志会提示执行迁移；之后随时执行迁移即可放回原队列。
- `--format` 需与 `QUEUE_SERIALIZATION_FORMAT` 一致（默认 `msgpack`）。
- 迁移使用受限的 Unpickler，只还原纯数据与 crawlo 自身的类；含其他对象的条目保留原样并列在输出中，
  命令以非零退出码结束。
- Redis Cluster 部署暂不支持该命令。
- **回滚到 1.7.3 前**，请先消费完队列：1.7.3 会把新版本写入的 msgpack 数据当作损坏数据删除。

从 1.8 回滚到 1.7 时同理：1.8 默认以 `QUEUE_SERIALIZATION_COMPAT = 'v2'` 写入请求，1.7 worker 读到会丢失回调。
回滚前先消费完队列，或先把所有 1.8 节点改为 `'v1'` 运行到队列中不再有 v2 数据，见
[迁移指南 · 分布式升级步骤](../migration/1.7-to-1.8.md#分布式升级步骤)。

### 3.4 断点续爬升级

升级前若启用检查点：

```bash
# 检查点目录独立于代码，升级后自动恢复
# （CHECKPOINT_ENABLED 不从环境变量读取：写在 settings.py，或用 -s 传入）
crawlo run myspider -s CHECKPOINT_ENABLED=True

# 若升级涉及 item 字段结构变化，先清空旧检查点避免字段不匹配
crawlo run myspider --clean-checkpoint
```

> 检查点（`CHECKPOINT_DIR`）与去重指纹（Redis）是**跨版本数据**：
> 升级只影响代码，不影响已抓取状态；但 schema 变更时需主动清理。

## 4. 回滚方案

### 4.1 快速回滚（未涉及数据迁移）

```bash
# 回退到备份版本
pip install crawlo==<上一个版本>

# 验证
python -c "import crawlo; print(crawlo.__version__)"
crawlo run myspider
```

### 4.2 容器化回滚（推荐）

镜像按版本打 tag，回滚即切换 tag。compose 文件中的 `image:` 是写死的 tag，回滚前必须先把它改回旧版本：

```bash
# 升级：先把 compose 中的 image 改为新 tag（如 my-crawler:1.8.0），再构建并启动
docker compose up -d --build

# 回滚：把 image 改回旧 tag（如 my-crawler:1.7.5），不要重新构建（--build 会用当前代码覆盖同名 tag）
docker compose up -d --no-build
# 或直接运行旧镜像
docker run my-crawler:1.7.5
```

详见 [Docker 部署](docker-deployment.md)。

### 4.3 回滚决策矩阵

| 场景 | 回滚 | 不回滚 |
|---|---|---|
| 新版本 import 报错 | ✅ 立即回滚 | |
| 吞吐/错误率异常（监控告警触发） | ✅ 回滚并保留现场 | |
| 数据 schema 已迁移 | | ⚠️ 先评估逆向迁移成本 |
| 仅指标异常但任务正常 | | 先排查，再决定 |

> **重要**：分布式模式下升级后 Redis 里的队列/指纹数据属于新版本格式时，
> 回滚到旧版本可能无法读取。升级前对关键任务做好 Redis 快照
> （`redis-cli BGSAVE` + 备份 dump.rdb）。

## 5. 升级演练清单

- [ ] （维护者发版时）`python scripts/release_check.py --dry-run` 通过
- [ ] 阅读 Breaking Changes / DEPRECATION / 迁移指南
- [ ] 代码中无已移除模块的导入（`crawlo.bot`、`crawlo.network` 等已物理删除，导入会抛 ModuleNotFoundError；
  清单见 [DEPRECATION.md · 历史删除记录](../reference/DEPRECATION.md#6-历史删除记录)，可用 `rg "crawlo\.(bot|network)" .` 检查）
- [ ] `python -W error::DeprecationWarning -c "import myproject.settings"` 无弃用警告
- [ ] 升级前 Redis 快照 + requirements 备份
- [ ] 冒烟爬虫通过
- [ ] 监控指标正常（吞吐/错误率/队列）
- [ ] 回滚路径已确认（镜像 tag / pip 版本）
