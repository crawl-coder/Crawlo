# -*- coding: UTF-8 -*-
"""
ofweek_distributed 项目配置文件（分布式版）
=============================
基于 Crawlo 框架的分布式爬虫项目配置。
适合大规模数据采集和多节点部署。

此配置使用 CrawloConfig.distributed() 工厂方法创建分布式模式配置，
支持多节点协同工作，适用于大规模数据采集任务。
"""

import os

from crawlo.core.config import CrawloConfig

# 使用分布式模式配置工厂创建配置。
# Redis 连接参数必须作为参数传给 distributed()：它会写出 REDIS_HOST / REDIS_PORT / REDIS_URL 等键，
# 写在 globals().update(...) 之前的 REDIS_* 会被覆盖（未传时为 127.0.0.1:6379）。
config = CrawloConfig.distributed(
    project_name='ofweek_distributed',
    concurrency=8,  # 分布式模式下并发数（每个 worker）
    download_delay=1.0,  # 请求间隔（秒）
    redis_host='127.0.0.1',  # Redis 主机地址
    redis_port=6379,  # Redis 端口
    redis_password=os.environ.get('REDIS_PASSWORD', ''),  # Redis 密码（读环境变量）
    redis_username='',  # Redis 用户名（Redis 6.0+ ACL）
    redis_db=0,  # Redis 数据库编号
)

# 将配置转换为当前模块的全局变量
globals().update(config.to_dict())

# =================================== 爬虫配置 ===================================

# 爬虫模块配置
SPIDER_MODULES = ['ofweek_distributed.spiders']

# 默认请求头
# DEFAULT_REQUEST_HEADERS = {}

# 允许的域名
# ALLOWED_DOMAINS = []

# 数据管道
# 如需添加自定义管道，请取消注释并添加
PIPELINES = {
    'crawlo.pipelines.MySQLPipeline': 500,
    'crawlo.pipelines.ConsolePipeline': 300,
}

# =================================== 系统配置 ===================================

# 扩展组件
# 如需添加自定义扩展，请取消注释并添加
# EXTENSIONS = [
#     # 'ofweek_distributed.extensions.CustomExtension',  # 用户自定义扩展示例
# ]

# 中间件
# 如需添加自定义中间件，请取消注释并添加
# MIDDLEWARES = {
#     # 'ofweek_distributed.middlewares.CustomMiddleware': 50,  # 用户自定义中间件示例
# }

# 日志配置
LOG_LEVEL = 'INFO'
# 固定日志文件名（按天轮转，保留 LOG_FILE_BACKUP_COUNT 份），便于日志采集与排查。
# 分布式模式：日志文件名自动追加 worker_id（多 Worker 各自独立日志），
# 切换 CrawloConfig.distributed() 即自动开启，无需手动设置；如需关闭：
# LOG_FILE_WORKER_ID = False
LOG_FILE = 'logs/ofweek_distributed.log'
LOG_FILE_WHEN = 'midnight'  # 轮转周期：每天 0 点（可改 S/M/H/D）
LOG_FILE_BACKUP_COUNT = 7  # 保留 7 份轮转文件
LOG_FILE_UTF8_BACKUP = True  # 日志与轮转备份统一 UTF-8（中文不乱码）
LOG_ENCODING = 'utf-8'  # 明确指定日志文件编码（LOG_FILE_UTF8_BACKUP=True 时恒为 UTF-8）

# 输出配置
OUTPUT_DIR = 'output'

# =================================== 数据库配置 ===================================

# Redis 配置见文件开头的 CrawloConfig.distributed(redis_host=..., ...)，不要在这里重新赋值 REDIS_*

# MySQL配置（密码从环境变量 MYSQL_PASSWORD 读取；MySQL 8 认证方式见 examples/ofweek_standalone/schema.sql 头注释）
MYSQL_HOST = '127.0.0.1'
MYSQL_PORT = 3306
MYSQL_USER = 'crawlo'
MYSQL_PASSWORD = os.environ.get('MYSQL_PASSWORD', '')
MYSQL_DB = 'crawlo_deployer'
MYSQL_TABLE = 'ofweek_news'  # 表结构见 examples/ofweek_standalone/schema.sql（MySQLPipeline 不自动建表）
MYSQL_BATCH_SIZE = 100
MYSQL_USE_BATCH = True

# =================================== 代理配置 ===================================

# 简单代理（SimpleProxyMiddleware）
# 配置代理列表后中间件自动启用
# PROXY_LIST = ["http://proxy1:8080", "http://proxy2:8080"]

# 动态代理（ProxyMiddleware）
# 配置代理API URL后中间件自动启用
# PROXY_API_URL = "http://your-proxy-api.com/get-proxy"
