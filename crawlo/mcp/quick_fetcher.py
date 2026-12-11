"""
QuickFetcher - 快速抓取器

MCP 场景下的轻量级抓取器：
- basic 模式：直接使用 aiohttp（快速、1-3秒）
- stealth/max-stealth 模式：调用 Crawlo 的浏览器下载器（反检测）

设计原则：
- MCP 场景需要快速响应，不需要完整的 Spider/Engine 流程
- basic 模式直接用 aiohttp，避免中间件链的开销
- stealth 模式才调用 Crawlo 的反检测能力
"""

import logging

import asyncio
import atexit
import contextlib
import io
import json
import os
import re
import sys
import time
from typing import Optional, Dict, Any, List
from dataclasses import dataclass, field
from urllib.parse import urlparse
from crawlo.http.response import Response

import aiohttp
from aiohttp import ClientSession, TCPConnector, ClientTimeout

# Cookie 持久化文件路径
# v2 按主机名分组存储（{host: {name: value}}），文件权限 0600。
# 旧版 mcp_cookies.json 是不分站点的扁平字典，会把所有站点的 Cookie 发给任意 URL，已不再读取。
_COOKIE_FILE = os.path.expanduser("~/.crawlo/mcp_cookies_v2.json")


def _cookie_host_matches(request_host: str, cookie_host: str) -> bool:
    """request_host 是否属于 cookie_host（同主机或其子域，按 '.' 边界匹配）"""
    request_host = (request_host or "").lower()
    cookie_host = (cookie_host or "").lower().lstrip(".")
    return bool(cookie_host) and (
        request_host == cookie_host or request_host.endswith("." + cookie_host)
    )


@contextlib.contextmanager
def _redirect_browser_stdout():
    """临时重定向 sys.stdout，防止 Camoufox 首次下载浏览器时
    把 tqdm 进度条 / click 输出打到 stdout，污染 MCP 的 stdio
    JSON-RPC 消息流。

    MCP 的 stdio transport 读写依赖底层文件描述符（而非 Python 的
    sys.stdout 文本对象），因此临时替换 sys.stdout 不会破坏协议通道，
    但能截住 Camoufox 的下载输出（写入日志文件）。
    """
    import logging

    logger = logging.getLogger("crawlo.mcp.camoufox")

    if not sys.stdout:
        yield
        return

    log_path = os.path.expanduser("~/.crawlo/camoufox_download.log")
    try:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        real_stdout = sys.stdout
        buf = io.StringIO()
        sys.stdout = buf
        try:
            yield
        finally:
            sys.stdout = real_stdout
        captured = buf.getvalue()
        if captured.strip():
            logger.warning(
                "Camoufox browser output redirected (MCP stdio protection):\n%s",
                captured,
            )
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(captured)
                f.write("\n")
    except Exception as e:
        # 兜底：即使重定向失败也不影响主流程
        logger.warning("Failed to redirect browser stdout: %s", e)
        yield


@dataclass
class FetchResult:
    """抓取结果"""

    url: str
    status_code: int = 0
    content: str = ""
    error: Optional[str] = None
    error_code: Optional[str] = None
    headers: Dict[str, str] = field(default_factory=dict)
    cookies: Dict[str, str] = field(default_factory=dict)
    size: int = 0
    duration: float = 0.0
    success: bool = False


