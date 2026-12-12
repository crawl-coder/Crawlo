# -*- coding:UTF-8 -*-
"""
默认配置文件
包含 Crawlo 框架的所有默认设置项

本文件由 scripts/gen_default_settings.py 根据 crawlo/settings/schema.py 生成，请勿手工编辑。
修改默认值、说明或分组请改 schema.py，再运行 ``python scripts/gen_default_settings.py``
（tests/arch/test_settings_schema.py 校验二者一致）。
"""

from crawlo.settings.schema import (
    brotli_available,
    default_request_headers,
    env_default,
    framework_version,
)

# #############################################################################
# 1. 框架基础配置
# #############################################################################

PROJECT_NAME: str = env_default('CRAWLO_PROJECT_NAME', 'crawlo')  # 项目名称
VERSION: str = framework_version()  # 框架版本号
# 运行模式：standalone | distributed | auto
RUN_MODE: str = env_default('CRAWLO_MODE', 'standalone')
CONCURRENCY: int = env_default('CRAWLO_CONCURRENCY', 8)  # 并发请求数
MAX_RUNNING_SPIDERS = 3  # 最多同时运行的爬虫数

# ---------------------------------------------------------------------------#
# 爬虫模块
# ---------------------------------------------------------------------------#

SPIDER_MODULES = []  # 爬虫模块列表
SPIDER_LOADER_WARN_ONLY = False  # 爬虫加载器是否只警告不报错

# ---------------------------------------------------------------------------#
# 默认下载器
# ---------------------------------------------------------------------------#

DOWNLOADER = 'crawlo.downloader.HybridDownloader'  # 默认使用混合下载器


# #############################################################################
# 2. 调度器与队列配置
# #############################################################################

# ---------------------------------------------------------------------------#
# 下载延迟
# ---------------------------------------------------------------------------#

DOWNLOAD_DELAY = 0.5  # 请求延迟（秒）
RANDOMNESS = True  # 是否启用随机延迟
RANDOM_RANGE = [0.5, 1.5]  # 随机延迟范围因子

# ---------------------------------------------------------------------------#
# 深度优先级
# ---------------------------------------------------------------------------#

# 正数: 深度越深优先级越小 → 深度优先（详情页优先出队）
# 负数: 深度越深优先级越大 → 广度优先（列表页优先出队）
# 0:    不按深度调整优先级
DEPTH_PRIORITY = 1  # 深度优先级调整系数

# ---------------------------------------------------------------------------#
# 2.1 队列大小
# ---------------------------------------------------------------------------#

SCHEDULER_MAX_QUEUE_SIZE = 50000  # 调度器队列最大大小（向后兼容，将被下面特定配置覆盖）
MEMORY_SCHEDULER_MAX_QUEUE_SIZE = 50000  # 内存队列最大大小（单机模式）
REDIS_SCHEDULER_MAX_QUEUE_SIZE = 100000  # Redis 队列最大大小（分布式模式）

# ---------------------------------------------------------------------------#
# 2.2 背压控制
# ---------------------------------------------------------------------------#

# 策略选项: queue_size（推荐）| adaptive（实验性）| composite（高级）
BACKPRESSURE_STRATEGY = 'queue_size'  # 背压策略
BACKPRESSURE_ENABLED = True  # 背压总开关（False = 简化模式，跳过智能计算器与策略延迟）
BACKPRESSURE_CHECK_INTERVAL = 0.1  # 背压检查间隔（秒）
ADAPTIVE_BACKPRESSURE_ENABLED = False  # 自适应背压（实验性）

# 内存队列背压（单机小规模，纳秒级访问）
MEMORY_BACKPRESSURE_RATIO = 0.5  # 触发阈值
MEMORY_BACKPRESSURE_DELAY_BASE = 0.5  # 基础延迟（秒）
MEMORY_BACKPRESSURE_DELAY_MAX = 5.0  # 最大延迟（秒）
MEMORY_BACKPRESSURE_WARNING_THRESHOLD = 0.4  # 警告阈值
MEMORY_BACKPRESSURE_CRITICAL_THRESHOLD = 0.7  # 危险阈值

# Redis 队列背压（分布式大规模，毫秒级网络延迟）
REDIS_BACKPRESSURE_RATIO = 0.6  # 触发阈值
REDIS_BACKPRESSURE_DELAY_BASE = 0.5  # 基础延迟（秒）
REDIS_BACKPRESSURE_DELAY_MAX = 5.0  # 最大延迟（秒）
REDIS_BACKPRESSURE_WARNING_THRESHOLD = 0.5  # 警告阈值
REDIS_BACKPRESSURE_CRITICAL_THRESHOLD = 0.8  # 危险阈值

# 向后兼容的旧配置（将被队列类型特定配置覆盖）
BACKPRESSURE_RATIO = 0.75
BACKPRESSURE_DELAY_BASE = 0.2
BACKPRESSURE_DELAY_MAX = 3.0
BACKPRESSURE_WARNING_THRESHOLD = 0.7
BACKPRESSURE_CRITICAL_THRESHOLD = 0.9

# ---------------------------------------------------------------------------#
# 2.2.1 入队阻塞策略（背压双层合并）
# ---------------------------------------------------------------------------#

#   QueueManager.put 队列满时阻塞等待，超时抛 QueueFullTimeout。
#   Scheduler.enqueue_request 按 ENQUEUE_FULL_POLICY 决策：
#     - block            : 无限等待直到有空位（受 ENQUEUE_BLOCK_TIMEOUT 上限约束）
#     - drop_with_counter: 超时丢弃并递增 scheduler/enqueue_dropped_count（默认，与旧行为一致）
#     - raise            : 超时抛 QueueFullTimeout 给上层

ENQUEUE_FULL_POLICY = 'drop_with_counter'  # 入队满策略
ENQUEUE_BLOCK_TIMEOUT = None  # 阻塞等待上限（秒），None=无限（仅 block 策略读取）
# drop_with_counter/raise 策略的等待超时（秒，默认 50s 匹配旧行为 100×0.5s）
ENQUEUE_DROP_TIMEOUT = 50.0
# block 模式下既无入队也无出队的停滞告警阈值（秒）
ENQUEUE_BLOCK_STALL_ALERT_SECONDS = 120

# 请求生成控制
REQUEST_GENERATION_BATCH_SIZE = 10  # 请求生成批处理大小
REQUEST_GENERATION_INTERVAL = 0.01  # 请求生成间隔（秒）
ENABLE_CONTROLLED_REQUEST_GENERATION = False  # 是否启用受控请求生成

# ---------------------------------------------------------------------------#
# 2.3 队列类型
# ---------------------------------------------------------------------------#

QUEUE_TYPE = 'auto'  # 队列类型：memory | redis | redis_stream | auto
QUEUE_MAX_RETRIES = 3  # 队列操作最大重试次数
QUEUE_TIMEOUT = 300  # 队列操作超时时间（秒）

# 安全修复：Redis 队列不再支持 pickle 反序列化，避免共享 Redis 被写入恶意数据时 RCE
# 可选格式为 msgpack（默认）与 json；显式设置 pickle 会被归一化为 msgpack
QUEUE_SERIALIZATION_FORMAT = 'msgpack'  # 序列化格式：msgpack（默认）| json

