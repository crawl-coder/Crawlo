#!/usr/bin/python
# -*- coding:UTF-8 -*-
"""
Crawlo Downloader Module
========================
提供多种高性能异步下载器实现。

下载器类型:
- AioHttpDownloader: 基于aiohttp的高性能下载器
- CurlCffiDownloader: 支持浏览器指纹模拟的curl-cffi下载器
- HttpXDownloader: 支持HTTP/2的httpx下载器

核心类:
- DownloaderBase: 下载器基类（ABC）
- ActivateRequestManager: 活跃请求管理器
"""

import functools
import inspect
import warnings
from abc import abstractmethod, ABC
from typing import Final, Set, Optional, TYPE_CHECKING, Dict, Any

from crawlo.logging import get_logger
from crawlo.utils.misc import load_object, safe_get_config

# 未注入中间件管理器时按路径加载（DL-10：下载器层不导入同层的 middleware 包）
_MIDDLEWARE_MANAGER_PATH = 'crawlo.middleware.middleware_manager.MiddlewareManager'

if TYPE_CHECKING:
    from crawlo.http.response import Response


class _ActivatedRequest:
    """类式上下文管理器（非生成器），避免 Python 3.12 asynccontextmanager + athrow(CancelledError) bug"""

    __slots__ = ('_mgr', '_request', '_success')

    def __init__(self, mgr: 'ActivateRequestManager', request):
        self._mgr = mgr
        self._request = request
        self._success = False

    async def __aenter__(self):
        self._mgr.add(self._request)
        return self._request

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if exc_type is None:
            self._success = True
        self._mgr.remove(self._request, self._success)
        return False  # 不抑制异常，让其向上传播


class ActivateRequestManager:
    """活跃请求管理器 - 跟踪和管理正在处理的请求"""

    def __init__(self):
        self._active: Final[Set[Any]] = set()
        self._total_requests: int = 0
        self._completed_requests: int = 0
        self._failed_requests: int = 0

    def add(self, request):
        """Add active request"""
        self._active.add(request)
        self._total_requests += 1
        return request

    def remove(self, request, success: bool = True):
        """Remove active request and update statistics"""
        self._active.discard(request)
        if success:
            self._completed_requests += 1
        else:
            self._failed_requests += 1

    def __call__(self, request):
        """返回类式上下文管理器（非 asynccontextmanager 生成器）"""
        return _ActivatedRequest(self, request)

    def __len__(self):
        """Return current active request count"""
        return len(self._active)

    def get_stats(self) -> Dict[str, Any]:
        """Get request statistics"""
        completed = self._completed_requests + self._failed_requests
        return {
            'active_requests': len(self._active),
            'total_requests': self._total_requests,
            'completed_requests': self._completed_requests,
            'failed_requests': self._failed_requests,
            'success_rate': (
                self._completed_requests / completed * 100 if completed > 0 else 100.0
            ),
        }

    def reset_stats(self):
        """Reset statistics (does not clear _active — ongoing requests preserved)"""
        self._total_requests = 0
        self._completed_requests = 0
        self._failed_requests = 0


def _utf8_content_type_headers(headers: Dict[str, Any]) -> Dict[str, Any]:
    """浏览器下载器把 page.content() 按 utf-8 编码作为 body，
    这里同步把 Content-Type 的 charset 改写为 utf-8，避免按原 charset（如 gbk）解码出乱码。"""
    result = {}
    content_type = None
    ct_key = 'Content-Type'
    for key, value in (headers or {}).items():
        if isinstance(key, str) and key.lower() == 'content-type':
            ct_key, content_type = key, value
        else:
            result[key] = value
    mime = str(content_type).split(';', 1)[0].strip() if content_type else ''
    result[ct_key] = f"{mime or 'text/html'}; charset=utf-8"
    return result


