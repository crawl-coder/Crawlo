# -*- coding: UTF-8 -*-
"""
real_world_catalog 项目配置
===========================

一个"整站抓取" cookbook 示例：列表页 → 分页 → 详情页 → 去重 → 存储
→ 监控告警。支持单机与分布式两种模式（见 run.py）。
"""

import os

from crawlo.core.config import CrawloConfig


def _distributed() -> bool:
    """分布式模式由环境变量 / 命令行开关控制。"""
    return os.environ.get("CRAWLO_MODE", "standalone") == "distributed"


# ── 运行模式 ──
# 单机：auto（Redis 可用时用 Redis 去重，否则内存）；
# 分布式：CrawloConfig.distributed() → RUN_MODE='distributed' + QUEUE_TYPE='redis_stream'，
# 启用集群组件（种子锁、ACK、故障回收、Leader 协调退出）
if _distributed():
    config = CrawloConfig.distributed(
        project_name="real_world_catalog",
        redis_host=os.environ.get("REDIS_HOST", "127.0.0.1"),
        redis_port=int(os.environ.get("REDIS_PORT", "6379")),
        concurrency=8,
        download_delay=0.2,
    )
else:
    config = CrawloConfig.auto(
        project_name="real_world_catalog",
        concurrency=8,
        download_delay=0.2,
    )

locals().update(config.to_dict())

# ── 爬虫发现 ──
SPIDER_MODULES = ["real_world_catalog.spiders"]

if _distributed():
    # 分布式运行参数（示例值，生产按需调整）
    DISTRIBUTED_WORKER_IDLE_TIMEOUT = 60
    CLUSTER_HEARTBEAT_INTERVAL = 10

# ── 中间件 ──
MIDDLEWARES = {
    "crawlo.middleware.RetryMiddleware": 550,
    "crawlo.middleware.DownloadDelayMiddleware": 100,
    "crawlo.middleware.OffsiteMiddleware": 500,
}

# ── 管道：JSONL 存储（开箱即用）+ 可选 MySQL ──
PIPELINES = {
    "real_world_catalog.pipelines.JsonlCatalogPipeline": 300,
}

MYSQL_ENABLED = os.environ.get("CRAWLO_MYSQL_ENABLED", "0") == "1"
if MYSQL_ENABLED:
    # 启用 MySQL 存储（需 asyncmy）：crawlo.pipelines.MySQLPipeline 的完整配置见教程
    PIPELINES["crawlo.pipelines.MySQLPipeline"] = 400
    MYSQL_HOST = os.environ.get("MYSQL_HOST", "127.0.0.1")
    MYSQL_PORT = int(os.environ.get("MYSQL_PORT", "3306"))
    MYSQL_USER = os.environ.get("MYSQL_USER", "root")
    MYSQL_PASSWORD = os.environ.get("MYSQL_PASSWORD", "")
    MYSQL_DB = os.environ.get("MYSQL_DB", "crawlo_catalog")
    MYSQL_TABLE = "catalog_items"
    MYSQL_USE_BATCH = True
    MYSQL_BATCH_SIZE = 100

# ── 输出文件（JSONL 管道使用）──
CATALOG_OUTPUT_PATH = os.environ.get(
    "CATALOG_OUTPUT_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "output", "catalog.jsonl"),
)

# ── 监控 ──
EXTENSIONS = [
    "crawlo.extensions.HealthCheckExtension",
    "crawlo.extensions.LogStats",
]
STATS_DUMP = True
HEALTH_CHECK_INTERVAL = 60

# ── 日志 ──
LOG_LEVEL = "INFO"
# 固定日志文件名（按天轮转，保留 LOG_FILE_BACKUP_COUNT 份），便于日志采集与排查。
# 如需每次启动独立文件，可改为带时间戳：f'logs/real_world_catalog_{timestamp}.log'
LOG_FILE = "logs/real_world_catalog.log"
LOG_FILE_WHEN = "midnight"  # 轮转周期：每天 0 点（可改 S/M/H/D）
LOG_FILE_BACKUP_COUNT = 7  # 保留 7 份轮转文件
LOG_FILE_UTF8_BACKUP = True  # 日志与轮转备份统一 UTF-8（中文不乱码）
# 分布式模式：日志文件名自动追加 worker_id（多 Worker 各自独立日志）。
# 切换 CrawloConfig.distributed() 即自动开启，无需手动设置；如需关闭：
# LOG_FILE_WORKER_ID = False
LOG_ENCODING = "utf-8"

# ── 通知（可选，配置后启用）──
# NOTIFICATION_ENABLED = True
# NOTIFICATION_CHANNELS = ["dingtalk"]
# DINGTALK_WEBHOOK = "https://oapi.dingtalk.com/robot/send?access_token=xxx"
