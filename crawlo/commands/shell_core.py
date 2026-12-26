#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
CrawloShell 核心类
==================
交互式终端的核心实现，提供 fetch、view 等功能。

事件循环模型（CLI-04，修 [11 B6]）：每个 ``CrawloShell`` 在后台线程里常驻一个事件循环，
下载器 / aiohttp session 只在这个 loop 上创建和使用：

- 同步 ``fetch()``（原生 Console / IPython 默认）经 ``run_coroutine_threadsafe`` 提交到该 loop；
- ``await fetch_async()``（IPython ``%autoawait``，每个 cell 可能是不同的 loop）同样转发到该 loop；
- 控制台在主线程同步运行，不再放进 ``asyncio.run(shell.start())`` 的协程里。

此前 ``_run_async`` 每次新开线程 + 新 loop，而 session 绑定第一次使用的 loop：
``fetch()`` 只能成功一次，之后报 "attached to a different loop" 并泄漏 session。
"""

import os
import asyncio
import tempfile
import webbrowser
import atexit
import threading
from typing import Optional, Any, Dict

from crawlo.logging import get_logger
from crawlo.http.request import Request
from crawlo.http.response import Response
from crawlo.settings.setting_manager import SettingManager
from crawlo.downloader.standalone import (
    StandaloneConfig,
    StandaloneFetcher,
    create_session,
)


class _ShellLoop:
    """后台线程中常驻的事件循环（shell 下载器只在这个 loop 上运行）"""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self.thread = threading.Thread(
            target=self._run, name='crawlo-shell-loop', daemon=True
        )
        self.thread.start()
        self._ready.wait()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.call_soon(self._ready.set)
        try:
            self.loop.run_forever()
        finally:
            try:
                self.loop.run_until_complete(self.loop.shutdown_asyncgens())
            except Exception as e:
                get_logger(__name__).debug("Suppressed exception: %s", e)
            self.loop.close()

    @property
    def alive(self) -> bool:
        return self.thread.is_alive() and not self.loop.is_closed()

    def in_loop_thread(self) -> bool:
        return threading.current_thread() is self.thread

    def submit(self, coro):
        """提交协程，返回 concurrent.futures.Future"""
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def stop(self, timeout: float = 5.0) -> None:
        if self.loop.is_closed():
            return
        self.loop.call_soon_threadsafe(self.loop.stop)
        if not self.in_loop_thread():
            self.thread.join(timeout)


class _MockCrawler:
    """轻量级 Crawler 替身，供 Shell 中的下载器使用

    模拟完整 Crawler 接口，避免中间件初始化时因缺少属性而崩溃。
    """

    def __init__(self, settings=None):
        if settings is None:
            # 使用默认 SettingManager
            try:
                # SettingManager 已在顶部导入
                self.settings = SettingManager()
            except Exception as e:
                get_logger(__name__).warning(
                    f"Failed to create SettingManager, using empty dict: {e}"
                )
                self.settings = {}
        elif isinstance(settings, dict):
            # 合并 dict 到 SettingManager
            try:
                # SettingManager 已在顶部导入
                sm = SettingManager()
                for k, v in settings.items():
                    sm.attributes[k] = v
                self.settings = sm
            except Exception as e:
                get_logger(__name__).warning(
                    f"Failed to create SettingManager, using dict: {e}"
                )
                self.settings = settings
        else:
            # 已经是配置对象，直接使用
            self.settings = settings

        self.spider = _MockSpider()
        self.engine = None
        self.stats = None


class _MockSpider:
    """轻量级 Spider 替身"""

    name = 'shell'

    def __str__(self):
        return self.name


class CrawloShell:
    """
    Crawlo 交互式终端

    提供交互式环境：
    - fetch(url): 抓取页面并更新 request/response
    - view(response): 在浏览器中预览页面
    - 支持 IPython（await 异步代码）和原生 Console 降级
    """

    def __init__(self, settings: Optional[Any] = None):
        """
        初始化 Shell

        Args:
            settings: 项目配置对象
        """
        self.settings = settings or {}
        self.logger = get_logger(self.__class__.__name__)

        # 环境变量
        self.request: Optional[Request] = None
        self.response: Optional[Response] = None

        # 内部状态
        self._downloader = None
        self._loop: Optional[_ShellLoop] = None  # 后台常驻 loop（首次使用时创建）
        self._loop_lock = threading.Lock()
        self._temp_files = []
        self._user_ns = {}  # 交互式终端命名空间

        # 注册清理
        atexit.register(self._cleanup_temp_files)

    # ==================== 核心方法 ====================

    async def fetch(self, url: str, **kwargs) -> Optional[Response]:
        """
        抓取 URL 并更新环境中的 request/response

        Args:
            url: 目标 URL
            **kwargs: 额外请求参数（如 headers, cookies, meta 等）

        Returns:
            Response 对象，失败时返回 None
        """
        try:
            # 延迟初始化下载器
            downloader = await self._get_downloader()
            if downloader is None:
                self.logger.error("下载器初始化失败")
                return None

            # 创建 Request
            self.request = Request(url=url, **kwargs)

            # 执行下载（在 shell 的常驻 loop 上，session 始终绑定同一个 loop）
            self.response = await self._on_shell_loop(downloader.fetch(self.request))

            if self.response:
                status = getattr(
                    self.response, 'status_code', getattr(self.response, 'status', '?')
                )
                self.logger.info(f"Fetched {url} (status={status})")

                # 更新交互式命名空间中的 request/response
                self._user_ns['request'] = self.request
                self._user_ns['response'] = self.response
            else:
                self.logger.warning(f"Failed to fetch {url}")

            return self.response

        except Exception as e:
            self.logger.error(f"Error fetching {url}: {type(e).__name__}: {e}")
            return None

    def sync_fetch(self, url: str, **kwargs) -> Optional[Response]:
        """
        同步版本的 fetch（供原生 Console 使用）

        Args:
            url: 目标 URL
            **kwargs: 额外请求参数

        Returns:
            Response 对象，失败时返回 None
        """
        return self._run_async(self.fetch(url, **kwargs))

    async def from_curl(self, curl_cmd: str, **kwargs) -> Optional[Response]:
        """
        从 curl 命令创建请求并抓取

        解析浏览器 DevTools 复制的 curl 命令，自动转换为 Crawlo Request 并执行。

        Args:
            curl_cmd: 完整的 curl 命令字符串
            **kwargs: 额外覆盖参数（如 meta, callback 等）

        Returns:
            Response 对象，失败时返回 None

        Example::

            from_curl('curl https://api.example.com -H "Authorization: Bearer xxx"')
        """
        try:
            from crawlo.http.curl import CurlParser
        except ImportError:
            self.logger.error(
                "CurlParser not available (crawlo.http.curl import failed)"
            )
            return None

        try:
            request = CurlParser.to_request(curl_cmd, **kwargs)

            # 延迟初始化下载器
            downloader = await self._get_downloader()
            if downloader is None:
                self.logger.error("下载器初始化失败")
                return None

            self.request = request
            self.response = await self._on_shell_loop(downloader.fetch(self.request))

            if self.response:
                status = getattr(
                    self.response, 'status_code', getattr(self.response, 'status', '?')
                )
                self.logger.info(f"Fetched via curl: {request.url} (status={status})")
                self._user_ns['request'] = self.request
                self._user_ns['response'] = self.response
            else:
                self.logger.warning(f"Failed to fetch via curl: {request.url}")

            return self.response

        except ValueError as e:
            self.logger.error(f"Invalid curl command: {e}")
            return None
        except Exception as e:
            self.logger.error(f"Error in from_curl: {type(e).__name__}: {e}")
            return None

    def sync_from_curl(self, curl_cmd: str, **kwargs) -> Optional[Response]:
        """同步版本的 from_curl（供原生 Console 使用）"""
        return self._run_async(self.from_curl(curl_cmd, **kwargs))

    def view(self, response: Optional[Response] = None) -> None:
        """
        在浏览器中打开响应 HTML

        Args:
            response: 响应对象，默认使用最近一次的 response
        """
        resp = response or self.response
        if resp is None:
            self.logger.warning("No response available. Use fetch(url) first.")
            return

        # 获取 HTML 内容
        html = getattr(resp, 'text', getattr(resp, 'body', None))
        if html is None:
            self.logger.warning("Response has no HTML content")
            return

        if isinstance(html, bytes):
            encoding = getattr(resp, 'encoding', 'utf-8') or 'utf-8'
            html = html.decode(encoding, errors='replace')

        # 写入临时文件
        try:
            fd, path = tempfile.mkstemp(suffix='.html', prefix='crawlo_shell_')
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                f.write(html)
            self._temp_files.append(path)

            # 在浏览器中打开
            webbrowser.open(f'file://{path}')
            self.logger.info(f"Opened in browser: {path}")
        except Exception as e:
            self.logger.error(f"Failed to open browser: {e}")

    # ==================== 环境命名空间 ====================

    def get_namespace(self) -> Dict[str, Any]:
        """
        获取 Shell 环境命名空间

        Returns:
            可在交互式终端中使用的变量字典
        """
        self._user_ns.update(
            {
                # 核心函数
                'fetch': self.sync_fetch,  # 同步 fetch（原生 Console 用）
                'from_curl': self.sync_from_curl,  # curl 命令转 Request
                'view': self.view,  # 浏览器预览
                # 环境变量
                'request': self.request,
                'response': self.response,
                'settings': self.settings,
                # 工具类
                'Request': Request,
            }
        )
        return self._user_ns

    def update_namespace(self) -> Dict[str, Any]:
        """更新命名空间中的动态变量（fetch 后调用）"""
        self._user_ns['request'] = self.request
        self._user_ns['response'] = self.response
        return self._user_ns

    # ==================== 终端启动 ====================

    def run(self, url: Optional[str] = None, curl_cmd: Optional[str] = None) -> None:
        """同步启动交互式终端（``crawlo shell`` 使用）：先预抓取，再在当前线程运行控制台

        Args:
            url: 可选，启动时预抓取的 URL
            curl_cmd: 可选，启动时用 curl 命令预抓取
        """
        self.get_namespace()
        if curl_cmd:
            self.sync_from_curl(curl_cmd)
        if url:
            self.logger.info(f"Pre-fetching {url}...")
            self.sync_fetch(url)
        self._interact(url)

    async def start(self, url: Optional[str] = None) -> None:
        """
        启动交互式终端（保留的异步入口；控制台会阻塞调用方的事件循环，
        命令行入口改用同步的 ``run()``）

        Args:
            url: 可选，启动时预抓取的 URL
        """
        # 初始化命名空间
        self.get_namespace()

        # 如有 URL，先抓取
        if url:
            self.logger.info(f"Pre-fetching {url}...")
            await self.fetch(url)

        self._interact(url)

    def _interact(self, url: Optional[str] = None) -> None:
        """运行交互式终端：优先 IPython，否则原生 Console"""
        try:
            from IPython import embed
        except ImportError:
            # 降级到原生 Console
            self.logger.info("IPython not found, using standard Python console")
            self._start_basic_console(url)
            return

        # fetch_async 可在任意事件循环中 await（内部转发到 shell 的常驻 loop）
        self._user_ns['fetch_async'] = self.fetch
        self._user_ns['from_curl_async'] = self.from_curl

        self.logger.info("Starting IPython shell...")
        self.logger.info(
            "Available: fetch(url), view(response), request, response, settings"
        )
        self.logger.info("Use 'await fetch_async(url)' for async fetch in IPython")

        embed(
            user_ns=self._user_ns,
            colors='Neutral',
            banner2=self._get_banner(url),
        )

    def _start_basic_console(self, url: Optional[str] = None) -> None:
        """启动原生 Python 交互式终端"""
        import code

        banner = self._get_banner(url)
        banner += "\n(Note: Install IPython for async support: pip install ipython)"

        console = code.InteractiveConsole(locals=self._user_ns)
        console.interact(banner=banner, exitmsg="Crawlo Shell closed")

    def _get_banner(self, url: Optional[str] = None) -> str:
        """获取启动横幅"""
        lines = [
            "=" * 60,
            "  Crawlo Shell - Interactive Console",
            "=" * 60,
            "",
            "Available objects:",
            "  fetch(url)        - Fetch a URL and update request/response",
            "  from_curl(curl)   - Parse curl command and fetch",
            "  view(response)    - Open response HTML in browser",
            "  request           - Last Request object",
            "  response          - Last Response object",
            "  settings          - Project settings",
            "",
            "Selector tips:",
            "  response.css('div.title::text').get()",
            "  response.xpath('//h1/text()').getall()",
            "  response.json()",
            "  response.css('.btn', adaptive=True).get() # Try adaptive mode",
            "",
            "Dynamic rendering (if HybridDownloader is used):",
            "  fetch(url, meta={'use_dynamic_loader': True})",
        ]

        if url:
            lines.append("")
            lines.append(f"Pre-fetched: {url}")

        lines.append("")
        lines.append("=" * 60)
        return "\n".join(lines)

    # ==================== 内部方法 ====================

    async def _get_downloader(self):
        """延迟初始化下载器

        优先级：
        1. AioHttpDownloader (框架下载器，绕过中间件直接 download)
        2. _SimpleFetcher (纯 aiohttp 回退)

        注意：不使用 HybridDownloader，因为其 _get_or_create_downloader()
        会调用子下载器的 open()，而 open() 必须初始化 MiddlewareManager，
        在 Shell 场景中无法提供完整 Crawler 上下文。
        """
        if self._downloader is not None:
            return self._downloader

        crawler = _MockCrawler(settings=self.settings)

        # 1. 尝试 AioHttpDownloader（轻量，session 由 _DownloaderAdapter 管理）
        try:
            from crawlo.downloader.aiohttp_downloader import AioHttpDownloader

            dl = AioHttpDownloader(crawler)
            self._downloader = _DownloaderAdapter(dl, settings=self.settings)
            self.logger.info("Using AioHttpDownloader (shell mode)")
            return self._downloader
        except Exception as e:
            self.logger.debug(f"Failed to init AioHttpDownloader: {e}")

        # 2. 回退到纯 aiohttp
        try:
            self._downloader = _SimpleFetcher(self.settings)
            self.logger.info("Using simple aiohttp fetcher (no framework features)")
            return self._downloader
        except Exception as e:
            self.logger.error(f"Failed to initialize any downloader: {e}")
            return None

    def _shell_loop(self) -> _ShellLoop:
        """后台常驻 loop（惰性创建；关闭后再次使用会重新创建）"""
        with self._loop_lock:
            if self._loop is None or not self._loop.alive:
                self._loop = _ShellLoop()
            return self._loop

    async def _on_shell_loop(self, coro):
        """在 shell 的常驻 loop 上执行协程（当前已在该 loop 上时直接 await）"""
        shell_loop = self._shell_loop()
        if shell_loop.in_loop_thread():
            return await coro
        return await asyncio.wrap_future(shell_loop.submit(coro))

    def _run_async(self, coro):
        """同步运行协程（同步 fetch / from_curl 使用）

        协程总是提交到 shell 的后台常驻 loop 并阻塞等待结果：无论调用方是否处在
        运行中的事件循环里（IPython / 旧的 ``asyncio.run(shell.start())``），下载器都
        始终在同一个 loop 上运行。
        """
        shell_loop = self._shell_loop()
        if shell_loop.in_loop_thread():
            coro.close()
            raise RuntimeError(
                "不能在 shell 事件循环内部同步等待协程，请使用 await fetch_async(...)"
            )
        return shell_loop.submit(coro).result()

    async def close(self) -> None:
        """关闭 Shell 并清理资源"""
        if self._downloader is not None:
            try:
                if hasattr(self._downloader, 'close'):
                    closing = self._downloader.close()
                    if self._loop is not None and self._loop.alive:
                        # 下载器的 session 绑定在 shell loop 上，在那里关闭
                        await self._on_shell_loop(closing)
                    else:
                        await closing
            except Exception as e:
                self.logger.debug(f"Error closing downloader: {e}")
            self._downloader = None

        loop, self._loop = self._loop, None
        if loop is not None:
            loop.stop()

        self._cleanup_temp_files()
        self.logger.info("Shell closed")

    def _cleanup_temp_files(self) -> None:
        """清理临时文件"""
        for path in self._temp_files:
            try:
                if os.path.exists(path):
                    os.unlink(path)
            except OSError as e:
                self.logger.debug(f"Failed to remove temp file {path}: {e}")
        self._temp_files.clear()


class _DownloaderAdapter:
    """下载器适配器，绕过中间件直接调用 download 方法

    Shell 场景不需要完整的中间件链。
    核心职责：
    1. 跳过 open()（避免 MiddlewareManager 初始化）
    2. 手动管理 session 生命周期（_ensure_session / close）
    3. 直接调用 download() 绕过 fetch() 的中间件链路
    """

    def __init__(self, downloader, settings=None):
        self._downloader = downloader
        self._session_initialized = False
        self._settings = settings or {}

    async def fetch(self, request: Request) -> Optional[Response]:
        """直接调用下载器的 download 方法"""
        try:
            await self._ensure_session()
            return await self._downloader.download(request)
        except Exception as e:
            get_logger(__name__).error(f"Download error: {e}")
            return None

    async def _ensure_session(self):
        """确保下载器 session 已初始化

        对于 AioHttpDownloader，由于跳过了 open()，需要手动创建 session
        并设置必要的属性（max_download_size 等）。
        """
        if self._session_initialized:
            return

        dl = self._downloader

        if hasattr(dl, 'session') and dl.session is None:
            try:
                # 从项目 settings 读取 DOWNLOAD_TIMEOUT / DOWNLOAD_MAXSIZE 等（[11 B18]：
                # 此前用 getattr 读 dict / SettingManager，恒取默认值）
                config = StandaloneConfig.from_settings(self._settings)
                dl.session = create_session(config)

                # open() 未调用时 max_download_size 为 0，会导致所有请求被拒绝
                if hasattr(dl, 'max_download_size') and not dl.max_download_size:
                    dl.max_download_size = config.max_size
                if hasattr(dl, '_timeout_secs'):
                    dl._timeout_secs = config.timeout

                self._session_initialized = True
            except Exception as e:
                get_logger(__name__).debug(f"Failed to init session: {e}")
        else:
            self._session_initialized = True

    async def close(self):
        """关闭下载器，优先关闭手动创建的 session"""
        try:
            # 先关闭我们手动创建的 session
            if self._session_initialized and hasattr(self._downloader, 'session'):
                session = self._downloader.session
                if session and not getattr(session, 'closed', True):
                    await session.close()
                    self._downloader.session = None
            # 再尝试下载器自身的 close
            await self._downloader.close()
        except Exception as e:
            get_logger(__name__).debug(f"Error closing downloader: {e}")


class _SimpleFetcher(StandaloneFetcher):
    """纯 aiohttp 回退抓取器（AioHttpDownloader 不可用时）

    与 MCP QuickFetcher 共用 ``crawlo.downloader.standalone``（CLI-04）；session 在
    多次请求间复用（Cookie 保持），失败时记录日志并返回 None。
    """

    async def fetch(self, request: Request) -> Optional[Response]:
        try:
            return await super().fetch(request)
        except Exception as e:
            get_logger(__name__).error(f"Fetch error: {e}")
            return None