class QuickFetcher:
    """
    快速抓取器

    针对 MCP 场景优化：
    - basic 模式：aiohttp 直接请求（快速）
    - stealth 模式：DrissionPage（反检测）
    - max-stealth 模式：HybridDownloader + Camoufox（最强反检测）
    """

    def __init__(self, custom_settings: Optional[Dict[str, Any]] = None):
        self._custom_settings = custom_settings or {}
        self._session: Optional[ClientSession] = None
        self._cookies: Dict[str, Dict[str, str]] = {}  # 会话 Cookie，按主机名分组

        # 浏览器单例池（复用实例，避免每次 3-10s 启动开销）
        self._stealth_page: Optional[Any] = None  # DrissionPage ChromiumPage
        self._stealth_lock = asyncio.Lock()
        self._stealth_fetch_lock = asyncio.Lock()  # stealth 互斥（单 Page 安全）
        # DrissionPage 是同步 API，调用都放进 asyncio.to_thread（MCP-03）；
        # 单个 Page 不是线程安全的，所有页面操作经此锁串行，避免并发工具调用
        # 在不同工作线程里同时驱动同一个浏览器页。
        self._stealth_page_lock = asyncio.Lock()
        self._camoufox_browser: Optional[Any] = None  # AsyncCamoufox
        self._camoufox_lock = asyncio.Lock()

        # 加载持久化 Cookie
        self._load_cookies()

    async def _get_session(self) -> ClientSession:
        """获取或创建 aiohttp session"""
        if self._session is None or self._session.closed:
            timeout = ClientTimeout(total=30, connect=15)
            connector = TCPConnector(
                limit=10,
                limit_per_host=5,
                ttl_dns_cache=300,
            )
            self._session = ClientSession(
                connector=connector,
                timeout=timeout,
                cookie_jar=aiohttp.CookieJar(unsafe=True),
            )
        return self._session

    async def fetch(
        self,
        url: str,
        mode: str = 'basic',
        format: str = 'markdown',
        timeout: float = 30.0,
        cookies: Optional[Dict[str, str]] = None,
        headers: Optional[Dict[str, str]] = None,
        persist_session: bool = True,
    ) -> FetchResult:
        """
        抓取单个页面

        Args:
            url: 目标 URL
            mode: 抓取模式 - basic/stealth/max-stealth
            format: 输出格式 - html/markdown/text
            timeout: 超时时间（秒）
            cookies: 自定义 Cookie
            headers: 自定义 Header
            persist_session: 是否保持会话（Cookie）

        Returns:
            FetchResult: 抓取结果
        """
        start = time.time()
        result = FetchResult(url=url)

        # URL 验证
        if not url or not isinstance(url, str):
            result.error = "URL cannot be empty"
            result.error_code = "INVALID_URL"
            result.duration = time.time() - start
            return result

        parsed = urlparse(url)
        if parsed.scheme not in ('http', 'https'):
            result.error = (
                f"URL must use HTTP or HTTPS scheme, got: {parsed.scheme or 'empty'}"
            )
            result.error_code = "INVALID_SCHEME"
            result.duration = time.time() - start
            return result

        if not parsed.netloc:
            result.error = "URL must contain a valid domain"
            result.error_code = "INVALID_URL"
            result.duration = time.time() - start
            return result

        # 合并 Cookie
        current_cookies = self._cookies_for(parsed.hostname) if persist_session else {}
        if cookies:
            current_cookies.update(cookies)

        try:
            if mode == 'basic':
                response = await self._fetch_basic(
                    url, timeout, current_cookies, headers
                )
            elif mode == 'stealth':
                response = await self._fetch_stealth(
                    url, timeout, current_cookies, headers
                )
                if response is None:
                    result.error = "Stealth mode failed: DrissionPage not installed or browser error"
                    result.error_code = "STEALTH_UNAVAILABLE"
                    return result
            elif mode == 'max-stealth':
                response = await self._fetch_max_stealth(
                    url, timeout, current_cookies, headers
                )
                if response is None:
                    result.error = "Max-stealth mode failed: camoufox not installed or browser error"
                    result.error_code = "MAX_STEALTH_UNAVAILABLE"
                    return result
            else:
                result.error = f"Unknown mode: {mode}"
                result.error_code = "INVALID_MODE"
                return result

            if response:
                result.status_code = response.status
                result.headers = dict(response.headers)
                result.cookies = (
                    response.cookies if hasattr(response, 'cookies') else {}
                )
                result.size = len(response.body)
                result.success = 200 <= response.status < 400

                if persist_session and result.cookies:
                    self._cookies.setdefault(
                        (parsed.hostname or "").lower(), {}
                    ).update(result.cookies)
                    self._save_cookies()  # 持久化到文件

                if format == 'html':
                    result.content = response.text
                elif format == 'markdown':
                    result.content = self._html_to_markdown(response.text)
                else:
                    result.content = self._html_to_text(response.text)
            else:
                result.error = "No response received"
                result.error_code = "EMPTY_RESPONSE"

        except asyncio.TimeoutError:
            result.error = f"Request timed out after {timeout}s"
            result.error_code = "TIMEOUT"
        except aiohttp.ClientError as e:
            result.error = str(e)
            result.error_code = "CONNECTION_ERROR"
        except Exception as e:
            result.error = str(e)
            result.error_code = type(e).__name__.upper()

        result.duration = time.time() - start
        return result

    async def _fetch_basic(
        self,
        url: str,
        timeout: float,
        cookies: Dict[str, str],
        headers: Optional[Dict[str, str]],
    ):
        """basic 模式：直接使用 aiohttp"""
        # Response 已在顶部导入
        from yarl import URL

        session = await self._get_session()
        async with session.get(url, cookies=cookies, headers=headers) as resp:
            body = await resp.read()
            response = Response(
                url=str(resp.url),
                headers=dict(resp.headers),
                body=body,
                status=resp.status,
            )
            # 提取与当前 URL 相关的 Cookie（避免获取所有域名的 Cookie）。
            # 交给 CookieJar.filter_cookies 按 RFC 6265 做域匹配（带点边界：
            # evil-example.com 不会匹配 example.com），同时处理 path/secure。
            response.cookies = {
                name: morsel.value
                for name, morsel in session.cookie_jar.filter_cookies(URL(url)).items()
            }
            return response

    @staticmethod
    def _new_stealth_page_sync():
        """创建 DrissionPage 浏览器（同步，启动需 3-10s；在工作线程中执行）"""
        from DrissionPage import ChromiumPage, ChromiumOptions

        co = ChromiumOptions()
        co.set_argument('--headless', True)
        co.set_argument('--disable-gpu')
        co.set_argument('--no-sandbox')
        return ChromiumPage(addr_or_opts=co)

    async def _get_stealth_page(self):
        """获取或创建 DrissionPage 浏览器实例（单例池）。

        健康检查与浏览器启动都是同步阻塞调用，经 asyncio.to_thread 执行，
        不阻塞事件循环（MCP-03）。
        """
        async with self._stealth_lock:
            # 检查已存在的实例是否还可用
            if self._stealth_page is not None:
                page = self._stealth_page
                try:
                    await asyncio.to_thread(getattr, page, 'url')  # 快速健康检查
                    return page
                except Exception:
                    await self._stealth_try_quit()
                    self._stealth_page = None

            self._stealth_page = await asyncio.to_thread(self._new_stealth_page_sync)
            return self._stealth_page

    async def _stealth_try_quit(self):
        """安全退出 stealth 浏览器（quit 为同步调用，在工作线程中执行）"""
        page = self._stealth_page
        if page:
            self._stealth_page = None
            try:
                await asyncio.to_thread(page.quit)
            except Exception as _exc:  # nosec B110
                logging.getLogger(__name__).debug("Suppressed exception: %s", _exc)

    async def _run_on_stealth_page(self, fn, *args):
        """在共享 stealth 页上串行执行同步操作 ``fn(page, *args)``（工作线程中）。

        出错时在锁内销毁浏览器（下次重建）后重新抛出，避免销毁时
        另一个调用正在使用同一个页面。
        """
        async with self._stealth_page_lock:
            try:
                page = await self._get_stealth_page()
                return await asyncio.to_thread(fn, page, *args)
            except Exception:
                await self._stealth_try_quit()
                raise

    @staticmethod
    def _stealth_set_cookies_sync(page, url: str, cookies: Optional[Dict[str, str]]):
        """在浏览器页上设置 Cookie（同步）"""
        for k, v in (cookies or {}).items():
            try:
                page.set.cookie(name=k, value=v, url=url)
            except Exception as _exc:  # nosec B110
                logging.getLogger(__name__).debug("Suppressed exception: %s", _exc)

    @classmethod
    def _stealth_fetch_sync(
        cls, page, url: str, timeout: float, cookies: Dict[str, str]
    ):
        """stealth 抓取的同步部分：返回 (html, current_url, page_cookies)"""
        cls._stealth_set_cookies_sync(page, url, cookies)
        page.get(url, timeout=timeout)
        page.wait.doc_loaded()

        html = page.html
        current_url = page.url
        try:
            page_cookies = {c['name']: c['value'] for c in page.cookies()}
        except Exception:
            page_cookies = {}
        return html, current_url, page_cookies

    @classmethod
    def _stealth_evaluate_sync(
        cls, page, url: str, script: str, cookies: Optional[Dict[str, str]]
    ):
        """stealth evaluate 的同步部分（DrissionPage: run_js 返回结果）"""
        cls._stealth_set_cookies_sync(page, url, cookies)
        page.get(url)
        return page.run_js(script)

    @staticmethod
    def _stealth_screenshot_sync(page, url: str) -> Optional[bytes]:
        """stealth 截图的同步部分"""
        page.get(url)
        return page.get_screenshot(as_bytes='png')

    async def _fetch_stealth(
        self,
        url: str,
        timeout: float,
        cookies: Dict[str, str],
        headers: Optional[Dict[str, str]],
    ):
        """stealth 模式：使用 DrissionPage（浏览器池复用）。

        DrissionPage 为同步 API，页面操作经 asyncio.to_thread 执行（MCP-03）。
        未安装 DrissionPage 时 _get_stealth_page 抛 ImportError，落入下方 except 返回 None。
        """
        try:
            html, current_url, page_cookies = await self._run_on_stealth_page(
                self._stealth_fetch_sync, url, timeout, cookies
            )

            # 检测实际状态：页面内容为空 → 可能加载失败
            if not html or len(html.strip()) < 50:
                status = 502
            elif current_url != url:
                status = 302  # 发生重定向
            else:
                status = 200

            response = Response(
                url=current_url,
                headers={'Content-Type': 'text/html; charset=utf-8'},
                body=html.encode('utf-8') if isinstance(html, str) else html,
                status=status,
            )
            response.cookies = page_cookies
            return response

        except Exception:
            # 浏览器出错，销毁当前实例，下次重建
            await self._stealth_try_quit()
            return None

    async def _get_camoufox_browser(self):
        """获取或创建 Camoufox 浏览器实例（单例池）"""
        from camoufox.async_api import AsyncCamoufox

        async with self._camoufox_lock:
            if self._camoufox_browser is not None:
                try:
                    # 健康检查：尝试获取 contexts
                    _ = self._camoufox_browser.contexts
                    return self._camoufox_browser
                except Exception:
                    await self._camoufox_try_close()
                    self._camoufox_browser = None

            # 首次创建可能触发 Camoufox 浏览器下载（tqdm 进度条打到 stdout），
            # 临时重定向以免污染 MCP stdio 的 JSON-RPC 消息流
            with _redirect_browser_stdout():
                self._camoufox_browser = await AsyncCamoufox(headless=True).__aenter__()
            return self._camoufox_browser

    async def _camoufox_try_close(self):
        """安全关闭 Camoufox 浏览器"""
        if self._camoufox_browser:
            try:
                await self._camoufox_browser.__aexit__(None, None, None)
            except Exception as _exc:  # nosec B110
                logging.getLogger(__name__).debug("Suppressed exception: %s", _exc)
            self._camoufox_browser = None

    async def _fetch_max_stealth(
        self,
        url: str,
        timeout: float,
        cookies: Dict[str, str],
        headers: Optional[Dict[str, str]],
    ):
        """max-stealth 模式：使用 Camoufox（浏览器池复用）"""
        try:
            pass
        except ImportError:
            return None

        try:
            browser = await self._get_camoufox_browser()
            context = await browser.new_context()

            if cookies:
                try:
                    pw_cookies = [
                        {"name": k, "value": v, "url": url} for k, v in cookies.items()
                    ]
                    await context.add_cookies(pw_cookies)
                except Exception as _exc:  # nosec B110
                    logging.getLogger(__name__).debug("Suppressed exception: %s", _exc)

            page = await context.new_page()

            if headers:
                try:
                    await page.set_extra_http_headers(headers)
                except Exception as _exc:  # nosec B110
                    logging.getLogger(__name__).debug("Suppressed exception: %s", _exc)

            response_obj = await page.goto(
                url, wait_until='networkidle', timeout=timeout * 1000
            )

            html = await page.content()
            current_url = page.url
            status = response_obj.status if response_obj else 200
            resp_headers = (
                dict(response_obj.headers)
                if response_obj
                else {'Content-Type': 'text/html; charset=utf-8'}
            )

            try:
                page_cookies = {c['name']: c['value'] for c in await context.cookies()}
            except Exception:
                page_cookies = {}

            response = Response(
                url=current_url,
                headers=resp_headers,
                body=html.encode('utf-8') if isinstance(html, str) else html,
                status=status,
            )
            response.cookies = page_cookies

            # 清理本次 context/page（但不关闭浏览器）
            await page.close()
            await context.close()
            return response

        except Exception:
            await self._camoufox_try_close()
            return None

    async def fetch_multiple(
        self,
        urls: List[str],
        mode: str = 'basic',
        format: str = 'markdown',
        concurrency: int = 2,
        delay: float = 0.0,
    ) -> List[FetchResult]:
        """
        并发抓取多个页面

        Args:
            urls: URL 列表
            mode: 抓取模式
            format: 输出格式
            concurrency: 并发数
            delay: 请求间隔（秒），避免对目标站点造成压力

        Returns:
            List[FetchResult]: 抓取结果列表
        """
        semaphore = asyncio.Semaphore(concurrency)
        _delay_counter = 0  # 用于错峰延迟

        async def _limited_fetch(url: str, index: int) -> FetchResult:
            nonlocal _delay_counter
            if mode == 'stealth':
                # 浏览器模式共享单 Page，必须串行执行
                async with self._stealth_fetch_lock:
                    if delay > 0:
                        await asyncio.sleep(delay)
                    return await self.fetch(url, mode, format)
            else:
                async with semaphore:
                    if delay > 0:
                        stagger = (index % concurrency) * delay
                        await asyncio.sleep(stagger)
                    return await self.fetch(url, mode, format)

        tasks = [_limited_fetch(url, i) for i, url in enumerate(urls)]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        final_results = []
        for i, result in enumerate(results):
            if isinstance(result, Exception):
                final_results.append(
                    FetchResult(
                        url=urls[i],
                        error=str(result),
                        error_code=type(result).__name__.upper(),
                    )
                )
            else:
                final_results.append(result)

        return final_results

    def _html_to_text(self, html: str) -> str:
        """将 HTML 转换为纯文本"""
        # 移除脚本和样式
        text = re.sub(
            r'<script[^>]*>.*?</script>', '', html, flags=re.DOTALL | re.IGNORECASE
        )
        text = re.sub(
            r'<style[^>]*>.*?</style>', '', text, flags=re.DOTALL | re.IGNORECASE
        )
        text = re.sub(r'<!--.*?-->', '', text, flags=re.DOTALL)
        text = re.sub(r'<[^>]+>', ' ', text)
        text = re.sub(r'\s+', ' ', text)
        return text.strip()

    def _html_to_markdown(self, html: str) -> str:
        """Convert HTML to Markdown"""
        try:
            from markdownify import markdownify as md

            return md(html)
        except ImportError:
            # Fallback to plain text if markdownify is not available
            return self._html_to_text(html)

    # ---- Cookie 持久化 ----

    def _cookies_for(self, host: Optional[str]) -> Dict[str, str]:
        """只返回属于该主机（含父域）的 Cookie，避免把其他站点的会话 Cookie 发出去"""
        merged: Dict[str, str] = {}
        # 父域在前、精确主机在后，同名时更具体的主机覆盖
        for cookie_host in sorted(self._cookies, key=len):
            if _cookie_host_matches(host or "", cookie_host):
                merged.update(self._cookies[cookie_host])
        return merged

    def _save_cookies(self):
        """持久化 Cookie 到文件（仅当前用户可读写）"""
        if not self._cookies:
            return
        try:
            os.makedirs(os.path.dirname(_COOKIE_FILE), mode=0o700, exist_ok=True)
            fd = os.open(_COOKIE_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, 'w') as f:
                json.dump(self._cookies, f)
            os.chmod(_COOKIE_FILE, 0o600)
        except Exception as _exc:  # nosec B110
            logging.getLogger(__name__).debug("Suppressed exception: %s", _exc)

    def _load_cookies(self):
        """从文件加载持久化 Cookie（只接受按主机分组的格式）"""
        try:
            with open(_COOKIE_FILE) as f:
                data = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return
        if isinstance(data, dict) and all(isinstance(v, dict) for v in data.values()):
            self._cookies = {
                str(host).lower(): dict(values) for host, values in data.items()
            }

    # ---- evaluate / screenshot ----

    async def evaluate(
        self,
        url: str,
        script: str,
        mode: str = 'stealth',
        cookies: Optional[Dict[str, str]] = None,
    ) -> str:
        """Execute JavaScript on a page and return the result.

        Args:
            url: Target URL
            script: JavaScript code to execute
            mode: stealth or max-stealth
            cookies: Optional cookies
        """
        if mode == 'max-stealth':
            try:
                pass
            except ImportError:
                return "Error: camoufox not installed"
            try:
                browser = await self._get_camoufox_browser()
                context = await browser.new_context()
                page = await context.new_page()
                await page.goto(url, wait_until='networkidle', timeout=30000)
                result = await page.evaluate(script)
                await page.close()
                await context.close()
                return str(result)
            except Exception as e:
                await self._camoufox_try_close()
                return f"Error: {e}"
        else:
            try:
                result = await self._run_on_stealth_page(
                    self._stealth_evaluate_sync, url, script, cookies
                )
                return str(result) if result is not None else 'null'
            except Exception as e:
                await self._stealth_try_quit()
                return f"Error: {e}"

    async def screenshot(self, url: str, mode: str = 'stealth') -> Optional[bytes]:
        """Take a screenshot of a web page.

        Returns:
            bytes: PNG image bytes, or None if failed
        """
        if mode == 'max-stealth':
            try:
                browser = await self._get_camoufox_browser()
                context = await browser.new_context()
                page = await context.new_page()
                await page.goto(url, wait_until='networkidle', timeout=30000)
                data = await page.screenshot(type='png', full_page=False)
                await page.close()
                await context.close()
                return data
            except Exception:
                await self._camoufox_try_close()
                return None
        else:
            try:
                return await self._run_on_stealth_page(
                    self._stealth_screenshot_sync, url
                )
            except Exception:
                await self._stealth_try_quit()
                return None

    async def close(self):
        """清理资源"""
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None
        await self._stealth_try_quit()
        await self._camoufox_try_close()
        self._cookies.clear()