def _template_close(close):
    """把子类的 ``close`` 包装为模板方法（DL-11）：只执行一次，结束后置 ``_closed``。

    子类不必调用 ``super().close()``；重复关闭直接返回（此前部分下载器关闭时清空了
    logger 等引用，第二次关闭会抛 AttributeError）。
    """

    @functools.wraps(close)
    async def wrapper(self, *args, **kwargs):
        if getattr(self, '_closing_done', False):
            return None
        try:
            return await close(self, *args, **kwargs)
        finally:
            self._closing_done = True
            self._closed = True

    wrapper.__crawlo_template_close__ = True  # type: ignore[attr-defined]
    return wrapper


def http2_enabled(settings) -> bool:
    """``DOWNLOAD_HTTP2`` 是否开启（DL-12）；只认显式的真值（布尔 / 1 / "true" 等）"""
    if settings is None:
        return False
    try:
        value = settings.get("DOWNLOAD_HTTP2", False)
    except Exception:
        return False
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return value is True or (type(value) is int and value == 1)


class DownloaderBase(ABC):
    """下载器基类 — 所有下载器实现应继承此类

    生命周期（DL-11）：``open()``（同步）/ ``aopen()``（异步，默认调用 ``open()``；新运行时优先使用）
    → ``fetch()`` / ``download()`` → ``close()``（模板方法：只执行一次）。
    ``idle()`` 由基类按整个 ``fetch()``（含中间件阶段）的在途数判断，子类不应覆盖。
    """

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        close = cls.__dict__.get('close')
        if close is not None and inspect.iscoroutinefunction(close):
            if not getattr(close, '__crawlo_template_close__', False):
                cls.close = _template_close(close)  # type: ignore[method-assign]
        if 'idle' in cls.__dict__ and not cls.__module__.startswith('crawlo.'):
            warnings.warn(
                f"{cls.__qualname__} 覆盖了 DownloaderBase.idle()：基类按整个 fetch()"
                "（含中间件阶段）统计在途请求，子类覆盖只看下载阶段会误报空闲（[04 X6]）。"
                "1.8 仍使用子类实现，计划 2.0 起忽略",
                DeprecationWarning,
                stacklevel=2,
            )

    #: 下载器能力（DL-12）：``'http2'``（支持 HTTP/2）、``'tls_fingerprint'``（模拟浏览器 TLS 指纹）、
    #: ``'javascript'``（执行页面脚本）。``DOWNLOAD_HTTP2`` / ``meta['http2']`` 据此路由
    capabilities: frozenset = frozenset()

    if TYPE_CHECKING:
        # 组合根 / HybridDownloader 在实例上动态设置（_HttpDownloaderBase 带默认值 False），
        # 浏览器下载器不读取；此处仅向类型检查器声明，运行时不新增类属性
        concurrency_managed: bool

    def __init__(self, crawler):
        self.crawler = crawler
        self._active = ActivateRequestManager()
        self.middleware: Optional[Any] = None  # MiddlewareManager，由引擎注入
        self.logger = get_logger(self.__class__.__name__)
        self._closed = False
        self._stats_enabled = safe_get_config(
            crawler.settings, "DOWNLOAD_STATS", True, bool
        )

    @classmethod
    def create_instance(cls, *args, **kwargs):
        """创建下载器实例"""
        return cls(*args, **kwargs)

    def open(self) -> None:
        """Initialize downloader"""
        if self._closed:
            raise RuntimeError(
                f"{self.__class__.__name__} is closed, cannot be reopened"
            )

        downloader_class = f"{type(self).__module__}.{type(self).__name__}"

        # 判断是否为 HybridDownloader 的子下载器（不重复打印启用日志）
        is_hybrid = type(self).__name__ == 'HybridDownloader'
        is_sub_downloader = False
        if not is_hybrid and self.crawler and self.crawler.settings:
            main_downloader_cls = self._get_main_downloader_cls()
            if (
                main_downloader_cls
                and main_downloader_cls.__name__ == 'HybridDownloader'
            ):
                is_sub_downloader = not isinstance(self, main_downloader_cls)

        if not is_sub_downloader and not is_hybrid:
            self.logger.info(f"enabled downloader: {downloader_class}")
            if http2_enabled(self.crawler.settings) and (
                'http2' not in type(self).capabilities
            ):
                # DL-12：只有 HybridDownloader 会按请求路由到支持 HTTP/2 的下载器
                raise RuntimeError(
                    f"DOWNLOAD_HTTP2=True，但下载器 {type(self).__name__} 不支持 HTTP/2。"
                    "请使用 DOWNLOADER='crawlo.downloader.HybridDownloader'（默认，按请求路由到 "
                    "httpx / curl_cffi）或 DOWNLOADER_TYPE='httpx'（需 pip install 'httpx[http2]'）"
                    " / 'curl_cffi'"
                )

        concurrency = safe_get_config(self.crawler.settings, "CONCURRENCY", 8, int)
        self.logger.debug(
            "%s <Downloader class: %s> <Concurrency: %s>",
            self.crawler.spider,
            downloader_class,
            concurrency,
        )

        try:
            # MW-02：中间件管理器只在未注入时创建。新运行时由组合根创建唯一实例并注入；
            # HybridDownloader 把自己的实例注入子下载器（子下载器的 download 由 Hybrid 直接调用，
            # 此前各自创建的管理器从未被使用，却重复实例化全部中间件、重复订阅事件）
            # DL-10：中间件管理器由引擎创建并注入；未注入（单独使用下载器）时按路径加载，
            # 下载器层不再导入同层的 middleware 包
            if self.middleware is None:
                manager_cls = globals().get('MiddlewareManager') or load_object(
                    _MIDDLEWARE_MANAGER_PATH
                )
                self.middleware = manager_cls.create_instance(self.crawler)
            # 暴露给 Processor 以执行中间件 open/close 生命周期钩子。
            # 只由最先 open 的下载器赋值（HybridDownloader 先于其子下载器 open，
            # 赋值的是实际处理请求的那个 manager）。
            if getattr(self.crawler, 'middleware_manager', None) is None:
                self.crawler.middleware_manager = self.middleware
            self.logger.debug("%s middleware initialized", self.__class__.__name__)
        except Exception as e:
            self.logger.error(f"Middleware initialization failed: {e}")
            raise

    async def aopen(self) -> None:
        """异步打开（DL-11）：默认调用 ``open()``。需要异步初始化（如启动浏览器）的下载器覆盖它，
        避免在事件循环里同步阻塞；新运行时的组合根优先调用它"""
        self.open()

    def _get_main_downloader_cls(self):
        """解析 settings 中配置的主下载器类（避免字符串匹配，使用 isinstance）"""
        from . import DOWNLOADER_MAP

        main_downloader_name = self.crawler.settings.get('DOWNLOADER')
        if not main_downloader_name:
            return None
        # 支持完整类路径（如 'crawlo.downloader.hybrid_downloader.HybridDownloader'）
        # 和短名称（如 'hybrid'）
        if main_downloader_name in DOWNLOADER_MAP:
            return DOWNLOADER_MAP[main_downloader_name]
        # 尝试按完整类路径加载
        try:
            from crawlo.utils.misc import load_object

            return load_object(main_downloader_name)
        except Exception:
            return None

    async def fetch(self, request) -> 'Optional[Response]':
        """Fetch request response (with middleware processing)"""
        if self._closed:
            raise RuntimeError(f"{self.__class__.__name__} is closed")
        if not self.middleware:
            raise RuntimeError("Middleware not initialized")

        async with self._active(request):
            try:
                response = await self.middleware.download(request)
                return response
            except Exception as e:
                self.logger.debug(
                    "Download failed for %s: %s: %s", request.url, type(e).__name__, e
                )
                raise

    @abstractmethod
    async def download(self, request) -> 'Optional[Response]':
        """Download method that subclasses must implement（返回 None 表示未取得响应）"""
        pass

    async def close(self) -> None:
        """Close downloader and cleanup resources"""
        if not self._closed:
            self._closed = True
            self.logger.debug("%s closed", self.__class__.__name__)

    def idle(self) -> bool:
        """Check if idle (no active requests) — 替代 bool() 判断"""
        return len(self._active) == 0

    def __len__(self) -> int:
        """Return active request count"""
        return len(self._active)

    def get_stats(self) -> Dict[str, Any]:
        """Get downloader statistics"""
        base_stats = {
            'downloader_class': self.__class__.__name__,
            'is_idle': self.idle(),
            'is_closed': self._closed,
        }
        if self._stats_enabled:
            base_stats.update(self._active.get_stats())
        return base_stats

    def reset_stats(self):
        """Reset statistics"""
        if self._stats_enabled:
            self._active.reset_stats()

    def health_check(self) -> Dict[str, Any]:
        """Health check"""
        return {
            'status': 'healthy'
            if not self._closed and self.middleware
            else 'unhealthy',
            'active_requests': len(self._active),
            'middleware_ready': self.middleware is not None,
            'closed': self._closed,
        }