# 请求 dict 格式（HTTP-04）：'v2'（默认：二进制 body、errback 可恢复）| 'v1'（1.7 格式）。
# 从 1.7 滚动升级分布式集群时先设为 'v1'，全部 worker 升级后再改回 'v2'；读取两种格式都支持
QUEUE_SERIALIZATION_COMPAT = 'v2'

# Stream 配置（仅 QUEUE_TYPE='redis_stream' 时生效）
STREAM_MAX_LENGTH = 100000  # Stream 最大长度（近似修剪）
STREAM_CONSUMER_IDLE_TIMEOUT = 90000  # ms，任务超时未 ACK 可被回收（1.5 min）
# 最大投递次数（超过进死信，网络抖动时避免过早判定失败）
STREAM_DELIVERY_COUNT_LIMIT = 5
STREAM_BLOCK_TIMEOUT = 5000  # ms，XREADGROUP 阻塞超时
STREAM_COMPACT = True  # 精简序列化（仅存储非空字段，节省内存）
# Stream 序列化格式（默认 json，使 redis-cli 可读）
STREAM_SERIALIZATION_FORMAT = 'json'
# 双 Stream 优先级支持（True: 独立高优 Stream, False: 单 Stream FIFO）
STREAM_PRIORITY_ENABLED = True

# Sentinel 高可用配置
# 优先级：REDIS_SENTINEL_URLS 非空 → 走 Sentinel 模式，忽略 REDIS_HOST/REDIS_PORT
#          REDIS_SENTINEL_URLS 为空 → 走直连模式，使用 REDIS_HOST/REDIS_PORT
# Sentinel 地址列表，如 ["redis://10.0.0.1:26379", "redis://10.0.0.2:26379"]
REDIS_SENTINEL_URLS = []
REDIS_SENTINEL_SERVICE = 'mymaster'  # Sentinel 监控的 Master 名称
REDIS_CLUSTER_ENABLED = False  # 是否使用 Redis Cluster（Stream 读取走轮询回退）
REDIS_CLUSTER_NODES = []  # Cluster 节点列表，如 ["10.0.0.1:7000", "10.0.0.2:7001"]

# 分布式 Worker 配置
DISTRIBUTED_WORKER_IDLE_TIMEOUT = 120  # 连续空闲 N 秒后退出（0 = 永不退出）
# 是否启用 Leader 协调退出（在所有 Worker 空闲时自动广播 shutdown）
DISTRIBUTED_COORDINATED_SHUTDOWN_ENABLED = True
# 任务完成后是否清理 Redis 运行数据（control:state、leader、无 pending 的 stream；dedup、registry 保留）
CLUSTER_CLEANUP_ON_SHUTDOWN = True
# 分布式主循环查询 control:state 的兜底间隔（秒）：暂停 / 恢复 / 停止由 pubsub 推送即时生效，这里只防漏收消息；0 = 每轮主循环都查询（1.7 行为）
CLUSTER_CONTROL_POLL_INTERVAL = 5.0
# 启动时若检测到 control:state = shutdown 且 registry 为空（集群已停止），自动重置为 running，避免上次异常退出导致 Worker 启动即退出
CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START = True

# 分布式 idle 主动 XCLAIM 扫描配置（双层回收的主动层）
# 被动层：FailoverManager 心跳检测崩溃 Worker → 批量回收（30s+ 延迟）
# 主动层：idle Worker 累计 idle 时间达到阈值后扫描 stale pending → 重新入队
DISTRIBUTED_IDLE_XCLAIM_SCAN_INTERVAL = 15  # 累计 idle 多少秒后触发一次扫描（秒）
DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE = 120  # pending 消息 idle 超过多少秒视为 stale（秒）
DISTRIBUTED_IDLE_XCLAIM_BATCH = 200  # 每次扫描每个 Stream 最多回收的消息数

# 集群配置
CLUSTER_HEARTBEAT_INTERVAL = 15  # 心跳间隔（秒）
CLUSTER_WORKER_TIMEOUT = 90  # Worker 超时（秒）
CLUSTER_AUTO_DEREGISTER = True  # 崩溃后自动注销
# 故障检测间隔（秒），更短间隔使死 Worker 更快被发现
CLUSTER_FAILOVER_CHECK_INTERVAL = 15
CLUSTER_FAILOVER_LOCK_TIMEOUT = 30  # 故障检测锁超时（秒）
CLUSTER_GRACEFUL_SHUTDOWN_TIMEOUT = 30  # 优雅关闭等待在途任务 drain 超时（秒）

# 分布式锁配置
DISTRIBUTED_LOCK_TIMEOUT = 30  # 分布式锁默认超时（秒）
DISTRIBUTED_LOCK_RETRY_COUNT = 3  # 获取锁失败重试次数
DISTRIBUTED_LOCK_RETRY_DELAY = 0.5  # 获取锁重试间隔（秒）

# 进度聚合
PROGRESS_REPORT_INTERVAL = 10  # 进度上报间隔（秒）

# 分布式限流
# 是否启用分布式全局限速（Redis 令牌桶，所有 worker 共享域名配额；需新运行时，CLU-07）
DISTRIBUTED_RATE_LIMIT_ENABLED = False
DISTRIBUTED_RATE_LIMIT_DEFAULT_RATE = 0  # 默认速率（0=不限，单位：req/s）
DISTRIBUTED_RATE_LIMIT_CAPACITY = 10  # 令牌桶容量（允许突发）

# 动态配置
DYNAMIC_CONFIG_ENABLED = False  # 是否启用动态配置


# #############################################################################
# 3. 下载器配置
# #############################################################################

# ---------------------------------------------------------------------------#
# 3.1 协议下载器通用配置
# ---------------------------------------------------------------------------#

DOWNLOAD_TIMEOUT = 15  # 下载超时时间（秒）

# HTTP/2（DL-12）：True 时 HybridDownloader 把协议请求路由到支持 HTTP/2 的下载器
# （HYBRID_HTTP2_DOWNLOADERS 中第一个可用的：httpx 需 pip install 'httpx[http2]'，其次 curl_cffi），
# 没有可用实现时启动报错；单个请求可用 meta['http2']=True / False 覆盖。默认 aiohttp 只支持 HTTP/1.1
DOWNLOAD_HTTP2 = False
HYBRID_HTTP2_DOWNLOADERS = ['httpx', 'curl_cffi']
VERIFY_SSL = True  # 是否验证 SSL 证书
CONNECTION_POOL_LIMIT = 100  # 连接池大小限制
CONNECTION_POOL_LIMIT_PER_HOST = 20  # 每个主机的连接池大小限制
DOWNLOAD_MAXSIZE = 10485760  # 最大下载大小（字节）
DOWNLOAD_STATS = True  # 是否启用下载统计
DOWNLOAD_RETRY_TIMES = 3  # 下载重试次数

# ---------------------------------------------------------------------------#
# 3.2 重试配置
# ---------------------------------------------------------------------------#

MAX_RETRY_TIMES = 3  # 最大重试次数

