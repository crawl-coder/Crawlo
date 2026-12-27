# 检查点持久化 (Checkpoint)

检查点功能支持爬取过程的**持久化存储**与**断点续爬**。进程收到 SIGINT（Ctrl+C）或 SIGTERM 优雅关闭时，系统保存当前状态（待处理请求、去重指纹、统计信息），重启时自动从断点继续。

**检查点功能默认关闭**，需要同时开启 `CHECKPOINT_ENABLED` 与 `CHECKPOINT_SAVE_ON_SIGNAL`（见第 2 节）。

## 1. 工作原理

```
爬虫运行中 ──SIGINT / SIGTERM──> 保存检查点 ──重启──> 加载检查点 ──> 从断点续爬
            （请求 + 指纹 + 统计）            （恢复队列）
```

### 保存时机

| 场景 | 是否保存检查点 | 说明 |
|------|---------------|------|
| SIGINT（Ctrl+C）/ SIGTERM 优雅关闭 | ✅ 是（需 `CHECKPOINT_SAVE_ON_SIGNAL = True`） | 关闭原因 = `shutdown` |
| 正常完成 | ❌ 否 | 关闭原因 = `finished`，自动清除检查点 |
| 关闭原因为 `error`（如 `start_requests` 抛错） | ❌ 否 | 不保存，也不清除已有检查点，修复后可从上一次保存的检查点续爬 |
| 进程崩溃 / 被 SIGKILL | ❌ 否 | 信号处理器不会运行，无法保存；只能恢复到上一次保存的检查点 |