# ============================================================
# 具体下载器按需导入（DL-02）
# ------------------------------------------------------------
# 此前 import crawlo.downloader 会立即导入全部 8 个实现（拉起 aiohttp / httpx /
# curl_cffi 等），依赖缺失的类静默变成 None，并改写 __module__ 为短路径。
# 现在：访问类名时才导入；依赖缺失时抛出带安装提示的 ImportError；不改写 __module__。
# ============================================================

import importlib as _importlib  # noqa: E402
import importlib.util as _importlib_util  # noqa: E402

from crawlo.utils import plugins as _plugins  # noqa: E402

# 类名 -> (模块名, 需要的第三方包, pip extra)
# 类名 -> (实现模块, 依赖包, setup.cfg 中的 extras 名；None = 随 crawlo 安装)
_BUILTIN_DOWNLOADERS: Dict[str, tuple] = {
    'AioHttpDownloader': ('aiohttp_downloader', 'aiohttp', None),
    'HttpXDownloader': ('httpx_downloader', 'httpx', None),
    'CurlCffiDownloader': ('cffi_downloader', 'curl_cffi', None),
    'DrissionPageDownloader': ('drissionpage_downloader', 'DrissionPage', 'render'),
    'PlaywrightDownloader': ('playwright_downloader', 'playwright', 'render'),
    'HybridDownloader': ('hybrid_downloader', None, None),
    'CloakBrowserDownloader': (
        'cloakbrowser_downloader',
        'cloakbrowser',
        'stealth',
    ),
    'CamoufoxDownloader': ('camoufox_downloader', 'camoufox', 'render'),
}
# 配置中可用的短名称
_SHORT_NAMES: Dict[str, str] = {
    'aiohttp': 'AioHttpDownloader',
    'httpx': 'HttpXDownloader',
    'curl_cffi': 'CurlCffiDownloader',
    'cffi': 'CurlCffiDownloader',
    'drissionpage': 'DrissionPageDownloader',
    'playwright': 'PlaywrightDownloader',
    'hybrid': 'HybridDownloader',
    'cloakbrowser': 'CloakBrowserDownloader',
    'camoufox': 'CamoufoxDownloader',
}