# 重试方式（MW-04）：'inline'（1.8 默认）在原任务内退避后重新下载；'requeue' 写入 _not_before 后
# 以 dont_filter=True 重新入队，RETRY_PRIORITY 生效、退避期间不占并发槽（需新运行时 LEGACY_ENGINE=False；
# 现有引擎下告警并按 inline 执行）。2.0 默认 'requeue'
RETRY_QUEUE_MODE = 'inline'
# 重试优先级调整（作用于用户优先级：负数=降低）；只在 RETRY_QUEUE_MODE='requeue' 时被队列消费
RETRY_PRIORITY = -100
RETRY_HTTP_CODES = [500, 502, 503, 504, 408, 429]  # 需要重试的 HTTP 状态码
IGNORE_HTTP_CODES = [400, 401, 403, 404, 410]  # 不需要重试的 HTTP 状态码
RETRY_EXCEPTIONS = []  # 额外的自定义重试异常类型列表

# ---------------------------------------------------------------------------#
# 3.3 协议下载器特有配置
# ---------------------------------------------------------------------------#

# AioHttp 下载器
AIOHTTP_AUTO_DECOMPRESS = True  # 是否自动解压响应

# Curl-Cffi 下载器（TLS 指纹模拟，可绕过部分 Cloudflare 检测）
CURL_BROWSER_TYPE = 'chrome'  # chrome | edge | safari | firefox
CURL_BROWSER_VERSION_MAP = {
    'chrome': 'chrome136',  # chrome99, chrome100, ..., chrome136
    'edge': 'edge101',  # edge99, edge101
    'safari': 'safari184',  # safari154, safari155, ..., safari184
    'firefox': 'firefox135',  # firefox110, firefox117, ..., firefox135
}

# ---------------------------------------------------------------------------#
# 3.4 混合下载器（HybridDownloader）
# ---------------------------------------------------------------------------#

# 检测优先级：请求标记 > URL 模式 > 域名配置 > 文件扩展名 > 默认
# 默认协议下载器（1.7.5 起 aiohttp；可设 "httpx" 切回，httpx 支持 HTTP/2）
HYBRID_DEFAULT_PROTOCOL_DOWNLOADER = 'aiohttp'
# 默认动态下载器（1.8 起为 playwright，属 render extra；此前为 cloakbrowser）
HYBRID_DEFAULT_DYNAMIC_DOWNLOADER = 'playwright'
HYBRID_VERBOSE_LOGGING = False  # 是否启用详细日志

# 以下 4 个路由键已弃用（MW-06）：作为 DYNAMIC_RENDER_URL_PATTERNS / DYNAMIC_RENDER_STATIC_PATTERNS /
# DYNAMIC_RENDER_DOMAINS / DYNAMIC_RENDER_STATIC_DOMAINS 的别名合并，设置时警告；计划 2.0 删除
HYBRID_DYNAMIC_URL_PATTERNS = []
HYBRID_PROTOCOL_URL_PATTERNS = []
HYBRID_DYNAMIC_DOMAINS = []
HYBRID_PROTOCOL_DOMAINS = []

# ---------------------------------------------------------------------------#
# 3.4.1 浏览器下载器通用配置
# ---------------------------------------------------------------------------#

# 适用于 Playwright / Camoufox / CloakBrowser / DrissionPage
# 读取优先级：{PREFIX}_{KEY} > BROWSER_{KEY} > 硬编码默认值
# 各下载器可通过自身前缀参数覆盖通用配置（如 CLOAKBROWSER_HEADLESS 覆盖 BROWSER_HEADLESS）

BROWSER_HEADLESS = True  # 无头模式
BROWSER_TIMEOUT = 30000  # 超时时间（毫秒）
BROWSER_LOAD_TIMEOUT = 10000  # 页面加载超时（毫秒）
BROWSER_VIEWPORT_WIDTH = 1280  # 视口宽度
BROWSER_VIEWPORT_HEIGHT = 720  # 视口高度
BROWSER_MAX_PAGES = 10  # 单浏览器最大页面数
CLOAKBROWSER_PROXY = None  # 浏览器下载器代理（CloakBrowser/Camoufox/Playwright）
BROWSER_BLOCK_RESOURCES = ['image', 'font', 'media']  # 屏蔽的资源类型
BROWSER_AUTO_SCROLL = False  # 是否自动滚动加载更多内容
BROWSER_SCROLL_DELAY = 500  # 滚动延迟（毫秒）
# 等待策略：auto | networkidle | domcontentloaded | element
BROWSER_WAIT_STRATEGY = 'auto'
BROWSER_WAIT_TIMEOUT = 10000  # 智能等待超时时间（毫秒）
BROWSER_WAIT_FOR_ELEMENT = None  # 等待特定元素选择器
BROWSER_STEALTH_LEVEL = 'basic'  # 反检测级别：none | basic | advanced
BROWSER_HUMANIZE = False  # 是否启用拟人化行为模拟

# ---------------------------------------------------------------------------#
# 3.5 Playwright 下载器
# ---------------------------------------------------------------------------#

# 通用参数由 BROWSER_* 统一提供，以下仅保留 Playwright 特有参数

PLAYWRIGHT_BROWSER_TYPE = 'chromium'  # 浏览器类型：chromium | firefox | webkit
PLAYWRIGHT_SINGLE_BROWSER_MODE = True  # 单浏览器多标签页模式
PLAYWRIGHT_BLOCK_ADS = True  # 是否屏蔽广告
PLAYWRIGHT_SCROLL_COUNT = 3  # 滚动次数

# 高级反检测
PLAYWRIGHT_BLOCK_WEBRTC = False  # 是否阻止 WebRTC 泄露本地 IP
PLAYWRIGHT_HIDE_CANVAS = False  # 是否为 Canvas 添加随机噪声
PLAYWRIGHT_ALLOW_WEBGL = True  # 是否启用 WebGL
PLAYWRIGHT_REAL_CHROME = False  # 是否使用本地 Chrome 浏览器
PLAYWRIGHT_GOOGLE_REFERER = True  # 是否自动添加 Google Referer
PLAYWRIGHT_IGNORE_HTTPS_ERRORS = True  # 是否忽略 HTTPS 错误

# ---------------------------------------------------------------------------#
# 3.6 DrissionPage 下载器
# ---------------------------------------------------------------------------#

# 通用参数由 BROWSER_* 统一提供，框架自动完成毫秒→秒转换

DRISSIONPAGE_BROWSER_PATH = None  # 浏览器路径
DRISSIONPAGE_USER_DATA_PATH = None  # 用户数据目录
DRISSIONPAGE_LOAD_IMAGES = True  # 是否加载图片

# ---------------------------------------------------------------------------#
# 3.7 Camoufox 隐身浏览器
# ---------------------------------------------------------------------------#

# 基于 Firefox，内置 Cloudflare 绕过能力
# 安装：pip install camoufox
# 通用参数由 BROWSER_* 统一提供

CAMOUFOX_SOLVE_CLOUDFLARE = True  # 自动解决 Cloudflare Turnstile（核心能力）
CAMOUFOX_HUMANIZE = True  # 默认开启拟人化（覆盖 BROWSER_HUMANIZE=False）

# ---------------------------------------------------------------------------#
# 3.8 CloakBrowser 隐身浏览器
# ---------------------------------------------------------------------------#

# 源码级修补的 Chromium（57 项 C++ 补丁），内置全链路指纹伪造
# 安装：pip install cloakbrowser[geoip]
# 通用参数由 BROWSER_* 统一提供

