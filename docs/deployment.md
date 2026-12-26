# Crawlo 生产环境部署概览

> 适用：Linux 服务器（CentOS 7+ / Ubuntu 20.04+ / Debian 11+）

本页是生产部署的入口：环境准备、按模式选择部署方式、systemd 守护模板、调优、安全与排查。
具体主题见下方各篇，本页不重复。

| 主题 | 文档 |
|------|------|
| 三种运行模式的差异与选择 | [三种部署模式详解](architecture-overview.md)、[运行模式详解](guides/configuration/run-modes.md) |
| 从单机切到分布式、多 worker、集群控制、死信 | [分布式部署指南](guides/distributed-deployment.md) |
| 容器化构建与编排 | [Docker 部署](deployment/docker-deployment.md) |
| 规模化 worker 集群 | [Kubernetes 部署](deployment/kubernetes-deployment.md) |
| Redis Sentinel、长跑与故障注入 | [Redis 高可用与验证](deployment/redis-ha.md) |
| Prometheus、Grafana、告警与通知 | [监控与告警](deployment/monitoring-alerting.md) |
| 代理池接线与成本控制 | [代理池与轮换](deployment/proxy-rotation.md) |
| 发版检查、升级与回滚 | [升级与回滚](deployment/upgrade-rollback.md) |
| 数据入库（MySQL 等） | [Item 与管道](guides/items-pipelines.md) |
| 全部配置项 | [配置参考](reference/settings.md) |

---

## 1. 环境要求

