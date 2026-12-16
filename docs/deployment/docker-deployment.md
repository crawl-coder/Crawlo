# Docker 部署指南

> 把 Crawlo 爬虫容器化的标准做法：Dockerfile 多阶段构建 + docker-compose
> 编排（爬虫 + Redis + 可选 MySQL/Prometheus），并支持与
> [Redis 高可用](redis-ha.md) 方案配合。

## 1. 镜像构建（Dockerfile）

```dockerfile
# ── 构建阶段：只装依赖，生成 wheel 缓存 ──
FROM python:3.12-slim AS builder

WORKDIR /build

# 系统依赖：lxml/curl-cffi 编译所需
# （git：从 GitHub tag 安装 1.8 预发布版时需要）
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential curl git \
    && rm -rf /var/lib/apt/lists/*

# 先装 crawlo（含常用 extras），利用层缓存。
# 1.8 预发布版尚未上 PyPI，从 GitHub tag 安装；使用 PyPI 稳定版（1.7.x）时改为 "crawlo[monitoring,mcp]"
COPY requirements.txt .
RUN pip install --prefix=/install \
    "crawlo[monitoring,mcp] @ git+https://github.com/crawl-coder/Crawlo.git@v1.8.0rc1" \
    asyncmy aiosqlite \
    -r requirements.txt

# ── 运行阶段：瘦身 ──
FROM python:3.12-slim

WORKDIR /app

COPY --from=builder /install /usr/local

# 非 root 运行（安全基线）
RUN useradd --create-home crawler
USER crawler

# 项目文件：crawlo.cfg + 项目包 + 入口
COPY --chown=crawler:crawler crawlo.cfg .
COPY --chown=crawler:crawler myproject/ myproject/
COPY --chown=crawler:crawler run.py .

# 默认命令：运行指定爬虫（等价于 crawlo run my_spider）。必须带爬虫名：
# 不带参数的 python run.py 只列出爬虫后退出，配合 restart 策略会反复重启。
# 运行模式、并发等用命令行覆盖，如 python run.py my_spider --mode distributed --concurrency 16
CMD ["python", "run.py", "my_spider"]
```

构建：

```bash
docker build -t my-crawler:1.8.0 .
```

## 2. docker-compose 编排

```yaml
services:
  crawler:
    build: .
    image: my-crawler:1.8.0
    # 运行模式 / 并发 / 单项配置用命令行传入（优先级高于 settings.py）
    command: ["python", "run.py", "my_spider", "--mode", "standalone", "--concurrency", "8"]
    environment:
      # 以下变量需在 settings.py 中用 os.environ 读取（见下方说明）
      LOG_LEVEL: INFO
      REDIS_HOST: redis
      # 分布式 + Sentinel：
      # REDIS_SENTINEL_URLS: redis://sentinel-1:26379,redis://sentinel-2:26379
      # REDIS_SENTINEL_SERVICE: mymaster
    volumes:
      - ./output:/app/output           # 抓取结果
      - ./logs:/app/logs               # 日志
      - ./jobs:/app/jobs               # 检查点/断点续爬
    depends_on:
      redis:
        condition: service_healthy
    restart: unless-stopped

  redis:
    image: redis:7-alpine
    command: ["redis-server", "--appendonly", "yes"]
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 5s
      timeout: 3s
      retries: 10
    volumes:
      - redis-data:/data

  # 可选：MySQL 存储管道
  mysql:
    image: mysql:8.0
    environment:
      MYSQL_ROOT_PASSWORD: ${MYSQL_ROOT_PASSWORD:-change-me}
      MYSQL_DATABASE: crawlo
    volumes:
      - mysql-data:/var/lib/mysql

  # 可选：Prometheus 指标采集
  prometheus:
    image: prom/prometheus
    volumes:
      - ./prometheus.yml:/etc/prometheus/prometheus.yml:ro
    ports:
      - "9090:9090"

volumes:
  redis-data:
  mysql-data:
```

**环境变量怎么生效**：