# 特有配置
CLOAKBROWSER_HUMAN_PRESET = 'default'  # humanize 预设：default | fast | slow
CLOAKBROWSER_HUMAN_CONFIG = None  # humanize 自定义配置（dict，覆盖 preset）
CLOAKBROWSER_GEOIP = False  # 是否启用 GeoIP 自动时区匹配
CLOAKBROWSER_TIMEZONE = None  # 手动设置时区（如 "Asia/Shanghai"）
CLOAKBROWSER_LOCALE = None  # 手动设置语言环境（如 "zh-CN"）
CLOAKBROWSER_BACKEND = 'playwright'  # 后端引擎
CLOAKBROWSER_STEALTH_ARGS = True  # 是否启用隐身启动参数
CLOAKBROWSER_FINGERPRINT = None  # 指纹种子（整数，相同种子生成相同指纹）
CLOAKBROWSER_FINGERPRINT_PLATFORM = None  # 指纹平台：windows | mac | linux
CLOAKBROWSER_ARGS = []  # 额外浏览器启动参数

# 持久化配置
CLOAKBROWSER_PERSISTENT_CONTEXT = False  # 是否使用持久化上下文模式
CLOAKBROWSER_USER_DATA_DIR = None  # 持久化上下文的用户数据目录


# #############################################################################
# 4. 中间件配置
# #############################################################################

# 优先级规则（实际执行序，与洋葱层次一致）：数值越大，请求阶段越先执行；数值越小，响应阶段越先执行
MIDDLEWARES = {
    # ===== 请求预处理阶段 =====
    'crawlo.middleware.RequestIgnoreMiddleware': 100,
    'crawlo.middleware.DownloadDelayMiddleware': 200,
    'crawlo.middleware.DefaultHeaderMiddleware': 300,
    'crawlo.middleware.DynamicRenderMiddleware': 350,
    'crawlo.middleware.CloudflareBypassMiddleware': 355,
    'crawlo.middleware.OffsiteMiddleware': 400,
    # ===== 响应处理阶段 =====
    # ⚠ 响应阶段按优先级【升序】执行（数值小者先处理响应）。以下三者的相对顺序是功能互锁：
    #   Retry(600) 必须先于 ResponseCode(650) / ResponseFilter(700)——
    #   可重试状态码（502/503 等）需先被 Retry 截获转重试，
    #   否则会被"默认仅放行 2xx"的 ResponseFilter 直接丢弃、重试机制失效。
    #   调整前先阅读 tests/arch/test_middleware_order_contract.py 与 docs/concepts/middleware-chain.md。
    'crawlo.middleware.RetryMiddleware': 600,
    'crawlo.middleware.ResponseCodeMiddleware': 650,
    'crawlo.middleware.ResponseFilterMiddleware': 700,
}  # 下载中间件 {路径: 优先级}（也可写成路径列表）


# #############################################################################
# 5. 管道配置
# #############################################################################

# 数据管道 {路径: 优先级}（也可写成路径列表）
PIPELINES = {'crawlo.pipelines.ConsolePipeline': 100}


# #############################################################################
# 6. 数据存储配置
# #############################################################################

# ---------------------------------------------------------------------------#
# 6.1 Redis
# ---------------------------------------------------------------------------#

# 键命名规范：
#   crawlo:{PROJECT_NAME}:filter:fingerprint  — 请求去重
#   crawlo:{PROJECT_NAME}:item:fingerprint    — 数据项去重
#   crawlo:{PROJECT_NAME}:queue:requests      — 请求队列
#   crawlo:{PROJECT_NAME}:queue:processing    — 处理中队列
#   crawlo:{PROJECT_NAME}:queue:failed        — 失败队列

REDIS_HOST = '127.0.0.1'  # Redis 主机地址
REDIS_PORT = 6379  # Redis 端口
REDIS_PASSWORD = ''  # Redis 密码  # nosec B105
REDIS_USER = ''  # Redis 用户名（Redis 6.0+ ACL）
REDIS_DB = 0  # Redis 数据库编号
REDIS_TTL = 0  # 指纹过期时间（0 = 永不过期）
REDIS_POOL_SHARED_MODE = False  # 连接池共享模式（True=共享单例）
DECODE_RESPONSES = True  # Redis 返回是否解码为字符串
FILTER_DEBUG = True  # 是否开启去重调试日志

# ---------------------------------------------------------------------------#
# 6.2 MySQL
# ---------------------------------------------------------------------------#

MYSQL_HOST = 'localhost'  # MySQL 主机地址
MYSQL_PORT = 3306  # MySQL 端口
MYSQL_USER = 'root'  # MySQL 用户名
MYSQL_PASSWORD = ''  # MySQL 密码  # nosec B105
MYSQL_DB = 'crawlo_db'  # 数据库名
MYSQL_TABLE = None  # 表名（默认 {spider_name}_items）

# 批量操作
MYSQL_BATCH_SIZE = 500  # 批量插入大小
MYSQL_USE_BATCH = True  # 是否启用批量插入
MYSQL_BATCH_TIMEOUT = 90  # 批量操作超时时间（秒）

# 冲突处理策略（三者互斥，按优先级生效）
MYSQL_UPDATE_COLUMNS = ()  # ON DUPLICATE KEY UPDATE
MYSQL_AUTO_UPDATE = False  # REPLACE INTO（完全覆盖）
MYSQL_INSERT_IGNORE = True  # INSERT IGNORE（忽略重复，最安全的默认行为）

# 连接池
MYSQL_POOL_MIN = 2  # 最小连接数
MYSQL_POOL_MAX = 30  # 最大连接数
MYSQL_POOL_SHARED_MODE = False  # 连接池共享模式
MYSQL_HEALTH_CHECK_INTERVAL = 300.0  # 连接池健康检查间隔（秒）
MYSQL_POOL_REPAIR_ATTEMPTS = 3  # 连接池修复尝试次数

# 执行重试
MYSQL_EXECUTE_MAX_RETRIES = 4  # SQL 执行最大重试次数
MYSQL_EXECUTE_RETRY_DELAY = 0.8  # 重试延迟系数

# 表检查
MYSQL_CHECK_TABLE_EXISTS = True  # 初始化时检查表存在性

# ---------------------------------------------------------------------------#
# 6.3 SQLite
# ---------------------------------------------------------------------------#

SQLITE_PATH = 'data'  # 数据库文件目录
SQLITE_DB = 'crawlo'  # 数据库文件名（不含 .db）
SQLITE_AUTO_UPDATE = False  # INSERT OR REPLACE（默认 INSERT OR IGNORE）
SQLITE_USE_TRANSACTION = False  # 默认关闭事务（SQLite 单写锁）
SQLITE_TABLE = None  # 表名（默认 {spider_name}_items）

# 通用配置（所有 SQL Pipeline 共享）
SQLITE_USE_BATCH = False  # 默认不启用批量
SQLITE_BATCH_SIZE = 100  # 批量大小
SQLITE_UPDATE_COLUMNS = ()  # 指定更新字段
SQLITE_INSERT_IGNORE = True  # INSERT OR IGNORE
SQLITE_EXECUTE_MAX_RETRIES = 3  # 重试次数
SQLITE_EXECUTE_RETRY_DELAY = 0.5  # 重试延迟

# ---------------------------------------------------------------------------#
# 6.4 PostgreSQL
# ---------------------------------------------------------------------------#

