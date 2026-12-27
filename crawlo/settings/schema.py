#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
配置 schema（SET-04）：框架全部配置项的唯一来源
==============================================

每个配置项用一个 :class:`Setting` 描述：默认值、类型、说明、所属分组、取值约束
（``choices`` / ``min`` / ``max``）、引入版本，以及"无效配置 / 仅登记无默认值"等元数据。
以下内容都由本文件派生，不再各自维护：

- ``crawlo/settings/default_settings.py``：由 ``scripts/gen_default_settings.py`` 生成
  （保留模块属性，IDE 补全与 ``from crawlo.settings.default_settings import X`` 照常可用）；
- ``crawlo.settings.validation`` 的 ``INEFFECTIVE_SETTINGS`` / ``EXTRA_KNOWN_SETTINGS``
  与 choices / min / max 校验；
- ``SettingManager.get(key)`` 在键不存在时的回退默认值（SET-05，取代原第二默认值表）；
- ``docs/reference/settings.md``：由 ``scripts/gen_settings_doc.py`` 生成。

修改默认值、说明或分组时改本文件，再运行::

    python scripts/gen_default_settings.py
    python scripts/gen_settings_doc.py

两个脚本的 ``--check`` 模式由 ``tests/arch/test_settings_schema.py`` 在 CI 中校验未漂移。