def _resolve_runtime_context():
    """优先从容器拿 RuntimeContext，否则 fallback ctx.runtime。"""
    try:
        from crawlo.core.application import default_container
        from crawlo.core.application import RuntimeContext

        if default_container.is_registered(RuntimeContext):
            return default_container.resolve(RuntimeContext)
    except Exception as _exc:  # nosec B110
        logging.getLogger(__name__).debug("Suppressed exception: %s", _exc)
    from crawlo.core.application import get_global_context

    return get_global_context().runtime


def _cleanup_fetcher():
    """清理全局 Fetcher 实例（通过 RuntimeContext 写位）。"""
    rctx = _resolve_runtime_context()
    fetcher = rctx.mcp_fetcher or rctx.quick_fetcher  # 共用时只需关一次
    if fetcher is not None:
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                loop.create_task(fetcher.close())
            else:
                loop.run_until_complete(fetcher.close())
        except Exception as _exc:  # nosec B110
            logging.getLogger(__name__).debug("Suppressed exception: %s", _exc)
        rctx.mcp_fetcher = None
        rctx.quick_fetcher = None


# 注册退出清理
atexit.register(_cleanup_fetcher)


async def get_fetcher(custom_settings: Optional[Dict[str, Any]] = None) -> QuickFetcher:
    """获取全局 QuickFetcher 实例（DI 容器优先 + RuntimeContext fallback）。"""
    try:
        from crawlo.core.application import default_container

        if default_container.is_registered(QuickFetcher):
            return default_container.resolve(QuickFetcher)
    except Exception as _exc:  # nosec B110
        logging.getLogger(__name__).debug("Suppressed exception: %s", _exc)
    rctx = _resolve_runtime_context()
    if rctx.quick_fetcher is None:
        inst = QuickFetcher(custom_settings)
        rctx.quick_fetcher = inst
        try:
            from crawlo.core.application import default_container as _c

            _c.register_instance(QuickFetcher, inst)
        except Exception as _exc:  # nosec B110
            logging.getLogger(__name__).debug("Suppressed exception: %s", _exc)
    return rctx.quick_fetcher


async def quick_fetch(
    url: str,
    mode: str = 'basic',
    format: str = 'markdown',
    timeout: float = 30.0,
) -> FetchResult:
    """
    快速抓取单个页面的便捷函数

    Args:
        url: 目标 URL
        mode: 抓取模式 - basic/stealth/max-stealth
        format: 输出格式 - html/markdown/text
        timeout: 超时时间（秒）

    Returns:
        FetchResult: 抓取结果
    """
    fetcher = await get_fetcher()
    return await fetcher.fetch(url, mode, format, timeout)