PG_HOST = '127.0.0.1'  # PostgreSQL 主机地址
PG_PORT = 5432  # PostgreSQL 端口
PG_USER = 'postgres'  # PostgreSQL 用户名
PG_PASSWORD = ''  # PostgreSQL 密码  # nosec B105
PG_DB = 'crawlo'  # 数据库名
PG_TABLE = None  # 表名（默认 {spider_name}_items）
PG_CONFLICT_COLUMNS = ()  # ON CONFLICT 冲突列（必需）
PG_USE_BATCH = False  # 默认不启用批量
PG_BATCH_SIZE = 100  # 批量大小
PG_UPDATE_COLUMNS = ()  # DO UPDATE SET 指定字段
PG_INSERT_IGNORE = False  # ON CONFLICT DO NOTHING
PG_AUTO_UPDATE = False  # 覆盖整行
PG_EXECUTE_MAX_RETRIES = 3  # 重试次数
PG_EXECUTE_RETRY_DELAY = 0.5  # 重试延迟
PG_USE_TRANSACTION = True  # 默认开启事务
PG_POOL_MIN = 2  # 最小连接数
PG_POOL_MAX = 10  # 最大连接数

# ---------------------------------------------------------------------------#
# 6.5 ClickHouse
# ---------------------------------------------------------------------------#

CLICKHOUSE_HOST = '127.0.0.1'  # ClickHouse 地址
CLICKHOUSE_PORT = 8123  # HTTP 端口
CLICKHOUSE_USER = 'default'  # 用户名
CLICKHOUSE_PASSWORD = ''  # 密码  # nosec B105
CLICKHOUSE_DB = 'crawlo'  # 数据库名
CLICKHOUSE_TABLE = None  # 表名（默认 {spider_name}_items）
CLICKHOUSE_USE_BATCH = True  # 默认启用批量
CLICKHOUSE_BATCH_SIZE = 10000  # 批量大小
CLICKHOUSE_EXECUTE_MAX_RETRIES = 3  # 重试次数
CLICKHOUSE_EXECUTE_RETRY_DELAY = 0.5  # 重试延迟
CLICKHOUSE_UPSERT_MODE = 'replacing'  # 'replacing' | 'collapsing' | 'insert_only'
CLICKHOUSE_FALLBACK_THRESHOLD = 10  # 降级阈值

# ---------------------------------------------------------------------------#
# 6.6 MongoDB
# ---------------------------------------------------------------------------#

MONGO_URI = 'mongodb://127.0.0.1:27017'  # MongoDB 连接字符串
MONGO_DB = 'crawlo_db'  # 数据库名
MONGO_COLLECTION = None  # 集合名（默认 {spider_name}）
MONGO_MAX_POOL_SIZE = 100  # 最大连接池大小
MONGO_MIN_POOL_SIZE = 10  # 最小连接池大小
MONGO_CONNECT_TIMEOUT_MS = 5000  # 连接超时（毫秒）
MONGO_SOCKET_TIMEOUT_MS = 30000  # Socket 超时（毫秒）
MONGO_USE_BATCH = False  # 默认不启用批量
MONGO_BATCH_SIZE = 100  # 批量大小
MONGO_EXECUTE_MAX_RETRIES = 3  # 重试次数
MONGO_EXECUTE_RETRY_DELAY = 0.5  # 重试延迟
MONGO_DEDUPLICATE_MODE = 'upsert'  # 'upsert'(覆盖) | 'insert'(跳过)
MONGO_FALLBACK_THRESHOLD = 10  # 降级阈值

# ---------------------------------------------------------------------------#
# 6.7 Elasticsearch
# ---------------------------------------------------------------------------#

ELASTICSEARCH_HOSTS = ['http://127.0.0.1:9200']  # ES 节点列表
ELASTICSEARCH_INDEX = None  # 索引名（默认 {spider_name}）
ELASTICSEARCH_TIMEOUT = 30  # 请求超时（秒）
ELASTICSEARCH_MAX_RETRIES = 3  # 最大重试次数
ELASTICSEARCH_USE_BATCH = True  # 默认启用批量
ELASTICSEARCH_BATCH_SIZE = 500  # 批量大小
ELASTICSEARCH_EXECUTE_MAX_RETRIES = 3  # 重试次数
ELASTICSEARCH_EXECUTE_RETRY_DELAY = 0.5  # 重试延迟
ELASTICSEARCH_FALLBACK_THRESHOLD = 10  # 降级阈值

# ---------------------------------------------------------------------------#
# 6.8 HBase
# ---------------------------------------------------------------------------#

HBASE_HOST = '127.0.0.1'  # Thrift 服务地址
HBASE_PORT = 9090  # Thrift 端口
HBASE_TABLE = None  # 表名（默认 {spider_name}_data）
HBASE_COLUMN_FAMILY = 'cf'  # 列族名
HBASE_TIMEOUT = 30000  # 连接超时（毫秒）
HBASE_USE_BATCH = True  # 默认启用批量
HBASE_BATCH_SIZE = 100  # 批量大小

# ---------------------------------------------------------------------------#
# 6.9 CSV
# ---------------------------------------------------------------------------#

CSV_DELIMITER = ','  # 分隔符
CSV_QUOTECHAR = '"'  # 引号字符
CSV_INCLUDE_HEADERS = True  # 是否写入表头
CSV_USE_BUFFER = False  # 是否启用批量缓冲（合并原 CsvBatchPipeline）
CSV_BATCH_SIZE = 100  # 批量缓冲大小

# ---------------------------------------------------------------------------#
# 6.10 JSON
# ---------------------------------------------------------------------------#

JSON_FILE = None  # JSON Lines 输出文件路径
JSON_ADD_METADATA = False  # 是否添加爬取元数据
JSON_ARRAY_FILE = None  # JSON Array 输出文件路径
JSON_ARRAY_MAX_ITEMS = 100000  # 内存限流阈值

# ---------------------------------------------------------------------------#
# 6.11 去重管道全局配置
# ---------------------------------------------------------------------------#

DEFAULT_DEDUP_PIPELINE = 'crawlo.pipelines.MemoryDedupPipeline'
FILTER_CLASS = 'crawlo.filters.MemoryFilter'
# 纳入请求去重指纹的 header 列表（默认空=不参与，与 Scrapy 一致）
DUPEFILTER_INCLUDE_HEADERS = []
DUPEFILTER_INCLUDE_META = []  # 纳入请求去重指纹的 meta key 列表（默认空=不参与）

# MemoryFileFilter 落盘策略（QUE-09）：'interval'（默认，最多每 1 秒 flush+fsync 一次）|
# 'always'（每条指纹 fsync，1.7 行为）| 'close'（只在关闭时 fsync）
FILTER_FSYNC = 'interval'

# MemoryFilter 达到 MEMORY_FILTER_MAX_CAPACITY 时：默认只告警、不删除指纹（避免重复抓取）；
# True 恢复 1.7 的随机淘汰（QUE-09，计划 2.0 删除）
LEGACY_MEMORY_FILTER_EVICT = False
BLOOM_FILTER_CAPACITY = 1000000  # Bloom 过滤器容量
BLOOM_FILTER_ERROR_RATE = 0.001  # Bloom 过滤器错误率