保存失败（检查点目录不可写、磁盘满等）时记 ERROR `Checkpoint NOT saved ...`，`crawlo run` 以退出码 1 结束，`--json` 输出 `"checkpoint_saved": false`（保存成功时为 `true`）；调度脚本据此判断断点是否可用（1.8.1 起；此前仍以 0 退出）。见 [CLI 参考 · 退出码](../reference/cli-reference.md#crawlo-run)。

### 存储内容

- **待处理请求**：队列中尚未抓取的 Request（恢复时以 `dont_filter=True` 重新入队）
- **去重指纹**：内存类过滤器（`MemoryFilter` 等）的指纹集合；Redis 去重过滤器的指纹**不保存**（保存时打印 warning，依赖 Redis 自身持久化）
- **统计信息**：下载数、错误数等运行时统计（默认不累加回续爬后的统计，见 `CHECKPOINT_RESTORE_STATS`）

### 与 Redis 的关系

Redis 队列模式下，请求天然持久化（已在 Redis 中）。检查点主要解决**单机模式（Memory 队列）**的持久化问题，并统一恢复指纹和统计信息。

---

## 2. 启用检查点

在 `settings.py` 中启用检查点功能：

```python
# 启用检查点功能（默认 False）：启动时自动恢复已有检查点、正常完成时清除
CHECKPOINT_ENABLED = True

# 收到 SIGINT（Ctrl+C）/ SIGTERM 时保存检查点（默认 False，必须显式开启，否则关闭时不保存）
CHECKPOINT_SAVE_ON_SIGNAL = True

# 存储后端：'json'（默认）或 'sqlite'
CHECKPOINT_STORAGE = 'json'

# 存储根目录（默认 None = 当前工作目录下的 .checkpoints）
# 检查点文件为 {CHECKPOINT_DIR}/{PROJECT_NAME}/{spider}.json（sqlite 为 .db）
CHECKPOINT_DIR = None
```

### 存储后端对比

| 特性 | JSON（默认） | SQLite |
|------|-------------|--------|
| 适用场景 | 小规模爬虫（< 10000 请求） | 大规模爬虫（> 10000 请求） |
| 性能 | 中等（JSON 序列化/反序列化） | 高（数据库索引） |
| 文件大小 | 较大（文本格式） | 较小（二进制） |
| 可读性 | ✅ 可直接编辑查看 | ❌ 需 SQLite 客户端 |

---

## 3. 命令行使用

### 恢复爬取（默认行为）

```bash
crawlo run myspider
```

如果存在检查点文件，自动从断点续爬。

### 从头开始（删除检查点）

```bash
crawlo run myspider --fresh             # 删除检查点后从头开始
crawlo run myspider --no-resume         # 同 --fresh（兼容别名）
crawlo run myspider --clean-checkpoint  # 同样删除检查点，并打印"检查点已清除"
```

三个选项都会**删除**该爬虫的检查点文件（只对单个爬虫生效，`crawlo run all` 时忽略），区别只在于
`--clean-checkpoint` 多打印一行提示。它们不清除去重指纹：Redis 去重（distributed / auto 模式）的指纹跨运行保留。

### 禁用检查点功能

检查点功能默认关闭。如果已启用但想临时从头开始，用上面的 `--fresh`；长期关闭则在 `settings.py` 中设置：

```python
CHECKPOINT_ENABLED = False
```

---

## 4. 存储路径

检查点文件的默认存储路径（相对于运行 `crawlo run` 时的当前工作目录；设置 `CHECKPOINT_DIR` 时以它替换 `.checkpoints`）：

```
.checkpoints/
└── {project_name}/
 └── {spider_name}.json # JSON 后端
 └── {spider_name}.db # SQLite 后端
```

示例：

```
.checkpoints/
└── myproject/
 └── news_spider.json
```

> **注意**：在项目根目录运行 `crawlo run` 时，检查点位于项目根目录下的 `.checkpoints/`（建议加入 `.gitignore`）。

---

## 5. 检查点的工作原理

### 框架自动管理

检查点系统由 Crawlo 框架**自动管理**，用户无需编写任何代码：

1. **自动保存**：
   - 收到 SIGINT（Ctrl+C）/ SIGTERM、关闭原因为 `shutdown` 时保存（需 `CHECKPOINT_SAVE_ON_SIGNAL = True`）
   - 爬虫正常完成（`finished`）时自动清除
   - 保存位置：`.checkpoints/{project}/{spider}.json`（sqlite 为 `.db`）

2. **自动恢复**：
   - 运行 `crawlo run spider_name` 时自动检测
   - 如果存在检查点，自动从断点续爬
   - 使用 `--fresh` 参数删除检查点后从头开始

3. **内部流程**：
 ```
 Engine 初始化
 ↓
 创建 CheckpointManager
 ↓
 检查是否存在检查点
 ↓
 如果存在 → 加载并恢复
 ↓
 爬虫运行
 ↓
 SIGINT / SIGTERM（reason='shutdown'）→ 保存（需 CHECKPOINT_SAVE_ON_SIGNAL）
 ```

### 底层实现（仅供了解）

> **普通用户无需关心**，以下是框架内部实现细节。 
框架内部使用 `CheckpointManager` 类管理检查点：

```python
# 框架内部代码示意（用户不需要写）
from crawlo.checkpoint import CheckpointManager


async def resume_and_save(spider, settings, scheduler, stats):
    checkpoint_mgr = CheckpointManager(spider.name, settings)

    # 启动时：检查是否存在检查点，存在则加载并恢复
    if await checkpoint_mgr.has_checkpoint():
        data = await checkpoint_mgr.load()

    # 关闭原因为 shutdown 且 CHECKPOINT_SAVE_ON_SIGNAL=True 时保存
    await checkpoint_mgr.save(scheduler=scheduler, stats=stats)
```

**关键点**：
- ✅ 用户只需在 `settings.py` 中设置 `CHECKPOINT_ENABLED = True` 与 `CHECKPOINT_SAVE_ON_SIGNAL = True`
- ✅ 所有保存/恢复逻辑由框架自动处理
- ✅ 无需在 Spider 中手动调用任何方法

---

## 6. 注意事项

### 内存队列 vs Redis 队列

- **Memory 队列**：检查点是唯一的持久化手段，如需断点续爬**必须启用**。
- **Redis 队列**：请求与去重指纹已在 Redis 中持久化（依赖 Redis 的 AOF / RDB）。检查点不保存 Redis 去重过滤器的指纹；
  Redis 队列后端没有快照接口，保存时会逐个取出再放回待处理请求，因此 Redis 模式下不建议依赖检查点。

### 检查点一致性

- 检查点保存是**原子操作**（先写临时文件，再重命名）
- 如果保存过程中断，旧的检查点文件不会被损坏

### 版本兼容性

- 检查点文件格式可能随 Crawlo 版本变化
- 建议升级 Crawlo 后使用 `--clean-checkpoint` 清除旧检查点

### 性能影响

- JSON 后端：保存/加载时间与请求数成正比（10000 请求约 1-2 秒）
- SQLite 后端：几乎恒定时间（数据库索引优化）
- 正常完成时不保存检查点，**无性能影响**

---

## 7. 故障排查

### 检查点未保存

1. 确认检查点已启用：`CHECKPOINT_ENABLED = True`
2. 确认收到信号时保存：`CHECKPOINT_SAVE_ON_SIGNAL = True`（默认 False）
3. 检查关闭原因：必须是 `reason='shutdown'`（SIGINT / SIGTERM 或集群 shutdown）；`finished` 会清除检查点，`error` 不保存
4. 查看日志：搜索 `Checkpoint saved` 关键字

### 检查点未恢复

1. 确认检查点文件存在：`ls .checkpoints/{project}/{spider}.json`
2. 检查 `--fresh` 或 `--no-resume` 参数是否误用
3. 查看日志：搜索 `Checkpoint loaded` 关键字

### 检查点文件过大

1. 切换到 SQLite 后端：`CHECKPOINT_STORAGE = 'sqlite'`
2. 正常完成后检查点会自动清除
3. 手动清理：`crawlo run myspider --clean-checkpoint`