def _load_builtin(class_name: str):
    module_name, package, extra = _BUILTIN_DOWNLOADERS[class_name]
    try:
        module = _importlib.import_module(f'crawlo.downloader.{module_name}')
    except ImportError as e:
        from crawlo.utils.optional_deps import install_hint

        hint = f"pip install 'crawlo[{extra}]'" if extra else install_hint(package)
        raise ImportError(
            f"{class_name} 需要可选依赖 {package or ''}，当前不可用：{e}。安装：{hint}"
        ) from e
    cls = getattr(module, class_name)
    globals()[class_name] = cls  # 缓存，后续访问不再走 __getattr__
    return cls


def __getattr__(name: str):
    if name in _BUILTIN_DOWNLOADERS:
        return _load_builtin(name)
    if name == 'MiddlewareManager':
        # 兼容 1.7 的 ``crawlo.downloader.MiddlewareManager`` 访问 / 打补丁（DL-10 起不再模块级导入）
        return load_object(_MIDDLEWARE_MANAGER_PATH)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _dependency_installed(class_name: str) -> bool:
    package = _BUILTIN_DOWNLOADERS[class_name][1]
    return package is None or _importlib_util.find_spec(package) is not None


def available_downloaders() -> Dict[str, str]:
    """返回依赖已安装、可直接使用的内置下载器：短名称 -> 类名（不导入实现模块）"""
    return {
        short: cls_name
        for short, cls_name in _SHORT_NAMES.items()
        if _dependency_installed(cls_name)
    }