# MySQLDedupPipeline
REDIS_DEDUP_CLEANUP = False  # 关闭时是否清理 Redis 指纹
DB_DEDUP_TABLE = 'item_fingerprints'  # 去重表名
DB_HOST = 'localhost'  # 去重数据库地址
DB_PORT = 3306  # 去重数据库端口
DB_USER = 'root'  # 去重数据库用户
DB_PASSWORD = ''  # 去重数据库密码  # nosec B105
DB_NAME = 'crawlo'  # 去重数据库名


# #############################################################################
# 7. 网络配置
# #############################################################################

# ---------------------------------------------------------------------------#
# 7.1 请求头
# ---------------------------------------------------------------------------#

# 只有安装了 Brotli 解码库时才声明 br：否则站点返回 br 压缩内容时，aiohttp（默认协议下载器）
# 每个请求都报 "Can not decode content-encoding: br"，httpx 则把压缩字节当正文返回。
# 需要 br 时安装 Brotli（pip install Brotli）即可自动启用。

# 是否安装了 Brotli 解码库（内部值，决定默认 Accept-Encoding）
_BROTLI_AVAILABLE: bool = brotli_available()
DEFAULT_REQUEST_HEADERS: dict = default_request_headers()  # 默认请求头
# 默认 User-Agent
USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36'

# ---------------------------------------------------------------------------#
# 7.2 代理
# ---------------------------------------------------------------------------#

PROXY_LIST = []  # 静态代理列表
PROXY_API_URL = ''  # 动态代理 API
# 代理提取方式：JSON 响应的顶层字段名（不支持 jsonpath/自定义函数）
PROXY_EXTRACTOR = 'proxy'
PROXY_MAX_FAILED_ATTEMPTS = 3  # 代理最大失败尝试次数
PROXY_FAILED_TTL = 300  # 拉黑代理的恢复时间（秒）
# 动态代理 API 结果缓存秒数（0=每次请求实时拉取；>0 启用缓存+并发单飞）
PROXY_API_TTL = 0

# ---------------------------------------------------------------------------#
# 7.3 域名过滤
# ---------------------------------------------------------------------------#

ALLOWED_DOMAINS = []  # 允许的域名列表


# #############################################################################
# 8. 反反爬虫配置
# #############################################################################

# ---------------------------------------------------------------------------#
# 8.1 动态渲染中间件
# ---------------------------------------------------------------------------#

# 与 HybridDownloader 分层协作：中间件设置请求标记，下载器读取标记选择下载方式
DYNAMIC_RENDER_ENABLED = True  # 是否启用动态渲染中间件
DYNAMIC_RENDER_DEFAULT_DYNAMIC = False  # 默认是否使用动态下载器
# 已无作用（MW-06：不再按域名缓存 URL 模式命中结果）
DYNAMIC_RENDER_CACHE_ENABLED = True
DYNAMIC_RENDER_DOMAINS = []  # 需要动态渲染的域名列表
DYNAMIC_RENDER_STATIC_DOMAINS = []  # 静态内容域名列表
DYNAMIC_RENDER_URL_PATTERNS = []  # 动态内容 URL 模式
DYNAMIC_RENDER_STATIC_PATTERNS = []  # 静态内容 URL 模式

# ---------------------------------------------------------------------------#
# 8.2 Cloudflare 绕过
# ---------------------------------------------------------------------------#

# 当检测到 Cloudflare 挑战页面时，自动使用隐身浏览器重新请求
CLOUDFLARE_BYPASS_MAX_RETRIES = 2  # 最大绕过重试次数
CLOUDFLARE_BYPASS_DOWNLOADER = 'cloakbrowser'  # 绕过时使用的下载器（单一下载器模式）
# 渐进式升级链：当前下载器失败后自动尝试下一个
CLOUDFLARE_BYPASS_DOWNLOADER_CHAIN = ['cloakbrowser']
# 成功绕过后将 cf_clearance cookie 缓存复用
CLOUDFLARE_BYPASS_COOKIE_CACHE_ENABLED = True


# #############################################################################
# 9. 监控与日志配置
# #############################################################################

# ---------------------------------------------------------------------------#
# 9.1 健康检查
# ---------------------------------------------------------------------------#

HEALTH_CHECK_ENABLED = True  # 是否启用健康检查
HEALTH_CHECK_INTERVAL = 60  # 健康检查间隔（秒）

# ---------------------------------------------------------------------------#
# 9.2 日志
# ---------------------------------------------------------------------------#

# 配置校验（1.7.5 起）：按默认值推断类型校验、提示疑似拼写错误与无效配置项
# warn（默认，只记录警告）| strict（发现问题即报错，建议 CI 中使用）| off
SETTINGS_VALIDATION = 'warn'
LOG_LEVEL = 'INFO'  # 日志级别：DEBUG | INFO | WARNING | ERROR
LOG_FILE = None  # 日志文件路径
# 日志轮转周期：midnight/S/M/H/D/W0-W6（TimedRotatingFileHandler）
LOG_FILE_WHEN = 'midnight'
LOG_FILE_BACKUP_COUNT = 7  # 保留的轮转日志文件数（0=不限制）
# 日志文件与轮转备份统一 UTF-8（中文日志不乱码；False 时跟随 LOG_ENCODING）
LOG_FILE_UTF8_BACKUP = True

# 分布式：日志文件名自动追加 worker_id（仅分布式进集群时生效，单机无副作用）。
# 切换 CrawloConfig.distributed() 即自动开启，无需手动设置；显式设 False 可关闭。
LOG_FILE_WORKER_ID = True
LOG_FORMAT = '%(asctime)s - [%(name)s] - %(levelname)s: %(message)s'
LOG_ENCODING = 'utf-8'
STATS_DUMP = True  # 是否周期性输出统计信息
STATS_BACKEND = 'memory'  # 统计后端：memory（默认）| redis | file | prometheus
# 爬取结束时把最终统计写入该目录（crawlo run 默认为项目 logs/stats，供 crawlo stats 查看）
STATS_RECORD_DIR = None

# 1.7.5 起统计输出（结束时的统计、crawlo stats 记录、检查点）的键名不再带 STATS_PREFIX 前缀；
# 依赖旧键名（如 'crawlo:item_successful_count'）的监控脚本可设为 True 恢复，计划 2.0 删除
LEGACY_STATS_PREFIXED_KEYS = False

# 1.8 起 item / 调度计数在 PipelineManager / Scheduler 中直接累加，LogStats、HealthCheck 不再订阅
# 逐请求事件（每请求少建任务）。设为 True 恢复旧的"经事件计数"方式，计划 2.0 删除（PIPE-10、EXT-04）
LEGACY_EVENT_COUNTERS = False

# 1.8 起默认不再用 PriorityCalculator 改写请求优先级（它会把用户优先级再加一遍并按域名访问次数调整，
# 使"降低优先级"实为提高、同优先级不按入队顺序）。设为 True 恢复，计划 2.0 删除（QUE-03）
LEGACY_QUEUE_PRIORITY_CALCULATOR = False

# 队列 put 路径（QUE-04）：默认只保留硬上限（SCHEDULER_MAX_QUEUE_SIZE）与种子水位；
# True 时恢复内存队列 Semaphore 与"队列超过 BACKPRESSURE_RATIO 后每次入队 sleep"的背压延迟
LEGACY_QUEUE_BACKPRESSURE = False

