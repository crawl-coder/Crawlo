# -*- coding: UTF-8 -*-
"""
ofweek_standalone 项目配置文件
=============================
基于 Crawlo 框架的爬虫项目配置。

此配置使用 CrawloConfig.standalone() 工厂方法创建单机模式配置（内存队列 + 内存去重）。
下方的 REDIS_* 只供需要 Redis 的可选功能使用；若改用 CrawloConfig.auto() / distributed()，
Redis 连接参数要作为 redis_host= 等参数传给工厂方法，而不是写在后面。
"""

import os

from crawlo.core.config import CrawloConfig

# 使用单机模式配置工厂创建配置
config = CrawloConfig.standalone(
    project_name='ofweek_standalone',
    concurrency=12,  # 降低并发以便测试中断
    download_delay=1.0,  # 增加延时，方便测试检查点
)

# 将配置转换为当前模块的全局变量
locals().update(config.to_dict())

# =================================== 爬虫配置 ===================================

# 启用检查点（断点续爬）
CHECKPOINT_ENABLED = False
CHECKPOINT_DIR = '.checkpoints'  # 检查点存储目录
CHECKPOINT_SAVE_ON_SIGNAL = True  # Ctrl+C 时保存检查点（用于演示中断续爬）

# 队列容量（1800 页测试）：上限 + 种子水位（1.8 起只由这两项决定）
SEED_QUEUE_WATERMARK = 0.5  # 队列达到 上限 × 0.5 时暂停拉取种子
SCHEDULER_MAX_QUEUE_SIZE = 200  # 小队列让背压更明显
# 并发数（⚠️ 请在上方 CrawloConfig.standalone(concurrency=N) 中设置，不要在这里重新赋值）
# 如果需要临时改小，请修改上面 concurrency=12 的参数

DOWNLOADER = "crawlo.downloader.aiohttp_downloader.AioHttpDownloader"

# ===================================
# 日志 & 监控指标发布周期
# ===================================
LOG_INTERVAL = 60  # 日志 & gauge 发布周期（秒）
EVENTLOOP_LAG_SAMPLE_INTERVAL = 0.5
EVENTLOOP_LAG_PUBLISH_INTERVAL = 2

# 爬虫模块配置
SPIDER_MODULES = ['ofweek_standalone.spiders']

# 默认请求头
# DEFAULT_REQUEST_HEADERS = {}

# 允许的域名
# ALLOWED_DOMAINS = []

# 数据管道
# 如需添加自定义管道，请取消注释并添加
PIPELINES = [
    'crawlo.pipelines.MySQLPipeline',
]

# =================================== 系统配置 ===================================

# 扩展组件
# 如需添加自定义扩展，请取消注释并添加
# EXTENSIONS = [
#     # 'ofweek_standalone.extensions.CustomExtension',  # 用户自定义扩展示例
# ]

# 中间件
# 如需添加自定义中间件，请取消注释并添加
# MIDDLEWARES = {
#     # 'crawlo.middleware.proxy.ProxyMiddleware': 50,
#     'ofweek_standalone.middlewares.OfweekStandaloneMiddleware': 40,  # 用户自定义中间件示例
# }

LOG_LEVEL = 'INFO'
# 固定日志文件名（按天轮转，保留 LOG_FILE_BACKUP_COUNT 份），便于日志采集与排查。
# 如需每次启动独立文件，可改为带时间戳：f'logs/{{project_name}}_{{timestamp}}.log'
LOG_FILE = 'logs/ofweek_standalone.log'
LOG_FILE_WHEN = 'midnight'  # 轮转周期：每天 0 点（可改 S/M/H/D）
LOG_FILE_BACKUP_COUNT = 7  # 保留 7 份轮转文件
# 分布式模式：日志文件名自动追加 worker_id（多 Worker 各自独立日志）。
# 切换 CrawloConfig.distributed() 即自动开启，无需手动设置；如需关闭取消注释设为 False：
# LOG_FILE_WORKER_ID = False
LOG_ENCODING = 'utf-8'


# 输出配置
OUTPUT_DIR = 'output'

# =================================== 数据库配置 ===================================

# Redis配置
REDIS_HOST = '127.0.0.1'
REDIS_PORT = 6379
REDIS_PASSWORD = ''
REDIS_DB = 0


# MySQL配置（密码从环境变量 MYSQL_PASSWORD 读取；MySQL 8 认证方式见 ../schema.sql 头注释）
MYSQL_HOST = '127.0.0.1'
MYSQL_PORT = 3306
MYSQL_USER = 'crawlo'
MYSQL_PASSWORD = os.environ.get('MYSQL_PASSWORD', 'crawlo123')
MYSQL_DB = 'crawlo_deployer'