class _LazyDownloaderMap(dict):
    """统一插件注册表的 downloader 分区：内置项以类名占位，首次访问时才导入。

    用户注册的下载器直接存类对象；内置项缺依赖时访问抛 ImportError（带安装提示）。
    """

    def _resolve(self, key, value):
        if isinstance(value, str) and value in _BUILTIN_DOWNLOADERS:
            value = _load_builtin(value)
            dict.__setitem__(self, key, value)
        return value

    def __getitem__(self, key):
        return self._resolve(key, dict.__getitem__(self, key))

    def get(self, key, default=None):
        if key not in self:
            return default
        return self[key]

    def _usable_keys(self):
        # 遍历时跳过依赖缺失的内置项（与旧版本"映射中不含不可用下载器"一致）
        for key in self.keys():
            value = dict.__getitem__(self, key)
            if isinstance(value, str) and value in _BUILTIN_DOWNLOADERS:
                if not _dependency_installed(value):
                    continue
            yield key

    def values(self):
        return [self[k] for k in self._usable_keys()]

    def items(self):
        return [(k, self[k]) for k in self._usable_keys()]


def _install_downloader_map() -> Dict[str, Any]:
    existing = _plugins.registry('downloader')
    lazy = _LazyDownloaderMap({k: v for k, v in _SHORT_NAMES.items()})
    lazy.update(existing)  # 保留已注册的用户下载器
    _plugins.install_registry('downloader', lazy)
    return lazy


# DOWNLOADER_MAP 就是统一插件注册表的 downloader 分区（同一个对象，BOOT-06）
DOWNLOADER_MAP = _install_downloader_map()


__all__ = [
    'DownloaderBase',
    'ActivateRequestManager',
    'DOWNLOADER_MAP',
    'available_downloaders',
    'get_downloader_class',
] + [name for name in _BUILTIN_DOWNLOADERS if _dependency_installed(name)]


def get_downloader_class(name: str):
    """根据名称获取下载器类"""
    if name in DOWNLOADER_MAP:
        return DOWNLOADER_MAP[name]
    raise ValueError(
        f"未知的下载器类型: {name}。可用类型: {list(DOWNLOADER_MAP.keys())}"
    )


def register_downloader(name: str, cls) -> None:
    """注册自定义下载器到全局映射（P3-2 统一扩展点）。

    Args:
        name: 下载器短名称（如 'my_downloader'），可在 settings 的
            DOWNLOADER 中直接使用
        cls: 下载器类（需继承 DownloaderBase）
    """
    if not name or not isinstance(name, str):
        raise ValueError(f"下载器名称必须是非空字符串，got {name!r}")
    _plugins.register('downloader', name, cls)


def unregister_downloader(name: str) -> bool:
    """注销自定义下载器（内置下载器也可注销，谨慎使用）。"""
    existed = name in DOWNLOADER_MAP
    if existed:
        del DOWNLOADER_MAP[name]
    return existed


__all__ += ['register_downloader', 'unregister_downloader']