| 组件 | 单机 | 多进程共享队列（auto） | 分布式（distributed） |
|------|------|-----------|-----------|
| Python | ≥ 3.10 | ≥ 3.10 | ≥ 3.10 |
| Redis | — | ≥ 5.0（推荐 7+） | ≥ 5.0（推荐 7+） |
| 数据库 | 可选 | 可选 | 推荐（存储端需幂等，见[可靠性 · 幂等](concepts/distributed-reliability.md#3-重复处理与幂等)） |
| 内存 | ≥ 512MB | ≥ 1GB | ≥ 2GB / 节点 |
| 网络 | — | 内网互通 | 内网互通 |

---

## 2. 基础环境

```bash
# Python（Ubuntu 22.04+ 自带 3.10+；Ubuntu 20.04 需 deadsnakes PPA 安装 python3.10）
sudo apt update && sudo apt install -y python3 python3-venv python3-pip

# 虚拟环境与 Crawlo
python3 -m venv /opt/crawlo/venv
source /opt/crawlo/venv/bin/activate
pip install --upgrade pip
pip install crawlo                 # MySQL / MongoDB 入库：pip install "crawlo[database]"

# 项目
mkdir -p /opt/crawlo/projects && cd /opt/crawlo/projects
crawlo startproject myproject && cd myproject
crawlo genspider news example.com
```

可选依赖（extras）见[安装指南](getting-started/installation.md)，项目结构见[创建第一个爬虫](getting-started/first-spider.md)，
命令行参数见[命令行参考](reference/cli-reference.md)。项目模板自带 `run.py`：`python run.py <spider>` 等价于
`crawlo run <spider>`，`python run.py --schedule` 启动定时调度。

---

## 3. 选择部署方式

| 模式 | 适用场景 | settings.py | 部署要点 |
|------|---------|-------------|---------|
| 单机 `standalone` | 数据量 < 10 万页、单机调试 | `CrawloConfig.standalone(...)` | 一个进程；可开检查点续爬；定时任务用 `run.py --schedule` |
| 多进程共享队列 `auto` | 多台机器分担、可接受崩溃时丢失在途请求 | `CrawloConfig.auto(redis_host=..., ...)` | 所有节点同一份代码与配置，竞争消费 Redis ZSET 队列 |
| 分布式 `distributed` | 生产环境、数据不能丢、需要故障转移与死信 | `CrawloConfig.distributed(redis_host=..., ...)` | 见[分布式部署指南](guides/distributed-deployment.md) |

### 单机示例

```python
# myproject/settings.py
from crawlo.core.config import CrawloConfig

config = CrawloConfig.standalone(
    project_name='myproject',
    concurrency=16,
    download_delay=0.5,
)
locals().update(config.to_dict())

CHECKPOINT_ENABLED = True          # 可选：断点续爬，存储在 .checkpoints/{project}/{spider}

CRON_ENABLED = True                # 可选：定时调度，见定时任务调度器
CRON_JOBS = [
    {'spider': 'news', 'cron': '0 2 * * *', 'enabled': True},
]

LOG_FILE = 'logs/crawlo.log'       # 生产日志（目录自动创建，默认按天轮转）
LOG_FILE_ENABLED = True
LOG_FILE_BACKUP_COUNT = 7
```

相关文档：[检查点](concepts/checkpoint-guide.md)、[定时任务调度器](guides/scheduling/scheduler.md)、
[Item 与管道](guides/items-pipelines.md)（入库配置；SQL 管道不会自动建表，需事先建表）。

### 多进程共享队列 / 分布式

Redis 连接参数要传给 `CrawloConfig.auto()` / `distributed()`：它们在调用时生成 `REDIS_URL`，在
`locals().update()` 之后再写 `REDIS_HOST` 等分项不会生效。

```python
# myproject/settings.py（所有节点相同）
from crawlo.core.config import CrawloConfig

config = CrawloConfig.distributed(     # 多进程共享队列用 CrawloConfig.auto(...)，参数相同
    project_name='myproject',
    redis_host='10.0.0.1',
    redis_port=6379,
    redis_password='your_password',
    concurrency=12,
    download_delay=1.0,
)
locals().update(config.to_dict())
```

`auto()` 会探测 Redis：可连接时用 Redis ZSET 队列与 Redis 去重，否则退回内存队列；`distributed()` 在 Redis
不可用时启动失败，不会降级。多 worker 启动、集群控制与死信见[分布式部署指南](guides/distributed-deployment.md)，
Redis 的安装与高可用见 [Docker 部署](deployment/docker-deployment.md)与 [Redis 高可用](deployment/redis-ha.md)。

---

## 4. systemd 守护

### 单机定时任务

```ini
# /etc/systemd/system/crawlo-news.service
[Unit]
Description=Crawlo News Spider
After=network.target

[Service]
Type=simple
User=crawlo
WorkingDirectory=/opt/crawlo/projects/myproject
ExecStart=/opt/crawlo/venv/bin/python /opt/crawlo/projects/myproject/run.py --schedule
Restart=always
RestartSec=10
# 框架自带 LOG_FILE 日志，StandardOutput 仅记录框架外输出
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now crawlo-news
sudo journalctl -u crawlo-news -f
```

### 多 worker（auto / distributed）

```ini
# /etc/systemd/system/crawlo-worker@.service
[Unit]
Description=Crawlo Worker %i
After=network.target

[Service]
Type=simple
User=crawlo
WorkingDirectory=/opt/crawlo/projects/myproject
ExecStart=/opt/crawlo/venv/bin/python /opt/crawlo/projects/myproject/run.py <spider>
Restart=on-failure
RestartSec=30
StandardOutput=journal
StandardError=journal
# settings.py 使用 CrawloConfig.from_env() 时可用环境变量传入 Redis 地址，见附录
# Environment=CRAWLO_REDIS_HOST=10.0.0.1

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
for i in $(seq 1 10); do sudo systemctl enable --now crawlo-worker@$i; done   # 启动 10 个 worker
sudo systemctl status 'crawlo-worker@*'
for i in $(seq 1 10); do sudo systemctl stop crawlo-worker@$i; done           # SIGTERM，优雅退出
```

要让整个分布式集群停下，也可以用 `crawlo cluster shutdown <project> <spider>`，见[分布式部署指南](guides/distributed-deployment.md#4-集群控制crawlo-cluster)。

---

## 5. 性能调优

| 参数 | 建议值 | 说明 |
|------|--------|------|
| `concurrency` | 8-32 | 单 worker 并发数，`CrawloConfig.distributed()` 默认 16 |
| `download_delay` | 0.5-2.0 | 请求间隔（秒），按 worker 生效 |
| `MYSQL_BATCH_SIZE` | 100-500 | 批量入库条数，默认 500 |
| `SEED_QUEUE_WATERMARK` | 0.3-0.7 | 种子水位：队列达到 上限 × 水位 时暂停拉取种子 |
| `SCHEDULER_MAX_QUEUE_SIZE` | 200-100000 | 队列容量限制（内存 / Redis 共用） |
| `DISTRIBUTED_WORKER_IDLE_TIMEOUT` | 120-300 | worker 空闲超时（秒） |
| `STREAM_DELIVERY_COUNT_LIMIT` | 3-5 | 消息最大投递次数 |
| Redis `maxmemory` | 1-4GB | 根据指纹数量调整 |
| worker 数 | CPU 核数 × 2 | 单机 worker 数建议 |

N 个 worker 的总速率约为单个的 N 倍；集群总速率用分布式全局限速控制，见[并发与限流模型](concepts/concurrency.md)。
队列容量见[背压系统](guides/scheduling/backpressure.md)。

---

## 6. 安全建议

```bash
# 1. Redis 必须设密码并绑定内网 IP（/etc/redis/redis.conf）
requirepass your_strong_password
bind 10.0.0.1

# 2. 防火墙：仅内网访问 Redis / MySQL
sudo ufw allow from 10.0.0.0/24 to any port 6379
sudo ufw allow from 10.0.0.0/24 to any port 3306

# 3. 文件权限
chmod 600 /opt/crawlo/projects/myproject/myproject/settings.py
chown -R crawlo:crawlo /opt/crawlo/

# 4. 敏感配置用环境变量：CRAWLO_REDIS_PASSWORD 需 settings.py 使用 CrawloConfig.from_env()；
#    框架不直接读取 MYSQL_PASSWORD 环境变量，在 settings.py 中自行读取：
#    MYSQL_PASSWORD = os.environ.get('MYSQL_PASSWORD', '')
```

---

## 7. 故障排查

| 问题 | 排查方法 |
|------|---------|
| worker 无响应 | `journalctl -u crawlo-worker@1 -f` 或查看 `logs/crawlo.log` |
| Redis 连接失败 | `REDISCLI_AUTH=password redis-cli -h 10.0.0.1 ping` |
| 入库失败 / 数据没写进去 | 检查 `MYSQL_*` 配置与表结构，见 [Item 与管道 · 常见问题](guides/items-pipelines.md#常见问题) |
| 第二次运行抓到 0 条 | 跨运行去重生效，见[去重与队列用法](guides/dedup-queue.md#4-跨运行去重什么时候会抓到-0-条) |
| 任务不消费 | `crawlo cluster state <project> <spider>` 看是否暂停；`redis-cli XINFO GROUPS crawlo:{project}:{spider}:stream:tasks` 检查 lag / pending |
| 死信堆积 | `crawlo dead-letter stats <project> <spider>` |
| 检查点恢复异常 | `crawlo run news --fresh` 删除检查点后从头开始 |
| worker 频繁掉线 | 检查 `CLUSTER_HEARTBEAT_INTERVAL` 和网络延迟 |
| 内存占用过高 | 降低 `concurrency`，调小 `SEED_QUEUE_WATERMARK` / `SCHEDULER_MAX_QUEUE_SIZE` |
| 数据重复入库 | 确认 `MYSQL_INSERT_IGNORE=True`（默认）或启用数据项去重 |

更多见[故障排查 FAQ](faq/troubleshooting.md)。

---

## 附录：环境变量参考

settings.py 使用 `CrawloConfig.from_env()` 时读取以下环境变量（`CrawloConfig.auto()` / `distributed()` 与直接写大写配置的 settings.py **不读取**其中的 Redis 变量与 `CRAWLO_LOG_LEVEL`），适合 Docker / Kubernetes 部署。
例外：`CRAWLO_MODE`、`CRAWLO_PROJECT_NAME`、`CRAWLO_CONCURRENCY` 在任何情况下都作为 `RUN_MODE` / `PROJECT_NAME` / `CONCURRENCY` 的默认值生效（settings.py 显式设置时以 settings.py 为准）。

```python
# settings.py 改用环境变量
from crawlo.core.config import CrawloConfig

config = CrawloConfig.from_env(default_mode='auto')
locals().update(config.to_dict())
```

| 环境变量 | 对应配置 | 说明 |
|---------|---------|------|
| `CRAWLO_MODE` | `RUN_MODE` | standalone / auto / distributed |
| `CRAWLO_REDIS_HOST` | `REDIS_HOST` | Redis 地址 |
| `CRAWLO_REDIS_PORT` | `REDIS_PORT` | Redis 端口 |
| `CRAWLO_REDIS_PASSWORD` | `REDIS_PASSWORD` | Redis 密码 |
| `CRAWLO_REDIS_DB` | `REDIS_DB` | Redis 数据库 |
| `CRAWLO_PROJECT_NAME` | `PROJECT_NAME` | 项目名称 |
| `CRAWLO_CONCURRENCY` | `CONCURRENCY` | 并发数 |