# 编码检测（HTTP-02）：True 时恢复 1.7 的判定——GB18030 安全阀作用于 chardet 的任何结果、置信度低时
# 逐个尝试东亚编码，无声明的繁中 / 日 / 韩 / 德 / 西语页面会被判成 gb18030（[09 B5]）
LEGACY_ENCODING_GB18030_VALVE = False

# 数据项去重指纹：True（1.8 默认）沿用旧算法，嵌套 dict 的键顺序会影响指纹；
# False 时嵌套结构递归排序，指纹稳定（2.0 起为默认，3.0 删除开关）。
# 改为 False 后含嵌套字段的数据项指纹会变化，已持久化的去重记录不再命中（UTIL-07）
LEGACY_ITEM_FINGERPRINT = True

# 被 ResponseFilterMiddleware 过滤的响应（非 2xx、且不在 ALLOWED_RESPONSE_CODES / handle_httpstatus_list 中）：
# True（1.8 默认）仍交给 callback（1.7 行为，每个状态码 WARNING 一次）；False（2.0 默认）交给
# errback(Failure(HttpError))，计 response_filtered/<状态码>。需要在 callback 中处理某状态码时，
# 在 Spider 上设置 handle_httpstatus_list，或 meta['handle_httpstatus_list'] / meta['handle_httpstatus_all']（MW-03）
LEGACY_RESPONSE_PASSTHROUGH = True

# Redis Stream 主队列：1.8 起默认不再按 STREAM_MAX_LENGTH 裁剪（主 Stream 中只剩未投递 / 未确认的任务，
# 裁剪即静默丢任务，[03 B20]）。设为 True 恢复旧的 XADD MAXLEN ~ 裁剪；队列长度由
# REDIS_SCHEDULER_MAX_QUEUE_SIZE 与种子水位控制（QUE-06），计划 2.0 删除
LEGACY_STREAM_TRIM_UNACKED = False

# Redis Stream 双流：用户优先级 >= 本值的请求进高优流（默认 100 = RequestPriority.HIGH，QUE-05）。
# 此前只要内部优先级 < 0 就进高优流，默认 DEPTH_PRIORITY=1 会使所有请求都进高优流
STREAM_HIGH_PRIORITY_THRESHOLD = 100

# Redis ZSET 队列 member：默认 = 请求指纹 + 唯一后缀（QUE-07）；True 时新写入仍用旧的
# hash(url) & 0x7FFFFFFF（同 URL 不同 method/body 合并、31 位碰撞，[03 B3]）。读取两种都兼容
LEGACY_REDIS_PRIORITY_MEMBER_HASH = False

# 引擎选择（CORE-13，方案 3.15）：False 运行 1.8 新运行时（crawlo.core.runtime，1.8.0b1 起默认）；
# True 运行现有引擎（1.7 起的实现）。对外接口相同、无需修改用户代码；2.0 删除旧引擎与本开关
LEGACY_ENGINE = False

# 配置隔离（BOOT-03）：False 时每个未显式传 settings 的 CrawlerProcess() 持有框架全局配置的独立副本，
# 互不影响；True 恢复 1.7 行为——所有无参 CrawlerProcess() 共享并可互相改写同一 SettingManager 对象
# （[02 BUG-12]）。在项目 settings.py 中设置，计划 2.0 删除
LEGACY_SHARED_SETTINGS = False

# 新运行时（LEGACY_ENGINE=False）的限流（CORE-04）：每个域名同时在途的请求数上限，
# 0 / None = 与 CONCURRENCY 相同（不额外限制）；现有引擎不读取本项
CONCURRENCY_PER_DOMAIN = 0

# 新运行时：已出队、尚未开始下载的请求数上限（防止把整个队列拉进内存）
LIMITER_MAX_WAITING = 1000

# 新运行时的种子水位（CORE-05）：队列长度 < 队列上限 × 本值时才从 start_requests 拉取下一个种子。
# 回调产出的子请求不受队列上限阻塞（超过 2 倍上限时 WARNING 一次）
SEED_QUEUE_WATERMARK = 0.5

# 关闭下载器的超时（秒，DL-11）：浏览器类下载器关闭较慢，此前写死 5 秒，超时会留下孤儿浏览器进程。
# 超时只记录、不影响其他组件关闭
DOWNLOADER_CLOSE_TIMEOUT = 30.0
STATS_PREFIX = 'crawlo'  # 统计键前缀

# ---- Prometheus 监控（STATS_BACKEND='prometheus' 时生效） ----
PROMETHEUS_METRICS_PORT = 9100  # 指标暴露端口，设为 0 则自动分配可用端口
PROMETHEUS_LABELS = {}  # 额外标签，如 {'env': 'production'}
INTERVAL = 60  # 日志输出间隔（秒）
# 日志文件保留天数（爬虫关闭时自动清理兜底；轮转已按 LOG_FILE_BACKUP_COUNT 限制）
LOG_RETENTION_DAYS = 7

# ---------------------------------------------------------------------------#
# 9.3 内存监控
# ---------------------------------------------------------------------------#

MEMORY_MONITOR_ENABLED = False  # 是否启用内存监控
MEMORY_MONITOR_INTERVAL = 60  # 内存监控检查间隔（秒）
MEMORY_WARNING_THRESHOLD = 80.0  # 内存使用率警告阈值（百分比）
MEMORY_CRITICAL_THRESHOLD = 90.0  # 内存使用率严重阈值（百分比）

# ---------------------------------------------------------------------------#
# 9.4 MySQL 监控
# ---------------------------------------------------------------------------#

MYSQL_MONITOR_ENABLED = False  # 是否启用 MySQL 监控
MYSQL_MONITOR_INTERVAL = 300  # MySQL 监控检查间隔（秒）

# ---------------------------------------------------------------------------#
# 9.5 Redis 监控
# ---------------------------------------------------------------------------#

REDIS_MONITOR_ENABLED = False  # 是否启用 Redis 监控
REDIS_MONITOR_INTERVAL = 300  # Redis 监控检查间隔（秒）

# ---------------------------------------------------------------------------#
# 9.6 Eventloop Lag 探针
# ---------------------------------------------------------------------------#

EVENTLOOP_LAG_PROBE_ENABLED = True  # 是否启用事件循环 Lag 探针
EVENTLOOP_LAG_SAMPLE_INTERVAL = 1.0  # 采样间隔（秒）
EVENTLOOP_LAG_PUBLISH_INTERVAL = 5.0  # 指标发布/告警检查间隔（秒）
EVENTLOOP_LAG_WARN_THRESHOLD_MS = 200  # P99 Lag >= 此值（毫秒）时开始计数
EVENTLOOP_LAG_WARN_CONSECUTIVE = 3  # 连续 N 个发布周期都超阈值则打 WARN


# #############################################################################
# 10. 扩展配置
# #############################################################################

EXTENSIONS = [
    'crawlo.extensions.LogIntervalExtension',  # 定时日志
    'crawlo.extensions.LogStats',  # 统计信息
    'crawlo.extensions.CustomLoggerExtension',  # 自定义日志
    'crawlo.extensions.HealthCheckExtension',  # 健康检查 & dedup RPS 探针
    'crawlo.extensions.MemoryMonitorExtension',  # 内存监控
    'crawlo.extensions.MySQLMonitorExtension',  # MySQL 监控
    'crawlo.extensions.RedisMonitorExtension',  # Redis 监控
    'crawlo.extensions.EventloopLagProbe',  # 事件循环 Lag 探针
]  # 扩展列表（也可写成 {路径: 优先级} 字典）