MYSQL_TABLE = 'ofweek_news'  # 表结构见 examples/ofweek_standalone/schema.sql（MySQLPipeline 不自动建表）
MYSQL_BATCH_SIZE = 10  # 优化：增加批量大小以减少批量操作次数
MYSQL_USE_BATCH = True  # 是否启用批量插入
MYSQL_EXECUTE_TIMEOUT = 120  # 优化：SQL执行超时时间（秒），增加到2分钟

# MySQL SQL生成行为控制配置
MYSQL_AUTO_UPDATE = True  # 是否使用 REPLACE INTO（完全覆盖已存在记录）
MYSQL_INSERT_IGNORE = False  # 是否使用 INSERT IGNORE（忽略重复数据）
MYSQL_UPDATE_COLUMNS = ()  # 冲突时需更新的列名；指定后 MYSQL_AUTO_UPDATE 失效

# MongoDB配置
# MONGO_URI = 'mongodb://localhost:27017'
# MONGO_DATABASE = 'ofweek_standalone_db'
# MONGO_COLLECTION = 'ofweek_standalone_items'
# MONGO_MAX_POOL_SIZE = 200
# MONGO_MIN_POOL_SIZE = 20
# MONGO_BATCH_SIZE = 100  # 批量插入条数
# MONGO_USE_BATCH = False  # 是否启用批量插入

# =================================== 代理配置 ===================================

# 简单代理（SimpleProxyMiddleware）
# 配置代理列表后中间件自动启用
# PROXY_LIST = ["http://proxy1:8080", "http://proxy2:8080"]
# 动态代理（ProxyMiddleware）
# 配置代理API URL后中间件自动启用
# PROXY_API_URL = "http://your-proxy-api.com/get-proxy"

# =================================== 定时任务配置 ===================================

# 启用定时任务 - 用于测试
CRON_ENABLED = True


# 定时任务配置
CRON_JOBS = [
    {
        'spider': 'of_week',  # 爬虫名称（对应spider的name属性）
        'cron': '*/2 * * * *',  # 每2分钟执行一次
        'enabled': True,  # 任务启用状态
        'priority': 10,  # 任务优先级
        'max_retries': 3,  # 最大重试次数
        'retry_delay': 60,  # 重试延迟（秒）
        'args': {},  # 传递给爬虫的参数
    },
    {
        'spider': 'of_week_adaptive',  # 使用自适应元素追踪的爬虫
        'cron': '0 9 * * *',  # 每天上午9点执行一次
        'enabled': True,  # 任务启用状态
        'priority': 15,  # 任务优先级（比原爬虫低）
        'max_retries': 3,  # 最大重试次数
        'retry_delay': 120,  # 重试延迟（秒）
        'args': {},  # 传递给爬虫的参数
    },
    # {
    #     'spider': 'of_week2',           # 爬虫名称
    #     'cron': '*/30 * * * *',       # 每30分钟执行一次
    #     'enabled': True,              # 任务启用状态
    #     'priority': 15,               # 任务优先级
    #     'max_retries': 3,             # 最大重试次数
    #     'retry_delay': 60,            # 重试延迟（秒）
    #     'args': {},                   # 传递给爬虫的参数
    # },
    # {
    #     'spider': 'of_week',           # 爬虫名称
    #     'cron': '0 2 * * *',         # 每天凌晨2点执行
    #     'enabled': True,              # 任务启用状态
    #     'args': {'daily': True},      # 传递给爬虫的参数
    #     'priority': 20,               # 任务优先级
    #     'max_retries': 2,             # 最大重试次数
    #     'retry_delay': 120            # 重试延迟（秒）
    # }
]


# =================================== 通知系统配置 ===================================
# Crawlo 通知系统配置。Webhook / 加签密钥属于凭据，不要写进代码仓库：
# 从环境变量读取，未配置 DINGTALK_WEBHOOK 时不启用通知。

# 钉钉通知配置
DINGTALK_WEBHOOK = os.environ.get('DINGTALK_WEBHOOK', '')  # 钉钉机器人 Webhook 地址
DINGTALK_SECRET = os.environ.get('DINGTALK_SECRET', '')  # 钉钉机器人密钥（用于加签）
DINGTALK_KEYWORDS = ["爬虫"]  # 钉钉机器人关键词（用于通过关键词验证）
DINGTALK_AT_MOBILES = []  # 需要@的手机号列表，如 ["138xxxxxxxx"]
DINGTALK_IS_AT_ALL = False  # 是否@所有人（默认False）

# 启用通知系统（配置了 Webhook 才启用）
NOTIFICATION_ENABLED = bool(DINGTALK_WEBHOOK)
NOTIFICATION_CHANNELS = ['dingtalk']  # 启用的通知渠道列表

# 通知系统高级配置
NOTIFICATION_RETRY_ENABLED = True  # 启用通知发送失败重试
NOTIFICATION_RETRY_TIMES = 3  # 通知发送失败重试次数
NOTIFICATION_RETRY_DELAY = 5  # 通知发送失败重试延迟（秒）
NOTIFICATION_TIMEOUT = 30  # 通知发送超时时间（秒）