- `CRAWLO_*` 环境变量（`CRAWLO_MODE`、`CRAWLO_REDIS_HOST`、`CRAWLO_CONCURRENCY` 等）只有 settings.py 使用
  `CrawloConfig.from_env()` 时才会被完整读取（变量表见[生产部署指南 · 附录](../deployment.md#附录环境变量参考)）。
  其中 `CRAWLO_MODE` / `CRAWLO_PROJECT_NAME` / `CRAWLO_CONCURRENCY` 另外是 `RUN_MODE` / `PROJECT_NAME` / `CONCURRENCY`
  的框架默认值，但 `crawlo startproject` 生成的 settings.py 会显式设置这些项，环境变量随即被覆盖——
  对生成的项目单独设置它们**不会生效**。
- `REDIS_HOST`、`LOG_LEVEL`、`CHECKPOINT_ENABLED` 等配置不会从同名环境变量自动读取，
  需要在 settings.py 中显式读取，例如 `REDIS_HOST = os.environ.get('REDIS_HOST', '127.0.0.1')`
  （完整写法见 [Kubernetes 部署 · 用环境变量配置 worker](kubernetes-deployment.md#3-用环境变量配置-worker)）。
- 容器部署推荐在命令行传参：`crawlo run <spider> --mode ... --concurrency ... -s KEY=VALUE`
  （`python run.py <spider>` 接受相同选项），或在 settings.py 中改用 `CrawloConfig.from_env()`：

```python
# settings.py（环境变量方式）
from crawlo.core.config import CrawloConfig

config = CrawloConfig.from_env(default_mode='standalone')  # 读取 CRAWLO_MODE / CRAWLO_REDIS_HOST / CRAWLO_CONCURRENCY 等
locals().update(config.to_dict())
```

启动：

```bash
docker compose up -d
docker compose logs -f crawler
```

## 3. 优雅停机与断点续爬

Crawlo 支持 Ctrl+C 优雅保存检查点（`CHECKPOINT_ENABLED=True`）：

```yaml
services:
  crawler:
    stop_grace_period: 60s   # 给在途请求排空时间
    # 检查点配置用 -s 传入（也可直接写在 settings.py）
    command: ["python", "run.py", "my_spider", "-s", "CHECKPOINT_ENABLED=True", "-s", "CHECKPOINT_DIR=/app/jobs"]
```

`docker stop` 会发 SIGTERM → 爬虫排空在途请求并保存检查点 → 下次启动
自动恢复。长任务场景建议配合
[断点续爬](../concepts/checkpoint-guide.md) 与 `jobs/` 卷持久化。

## 4. 与 Redis HA 配合

生产环境不要用单点 Redis。先按
[Redis 高可用](redis-ha.md) 起 3 Sentinel + master + replica，再让爬虫
容器通过 Sentinel 接入：

```yaml
services:
  crawler:
    # --mode distributed 预设 QUEUE_TYPE='redis_stream' 及对应的去重配置
    command: ["python", "run.py", "my_spider", "--mode", "distributed"]
    environment:
      # 以下两项需在 settings.py 中读取
      REDIS_SENTINEL_URLS: redis://sentinel-1:26379,redis://sentinel-2:26379,redis://sentinel-3:26379
      REDIS_SENTINEL_SERVICE: mymaster
```

Sentinel 集群容器可参考 `scripts/redis_ha/docker-compose.yml`。注意它使用独立网络 `ha-net`
（172.28.0.0/24），Sentinel 返回的是 master 的容器 IP（如 `172.28.0.10`）：单独用
`docker compose -f scripts/redis_ha/docker-compose.yml up -d` 启动时，爬虫容器必须加入同一网络
（把 Redis 服务并入本文件，或给 crawler 声明 `networks: [ha-net]` 并把该网络设为 `external`），
否则既解析不到 `sentinel-1`，也连不上切换后的 master。

## 5. 生产注意事项

| 事项 | 建议 |
|---|---|
| **非 root 运行**| Dockerfile 已用 `USER crawler`；文件卷属主需 `--chown` |
| **日志**| `LOG_FILE` 指向 `/app/logs`，配合 `docker logs` 或日志采集 |
| **密钥**| webhook / DB 密码用环境变量或 Docker Secrets，勿写进镜像 |
| **资源限制**| `deploy.resources.limits.memory` 与 `CONCURRENCY` 匹配，防止 OOM |
| **健康检查**| 给 crawler 加 `HEALTHCHECK`：启用 `STATS_BACKEND='prometheus'` 后探测 `/metrics` 端口，或自定义进程探活（`crawlo check` 只做爬虫定义的静态检查，不反映运行状态） |
| **多 Worker**| 分布式模式起 N 个 crawler 副本（`docker compose up --scale crawler=5`） |
| **空闲退出**| 分布式 worker 连续空闲 `DISTRIBUTED_WORKER_IDLE_TIMEOUT` 秒（默认 120）后退出，配合 `restart: unless-stopped` 会被反复拉起；常驻部署加 `-s DISTRIBUTED_WORKER_IDLE_TIMEOUT=0`，一次性任务改用 `restart: "no"` |

## 6. 进阶：多 Worker + 调度

分布式多 Worker + 定时任务：

```bash
# 3 个 Worker 组成集群（command 带 --mode distributed；只有抢到种子锁的 Worker 运行 start_requests）
docker compose up -d --scale crawler=3

# 定时任务模式（--schedule 入口，需单独镜像或入口参数）
docker compose run --rm crawler python run.py --schedule
```

> 定时任务依赖 `CRON_ENABLED` 配置；容器内 cron 不如外部调度器
> （如 systemd timer / K8s CronJob）可靠，生产建议后者。