# #############################################################################
# 11. 通知系统配置
# #############################################################################

NOTIFICATION_ENABLED = False  # 是否启用通知系统
NOTIFICATION_CHANNELS = []  # 启用的通知渠道列表

# ---------------------------------------------------------------------------#
# 钉钉
# ---------------------------------------------------------------------------#

DINGTALK_WEBHOOK = ''  # 钉钉机器人 Webhook 地址
DINGTALK_SECRET = ''  # 钉钉机器人密钥（加签验证）  # nosec B105
DINGTALK_KEYWORDS = []  # 钉钉机器人关键词列表
DINGTALK_AT_MOBILES = []  # 需要 @ 的手机号列表
DINGTALK_AT_USERIDS = []  # 需要 @ 的用户 ID 列表
DINGTALK_IS_AT_ALL = False  # 是否 @ 所有人

# ---------------------------------------------------------------------------#
# 飞书
# ---------------------------------------------------------------------------#

FEISHU_WEBHOOK = ''  # 飞书机器人 Webhook 地址
FEISHU_SECRET = ''  # 飞书机器人密钥（验证）  # nosec B105
FEISHU_AT_USERS = []  # 需要 @ 的用户 ID 列表
FEISHU_AT_MOBILE = []  # 需要 @ 的手机号列表
FEISHU_IS_AT_ALL = False  # 是否 @ 所有人

# ---------------------------------------------------------------------------#
# 企业微信
# ---------------------------------------------------------------------------#

WECOM_WEBHOOK = ''  # 企业微信机器人 Webhook 地址
WECOM_SECRET = ''  # 企业微信机器人密钥（验证）  # nosec B105
WECOM_AGENT_ID = ''  # 企业微信应用 AgentId
WECOM_AT_USERS = []  # 需要 @ 的用户 ID 列表
WECOM_AT_MOBILE = []  # 需要 @ 的手机号列表
WECOM_IS_AT_ALL = False  # 是否 @ 所有人


# #############################################################################
# 12. 定时任务配置
# #############################################################################

# ---------------------------------------------------------------------------#
# 基础配置
# ---------------------------------------------------------------------------#

SCHEDULER_ENABLED = False  # 是否启用定时任务

# 每个任务的字段：
#   spider      爬虫名称（对应 spider 的 name 属性）
#   cron        Cron 表达式（示例 '*/2 * * * *' 为每 2 分钟执行一次）
#   enabled     任务启用状态
#   priority    任务优先级
#   max_retries 最大重试次数
#   retry_delay 重试延迟（秒）
#   args        传递给爬虫的参数（dict[str, Any]）
SCHEDULER_JOBS = [
    {
        'spider': 'spider_name',
        'cron': '*/2 * * * *',
        'enabled': True,
        'priority': 10,
        'max_retries': 3,
        'retry_delay': 60,
        'args': {},
    },
]  # 定时任务配置列表
SCHEDULER_CHECK_INTERVAL = 1  # 调度器检查间隔（秒）
# 爬虫实例最大并发数（同时运行的不同爬虫数量，非单个爬虫内部并发）
SCHEDULER_MAX_CONCURRENT = 3
SCHEDULER_JOB_TIMEOUT = 7200  # 单个任务超时时间（秒），长任务请调大

# ---------------------------------------------------------------------------#
# 资源监控
# ---------------------------------------------------------------------------#

SCHEDULER_RESOURCE_MONITOR_ENABLED = True  # 是否启用资源监控
SCHEDULER_RESOURCE_CHECK_INTERVAL = 300  # 资源检查间隔（秒）
SCHEDULER_RESOURCE_LEAK_THRESHOLD = 3600  # 资源泄露检测阈值（秒）

# ---------------------------------------------------------------------------#
# 高级配置
# ---------------------------------------------------------------------------#

SCHEDULER_TASK_CLEANUP_INTERVAL = 60  # 任务清理间隔（秒）
SCHEDULER_STATS_LOGGING_INTERVAL = 300  # 统计信息记录间隔（秒）
SCHEDULER_GRACEFUL_SHUTDOWN_TIMEOUT = 60  # 优雅关闭超时时间（秒）
SCHEDULER_ERROR_RETRY_DELAY = 30  # 错误重试延迟（秒）
SCHEDULER_ERROR_LOG_RETENTION_DAYS = 30  # 错误日志保留天数
SCHEDULER_STATS_RETENTION_HOURS = 24  # 统计信息保留小时数
SCHEDULER_HEARTBEAT_INTERVAL = 10  # 心跳间隔（秒）
SCHEDULER_RESOURCE_CLEANUP_ON_STOP = True  # 停止时是否清理资源
SCHEDULER_MAX_RESOURCE_AGE = 7200  # 资源最大存活时间（秒）


# #############################################################################
# 13. 自适应选择器配置
# #############################################################################

# 当网站改版导致选择器失效时自动重新定位元素（选择器自愈）
# 使用方式：items = response.css('.product', adaptive=True)

ADAPTIVE_STORAGE_BACKEND = 'sqlite'  # 存储后端：sqlite（单机）| redis（分布式）
# SQLite 数据库路径；留空时为 ~/.crawlo/adaptive/<PROJECT_NAME>.db（当前目录已有 1.8 之前的 adaptive_fingerprints.db 时继续使用它）
ADAPTIVE_SQLITE_PATH = ''
ADAPTIVE_SIMILARITY_THRESHOLD = 30.0  # 最低相似度阈值（0-100），低于此值的匹配将被丢弃
ADAPTIVE_MAX_FINGERPRINT_ELEMENTS = 10  # 每个选择器最多保存的元素指纹数


# #############################################################################
# 14. 检查点持久化配置
# #############################################################################

# 支持 Ctrl+C 优雅关闭后从断点续爬
# 保存内容：待处理请求 + 去重指纹 + 统计信息
# 检查点默认关闭，按需在 settings.py 显式开启：
#   CHECKPOINT_ENABLED = True              # 启用检查点（断点续爬 / Ctrl+C保存）
# 命令行控制：
#   crawlo run myspider                    # 若 CHECKPOINT_ENABLED=True，自动恢复检查点
#   crawlo run myspider --fresh            # 忽略检查点，从头开始
#   crawlo run myspider --clean-checkpoint # 清除检查点并从头开始

CHECKPOINT_ENABLED = False  # 是否启用检查点功能（默认关闭）
CHECKPOINT_STORAGE = 'json'  # 存储后端：json | sqlite
CHECKPOINT_DIR = None  # 存储目录（默认 .checkpoints/{project}/{spider}）
# Ctrl+C 时是否自动保存检查点（默认关闭，跟随 CHECKPOINT_ENABLED 显式开启）
CHECKPOINT_SAVE_ON_SIGNAL = False

# 断点续爬时把检查点中的计数类统计累加回本次统计（CKPT-02；默认关闭，统计只反映本次运行）
CHECKPOINT_RESTORE_STATS = False