本模块位于 ``crawlo.settings`` 底层：只依赖标准库与 ``crawlo.settings._env_config``。
"""

import copy
import importlib.util
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Any, ClassVar, Dict, FrozenSet, Mapping, Optional, Tuple, Union

from crawlo.settings._env_config import EnvConfigManager

__all__ = [
    'UNSET',
    'Setting',
    'Section',
    'EnvDefault',
    'Computed',
    'ENTRIES',
    'SCHEMA',
    'BROWSER_PREFIXES',
    'BROWSER_KEYS',
    'BROWSER_LAYERED_SETTINGS',
    'env_default',
    'framework_version',
    'brotli_available',
    'default_request_headers',
    'default_of',
    'kind_of',
    'ALIASES',
    'DEPRECATED',
    'COMMON_SETTINGS',
    'OPTION_SOURCES',
]


class _Unset:
    """哨兵：配置项没有默认值（只登记名字，default_settings.py 中不生成）"""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return 'UNSET'

    def __bool__(self) -> bool:
        return False


UNSET: Any = _Unset()


# ---------------------------------------------------------------------------#
# 动态默认值：在 default_settings.py 导入时求值
# ---------------------------------------------------------------------------#


def env_default(env_var: str, fallback: Any) -> Any:
    """读取环境变量作为默认值，按 fallback 的类型转换；未设置或无法转换时返回 fallback"""
    value_type = type(fallback)
    return value_type(EnvConfigManager.get_env_var(env_var, fallback, value_type))


def framework_version() -> str:
    """框架版本号（crawlo.__version__）"""
    return str(EnvConfigManager.get_version())


def brotli_available() -> bool:
    """是否安装了 Brotli 解码库（brotli 或 brotlicffi）"""
    return bool(
        importlib.util.find_spec('brotli') or importlib.util.find_spec('brotlicffi')
    )


def default_request_headers() -> Dict[str, str]:
    """默认请求头：只有安装了 Brotli 解码库时才在 Accept-Encoding 中声明 br

    否则站点返回 br 压缩内容时，aiohttp（默认协议下载器）每个请求都报
    "Can not decode content-encoding: br"，httpx 则把压缩字节当正文返回。
    需要 br 时安装 Brotli（pip install Brotli）即可自动启用。
    """
    return {
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        'Accept-Encoding': 'gzip, deflate, br'
        if brotli_available()
        else 'gzip, deflate',
    }


class _Dynamic:
    """动态默认值基类：``resolve()`` 求值，``source()`` 为 default_settings.py 中的表达式"""

    #: 值类型（用于类型校验与文档）
    kind: str = ''
    #: default_settings.py 需要从本模块导入的函数名
    helper: str = ''

    def resolve(self) -> Any:
        raise NotImplementedError

    def source(self) -> str:
        raise NotImplementedError

    def describe(self) -> str:
        raise NotImplementedError


@dataclass(frozen=True)
class EnvDefault(_Dynamic):
    """默认值可由环境变量覆盖：``CRAWLO_*`` 环境变量 → fallback"""

    env: str
    fallback: Any
    # 基类把 helper 声明为实例属性（Computed 由构造参数传入）；这里固定为类常量，
    # 不进 dataclass 字段，避免改变 EnvDefault 的构造签名 / repr / eq
    helper: ClassVar[str] = 'env_default'  # type: ignore[misc]

    @property
    def kind(self) -> str:  # type: ignore[override]
        return kind_of(self.fallback) or ''

    def resolve(self) -> Any:
        return env_default(self.env, self.fallback)

    def source(self) -> str:
        return f"env_default({self.env!r}, {self.fallback!r})"

    def describe(self) -> str:
        return f"`{self.fallback!r}`（环境变量 `{self.env}` 可覆盖）"


@dataclass(frozen=True)
class Computed(_Dynamic):
    """由本模块中的无参函数（``helper``）计算的默认值"""

    helper: str
    kind: str
    description: str = ''

    def resolve(self) -> Any:
        return globals()[self.helper]()

    def source(self) -> str:
        return f"{self.helper}()"

    def describe(self) -> str:
        return self.description


# ---------------------------------------------------------------------------#
# Setting / Section
# ---------------------------------------------------------------------------#


def kind_of(value: Any) -> Optional[str]:
    """按值推断配置类型：bool / int / float / str / list / dict；None 等不推断"""
    if isinstance(value, bool):
        return 'bool'
    if isinstance(value, int):
        return 'int'
    if isinstance(value, float):
        return 'float'
    if isinstance(value, str):
        return 'str'
    if isinstance(value, (list, tuple, set, frozenset)):
        return 'list'
    if isinstance(value, dict):
        return 'dict'
    return None


@dataclass(frozen=True)
class Setting:
    """一个配置项

    Attributes:
        name: 配置名（大写）
        default: 默认值；``UNSET`` 表示框架会读取但没有默认值（只登记，不生成到
            default_settings.py）；动态默认值用 :class:`EnvDefault` 等表示
        doc: 一行说明（default_settings.py 行尾注释 / 文档"说明"列）
        type: 允许的值类型（bool/int/float/str/list/dict），``None`` 表示按默认值推断；
            默认值为 None / UNSET 时不做类型校验
        choices: 允许的取值（配合 ``ignore_case``）
        min / max: 数值下限 / 上限（闭区间）
        ignore_case: choices 比较是否忽略大小写（与读取端是否 ``.lower()`` / ``.upper()`` 一致）
        since: 引入版本（1.7.4 及以前的键不标注）
        ineffective: 框架从不读取（设置了也不生效）；``replaced_by`` 为替代配置
        deprecated: 已弃用（SET-09，计划 2.0 删除）：不生成到 default_settings.py、不计入有效配置，
            schema 中保留默认值供旧路径回退；用户设置时 ``SettingManager`` 发 DeprecationWarning。
            ``replaced_by`` 为替代配置
        alias: 旧名别名（须同时 ``deprecated`` 且有 ``replaced_by``）：用户设置的值由
            ``SettingManager`` 转交给 ``replaced_by``（新名生效），框架只读取新名
        secret: 密码 / 密钥类配置（生成 ``# nosec B105`` 标注，文档中不展示默认值以外的内容）
        comment: 生成到赋值语句上方的注释行
        item_docs / item_notes: 字典 / 列表默认值逐项的行尾注释 / 上方注释（键为字典键或列表元素）
        group: 开关分类（TEST-11 开关矩阵）：``'legacy'`` 为 ``LEGACY_*`` 旧行为开关，
            ``'behavior'`` 为带行为含义的新配置项；两类都须在 ``tests/legacy/test_<键名小写>.py``
            中为两种取值各写行为用例（``tests/arch/test_switch_matrix.py`` 校验）
        common: 常用配置的一句话用途（非空即"常用"）：配置参考页顶部生成"常用配置"索引表，
            正文中加粗标出。只影响文档，不影响默认值与校验（由 ``COMMON_SETTINGS`` 填充）
        options_from: 可选值来源（类路径 / 短名类配置）：配置参考页"约束 / 可选值"列由
            ``scripts/gen_settings_doc.py`` 从该来源对应的框架注册表或内置清单读取，
            如 ``'downloader'`` 为下载器注册表（由 ``OPTION_SOURCES`` 填充）
        options: 没有注册表可读时声明的可选值（文档用，不参与校验；与代码的一致性由
            ``tests/arch/test_settings_doc_options.py`` 保证；由 ``OPTION_SOURCES`` 填充）
        section / subsection: 所属分组（由 ENTRIES 中的 :class:`Section` 顺序自动填充）
    """

    name: str
    default: Any = UNSET
    doc: str = ''
    type: Optional[Tuple[str, ...]] = None
    choices: Optional[Tuple[Any, ...]] = None
    min: Optional[Union[int, float]] = None
    max: Optional[Union[int, float]] = None
    ignore_case: bool = False
    since: Optional[str] = None
    ineffective: bool = False
    replaced_by: Optional[str] = None
    deprecated: bool = False
    alias: bool = False
    secret: bool = False
    comment: Tuple[str, ...] = ()
    item_docs: Mapping[Any, str] = field(default_factory=dict)
    item_notes: Mapping[Any, Tuple[str, ...]] = field(default_factory=dict)
    group: Optional[str] = None
    common: str = ''
    options_from: Optional[str] = None
    options: Tuple[str, ...] = ()
    section: str = ''
    subsection: str = ''

    def __post_init__(self):
        if isinstance(self.type, str):
            object.__setattr__(self, 'type', (self.type,))
        if self.type is None:
            if isinstance(self.default, _Dynamic):
                kind = self.default.kind
            else:
                kind = kind_of(self.default)
            if kind:
                object.__setattr__(self, 'type', (kind,))

    @property
    def has_default(self) -> bool:
        """是否有默认值（会生成到 default_settings.py）"""
        return self.default is not UNSET

    @property
    def generated(self) -> bool:
        """是否生成到 default_settings.py（有默认值、且不是弃用 / 无效配置）

        即"有效配置项"：SET-09 起弃用与无效配置只留在 schema 中（文档、校验、旧路径回退）"""
        return self.has_default and not self.deprecated and not self.ineffective

    @property
    def is_dynamic(self) -> bool:
        return isinstance(self.default, _Dynamic)

    def resolve_default(self) -> Any:
        """求默认值（动态默认值此时求值）；无默认值返回 None"""
        if self.default is UNSET:
            return None
        if isinstance(self.default, _Dynamic):
            return self.default.resolve()
        return self.default


@dataclass(frozen=True)
class Section:
    """分组标记：其后的 Setting 归入该组，直到下一个同级或更高级的 Section"""

    title: str
    level: int = 1
    comment: Tuple[str, ...] = ()


# 浏览器下载器通过 get_browser_config(settings, prefix, key) 读取 "{PREFIX}_{KEY}"，
# 回退到 BROWSER_{KEY}（crawlo/utils/misc.py）。这些前缀键不逐个登记默认值。
BROWSER_PREFIXES: Tuple[str, ...] = (
    'PLAYWRIGHT',
    'CAMOUFOX',
    'CLOAKBROWSER',
    'DRISSIONPAGE',
)
BROWSER_KEYS: Tuple[str, ...] = (
    'AUTO_SCROLL',
    'BLOCK_RESOURCES',
    'HEADLESS',
    'HUMANIZE',
    'LOAD_TIMEOUT',
    'MAX_PAGES',
    'PROXY',
    'SCROLL_DELAY',
    'STEALTH_LEVEL',
    'TIMEOUT',
    'VIEWPORT_HEIGHT',
    'VIEWPORT_WIDTH',
    'WAIT_FOR_ELEMENT',
    'WAIT_STRATEGY',
    'WAIT_TIMEOUT',
)
BROWSER_LAYERED_SETTINGS: FrozenSet[str] = frozenset(
    f"{prefix}_{key}" for prefix in BROWSER_PREFIXES for key in BROWSER_KEYS
)


# ---------------------------------------------------------------------------#
# 配置项（顺序即 default_settings.py 与文档中的顺序）
# ---------------------------------------------------------------------------#

ENTRIES: Tuple[Union[Section, Setting], ...] = (
    Section('1. 框架基础配置'),
    Setting('PROJECT_NAME', EnvDefault('CRAWLO_PROJECT_NAME', 'crawlo'), '项目名称'),
    Setting(
        'VERSION',
        Computed('framework_version', 'str', '`crawlo.__version__`'),
        '框架版本号（只读信息，不是配置；请用 crawlo.__version__）',
        deprecated=True,
    ),
    Setting(
        'RUN_MODE',
        EnvDefault('CRAWLO_MODE', 'standalone'),
        '运行模式：standalone | distributed | auto',
        choices=('standalone', 'distributed', 'auto'),
    ),
    Setting('CONCURRENCY', EnvDefault('CRAWLO_CONCURRENCY', 8), '并发请求数', min=1),
    Setting('MAX_RUNNING_SPIDERS', 3, '最多同时运行的爬虫数'),
    Section('爬虫模块', level=2),
    Setting('SPIDER_MODULES', [], '爬虫模块列表'),
    Setting('SPIDER_LOADER_WARN_ONLY', False, '爬虫加载器是否只警告不报错'),
    Section('默认下载器', level=2),
    Setting('DOWNLOADER', 'crawlo.downloader.HybridDownloader', '默认使用混合下载器'),
    Section('2. 调度器与队列配置'),
    Section('下载延迟', level=2),
    Setting('DOWNLOAD_DELAY', 0.5, '请求延迟（秒）', min=0),
    Setting('RANDOMNESS', True, '是否启用随机延迟'),
    Setting('RANDOM_RANGE', [0.5, 1.5], '随机延迟范围因子'),
    Section('深度优先级', level=2),
    Setting(
        'DEPTH_PRIORITY',
        1,
        '深度优先级调整系数',
        comment=(
            '正数: 深度越深优先级越小 → 深度优先（详情页优先出队）',
            '负数: 深度越深优先级越大 → 广度优先（列表页优先出队）',
            '0:    不按深度调整优先级',
        ),
    ),
    Section('2.1 队列大小', level=2),
    Setting(
        'SCHEDULER_MAX_QUEUE_SIZE',
        50000,
        '请求队列最大长度（内存 / Redis 队列共用；种子水位按它计算）',
    ),
    Setting(
        'MEMORY_SCHEDULER_MAX_QUEUE_SIZE',
        doc='旧名：内存队列最大长度',
        deprecated=True,
        alias=True,
        replaced_by='SCHEDULER_MAX_QUEUE_SIZE',
    ),
    Setting(
        'REDIS_SCHEDULER_MAX_QUEUE_SIZE',
        doc='旧名：Redis 队列最大长度（此前默认 100000）',
        deprecated=True,
        alias=True,
        replaced_by='SCHEDULER_MAX_QUEUE_SIZE',
    ),
    Section('2.2 背压控制', level=2),
    Setting(
        'BACKPRESSURE_STRATEGY',
        'queue_size',
        '背压策略：queue_size | adaptive（实验性）| composite',
        comment=(
            'SET-09：本小节的背压键均已弃用（计划 2.0 删除），容量只由 SCHEDULER_MAX_QUEUE_SIZE 与',
            'SEED_QUEUE_WATERMARK 决定；以下键只在旧引擎（LEGACY_ENGINE=True）或 LEGACY_QUEUE_BACKPRESSURE=True 时读取',
        ),
        deprecated=True,
        replaced_by='SEED_QUEUE_WATERMARK',
    ),
    Setting(
        'BACKPRESSURE_ENABLED',
        True,
        '背压总开关（False = 简化模式，跳过智能计算器与策略延迟）',
        deprecated=True,
    ),
    Setting('BACKPRESSURE_CHECK_INTERVAL', 0.1, '背压检查间隔（秒）', deprecated=True),
    Setting(
        'ADAPTIVE_BACKPRESSURE_ENABLED', False, '自适应背压（实验性）', ineffective=True
    ),
    Setting(
        'MEMORY_BACKPRESSURE_RATIO',
        0.5,
        '内存队列背压触发阈值',
        deprecated=True,
    ),
    Setting('MEMORY_BACKPRESSURE_DELAY_BASE', 0.5, '基础延迟（秒）', deprecated=True),
    Setting('MEMORY_BACKPRESSURE_DELAY_MAX', 5.0, '最大延迟（秒）', deprecated=True),
    Setting('MEMORY_BACKPRESSURE_WARNING_THRESHOLD', 0.4, '警告阈值', deprecated=True),
    Setting('MEMORY_BACKPRESSURE_CRITICAL_THRESHOLD', 0.7, '危险阈值', deprecated=True),
    Setting(
        'REDIS_BACKPRESSURE_RATIO',
        0.6,
        'Redis 队列背压触发阈值',
        deprecated=True,
    ),
    Setting('REDIS_BACKPRESSURE_DELAY_BASE', 0.5, '基础延迟（秒）', deprecated=True),
    Setting('REDIS_BACKPRESSURE_DELAY_MAX', 5.0, '最大延迟（秒）', deprecated=True),
    Setting('REDIS_BACKPRESSURE_WARNING_THRESHOLD', 0.5, '警告阈值', deprecated=True),
    Setting('REDIS_BACKPRESSURE_CRITICAL_THRESHOLD', 0.8, '危险阈值', deprecated=True),
    Setting(
        'BACKPRESSURE_RATIO',
        0.75,
        '通用背压触发阈值（未设置 MEMORY_/REDIS_ 前缀键时使用）',
        deprecated=True,
    ),
    Setting('BACKPRESSURE_DELAY_BASE', 0.2, deprecated=True),
    Setting('BACKPRESSURE_DELAY_MAX', 3.0, deprecated=True),
    Setting('BACKPRESSURE_WARNING_THRESHOLD', 0.7, deprecated=True),
    Setting('BACKPRESSURE_CRITICAL_THRESHOLD', 0.9, deprecated=True),
    Section(
        '2.2.1 入队阻塞策略（背压双层合并）',
        level=2,
        comment=(
            '  QueueManager.put 队列满时阻塞等待，超时抛 QueueFullTimeout。',
            '  Scheduler.enqueue_request 按 ENQUEUE_FULL_POLICY 决策：',
            '    - block            : 无限等待直到有空位（受 ENQUEUE_BLOCK_TIMEOUT 上限约束）',
            '    - drop_with_counter: 超时丢弃并递增 scheduler/enqueue_dropped_count（默认，与旧行为一致）',
            '    - raise            : 超时抛 QueueFullTimeout 给上层',
        ),
    ),
    Setting(
        'ENQUEUE_FULL_POLICY',
        'drop_with_counter',
        '入队满策略',
        choices=('block', 'drop_with_counter', 'raise'),
    ),
    Setting(
        'ENQUEUE_BLOCK_TIMEOUT',
        None,
        '阻塞等待上限（秒），None=无限（仅 block 策略读取）',
    ),
    Setting(
        'ENQUEUE_DROP_TIMEOUT',
        50.0,
        'drop_with_counter/raise 策略的等待超时（秒，默认 50s 匹配旧行为 100×0.5s）',
    ),
    Setting(
        'ENQUEUE_BLOCK_STALL_ALERT_SECONDS',
        120,
        'block 模式下既无入队也无出队的停滞告警阈值（秒）',
    ),
    Setting(
        'REQUEST_GENERATION_BATCH_SIZE',
        10,
        '受控请求生成的批处理大小（由种子水位取代）',
        deprecated=True,
        replaced_by='SEED_QUEUE_WATERMARK',
    ),
    Setting('REQUEST_GENERATION_INTERVAL', 0.01, '请求生成间隔（秒）', deprecated=True),
    Setting(
        'ENABLE_CONTROLLED_REQUEST_GENERATION',
        False,
        '是否启用受控请求生成',
        deprecated=True,
    ),
    Section('2.3 队列类型', level=2),
    Setting('QUEUE_TYPE', 'auto', '队列类型：memory | redis | redis_stream | auto'),
    Setting(
        'QUEUE_MAX_RETRIES',
        3,
        'Redis ZSET 队列 fail() 的重新入队次数；框架从不调用 fail()（下载重试由 MAX_RETRY_TIMES、'
        'Stream 重新投递由 STREAM_DELIVERY_COUNT_LIMIT 控制），设置无效',
        ineffective=True,
    ),
    Setting('QUEUE_TIMEOUT', 300, '队列操作超时时间（秒）'),
    Setting(
        'QUEUE_SERIALIZATION_FORMAT',
        'msgpack',
        '序列化格式：msgpack（默认）| json',
        comment=(
            '安全修复：Redis 队列不再支持 pickle 反序列化，避免共享 Redis 被写入恶意数据时 RCE',
            '可选格式为 msgpack（默认）与 json；显式设置 pickle 会被归一化为 msgpack',
        ),
    ),
    Setting(
        'QUEUE_SERIALIZATION_COMPAT',
        'v2',
        choices=('v1', 'v2'),
        ignore_case=True,
        comment=(
            "请求 dict 格式（HTTP-04）：'v2'（默认：二进制 body、errback 可恢复）| 'v1'（1.7 格式）。",
            "从 1.7 滚动升级分布式集群时先设为 'v1'，全部 worker 升级后再改回 'v2'；读取两种格式都支持",
        ),
        since='1.8.0',
        group='behavior',
    ),
    Setting(
        'STREAM_MAX_LENGTH',
        100000,
        'Stream 最大长度（近似修剪）',
        comment=("Stream 配置（仅 QUEUE_TYPE='redis_stream' 时生效）",),
    ),
    Setting(
        'STREAM_CONSUMER_IDLE_TIMEOUT',
        90000,
        'ms，原"未 ACK 超时可回收"阈值；框架回收 pending 消息不读取它'
        '（空闲回收阈值为 DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE，故障 Worker 的消息由 failover 立即回收）',
        ineffective=True,
        replaced_by='DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE',
    ),
    Setting(
        'STREAM_DELIVERY_COUNT_LIMIT',
        5,
        '队列层：同一消息被投递（未 ACK 后重新认领）的最大次数，超过进死信；与请求重试 MAX_RETRY_TIMES 无关',
    ),
    Setting('STREAM_BLOCK_TIMEOUT', 5000, 'ms，XREADGROUP 阻塞超时'),
    Setting('STREAM_COMPACT', True, '精简序列化（仅存储非空字段，节省内存）'),
    Setting(
        'STREAM_SERIALIZATION_FORMAT',
        'json',
        'Stream 序列化格式（默认 json，使 redis-cli 可读）',
    ),
    Setting(
        'STREAM_PRIORITY_ENABLED',
        True,
        '双 Stream 优先级支持（True: 独立高优 Stream, False: 单 Stream FIFO）',
    ),
    Setting(
        'REDIS_SENTINEL_URLS',
        [],
        'Sentinel 地址列表，如 ["redis://10.0.0.1:26379", "redis://10.0.0.2:26379"]',
        comment=(
            'Sentinel 高可用配置',
            '优先级：REDIS_SENTINEL_URLS 非空 → 走 Sentinel 模式，忽略 REDIS_HOST/REDIS_PORT',
            '         REDIS_SENTINEL_URLS 为空 → 走直连模式，使用 REDIS_HOST/REDIS_PORT',
        ),
    ),
    Setting('REDIS_SENTINEL_SERVICE', 'mymaster', 'Sentinel 监控的 Master 名称'),
    Setting(
        'REDIS_CLUSTER_ENABLED',
        False,
        '是否使用 Redis Cluster（Stream 读取走轮询回退）',
    ),
    Setting(
        'REDIS_CLUSTER_NODES',
        [],
        'Cluster 节点列表，如 ["10.0.0.1:7000", "10.0.0.2:7001"]',
    ),
    Setting(
        'DISTRIBUTED_WORKER_IDLE_TIMEOUT',
        120,
        '连续空闲 N 秒后退出（0 = 永不退出）',
        comment=('分布式 Worker 配置',),
    ),
    Setting(
        'DISTRIBUTED_COORDINATED_SHUTDOWN_ENABLED',
        True,
        '是否启用 Leader 协调退出（在所有 Worker 空闲时自动广播 shutdown）',
    ),
    Setting(
        'CLUSTER_CLEANUP_ON_SHUTDOWN',
        True,
        '任务完成后是否清理 Redis 运行数据（control:state、leader、无 pending 的 stream；dedup、registry 保留）',
        ineffective=True,
    ),
    Setting(
        'CLUSTER_CONTROL_POLL_INTERVAL',
        5.0,
        '分布式主循环查询 control:state 的兜底间隔（秒）：crawlo cluster pause / resume / shutdown 同时写'
        ' control:state 并发布 Pub/Sub，在线 Worker 即时生效；本轮询只兜底漏收消息的 Worker'
        '（如 Pub/Sub 断连）。0 = 每轮主循环都查询（1.7 行为）',
        min=0,
        since='1.8.0',
        group='behavior',
    ),
    Setting(
        'CLUSTER_AUTO_CLEAR_SHUTDOWN_ON_START',
        True,
        '启动时若检测到 control:state = shutdown 且 registry 为空（集群已停止），自动重置为 running，避免上次异常退出导致 Worker 启动即退出',
    ),
    Setting(
        'DISTRIBUTED_IDLE_XCLAIM_SCAN_INTERVAL',
        15,
        '累计 idle 多少秒后触发一次扫描（秒）',
        comment=(
            '分布式 idle 主动 XCLAIM 扫描配置（双层回收的主动层）',
            '被动层：FailoverManager 心跳检测崩溃 Worker → 批量回收（30s+ 延迟）',
            '主动层：idle Worker 累计 idle 时间达到阈值后扫描 stale pending → 重新入队',
        ),
    ),
    Setting(
        'DISTRIBUTED_IDLE_XCLAIM_MIN_IDLE',
        120,
        'pending 消息 idle 超过多少秒视为 stale（秒）',
    ),
    Setting(
        'DISTRIBUTED_IDLE_XCLAIM_BATCH', 200, '每次扫描每个 Stream 最多回收的消息数'
    ),
    Setting('CLUSTER_HEARTBEAT_INTERVAL', 15, '心跳间隔（秒）', comment=('集群配置',)),
    Setting('CLUSTER_WORKER_TIMEOUT', 90, 'Worker 超时（秒）'),
    Setting('CLUSTER_AUTO_DEREGISTER', True, '崩溃后自动注销', ineffective=True),
    Setting(
        'CLUSTER_FAILOVER_CHECK_INTERVAL',
        15,
        '故障检测间隔（秒），更短间隔使死 Worker 更快被发现',
    ),
    Setting('CLUSTER_FAILOVER_LOCK_TIMEOUT', 30, '故障检测锁超时（秒）'),
    Setting(
        'CLUSTER_GRACEFUL_SHUTDOWN_TIMEOUT', 30, '优雅关闭等待在途任务 drain 超时（秒）'
    ),
    Setting(
        'DISTRIBUTED_LOCK_TIMEOUT',
        30,
        '分布式锁默认超时（秒）',
        comment=('分布式锁配置',),
        ineffective=True,
        replaced_by='CLUSTER_FAILOVER_LOCK_TIMEOUT',
    ),
    Setting('DISTRIBUTED_LOCK_RETRY_COUNT', 3, '获取锁失败重试次数'),
    Setting('DISTRIBUTED_LOCK_RETRY_DELAY', 0.5, '获取锁重试间隔（秒）'),
    Setting(
        'PROGRESS_REPORT_INTERVAL',
        10,
        '进度上报间隔（秒）；ProgressAggregator.report 无调用者，从未生效',
        comment=('进度聚合',),
        ineffective=True,
    ),
    Setting(
        'DISTRIBUTED_RATE_LIMIT_ENABLED',
        False,
        '是否启用分布式全局限速（Redis 令牌桶，所有 worker 共享域名配额；需新运行时，CLU-07）',
        comment=('分布式限流',),
        group='behavior',
    ),
    Setting(
        'DISTRIBUTED_RATE_LIMIT_DEFAULT_RATE', 0, '默认速率（0=不限，单位：req/s）'
    ),
    Setting('DISTRIBUTED_RATE_LIMIT_CAPACITY', 10, '令牌桶容量（允许突发）'),
    Setting('DYNAMIC_CONFIG_ENABLED', False, '是否启用动态配置', comment=('动态配置',)),
    Section('3. 下载器配置'),
    Section('3.1 协议下载器通用配置', level=2),
    Setting('DOWNLOAD_TIMEOUT', 15, '下载超时时间（秒，可为小数）', type=('float',)),
    Setting(
        'DOWNLOAD_HTTP2',
        False,
        comment=(
            'HTTP/2（DL-12）：True 时 HybridDownloader 把协议请求路由到支持 HTTP/2 的下载器',
            "（HYBRID_HTTP2_DOWNLOADERS 中第一个可用的：httpx 需 pip install 'httpx[http2]'，其次 curl_cffi），",
            "没有可用实现时启动报错；单个请求可用 meta['http2']=True / False 覆盖。默认 aiohttp 只支持 HTTP/1.1",
        ),
        since='1.8.0',
        group='behavior',
    ),
    Setting('HYBRID_HTTP2_DOWNLOADERS', ['httpx', 'curl_cffi'], since='1.8.0'),
    Setting('VERIFY_SSL', True, '是否验证 SSL 证书'),
    Setting('CONNECTION_POOL_LIMIT', 100, '连接池大小限制'),
    Setting('CONNECTION_POOL_LIMIT_PER_HOST', 20, '每个主机的连接池大小限制'),
    Setting('DOWNLOAD_MAXSIZE', 10485760, '最大下载大小（字节）'),
    Setting('DOWNLOAD_STATS', True, '是否启用下载统计'),
    Setting(
        'DOWNLOAD_RETRY_TIMES',
        3,
        '下载重试次数',
        ineffective=True,
        replaced_by='MAX_RETRY_TIMES',
    ),
    Section(
        '3.2 重试配置',
        level=2,
        comment=(
            '重试分层（SET-09）：',
            '  请求层   MAX_RETRY_TIMES              RetryMiddleware 对一个请求的下载重试次数',
            '  反爬层   CLOUDFLARE_BYPASS_MAX_RETRIES  检测到 Cloudflare 挑战后换隐身浏览器重新请求的次数',
            '  队列层   STREAM_DELIVERY_COUNT_LIMIT  Redis Stream 消息最大投递次数（超过进死信）',
            '  存储层   {MYSQL|PG|...}_EXECUTE_MAX_RETRIES  管道执行 SQL / 写入失败的重试次数',
        ),
    ),
    Setting(
        'MAX_RETRY_TIMES',
        3,
        '请求层：一个请求下载失败后的最大重试次数（RetryMiddleware）',
        min=0,
    ),
    Setting(
        'RETRY_QUEUE_MODE',
        'inline',
        choices=('inline', 'requeue'),
        ignore_case=True,
        comment=(
            "重试方式（MW-04）：'inline'（1.8 默认）在原任务内退避后重新下载；'requeue' 写入 _not_before 后",
            '以 dont_filter=True 重新入队，RETRY_PRIORITY 生效、退避期间不占并发槽（需新运行时 LEGACY_ENGINE=False；',
            "现有引擎下告警并按 inline 执行）。2.0 默认 'requeue'",
        ),
        since='1.8.0',
        group='behavior',
    ),
    Setting(
        'RETRY_PRIORITY',
        -100,
        "重试优先级调整（作用于用户优先级：负数=降低）；只在 RETRY_QUEUE_MODE='requeue' 时被队列消费",
    ),
    Setting(
        'RETRY_HTTP_CODES', [500, 502, 503, 504, 408, 429], '需要重试的 HTTP 状态码'
    ),
    Setting('IGNORE_HTTP_CODES', [400, 401, 403, 404, 410], '不需要重试的 HTTP 状态码'),
    Setting('RETRY_EXCEPTIONS', [], '额外的自定义重试异常类型列表'),
    Section('3.3 协议下载器特有配置', level=2),
    Setting(
        'AIOHTTP_AUTO_DECOMPRESS', True, '是否自动解压响应', comment=('AioHttp 下载器',)
    ),
    Setting(
        'CURL_BROWSER_TYPE',
        'chrome',
        'chrome | edge | safari | firefox',
        comment=('Curl-Cffi 下载器（TLS 指纹模拟，可绕过部分 Cloudflare 检测）',),
    ),
    Setting(
        'CURL_BROWSER_VERSION_MAP',
        {
            'chrome': 'chrome136',
            'edge': 'edge101',
            'safari': 'safari184',
            'firefox': 'firefox135',
        },
        item_docs={
            'chrome': 'chrome99, chrome100, ..., chrome136',
            'edge': 'edge99, edge101',
            'safari': 'safari154, safari155, ..., safari184',
            'firefox': 'firefox110, firefox117, ..., firefox135',
        },
    ),
    Section('3.4 混合下载器（HybridDownloader）', level=2),
    Setting(
        'HYBRID_DEFAULT_PROTOCOL_DOWNLOADER',
        'aiohttp',
        '默认协议下载器（1.7.5 起 aiohttp；可设 "httpx" 切回，httpx 支持 HTTP/2）',
        comment=('检测优先级：请求标记 > URL 模式 > 域名配置 > 文件扩展名 > 默认',),
    ),
    Setting(
        'HYBRID_DEFAULT_DYNAMIC_DOWNLOADER',
        'playwright',
        '默认动态下载器（1.8 起为 playwright，属 render extra；此前为 cloakbrowser）',
    ),
    Setting('HYBRID_VERBOSE_LOGGING', False, '是否启用详细日志'),
    Setting(
        'HYBRID_DYNAMIC_URL_PATTERNS',
        [],
        '旧路由键：与新键的列表合并生效（MW-06，crawlo.http.routing）',
        comment=(
            '以下 4 个路由键已弃用（MW-06）：作为 DYNAMIC_RENDER_URL_PATTERNS / DYNAMIC_RENDER_STATIC_PATTERNS /',
            'DYNAMIC_RENDER_DOMAINS / DYNAMIC_RENDER_STATIC_DOMAINS 的别名合并，设置时警告；计划 2.0 删除',
        ),
        deprecated=True,
        replaced_by='DYNAMIC_RENDER_URL_PATTERNS',
    ),
    Setting(
        'HYBRID_PROTOCOL_URL_PATTERNS',
        [],
        deprecated=True,
        replaced_by='DYNAMIC_RENDER_STATIC_PATTERNS',
    ),
    Setting(
        'HYBRID_DYNAMIC_DOMAINS',
        [],
        deprecated=True,
        replaced_by='DYNAMIC_RENDER_DOMAINS',
    ),
    Setting(
        'HYBRID_PROTOCOL_DOMAINS',
        [],
        deprecated=True,
        replaced_by='DYNAMIC_RENDER_STATIC_DOMAINS',
    ),
    Section(
        '3.4.1 浏览器下载器通用配置',
        level=2,
        comment=(
            '适用于 Playwright / Camoufox / CloakBrowser / DrissionPage',
            '读取优先级：{PREFIX}_{KEY} > BROWSER_{KEY} > 硬编码默认值',
            '各下载器可通过自身前缀参数覆盖通用配置（如 CLOAKBROWSER_HEADLESS 覆盖 BROWSER_HEADLESS）',
        ),
    ),
    Setting('BROWSER_HEADLESS', True, '无头模式'),
    Setting('BROWSER_TIMEOUT', 30000, '超时时间（毫秒）'),
    Setting('BROWSER_LOAD_TIMEOUT', 10000, '页面加载超时（毫秒）'),
    Setting('BROWSER_VIEWPORT_WIDTH', 1280, '视口宽度'),
    Setting('BROWSER_VIEWPORT_HEIGHT', 720, '视口高度'),
    Setting('BROWSER_MAX_PAGES', 10, '单浏览器最大页面数'),
    Setting(
        'CLOAKBROWSER_PROXY',
        None,
        'CloakBrowser 下载器代理（未设置时回退 BROWSER_PROXY）；只作用于 CloakBrowser。'
        'Camoufox 用 CAMOUFOX_PROXY、DrissionPage 用 DRISSIONPAGE_PROXY（同样回退 BROWSER_PROXY），'
        'Playwright 只读 PLAYWRIGHT_PROXY（不回退 BROWSER_PROXY）',
    ),
    Setting('BROWSER_BLOCK_RESOURCES', ['image', 'font', 'media'], '屏蔽的资源类型'),
    Setting('BROWSER_AUTO_SCROLL', False, '是否自动滚动加载更多内容'),
    Setting('BROWSER_SCROLL_DELAY', 500, '滚动延迟（毫秒）'),
    Setting(
        'BROWSER_WAIT_STRATEGY',
        'auto',
        '等待策略：auto | networkidle | domcontentloaded | element',
    ),
    Setting('BROWSER_WAIT_TIMEOUT', 10000, '智能等待超时时间（毫秒）'),
    Setting('BROWSER_WAIT_FOR_ELEMENT', None, '等待特定元素选择器'),
    Setting('BROWSER_STEALTH_LEVEL', 'basic', '反检测级别：none | basic | advanced'),
    Setting('BROWSER_HUMANIZE', False, '是否启用拟人化行为模拟'),
    Section(
        '3.5 Playwright 下载器',
        level=2,
        comment=('通用参数由 BROWSER_* 统一提供，以下仅保留 Playwright 特有参数',),
    ),
    Setting(
        'PLAYWRIGHT_BROWSER_TYPE', 'chromium', '浏览器类型：chromium | firefox | webkit'
    ),
    Setting('PLAYWRIGHT_SINGLE_BROWSER_MODE', True, '单浏览器多标签页模式'),
    Setting('PLAYWRIGHT_BLOCK_ADS', True, '是否屏蔽广告'),
    Setting('PLAYWRIGHT_SCROLL_COUNT', 3, '滚动次数'),
    Setting(
        'PLAYWRIGHT_BLOCK_WEBRTC',
        False,
        '是否阻止 WebRTC 泄露本地 IP',
        comment=('高级反检测',),
    ),
    Setting('PLAYWRIGHT_HIDE_CANVAS', False, '是否为 Canvas 添加随机噪声'),
    Setting('PLAYWRIGHT_ALLOW_WEBGL', True, '是否启用 WebGL'),
    Setting('PLAYWRIGHT_REAL_CHROME', False, '是否使用本地 Chrome 浏览器'),
    Setting('PLAYWRIGHT_GOOGLE_REFERER', True, '是否自动添加 Google Referer'),
    Setting('PLAYWRIGHT_IGNORE_HTTPS_ERRORS', True, '是否忽略 HTTPS 错误'),
    Section(
        '3.6 DrissionPage 下载器',
        level=2,
        comment=('通用参数由 BROWSER_* 统一提供，框架自动完成毫秒→秒转换',),
    ),
    Setting('DRISSIONPAGE_BROWSER_PATH', None, '浏览器路径'),
    Setting('DRISSIONPAGE_USER_DATA_PATH', None, '用户数据目录'),
    Setting('DRISSIONPAGE_LOAD_IMAGES', True, '是否加载图片'),
    Section(
        '3.7 Camoufox 隐身浏览器',
        level=2,
        comment=(
            '基于 Firefox，内置 Cloudflare 绕过能力',
            '安装：pip install camoufox',
            '通用参数由 BROWSER_* 统一提供',
        ),
    ),
    Setting(
        'CAMOUFOX_SOLVE_CLOUDFLARE',
        True,
        '自动解决 Cloudflare Turnstile（Camoufox 下载器从未使用该值）',
        ineffective=True,
    ),
    Setting('CAMOUFOX_HUMANIZE', True, '默认开启拟人化（覆盖 BROWSER_HUMANIZE=False）'),
    Section(
        '3.8 CloakBrowser 隐身浏览器',
        level=2,
        comment=(
            '源码级修补的 Chromium（57 项 C++ 补丁），内置全链路指纹伪造',
            '安装：pip install cloakbrowser[geoip]',
            '通用参数由 BROWSER_* 统一提供',
        ),
    ),
    Setting(
        'CLOAKBROWSER_HUMAN_PRESET',
        'default',
        'humanize 预设：default | fast | slow',
        comment=('特有配置',),
    ),
    Setting(
        'CLOAKBROWSER_HUMAN_CONFIG', None, 'humanize 自定义配置（dict，覆盖 preset）'
    ),
    Setting('CLOAKBROWSER_GEOIP', False, '是否启用 GeoIP 自动时区匹配'),
    Setting('CLOAKBROWSER_TIMEZONE', None, '手动设置时区（如 "Asia/Shanghai"）'),
    Setting('CLOAKBROWSER_LOCALE', None, '手动设置语言环境（如 "zh-CN"）'),
    Setting('CLOAKBROWSER_BACKEND', 'playwright', '后端引擎', ineffective=True),
    Setting('CLOAKBROWSER_STEALTH_ARGS', True, '是否启用隐身启动参数'),
    Setting('CLOAKBROWSER_FINGERPRINT', None, '指纹种子（整数，相同种子生成相同指纹）'),
    Setting(
        'CLOAKBROWSER_FINGERPRINT_PLATFORM', None, '指纹平台：windows | mac | linux'
    ),
    Setting('CLOAKBROWSER_ARGS', [], '额外浏览器启动参数'),
    Setting(
        'CLOAKBROWSER_PERSISTENT_CONTEXT',
        False,
        '是否使用持久化上下文模式',
        comment=('持久化配置',),
    ),
    Setting('CLOAKBROWSER_USER_DATA_DIR', None, '持久化上下文的用户数据目录'),
    Section('4. 中间件配置'),
    Setting(
        'MIDDLEWARES',
        {
            'crawlo.middleware.RequestIgnoreMiddleware': 100,
            'crawlo.middleware.DownloadDelayMiddleware': 200,
            'crawlo.middleware.DefaultHeaderMiddleware': 300,
            'crawlo.middleware.DynamicRenderMiddleware': 350,
            'crawlo.middleware.OffsiteMiddleware': 400,
            'crawlo.middleware.RetryMiddleware': 600,
            'crawlo.middleware.ResponseCodeMiddleware': 650,
            'crawlo.middleware.ResponseFilterMiddleware': 700,
        },
        '下载中间件 {路径: 优先级}（也可写成路径列表）',
        type=('dict', 'list'),
        comment=(
            '优先级规则（实际执行序，与洋葱层次一致）：数值越大，请求阶段越先执行；数值越小，响应阶段越先执行',
            '1.8 起默认不启用 CloudflareBypassMiddleware（降级用的隐身浏览器属可选依赖），需要时加入：',
            "  MIDDLEWARES = {'crawlo.middleware.CloudflareBypassMiddleware': 355}",
        ),
        item_notes={
            'crawlo.middleware.RequestIgnoreMiddleware': (
                '===== 请求预处理阶段 =====',
            ),
            'crawlo.middleware.RetryMiddleware': (
                '===== 响应处理阶段 =====',
                '⚠ 响应阶段按优先级【升序】执行（数值小者先处理响应）。以下三者的相对顺序是功能互锁：',
                '  Retry(600) 必须先于 ResponseCode(650) / ResponseFilter(700)——',
                '  可重试状态码（502/503 等）需先被 Retry 截获转重试，',
                '  否则会被"默认仅放行 2xx"的 ResponseFilter 直接丢弃、重试机制失效。',
                '  调整前先阅读 tests/arch/test_middleware_order_contract.py 与 docs/concepts/middleware-chain.md。',
            ),
        },
    ),
    Section('5. 管道配置'),
    Setting(
        'PIPELINES',
        {},
        '数据管道 {路径: 优先级}（也可写成路径列表）',
        type=('dict', 'list'),
        comment=(
            '1.8 起默认不启用 ConsolePipeline（每个数据项以 INFO 打印，生产环境刷屏），需要时加入：',
            "  PIPELINES = {'crawlo.pipelines.ConsolePipeline': 100}",
        ),
    ),
    Section('6. 数据存储配置'),
    Section(
        '6.1 Redis',
        level=2,
        comment=(
            '键命名规范（crawlo.utils.redis.keys.ClusterKeys；{NS} = {PROJECT_NAME}[:{爬虫名}]）：',
            '  crawlo:{NS}:dedup:request     — 请求去重',
            '  crawlo:{NS}:dedup:item        — 数据项去重',
            '  crawlo:{NS}:queue:requests    — 请求队列（Redis ZSET 队列）',
            '  crawlo:{NS}:stream:tasks      — 请求队列（Redis Stream 队列；高优流 stream:tasks:high）',
            '  crawlo:{NS}:stream:failed     — 死信 Stream',
        ),
    ),
    Setting(
        'REDIS_URL',
        None,
        'Redis 连接 URL（主配置）；未设置时由 REDIS_HOST / PORT / USER / PASSWORD / DB 拼出',
        type=('str',),
        comment=(
            '连接优先级（SET-09，只在 crawlo.utils.redis.redis_url_from_settings 一处定义）：',
            '  REDIS_URL 非空 → 直接使用；否则由下面的分项拼出 URL',
        ),
        since='1.8.0',
    ),
    Setting('REDIS_HOST', '127.0.0.1', 'Redis 主机地址'),
    Setting('REDIS_PORT', 6379, 'Redis 端口', min=1, max=65535),
    Setting('REDIS_PASSWORD', '', 'Redis 密码', secret=True),
    Setting('REDIS_USER', '', 'Redis 用户名（Redis 6.0+ ACL）'),
    Setting('REDIS_DB', 0, 'Redis 数据库编号'),
    Setting('REDIS_TTL', 0, '指纹过期时间（0 = 永不过期）'),
    Setting(
        'REDIS_POOL_SHARED_MODE',
        False,
        '连接池共享模式（True=共享单例）',
        ineffective=True,
    ),
    Setting('DECODE_RESPONSES', True, 'Redis 返回是否解码为字符串', ineffective=True),
    Section('6.2 MySQL', level=2),
    Setting('MYSQL_HOST', 'localhost', 'MySQL 主机地址'),
    Setting('MYSQL_PORT', 3306, 'MySQL 端口'),
    Setting('MYSQL_USER', 'root', 'MySQL 用户名'),
    Setting('MYSQL_PASSWORD', '', 'MySQL 密码', secret=True),
    Setting('MYSQL_DB', 'crawlo_db', '数据库名'),
    Setting('MYSQL_TABLE', None, '表名（默认 {spider_name}_items）'),
    Setting('MYSQL_BATCH_SIZE', 500, '批量插入大小', comment=('批量操作',)),
    Setting('MYSQL_USE_BATCH', True, '是否启用批量插入'),
    Setting('MYSQL_BATCH_TIMEOUT', 90, '批量操作超时时间（秒）', ineffective=True),
    Setting(
        'MYSQL_UPDATE_COLUMNS',
        (),
        'ON DUPLICATE KEY UPDATE',
        comment=('冲突处理策略（三者互斥，按优先级生效）',),
    ),
    Setting('MYSQL_AUTO_UPDATE', False, 'REPLACE INTO（完全覆盖）'),
    Setting('MYSQL_INSERT_IGNORE', True, 'INSERT IGNORE（忽略重复，最安全的默认行为）'),
    Setting(
        'MYSQL_UPSERT_ALIAS',
        True,
        comment=(
            'MYSQL_UPDATE_COLUMNS 生成的 UPSERT 写法（UTIL-03）：True = VALUES (...) AS `excluded`',
            'ON DUPLICATE KEY UPDATE col=`excluded`.col（需 MySQL 8.0.19+）；',
            'False = ON DUPLICATE KEY UPDATE col=VALUES(col)（MySQL 5.7 / MariaDB 用这个）',
        ),
        since='1.8.0',
    ),
    Setting('MYSQL_POOL_MIN', 2, '最小连接数', comment=('连接池',)),
    Setting('MYSQL_POOL_MAX', 30, '最大连接数'),
    Setting('MYSQL_POOL_SHARED_MODE', False, '连接池共享模式', ineffective=True),
    Setting(
        'MYSQL_HEALTH_CHECK_INTERVAL',
        300.0,
        '连接池健康检查间隔（秒）',
        ineffective=True,
    ),
    Setting('MYSQL_POOL_REPAIR_ATTEMPTS', 3, '连接池修复尝试次数', ineffective=True),
    Setting(
        'MYSQL_EXECUTE_MAX_RETRIES', 4, 'SQL 执行最大重试次数', comment=('执行重试',)
    ),
    Setting('MYSQL_EXECUTE_RETRY_DELAY', 0.8, '重试延迟系数'),
    Setting(
        'MYSQL_CHECK_TABLE_EXISTS',
        True,
        '初始化时检查表存在性',
        comment=('表检查',),
        ineffective=True,
    ),
    Section('6.3 SQLite', level=2),
    Setting('SQLITE_PATH', 'data', '数据库文件目录'),
    Setting('SQLITE_DB', 'crawlo', '数据库文件名（不含 .db）'),
    Setting('SQLITE_AUTO_UPDATE', False, 'INSERT OR REPLACE（默认 INSERT OR IGNORE）'),
    Setting('SQLITE_USE_TRANSACTION', False, '默认关闭事务（SQLite 单写锁）'),
    Setting('SQLITE_TABLE', None, '表名（默认 {spider_name}_items）'),
    Setting(
        'SQLITE_USE_BATCH',
        False,
        '默认不启用批量',
        comment=('通用配置（所有 SQL Pipeline 共享）',),
    ),
    Setting('SQLITE_BATCH_SIZE', 100, '批量大小'),
    Setting('SQLITE_UPDATE_COLUMNS', (), '指定更新字段'),
    Setting('SQLITE_INSERT_IGNORE', True, 'INSERT OR IGNORE'),
    Setting('SQLITE_EXECUTE_MAX_RETRIES', 3, '重试次数'),
    Setting('SQLITE_EXECUTE_RETRY_DELAY', 0.5, '重试延迟'),
    Setting(
        'LEGACY_SQL_MISSING_AS_EMPTY',
        False,
        comment=(
            'SQL 管道批量写入（SQLite / ClickHouse，PIPE-06）：默认取整批列的并集、缺失列写 NULL；',
            "True 恢复 1.7 的只取首行列（其余行多出的列被静默丢弃）+ 缺失列写 ''（计划 2.0 删除）",
        ),
        since='1.8.0',
        group='legacy',
    ),
    Section('6.4 PostgreSQL', level=2),
    Setting('PG_HOST', '127.0.0.1', 'PostgreSQL 主机地址'),
    Setting('PG_PORT', 5432, 'PostgreSQL 端口'),
    Setting('PG_USER', 'postgres', 'PostgreSQL 用户名'),
    Setting('PG_PASSWORD', '', 'PostgreSQL 密码', secret=True),
    Setting('PG_DB', 'crawlo', '数据库名'),
    Setting('PG_TABLE', None, '表名（默认 {spider_name}_items）'),
    Setting('PG_CONFLICT_COLUMNS', (), 'ON CONFLICT 冲突列（必需）'),
    Setting('PG_USE_BATCH', False, '默认不启用批量'),
    Setting('PG_BATCH_SIZE', 100, '批量大小'),
    Setting('PG_UPDATE_COLUMNS', (), 'DO UPDATE SET 指定字段'),
    Setting('PG_INSERT_IGNORE', False, 'ON CONFLICT DO NOTHING'),
    Setting('PG_AUTO_UPDATE', False, '覆盖整行'),
    Setting('PG_EXECUTE_MAX_RETRIES', 3, '重试次数'),
    Setting('PG_EXECUTE_RETRY_DELAY', 0.5, '重试延迟'),
    Setting('PG_USE_TRANSACTION', True, '默认开启事务'),
    Setting('PG_POOL_MIN', 2, '最小连接数'),
    Setting('PG_POOL_MAX', 10, '最大连接数'),
    Section('6.5 ClickHouse', level=2),
    Setting('CLICKHOUSE_HOST', '127.0.0.1', 'ClickHouse 地址'),
    Setting('CLICKHOUSE_PORT', 8123, 'HTTP 端口'),
    Setting('CLICKHOUSE_USER', 'default', '用户名'),
    Setting('CLICKHOUSE_PASSWORD', '', '密码', secret=True),
    Setting('CLICKHOUSE_DB', 'crawlo', '数据库名'),
    Setting('CLICKHOUSE_TABLE', None, '表名（默认 {spider_name}_items）'),
    Setting('CLICKHOUSE_USE_BATCH', True, '默认启用批量'),
    Setting('CLICKHOUSE_BATCH_SIZE', 10000, '批量大小'),
    Setting('CLICKHOUSE_EXECUTE_MAX_RETRIES', 3, '重试次数'),
    Setting('CLICKHOUSE_EXECUTE_RETRY_DELAY', 0.5, '重试延迟'),
    Setting(
        'CLICKHOUSE_UPSERT_MODE',
        'replacing',
        "'replacing' | 'collapsing' | 'insert_only'（ClickHousePipeline 从未使用该值）",
        ineffective=True,
    ),
    Setting('CLICKHOUSE_FALLBACK_THRESHOLD', 10, '降级阈值'),
    Section('6.6 MongoDB', level=2),
    Setting('MONGO_URI', 'mongodb://127.0.0.1:27017', 'MongoDB 连接字符串'),
    Setting('MONGO_DB', 'crawlo_db', '数据库名'),
    Setting('MONGO_COLLECTION', None, '集合名（默认 {spider_name}）'),
    Setting('MONGO_MAX_POOL_SIZE', 100, '最大连接池大小'),
    Setting('MONGO_MIN_POOL_SIZE', 10, '最小连接池大小'),
    Setting('MONGO_CONNECT_TIMEOUT_MS', 5000, '连接超时（毫秒）'),
    Setting('MONGO_SOCKET_TIMEOUT_MS', 30000, 'Socket 超时（毫秒）'),
    Setting('MONGO_USE_BATCH', False, '默认不启用批量'),
    Setting('MONGO_BATCH_SIZE', 100, '批量大小'),
    Setting('MONGO_EXECUTE_MAX_RETRIES', 3, '重试次数'),
    Setting('MONGO_EXECUTE_RETRY_DELAY', 0.5, '重试延迟'),
    Setting('MONGO_DEDUPLICATE_MODE', 'upsert', "'upsert'(覆盖) | 'insert'(跳过)"),
    Setting('MONGO_FALLBACK_THRESHOLD', 10, '降级阈值'),
    Section('6.7 Elasticsearch', level=2),
    Setting('ELASTICSEARCH_HOSTS', ['http://127.0.0.1:9200'], 'ES 节点列表'),
    Setting('ELASTICSEARCH_INDEX', None, '索引名（默认 {spider_name}）'),
    Setting('ELASTICSEARCH_TIMEOUT', 30, '请求超时（秒）'),
    Setting('ELASTICSEARCH_MAX_RETRIES', 3, '最大重试次数'),
    Setting('ELASTICSEARCH_USE_BATCH', True, '默认启用批量'),
    Setting('ELASTICSEARCH_BATCH_SIZE', 500, '批量大小'),
    Setting('ELASTICSEARCH_EXECUTE_MAX_RETRIES', 3, '重试次数'),
    Setting('ELASTICSEARCH_EXECUTE_RETRY_DELAY', 0.5, '重试延迟'),
    Setting('ELASTICSEARCH_FALLBACK_THRESHOLD', 10, '降级阈值'),
    Section('6.8 HBase', level=2),
    Setting('HBASE_HOST', '127.0.0.1', 'Thrift 服务地址'),
    Setting('HBASE_PORT', 9090, 'Thrift 端口'),
    Setting('HBASE_TABLE', None, '表名（默认 {spider_name}_data）'),
    Setting('HBASE_COLUMN_FAMILY', 'cf', '列族名'),
    Setting('HBASE_TIMEOUT', 30000, '连接超时（毫秒）'),
    Setting('HBASE_USE_BATCH', True, '默认启用批量'),
    Setting('HBASE_BATCH_SIZE', 100, '批量大小'),
    Section('6.9 CSV', level=2),
    Setting('CSV_DELIMITER', ',', '分隔符'),
    Setting('CSV_QUOTECHAR', '"', '引号字符'),
    Setting('CSV_INCLUDE_HEADERS', True, '是否写入表头'),
    Setting(
        'CSV_USE_BUFFER',
        False,
        '兼容保留：1.8.1 起每行在 process_item 返回前写入、并发行自动合并写入，不再攒批',
    ),
    Setting(
        'CSV_BATCH_SIZE', 100, '兼容保留：1.8.1 起不再推迟写入（见 CSV_USE_BUFFER）'
    ),
    Section('6.10 JSON', level=2),
    Setting('JSON_FILE', None, 'JSON Lines 输出文件路径'),
    Setting('JSON_ADD_METADATA', False, '是否添加爬取元数据'),
    Setting('JSON_ARRAY_FILE', None, 'JSON Array 输出文件路径'),
    Setting('JSON_ARRAY_MAX_ITEMS', 100000, '内存限流阈值'),
    Section('6.11 去重管道全局配置', level=2),
    Setting('DEFAULT_DEDUP_PIPELINE', 'crawlo.pipelines.MemoryDedupPipeline'),
    Setting(
        'FILTER_CLASS',
        'crawlo.filters.MemoryFilter',
        '请求去重过滤器（调度器使用；与上面的数据项去重管道不同）',
    ),
    Setting(
        'FILTER_DEBUG',
        False,
        '是否输出请求去重调试日志（内存 / Redis 过滤器；1.8 起默认 False）',
    ),
    Setting(
        'DUPEFILTER_INCLUDE_HEADERS',
        [],
        '纳入请求去重指纹的 header 列表（默认空=不参与，与 Scrapy 一致）',
    ),
    Setting(
        'DUPEFILTER_INCLUDE_META',
        [],
        '纳入请求去重指纹的 meta key 列表（默认空=不参与）',
    ),
    Setting(
        'FILTER_FSYNC',
        'interval',
        choices=('interval', 'always', 'close'),
        ignore_case=True,
        comment=(
            "MemoryFileFilter 落盘策略（QUE-09）：'interval'（默认，最多每 1 秒 flush+fsync 一次）|",
            "'always'（每条指纹 fsync，1.7 行为）| 'close'（只在关闭时 fsync）",
        ),
        since='1.8.0',
        group='behavior',
    ),
    Setting(
        'LEGACY_MEMORY_FILTER_EVICT',
        False,
        comment=(
            'MemoryFilter 达到 MEMORY_FILTER_MAX_CAPACITY 时：默认只告警、不删除指纹（避免重复抓取）；',
            'True 恢复 1.7 的随机淘汰（QUE-09，计划 2.0 删除）',
        ),
        since='1.8.0',
        group='legacy',
    ),
    Setting('BLOOM_FILTER_CAPACITY', 1000000, 'Bloom 过滤器容量'),
    Setting('BLOOM_FILTER_ERROR_RATE', 0.001, 'Bloom 过滤器错误率'),
    Setting(
        'REDIS_DEDUP_CLEANUP',
        False,
        '关闭时是否清理 Redis 指纹',
        comment=('MySQLDedupPipeline',),
    ),
    Setting(
        'MYSQL_DEDUP_TABLE',
        'item_fingerprints',
        'MySQLDedupPipeline 的指纹表名（连接信息复用 MYSQL_*）',
        since='1.8.0',
    ),
    Setting(
        'DB_DEDUP_TABLE',
        doc='旧名：去重表名',
        deprecated=True,
        alias=True,
        replaced_by='MYSQL_DEDUP_TABLE',
    ),
    Setting(
        'DB_HOST',
        'localhost',
        '旧去重库地址（设置时 MySQLDedupPipeline 仍优先使用）',
        comment=(
            '以下 DB_* 已弃用（SET-09）：MySQLDedupPipeline 默认复用 MYSQL_* 连接信息',
        ),
        deprecated=True,
        replaced_by='MYSQL_HOST',
    ),
    Setting('DB_PORT', 3306, '旧去重库端口', deprecated=True, replaced_by='MYSQL_PORT'),
    Setting(
        'DB_USER', 'root', '旧去重库用户', deprecated=True, replaced_by='MYSQL_USER'
    ),
    Setting(
        'DB_PASSWORD',
        '',
        '旧去重库密码',
        secret=True,
        deprecated=True,
        replaced_by='MYSQL_PASSWORD',
    ),
    Setting('DB_NAME', 'crawlo', '旧去重库名', deprecated=True, replaced_by='MYSQL_DB'),
    Section('7. 网络配置'),
    Section(
        '7.1 请求头',
        level=2,
        comment=(
            '只有安装了 Brotli 解码库时才声明 br：否则站点返回 br 压缩内容时，aiohttp（默认协议下载器）',
            '每个请求都报 "Can not decode content-encoding: br"，httpx 则把压缩字节当正文返回。',
            '需要 br 时安装 Brotli（pip install Brotli）即可自动启用。',
        ),
    ),
    Setting(
        '_BROTLI_AVAILABLE',
        Computed('brotli_available', 'bool', '是否安装了 Brotli'),
        '是否安装了 Brotli 解码库（内部值，决定默认 Accept-Encoding）',
    ),
    Setting(
        'DEFAULT_REQUEST_HEADERS',
        Computed(
            'default_request_headers',
            'dict',
            'Accept / Accept-Language / Accept-Encoding（装了 Brotli 时含 `br`）',
        ),
        '默认请求头',
    ),
    Setting(
        'USER_AGENT',
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36',
        '默认 User-Agent',
    ),
    Section('7.2 代理', level=2),
    Setting('PROXY_LIST', [], '静态代理列表'),
    Setting('PROXY_API_URL', '', '动态代理 API'),
    Setting(
        'PROXY_EXTRACTOR',
        'proxy',
        '代理提取方式：JSON 响应的顶层字段名（不支持 jsonpath/自定义函数）',
    ),
    Setting('PROXY_MAX_FAILED_ATTEMPTS', 3, '代理最大失败尝试次数'),
    Setting('PROXY_FAILED_TTL', 300, '拉黑代理的恢复时间（秒）'),
    Setting(
        'PROXY_API_TTL',
        0,
        '动态代理 API 结果缓存秒数（0=每次请求实时拉取；>0 启用缓存+并发单飞）',
    ),
    Section('7.3 域名过滤', level=2),
    Setting('ALLOWED_DOMAINS', [], '允许的域名列表'),
    Section('8. 反反爬虫配置'),
    Section('8.1 动态渲染中间件', level=2),
    Setting(
        'DYNAMIC_RENDER_ENABLED',
        True,
        '是否启用动态渲染中间件',
        comment=(
            '与 HybridDownloader 分层协作：中间件设置请求标记，下载器读取标记选择下载方式',
        ),
    ),
    Setting('DYNAMIC_RENDER_DEFAULT_DYNAMIC', False, '默认是否使用动态下载器'),
    Setting(
        'DYNAMIC_RENDER_CACHE_ENABLED',
        True,
        '已无作用（MW-06：不再按域名缓存 URL 模式命中结果）',
        ineffective=True,
    ),
    Setting('DYNAMIC_RENDER_DOMAINS', [], '需要动态渲染的域名列表'),
    Setting('DYNAMIC_RENDER_STATIC_DOMAINS', [], '静态内容域名列表'),
    Setting('DYNAMIC_RENDER_URL_PATTERNS', [], '动态内容 URL 模式'),
    Setting('DYNAMIC_RENDER_STATIC_PATTERNS', [], '静态内容 URL 模式'),
    Section('8.2 Cloudflare 绕过', level=2),
    Setting(
        'CLOUDFLARE_BYPASS_MAX_RETRIES',
        2,
        '反爬层：检测到 Cloudflare 挑战后换隐身浏览器重新请求的最大次数',
        comment=(
            '当检测到 Cloudflare 挑战页面时，自动使用隐身浏览器重新请求',
            '1.8 起 CloudflareBypassMiddleware 默认不启用，需加入 MIDDLEWARES（见第 4 节）',
        ),
    ),
    Setting(
        'CLOUDFLARE_BYPASS_DOWNLOADER',
        'cloakbrowser',
        '绕过时使用的下载器（单一下载器模式；中间件只读取下载器链）',
        ineffective=True,
        replaced_by='CLOUDFLARE_BYPASS_DOWNLOADER_CHAIN',
    ),
    Setting(
        'CLOUDFLARE_BYPASS_DOWNLOADER_CHAIN',
        ['cloakbrowser'],
        '渐进式升级链：当前下载器失败后自动尝试下一个',
    ),
    Setting(
        'CLOUDFLARE_BYPASS_COOKIE_CACHE_ENABLED',
        True,
        '成功绕过后将 cf_clearance cookie 缓存复用',
    ),
    Section('9. 监控与日志配置'),
    Section('9.1 健康检查', level=2),
    Setting(
        'HEALTH_CHECK_ENABLED',
        True,
        '旧开关：设为 False 时不运行 HealthCheckExtension（请改为从 EXTENSIONS 中移除）',
        deprecated=True,
        replaced_by='EXTENSIONS',
    ),
    Setting('HEALTH_CHECK_INTERVAL', 60, '健康检查间隔（秒）'),
    Section('9.2 日志', level=2),
    Setting(
        'SETTINGS_VALIDATION',
        'warn',
        choices=('warn', 'strict', 'off'),
        ignore_case=True,
        comment=(
            '配置校验（1.7.5 起）：按默认值推断类型校验、提示疑似拼写错误与无效配置项',
            'warn（默认，只记录警告）| strict（发现问题即报错，建议 CI 中使用）| off',
        ),
        since='1.7.5',
    ),
    Setting(
        'LOG_LEVEL',
        'INFO',
        '日志级别：DEBUG | INFO | WARNING | ERROR',
        choices=('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'),
        ignore_case=True,
    ),
    Setting('LOG_FILE', None, '日志文件路径'),
    Setting(
        'LOG_FILE_WHEN',
        'midnight',
        '日志轮转周期：midnight/S/M/H/D/W0-W6（TimedRotatingFileHandler）',
        choices=(
            'S',
            'M',
            'H',
            'D',
            'MIDNIGHT',
            'W0',
            'W1',
            'W2',
            'W3',
            'W4',
            'W5',
            'W6',
        ),
        ignore_case=True,
    ),
    Setting('LOG_FILE_BACKUP_COUNT', 7, '保留的轮转日志文件数（0=不限制）'),
    Setting(
        'LOG_FILE_UTF8_BACKUP',
        True,
        '日志文件与轮转备份统一 UTF-8（中文日志不乱码；False 时跟随 LOG_ENCODING）',
    ),
    Setting(
        'LOG_FILE_WORKER_ID',
        True,
        comment=(
            '分布式：日志文件名自动追加 worker_id（仅分布式进集群时生效，单机无副作用）。',
            '切换 CrawloConfig.distributed() 即自动开启，无需手动设置；显式设 False 可关闭。',
        ),
    ),
    Setting('LOG_FORMAT', '%(asctime)s - [%(name)s] - %(levelname)s: %(message)s'),
    Setting('LOG_ENCODING', 'utf-8'),
    Setting('STATS_DUMP', True, '是否周期性输出统计信息'),
    Setting(
        'STATS_BACKEND', 'memory', '统计后端：memory（默认）| redis | file | prometheus'
    ),
    Setting(
        'STATS_RECORD_DIR',
        None,
        '爬取结束时把最终统计写入该目录（crawlo run 默认为项目 logs/stats，供 crawlo stats 查看）',
        since='1.7.5',
    ),
    Setting(
        'LEGACY_STATS_PREFIXED_KEYS',
        False,
        comment=(
            '1.7.5 起统计输出（结束时的统计、crawlo stats 记录、检查点）的键名不再带 STATS_PREFIX 前缀；',
            "依赖旧键名（如 'crawlo:item_successful_count'）的监控脚本可设为 True 恢复，计划 2.0 删除",
        ),
        since='1.7.5',
        group='legacy',
    ),
    Setting(
        'LEGACY_EVENT_COUNTERS',
        False,
        comment=(
            '1.8 起 item / 调度计数在 PipelineManager / Scheduler 中直接累加，LogStats、HealthCheck 不再订阅',
            '逐请求事件（每请求少建任务）。设为 True 恢复旧的"经事件计数"方式，计划 2.0 删除（PIPE-10、EXT-04）',
        ),
        since='1.8.0',
        group='legacy',
    ),
    Setting(
        'LEGACY_QUEUE_PRIORITY_CALCULATOR',
        False,
        comment=(
            '1.8 起默认不再用 PriorityCalculator 改写请求优先级（它会把用户优先级再加一遍并按域名访问次数调整，',
            '使"降低优先级"实为提高、同优先级不按入队顺序）。设为 True 恢复，计划 2.0 删除（QUE-03）',
        ),
        since='1.8.0',
        group='legacy',
    ),
    Setting(
        'LEGACY_QUEUE_BACKPRESSURE',
        False,
        comment=(
            '队列 put 路径（QUE-04）：默认只保留硬上限（SCHEDULER_MAX_QUEUE_SIZE）与种子水位；',
            'True 时恢复内存队列 Semaphore 与"队列超过 BACKPRESSURE_RATIO 后每次入队 sleep"的背压延迟',
        ),
        since='1.8.0',
        group='legacy',
    ),
    Setting(
        'LEGACY_ENCODING_GB18030_VALVE',
        False,
        comment=(
            '编码检测（HTTP-02）：True 时恢复 1.7 的判定——GB18030 安全阀作用于 chardet 的任何结果、置信度低时',
            '逐个尝试东亚编码，无声明的繁中 / 日 / 韩 / 德 / 西语页面会被判成 gb18030（[09 B5]）',
        ),
        since='1.8.0',
        group='legacy',
    ),
    Setting(
        'LEGACY_ITEM_FINGERPRINT',
        True,
        comment=(
            '数据项去重指纹：True（1.8 默认）沿用旧算法，嵌套 dict 的键顺序会影响指纹；',
            'False 时嵌套结构递归排序，指纹稳定（2.0 起为默认，3.0 删除开关）。',
            '改为 False 后含嵌套字段的数据项指纹会变化，已持久化的去重记录不再命中（UTIL-07）',
        ),
        since='1.8.0',
        group='legacy',
    ),
    Setting(
        'LEGACY_RESPONSE_PASSTHROUGH',
        True,
        comment=(
            '被 ResponseFilterMiddleware 过滤的响应（非 2xx、且不在 ALLOWED_RESPONSE_CODES / handle_httpstatus_list 中）：',
            'True（1.8 默认）仍交给 callback（1.7 行为，每个状态码 WARNING 一次）；False（2.0 默认）交给',
            'errback(Failure(HttpError))，计 response_filtered/<状态码>。需要在 callback 中处理某状态码时，',
            "在 Spider 上设置 handle_httpstatus_list，或 meta['handle_httpstatus_list'] / meta['handle_httpstatus_all']（MW-03）",
        ),
        since='1.8.0',
        group='legacy',
    ),
    Setting(
        'LEGACY_STREAM_TRIM_UNACKED',
        False,
        comment=(
            'Redis Stream 主队列：1.8 起默认不再按 STREAM_MAX_LENGTH 裁剪（主 Stream 中只剩未投递 / 未确认的任务，',
            '裁剪即静默丢任务，[03 B20]）。设为 True 恢复旧的 XADD MAXLEN ~ 裁剪；队列长度由',
            'SCHEDULER_MAX_QUEUE_SIZE 与种子水位 SEED_QUEUE_WATERMARK 控制（QUE-06），计划 2.0 删除',
        ),
        since='1.8.0',
        group='legacy',
    ),
    Setting(
        'STREAM_HIGH_PRIORITY_THRESHOLD',
        100,
        comment=(
            'Redis Stream 双流：用户优先级 >= 本值的请求进高优流（默认 100 = RequestPriority.HIGH，QUE-05）。',
            '此前只要内部优先级 < 0 就进高优流，默认 DEPTH_PRIORITY=1 会使所有请求都进高优流',
        ),
        since='1.8.0',
        group='behavior',
    ),
    Setting(
        'LEGACY_REDIS_PRIORITY_MEMBER_HASH',
        False,
        comment=(
            'Redis ZSET 队列 member：默认 = 请求指纹 + 唯一后缀（QUE-07）；True 时新写入仍用旧的',
            'hash(url) & 0x7FFFFFFF（同 URL 不同 method/body 合并、31 位碰撞，[03 B3]）。读取两种都兼容',
        ),
        since='1.8.0',
        group='legacy',
    ),
    Setting(
        'LEGACY_ENGINE',
        False,
        comment=(
            '引擎选择（CORE-13，方案 3.15）：False 运行 1.8 新运行时（crawlo.core.runtime，1.8.0b1 起默认）；',
            'True 运行现有引擎（1.7 起的实现）。对外接口相同、无需修改用户代码；2.0 删除旧引擎与本开关',
        ),
        since='1.8.0',
        group='legacy',
    ),
    Setting(
        'LEGACY_SHARED_SETTINGS',
        False,
        comment=(
            '配置隔离（BOOT-03）：False 时每个未显式传 settings 的 CrawlerProcess() 持有框架全局配置的独立副本，',
            '互不影响；True 恢复 1.7 行为——所有无参 CrawlerProcess() 共享并可互相改写同一 SettingManager 对象',
            '（[02 BUG-12]）。在项目 settings.py 中设置，计划 2.0 删除',
        ),
        since='1.8.0',
        group='legacy',
    ),
    Setting(
        'LEGACY_RUN_MODE_OVERRIDES',
        False,
        comment=(
            'RUN_MODE 预设（BOOT-B8）：False（1.8 默认）时 standalone / distributed 预设只填补未显式设置的',
            'QUEUE_TYPE / FILTER_CLASS / DEFAULT_DEDUP_PIPELINE，settings.py 或运行时配置中写出的值保留；',
            'True 恢复 1.7 行为——预设无条件覆盖这三项。计划 2.0 删除',
        ),
        since='1.8.0',
        group='legacy',
    ),
    Setting(
        'CONCURRENCY_PER_DOMAIN',
        0,
        comment=(
            '新运行时（LEGACY_ENGINE=False）的限流（CORE-04）：每个域名同时在途的请求数上限，',
            '0 / None = 与 CONCURRENCY 相同（不额外限制）；现有引擎不读取本项',
        ),
        since='1.8.0',
        group='behavior',
    ),
    Setting(
        'LIMITER_MAX_WAITING',
        1000,
        comment=(
            '新运行时：已出队、尚未开始下载的请求数上限（防止把整个队列拉进内存）',
        ),
        since='1.8.0',
        group='behavior',
    ),
    Setting(
        'SEED_QUEUE_WATERMARK',
        0.5,
        comment=(
            '新运行时的种子水位（CORE-05）：队列长度 < 队列上限 × 本值时才从 start_requests 拉取下一个种子。',
            '回调产出的子请求不受队列上限阻塞（超过 2 倍上限时 WARNING 一次）',
        ),
        since='1.8.0',
    ),
    Setting(
        'DOWNLOADER_CLOSE_TIMEOUT',
        30.0,
        comment=(
            '关闭下载器的超时（秒，DL-11）：浏览器类下载器关闭较慢，此前写死 5 秒，超时会留下孤儿浏览器进程。',
            '超时只记录、不影响其他组件关闭',
        ),
        since='1.8.0',
        group='behavior',
    ),
    Setting('STATS_PREFIX', 'crawlo', '统计键前缀'),
    Setting(
        'PROMETHEUS_METRICS_PORT',
        9100,
        '指标暴露端口，设为 0 则自动分配可用端口',
        comment=("---- Prometheus 监控（STATS_BACKEND='prometheus' 时生效） ----",),
    ),
    Setting('PROMETHEUS_LABELS', {}, "额外标签，如 {'env': 'production'}"),
    Setting(
        'LOG_INTERVAL',
        60,
        'LogIntervalExtension 输出统计的间隔（秒）',
        since='1.8.0',
    ),
    Setting(
        'INTERVAL',
        doc='旧名：日志输出间隔（秒）',
        deprecated=True,
        alias=True,
        replaced_by='LOG_INTERVAL',
    ),
    Setting(
        'LOG_RETENTION_DAYS',
        7,
        '旧机制：设置时爬虫关闭时按天数清理日志文件；未设置时不清理（日志保留只由轮转份数决定）',
        deprecated=True,
        replaced_by='LOG_FILE_BACKUP_COUNT',
    ),
    Section('9.3 内存监控', level=2),
    Setting(
        'MEMORY_MONITOR_ENABLED',
        False,
        '旧开关：设为 True 时把 MemoryMonitorExtension 加入扩展（请改为写进 EXTENSIONS）',
        deprecated=True,
        replaced_by='EXTENSIONS',
    ),
    Setting('MEMORY_MONITOR_INTERVAL', 60, '内存监控检查间隔（秒）'),
    Setting('MEMORY_WARNING_THRESHOLD', 80.0, '内存使用率警告阈值（百分比）'),
    Setting('MEMORY_CRITICAL_THRESHOLD', 90.0, '内存使用率严重阈值（百分比）'),
    Section('9.4 MySQL 监控', level=2),
    Setting(
        'MYSQL_MONITOR_ENABLED',
        False,
        '旧开关：设为 True 时把 MySQLMonitorExtension 加入扩展（请改为写进 EXTENSIONS）',
        deprecated=True,
        replaced_by='EXTENSIONS',
    ),
    Setting('MYSQL_MONITOR_INTERVAL', 300, 'MySQL 监控检查间隔（秒）'),
    Section('9.5 Redis 监控', level=2),
    Setting(
        'REDIS_MONITOR_ENABLED',
        False,
        '旧开关：设为 True 时把 RedisMonitorExtension 加入扩展（请改为写进 EXTENSIONS）',
        deprecated=True,
        replaced_by='EXTENSIONS',
    ),
    Setting('REDIS_MONITOR_INTERVAL', 300, 'Redis 监控检查间隔（秒）'),
    Section('9.6 Eventloop Lag 探针', level=2),
    Setting(
        'EVENTLOOP_LAG_PROBE_ENABLED',
        True,
        '旧开关：设为 False 时不运行 EventloopLagProbe（请改为从 EXTENSIONS 中移除）',
        deprecated=True,
        replaced_by='EXTENSIONS',
    ),
    Setting('EVENTLOOP_LAG_SAMPLE_INTERVAL', 1.0, '采样间隔（秒）'),
    Setting('EVENTLOOP_LAG_PUBLISH_INTERVAL', 5.0, '指标发布/告警检查间隔（秒）'),
    Setting(
        'EVENTLOOP_LAG_WARN_THRESHOLD_MS', 200, 'P99 Lag >= 此值（毫秒）时开始计数'
    ),
    Setting('EVENTLOOP_LAG_WARN_CONSECUTIVE', 3, '连续 N 个发布周期都超阈值则打 WARN'),
    Section('10. 扩展配置'),
    Setting(
        'EXTENSIONS',
        [
            'crawlo.extensions.LogIntervalExtension',
            'crawlo.extensions.LogStats',
            'crawlo.extensions.CustomLoggerExtension',
            'crawlo.extensions.HealthCheckExtension',
            'crawlo.extensions.EventloopLagProbe',
        ],
        '扩展列表（也可写成 {路径: 优先级} 字典）；列入即启用',
        type=('dict', 'list'),
        comment=(
            '是否启用扩展只由本列表决定（SET-09）：监控类扩展不再另设 *_ENABLED 开关，需要时加入，例如',
            "  EXTENSIONS = ['crawlo.extensions.MemoryMonitorExtension']  # 与默认列表合并",
            '可选：MemoryMonitorExtension / MySQLMonitorExtension / RedisMonitorExtension',
        ),
        item_docs={
            'crawlo.extensions.LogIntervalExtension': '定时日志',
            'crawlo.extensions.LogStats': '统计信息',
            'crawlo.extensions.CustomLoggerExtension': '自定义日志',
            'crawlo.extensions.HealthCheckExtension': '健康检查 & dedup RPS 探针',
            'crawlo.extensions.EventloopLagProbe': '事件循环 Lag 探针',
        },
    ),
    Section('11. 通知系统配置'),
    Setting('NOTIFICATION_ENABLED', False, '是否启用通知系统'),
    Setting('NOTIFICATION_CHANNELS', [], '启用的通知渠道列表'),
    Setting(
        'NOTIFICATION_ALERT_CHANNELS',
        ['dingtalk'],
        '框架内置告警（Worker 心跳丢失、队列积压、事件循环延迟）发送的渠道列表'
        '（dingtalk / feishu / wecom / email / sms；EXT-08，此前固定为钉钉）',
    ),
    Section('钉钉', level=2),
    Setting('DINGTALK_WEBHOOK', '', '钉钉机器人 Webhook 地址'),
    Setting('DINGTALK_SECRET', '', '钉钉机器人密钥（加签验证）', secret=True),
    Setting('DINGTALK_KEYWORDS', [], '钉钉机器人关键词列表'),
    Setting('DINGTALK_AT_MOBILES', [], '需要 @ 的手机号列表'),
    Setting('DINGTALK_AT_USERIDS', [], '需要 @ 的用户 ID 列表'),
    Setting('DINGTALK_IS_AT_ALL', False, '是否 @ 所有人'),
    Section('飞书', level=2),
    Setting('FEISHU_WEBHOOK', '', '飞书机器人 Webhook 地址'),
    Setting('FEISHU_SECRET', '', '飞书机器人密钥（验证）', secret=True),
    Setting('FEISHU_AT_USERS', [], '需要 @ 的用户 ID 列表'),
    Setting('FEISHU_AT_MOBILE', [], '需要 @ 的手机号列表'),
    Setting('FEISHU_IS_AT_ALL', False, '是否 @ 所有人'),
    Section('企业微信', level=2),
    Setting('WECOM_WEBHOOK', '', '企业微信机器人 Webhook 地址'),
    Setting('WECOM_SECRET', '', '企业微信机器人密钥（验证）', secret=True),
    Setting('WECOM_AGENT_ID', '', '企业微信应用 AgentId'),
    Setting('WECOM_AT_USERS', [], '需要 @ 的用户 ID 列表'),
    Setting('WECOM_AT_MOBILE', [], '需要 @ 的手机号列表'),
    Setting('WECOM_IS_AT_ALL', False, '是否 @ 所有人'),
    Section(
        '12. 定时任务配置',
        comment=(
            '1.8 起定时任务配置改用 CRON_ 前缀（SET-09），与请求调度器的 SCHEDULER_* 区分；',
            '旧名 SCHEDULER_ENABLED / SCHEDULER_JOBS 等作为别名继续生效并告警，计划 2.0 删除',
        ),
    ),
    Section('基础配置', level=2),
    Setting('CRON_ENABLED', False, '是否启用定时任务', since='1.8.0'),
    Setting(
        'CRON_JOBS',
        [
            {
                'spider': 'spider_name',
                'cron': '*/2 * * * *',
                'enabled': True,
                'priority': 10,
                'max_retries': 3,
                'retry_delay': 60,
                'args': {},
            }
        ],
        '定时任务配置列表',
        comment=(
            '每个任务的字段：',
            '  spider      爬虫名称（对应 spider 的 name 属性）',
            "  cron        Cron 表达式（示例 '*/2 * * * *' 为每 2 分钟执行一次）",
            '  enabled     任务启用状态',
            '  priority    任务优先级',
            '  max_retries 最大重试次数',
            '  retry_delay 重试延迟（秒）',
            '  timeout     单次运行超时（秒，可选；未设置时用 CRON_JOB_TIMEOUT）',
            '  args        本次运行的 settings 覆盖（dict，键为配置名，如',
            "              {'CONCURRENCY': 4}），作为 process.crawl(settings=...) 传入；",
            '              不是爬虫参数；不读取 kwargs 字段',
        ),
        since='1.8.0',
    ),
    Setting('CRON_CHECK_INTERVAL', 1, '定时任务检查间隔（秒）', since='1.8.0'),
    Setting(
        'CRON_MAX_CONCURRENT',
        3,
        '爬虫实例最大并发数（同时运行的不同爬虫数量，非单个爬虫内部并发）',
        since='1.8.0',
    ),
    Setting(
        'CRON_JOB_TIMEOUT',
        7200,
        '单个任务超时时间（秒），长任务请调大',
        comment=(
            '首次运行与每次重试各自计时；超时后爬虫以 shutdown 结束（取消在途请求），',
            '超时计为一次失败，按 max_retries 重试',
        ),
        since='1.8.0',
    ),
    Setting(
        'SCHEDULER_GRACEFUL_SHUTDOWN_TIMEOUT',
        60,
        '定时任务守护进程停止时等待运行中任务完成的时长（秒）',
        comment=(
            '守护进程（crawlo schedule）收到 SIGINT / SIGTERM 后不再调度新任务；',
            '运行中的任务超过这个时长仍未完成时，爬虫以 shutdown 结束（取消在途请求；',
            '启用检查点且 CHECKPOINT_SAVE_ON_SIGNAL = True 时保存检查点），随后清理连接池并退出；',
            '再次发送信号立即强制退出（退出码 1）。',
            '集群 Worker 的优雅关闭见 CLUSTER_GRACEFUL_SHUTDOWN_TIMEOUT',
        ),
    ),
    Section('资源监控', level=2),
    Setting('CRON_RESOURCE_MONITOR_ENABLED', True, '是否启用资源监控', since='1.8.0'),
    Setting('CRON_RESOURCE_CHECK_INTERVAL', 300, '资源检查间隔（秒）', since='1.8.0'),
    Setting(
        'CRON_RESOURCE_LEAK_THRESHOLD',
        3600,
        '资源泄露检测阈值（秒）',
        since='1.8.0',
    ),
    Section('旧名（别名）', level=2),
    Setting(
        'SCHEDULER_ENABLED',
        doc='旧名',
        deprecated=True,
        alias=True,
        replaced_by='CRON_ENABLED',
    ),
    Setting(
        'SCHEDULER_JOBS',
        doc='旧名',
        deprecated=True,
        alias=True,
        replaced_by='CRON_JOBS',
    ),
    Setting(
        'SCHEDULER_CHECK_INTERVAL',
        doc='旧名',
        deprecated=True,
        alias=True,
        replaced_by='CRON_CHECK_INTERVAL',
    ),
    Setting(
        'SCHEDULER_MAX_CONCURRENT',
        doc='旧名',
        deprecated=True,
        alias=True,
        replaced_by='CRON_MAX_CONCURRENT',
    ),
    Setting(
        'SCHEDULER_JOB_TIMEOUT',
        doc='旧名',
        deprecated=True,
        alias=True,
        replaced_by='CRON_JOB_TIMEOUT',
    ),
    Setting(
        'SCHEDULER_RESOURCE_MONITOR_ENABLED',
        doc='旧名',
        deprecated=True,
        alias=True,
        replaced_by='CRON_RESOURCE_MONITOR_ENABLED',
    ),
    Setting(
        'SCHEDULER_RESOURCE_CHECK_INTERVAL',
        doc='旧名',
        deprecated=True,
        alias=True,
        replaced_by='CRON_RESOURCE_CHECK_INTERVAL',
    ),
    Setting(
        'SCHEDULER_RESOURCE_LEAK_THRESHOLD',
        doc='旧名',
        deprecated=True,
        alias=True,
        replaced_by='CRON_RESOURCE_LEAK_THRESHOLD',
    ),
    Section('高级配置', level=2),
    Setting(
        'SCHEDULER_TASK_CLEANUP_INTERVAL', 60, '任务清理间隔（秒）', ineffective=True
    ),
    Setting(
        'SCHEDULER_STATS_LOGGING_INTERVAL',
        300,
        '统计信息记录间隔（秒）',
        ineffective=True,
    ),
    Setting('SCHEDULER_ERROR_RETRY_DELAY', 30, '错误重试延迟（秒）', ineffective=True),
    Setting(
        'SCHEDULER_ERROR_LOG_RETENTION_DAYS', 30, '错误日志保留天数', ineffective=True
    ),
    Setting(
        'SCHEDULER_STATS_RETENTION_HOURS', 24, '统计信息保留小时数', ineffective=True
    ),
    Setting(
        'SCHEDULER_HEARTBEAT_INTERVAL',
        10,
        '心跳间隔（秒）',
        ineffective=True,
        replaced_by='CLUSTER_HEARTBEAT_INTERVAL',
    ),
    Setting(
        'SCHEDULER_RESOURCE_CLEANUP_ON_STOP',
        True,
        '停止时是否清理资源',
        ineffective=True,
    ),
    Setting(
        'SCHEDULER_MAX_RESOURCE_AGE', 7200, '资源最大存活时间（秒）', ineffective=True
    ),
    Section(
        '13. 自适应选择器配置',
        comment=(
            '当网站改版导致选择器失效时自动重新定位元素（选择器自愈）',
            "使用方式：items = response.css('.product', adaptive=True)",
        ),
    ),
    Setting(
        'ADAPTIVE_STORAGE_BACKEND',
        'sqlite',
        '存储后端：sqlite（单机）| redis（分布式）',
    ),
    Setting(
        'ADAPTIVE_SQLITE_PATH',
        '',
        'SQLite 数据库路径；留空时为 ~/.crawlo/adaptive/<PROJECT_NAME>.db'
        '（当前目录已有 1.8 之前的 adaptive_fingerprints.db 时继续使用它）',
    ),
    Setting(
        'ADAPTIVE_SIMILARITY_THRESHOLD',
        30.0,
        '最低相似度阈值（0-100），低于此值的匹配将被丢弃',
        min=0,
        max=100,
    ),
    Setting('ADAPTIVE_MAX_FINGERPRINT_ELEMENTS', 10, '每个选择器最多保存的元素指纹数'),
    Section(
        '14. 检查点持久化配置',
        comment=(
            '收到 SIGINT（Ctrl+C）或 SIGTERM 优雅关闭时保存检查点，下次运行从断点续爬',
            '保存内容：待处理请求 + 去重指纹（内存过滤器）+ 统计信息；进程崩溃时不会保存',
            '检查点默认关闭，两项都需在 settings.py 显式开启：',
            '  CHECKPOINT_ENABLED = True              # 启用检查点（启动时自动恢复）',
            '  CHECKPOINT_SAVE_ON_SIGNAL = True       # 收到 SIGINT / SIGTERM 时保存',
            '命令行控制：',
            '  crawlo run myspider                    # 若 CHECKPOINT_ENABLED=True，自动恢复检查点',
            '  crawlo run myspider --fresh            # 删除检查点后从头开始（--no-resume 同义）',
            '  crawlo run myspider --clean-checkpoint # 删除检查点并提示，从头开始',
        ),
    ),
    Setting('CHECKPOINT_ENABLED', False, '是否启用检查点功能（默认关闭）'),
    Setting(
        'CHECKPOINT_STORAGE',
        'json',
        '存储后端：json | sqlite',
        choices=('json', 'sqlite'),
    ),
    Setting(
        'CHECKPOINT_DIR',
        None,
        '存储根目录（默认为当前工作目录下的 .checkpoints）；'
        '检查点文件为 {CHECKPOINT_DIR}/{PROJECT_NAME}/{spider}.json（sqlite 为 .db）',
    ),
    Setting(
        'CHECKPOINT_SAVE_ON_SIGNAL',
        False,
        '收到 SIGINT（Ctrl+C）或 SIGTERM 时是否保存检查点（默认 False；需与 CHECKPOINT_ENABLED = True 同时设置，'
        '否则关闭时不保存）',
    ),
    Setting(
        'CHECKPOINT_RESTORE_STATS',
        False,
        comment=(
            '断点续爬时把检查点中的计数类统计累加回本次统计（CKPT-02；默认关闭，统计只反映本次运行）',
        ),
        since='1.8.0',
        group='behavior',
    ),
    # #########################################################################
    # 仅登记的配置：框架会读取、但没有默认值（不生成到 default_settings.py）
    # #########################################################################
    Section(
        '附录：无默认值的配置',
        comment=(
            '以下配置框架会读取，但没有默认值（读取处各自回退），不生成到 default_settings.py；',
            '登记在此是为了让配置校验把它们视为已知配置（不误报拼写错误）。',
        ),
    ),
    Setting(
        'ALLOWED_RESPONSE_CODES', doc='ResponseFilterMiddleware 额外放行的状态码列表'
    ),
    Setting(
        'DENIED_RESPONSE_CODES', doc='ResponseFilterMiddleware 额外拒绝的状态码列表'
    ),
    Setting(
        'ATTACHMENT_DOWNLOAD_DIR', doc="附件下载目录（未设置时为 './attachments'）"
    ),
    Setting('ATTACHMENT_ALLOWED_EXTENSIONS', doc='允许下载的附件扩展名列表'),
    Setting('ATTACHMENT_CREATE_DIRS', doc='是否自动创建附件目录（未设置时为 True）'),
    Setting('ATTACHMENT_MAX_FILE_SIZE', doc='附件最大字节数（未设置时为 50 MB）'),
    Setting(
        'ATTACHMENT_RENAME_DUPLICATES', doc='重名附件是否自动重命名（未设置时为 True）'
    ),
    Setting(
        'ATTACHMENT_VERIFY_CONTENT_TYPE',
        doc='是否校验附件 Content-Type（未设置时为 True）',
    ),
    Setting(
        'CRAWLO_MODE',
        doc='仅作为环境变量生效（覆盖 RUN_MODE 默认值）；写在 settings 中无效',
    ),
    Setting('CRAWLO_REDIS_URL', doc='仅作为环境变量生效（crawlo 命令行的 Redis 地址）'),
    Setting(
        'CSV_EXTRASACTION',
        doc="CsvPipeline 遇到表头外字段时的处理（未设置时为 'ignore'）",
    ),
    Setting(
        'CSV_FIELDNAMES', doc='CsvPipeline 表头字段顺序（未设置时取第一条数据项的字段）'
    ),
    Setting('DEDUP_DEBUG', doc='去重管道调试日志（未设置时为 False）'),
    Setting('DOWNLOADER_TYPE', doc="下载器类型简写（如 'httpx'），优先于 DOWNLOADER"),
    Setting('DOWNLOAD_DELAY_OVERRIDES', doc='按域名覆盖下载延迟：{域名: 秒}'),
    Setting('EMAIL_HOST', doc='邮件通知：SMTP 服务器'),
    Setting('EMAIL_PORT', doc='邮件通知：SMTP 端口（未设置时为 587）'),
    Setting('EMAIL_USERNAME', doc='邮件通知：SMTP 用户名'),
    Setting('EMAIL_PASSWORD', doc='邮件通知：SMTP 密码', secret=True),
    Setting('EMAIL_FROM', doc='邮件通知：发件人（未设置时为 EMAIL_USERNAME）'),
    Setting('EMAIL_TO', doc='邮件通知：收件人列表'),
    Setting('EMAIL_USE_TLS', doc='邮件通知：是否使用 TLS（未设置时为 True）'),
    Setting('ENGINE_DISPATCHER_CLASS', doc='新运行时的分发器类路径（测试 / 扩展用）'),
    Setting(
        'EXTENSIONS_STRICT',
        doc='扩展路径无法解析时是否报错（未设置时为 False，只告警）',
    ),
    Setting('HOST', doc="集群节点注册的主机名（未设置时为 'localhost'）"),
    Setting('LOG_DIR', doc="LOG_FILE 未设置时的日志目录（未设置时为 'logs'）"),
    Setting('LOG_ENABLE_CUSTOM', doc='是否启用 CustomLoggerExtension 的自定义日志'),
    Setting(
        'LOG_LEVEL_NUM', doc='Redis 去重过滤器的日志级别数值（未设置时为 20 = INFO）'
    ),
    Setting('LOG_LEVELS', doc="按模块设置日志级别：{'模块名': 'DEBUG'}"),
    Setting('LOG_CONSOLE_ENABLED', doc='是否输出到控制台（未设置时为 True）'),
    Setting('LOG_FILE_ENABLED', doc='是否写日志文件（未设置时为 True）'),
    Setting('LOG_CONSOLE_LEVEL', doc='控制台单独的日志级别（未设置时同 LOG_LEVEL）'),
    Setting('LOG_FILE_LEVEL', doc='日志文件单独的日志级别（未设置时同 LOG_LEVEL）'),
    Setting('LOG_INCLUDE_THREAD_ID', doc='日志中是否包含线程 ID'),
    Setting('LOG_INCLUDE_PROCESS_ID', doc='日志中是否包含进程 ID'),
    Setting('LOG_INCLUDE_MODULE_PATH', doc='日志中是否包含模块路径'),
    Setting(
        'MEMORY_FILTER_MAX_CAPACITY',
        doc='MemoryFilter 指纹容量上限（未设置时为 1000000）',
    ),
    Setting(
        'MEMORY_FILTER_CLEANUP_THRESHOLD',
        doc='MemoryFilter 清理阈值比例（未设置时为 0.8）',
    ),
    Setting('MEMORY_LEAK_THRESHOLD_MB', doc='内存监控：判定疑似泄漏的增长阈值（MB）'),
    Setting('MEMORY_MIN_TREND_POINTS', doc='内存监控：趋势判断所需的最少采样点'),
    Setting('MEMORY_STABLE_THRESHOLD_PCT', doc='内存监控：判定稳定的波动百分比'),
    Setting('MONGO_DATABASE', doc='MONGO_DB 的旧名（MONGO_DB 未设置时读取）'),
    Setting('PIPELINE_BATCH_SIZE', doc='通用批量管道的批量大小（未设置时为 100）'),
    Setting('PIPELINE_USE_BATCH', doc='通用批量管道是否启用批量（未设置时为 False）'),
    Setting(
        'PLAYWRIGHT_PROXY',
        doc='Playwright 下载器代理（Context 级；不回退 BROWSER_PROXY，请求的 request.proxy 变化时重建 Context）',
    ),
    Setting('PROCESSOR_BATCH_SIZE', doc='Processor 批处理大小（未设置时为 10）'),
    Setting('PROCESSOR_TIMEOUT', doc='Processor 批处理等待超时（秒，未设置时为 1.0）'),
    Setting(
        'REDIS_USERNAME',
        doc='REDIS_USER 的旧别名',
        deprecated=True,
        alias=True,
        replaced_by='REDIS_USER',
    ),
    Setting('REQUEST_DIR', doc='MemoryFileFilter 指纹文件目录'),
    Setting('REQUEST_RECORDER_ENABLED', doc='是否启用请求记录扩展（未设置时为 False）'),
    Setting(
        'REQUEST_RECORDER_OUTPUT_DIR',
        doc="请求记录输出目录（未设置时为 'requests_log'）",
    ),
    Setting(
        'REQUEST_RECORDER_MAX_FILE_SIZE',
        doc='请求记录单文件最大字节数（未设置时为 10 MB）',
    ),
    Setting(
        'SCHEDULER_QUEUE_NAME',
        doc='请求队列名（未设置时为 crawlo:{PROJECT_NAME}:queue:requests）',
    ),
    Setting('SMS_PROVIDER', doc='短信通知：服务商'),
    Setting('SMS_ACCESS_KEY_ID', doc='短信通知：AccessKey ID'),
    Setting('SMS_ACCESS_KEY_SECRET', doc='短信通知：AccessKey Secret', secret=True),
    Setting('SMS_SIGN_NAME', doc='短信通知：签名'),
    Setting('SMS_TEMPLATE_CODE', doc='短信通知：模板编号'),
    Setting('SMS_PHONE_NUMBERS', doc='短信通知：接收号码列表'),
    Setting(
        'SPIDER_BATCH_SIZE',
        doc='start_requests 每批产出的请求数（未设置时为 0 = 不分批）',
    ),
    Setting('SPIDER_NAME', doc='当前爬虫名（框架运行时写入）'),
    Setting(
        'STATS_FILE',
        doc="STATS_BACKEND='file' 时的统计文件路径（未设置时为 'stats.json'）",
    ),
    Setting(
        'STATS_REDIS_KEY',
        doc="STATS_BACKEND='redis' 时的统计键（未设置时为 'crawlo:stats'）",
    ),
    Setting(
        'STATS_REDIS_EXPIRE',
        doc="STATS_BACKEND='redis' 时统计键的过期秒数（未设置时为 0 = 不过期）",
    ),
    Setting(
        'STATS_REDIS_FLUSH_INTERVAL',
        doc="STATS_BACKEND='redis' 时本地累计的计数写入 Redis 的最长间隔秒数"
        "（未设置时为 5.0；0 = 只在关闭时写入）",
        since='1.8.0',
    ),
    Setting('USER_AGENT_ROTATION', doc='是否轮换 User-Agent（未设置时为 False）'),
    Setting(
        'USER_AGENT_TYPE',
        doc="轮换 User-Agent 的设备类型：desktop | mobile | all（未设置时为 'desktop'）",
    ),
    Setting('WORKER_ID', doc='Worker 标识（分布式，框架运行时写入）'),
)


# ---------------------------------------------------------------------------#
# 文档元数据：常用配置与可选值来源（只影响 docs/reference/settings.md）
# ---------------------------------------------------------------------------#

#: 常用配置 → 一句话用途（依据快速上手、项目模板与各指南中实际出现的配置选出）；
#: 配置参考页顶部据此生成"常用配置"索引表
COMMON_SETTINGS: Mapping[str, str] = MappingProxyType(
    {
        'PROJECT_NAME': '项目名：日志文件名与 Redis 键前缀',
        'RUN_MODE': '运行模式：单机 / 共享队列 / 分布式',
        'CONCURRENCY': '每个爬虫同时进行的请求数',
        'DOWNLOADER': '使用的下载器（默认混合下载器）',
        'DOWNLOAD_DELAY': '请求间隔（秒）',
        'QUEUE_TYPE': '请求队列类型（一般由 RUN_MODE 决定）',
        'DOWNLOAD_TIMEOUT': '单个请求的下载超时（秒）',
        'MAX_RETRY_TIMES': '请求失败后的最大重试次数',
        'RETRY_HTTP_CODES': '触发重试的状态码',
        'HYBRID_DEFAULT_PROTOCOL_DOWNLOADER': '混合下载器使用的协议下载器',
        'HYBRID_DEFAULT_DYNAMIC_DOWNLOADER': '混合下载器使用的浏览器下载器',
        'BROWSER_HEADLESS': '浏览器是否无头运行',
        'MIDDLEWARES': '启用 / 禁用下载中间件（与默认列表合并）',
        'PIPELINES': '启用数据管道（存储、导出）',
        'REDIS_URL': 'Redis 连接 URL（优先于分项）',
        'REDIS_HOST': 'Redis 主机（REDIS_URL 未设置时使用）',
        'JSON_FILE': 'JsonLinesPipeline 的输出文件',
        'DEFAULT_DEDUP_PIPELINE': '数据项去重管道（一般由 RUN_MODE 决定）',
        'FILTER_CLASS': '请求去重过滤器（一般由 RUN_MODE 决定）',
        'DEFAULT_REQUEST_HEADERS': '所有请求默认携带的请求头',
        'USER_AGENT': '默认 User-Agent',
        'PROXY_LIST': '静态代理列表（需启用 ProxyMiddleware）',
        'PROXY_API_URL': '动态代理 API（需启用 ProxyMiddleware）',
        'DYNAMIC_RENDER_DOMAINS': '这些域名的请求走浏览器渲染',
        'LOG_LEVEL': '日志级别',
        'LOG_FILE': '日志文件路径',
        'LOG_INTERVAL': '运行中输出统计日志的间隔（秒）',
        'STATS_RECORD_DIR': '爬取结束时写出统计记录的目录',
        'SETTINGS_VALIDATION': '配置校验：warn / strict / off',
        'CHECKPOINT_ENABLED': '断点续爬（检查点）总开关',
        'DOWNLOAD_DELAY_OVERRIDES': '按域名设置不同的请求间隔',
    }
)

#: 类路径 / 短名类配置的可选值来源。值为字符串时是来源名，由 scripts/gen_settings_doc.py
#: 从对应的注册表读取：
#:   downloader          下载器注册表（crawlo.downloader 的短名称与内置类，可写短名或完整路径）
#:   downloader_name     同上，只接受短名称（get_downloader_class 查注册表）
#:   protocol_downloader 短名称中不执行 JavaScript 的下载器（capabilities 无 javascript）
#:   dynamic_downloader  短名称中执行 JavaScript 的浏览器下载器
#:   filter              crawlo/filters 中 BaseFilter 的内置实现
#:   dedup_pipeline      crawlo.pipelines.dedup.__all__（去重管道）
#: 值为元组时是声明的可选值（代码中没有可读的注册表；一致性由
#: tests/arch/test_settings_doc_options.py 校验）
OPTION_SOURCES: Mapping[str, Union[str, Tuple[str, ...]]] = MappingProxyType(
    {
        'DOWNLOADER': 'downloader',
        'DOWNLOADER_TYPE': 'downloader_name',
        'HYBRID_DEFAULT_PROTOCOL_DOWNLOADER': 'protocol_downloader',
        'HYBRID_DEFAULT_DYNAMIC_DOWNLOADER': 'dynamic_downloader',
        'FILTER_CLASS': 'filter',
        'DEFAULT_DEDUP_PIPELINE': 'dedup_pipeline',
        # QueueType 中 QueueType.DISK 未集成到框架（QueueManager 不支持），不列出
        'QUEUE_TYPE': ('memory', 'redis', 'redis_stream', 'auto'),
        # StatsBackendFactory.from_settings 按字符串分支创建，没有注册表
        'STATS_BACKEND': ('memory', 'redis', 'file', 'prometheus'),
    }
)


def _doc_metadata(name: str) -> Dict[str, Any]:
    meta: Dict[str, Any] = {}
    if name in COMMON_SETTINGS:
        meta['common'] = COMMON_SETTINGS[name]
    source = OPTION_SOURCES.get(name)
    if isinstance(source, str):
        meta['options_from'] = source
    elif source:
        meta['options'] = tuple(source)
    return meta


def _build(entries) -> Tuple[Tuple[Union[Section, Setting], ...], Dict[str, Setting]]:
    """按 Section 顺序为每个 Setting 填充 section / subsection 与文档元数据，并检查重名"""
    built = []
    schema: Dict[str, Setting] = {}
    section = subsection = ''
    for entry in entries:
        if isinstance(entry, Section):
            if entry.level == 1:
                section, subsection = entry.title, ''
            else:
                subsection = entry.title
            built.append(entry)
            continue
        if entry.name in schema:
            raise ValueError(f"配置项重复定义：{entry.name}")
        entry = replace(
            entry,
            section=section,
            subsection=subsection,
            **_doc_metadata(entry.name),
        )
        schema[entry.name] = entry
        built.append(entry)
    unknown = (set(COMMON_SETTINGS) | set(OPTION_SOURCES)) - set(schema)
    if unknown:
        raise ValueError(
            f"COMMON_SETTINGS / OPTION_SOURCES 中有未登记的配置：{sorted(unknown)}"
        )
    return tuple(built), schema


ENTRIES, _SCHEMA = _build(ENTRIES)

#: 配置名 → Setting（只读，顺序与 ENTRIES 一致）
SCHEMA: Mapping[str, Setting] = MappingProxyType(_SCHEMA)

#: 弃用配置名 → 替代配置（无替代时为 None；SET-09，计划 2.0 删除）
DEPRECATED: Mapping[str, Optional[str]] = MappingProxyType(
    {name: s.replaced_by for name, s in _SCHEMA.items() if s.deprecated}
)

#: 旧名 → 新名：用户设置旧名时 SettingManager 把值转交给新名（SET-09）
ALIASES: Mapping[str, str] = MappingProxyType(
    {
        name: s.replaced_by
        for name, s in _SCHEMA.items()
        if s.deprecated and s.alias and s.replaced_by
    }
)


def default_of(name: str) -> Any:
    """配置项的默认值（深拷贝，调用方修改不影响 schema）；未登记或无默认值时返回 None"""
    setting = SCHEMA.get(name)
    if setting is None:
        return None
    return copy.deepcopy(setting.resolve_default())
