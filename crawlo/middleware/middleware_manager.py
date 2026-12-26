#!/usr/bin/python
# -*- coding:UTF-8 -*-
from types import MethodType
from asyncio import create_task
import asyncio
import inspect
from collections import defaultdict
from typing import List, Dict, Callable, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from crawlo import Request, Response
else:
    # Import actual classes for isinstance checks
    from crawlo.http.request import Request
    from crawlo.http.response import Response
from crawlo.logging import get_logger
from crawlo.utils.request.sink import request_sink_of
from crawlo.utils.misc import load_object
from crawlo.middleware import BaseMiddleware
from crawlo.utils.aio import common_call
from crawlo.event import CrawlerEvent
from crawlo.utils.misc import safe_get_config
from crawlo.errors import MiddlewareInitError, InvalidOutputError, NotConfiguredError
from crawlo.http.exceptions import HttpError, IgnoreRequestError, RequestMethodError

# 中间件链产出新请求并已重新入队时，在原请求 meta 上打的标记。
# 此时 download() 返回 None 属于正常结果（新请求会单独调度），
# 引擎据此区分"已改为调度新请求"与"下载器确实没有拿到响应"。
RESCHEDULED_META_KEY = '_crawlo_rescheduled'

# 内部哨兵：沿重试递归链向上传递"已重新入队"，只在 download() 出口转换
_RESCHEDULED = object()
# process_exception 返回非 Request 的真值：中间件已处理异常，请求静默结束（MW-03）
_SWALLOWED = object()


def pop_rescheduled_flag(request) -> bool:
    """取出并清除请求的"已重新入队"标记。"""
    meta = getattr(request, 'meta', None)
    if not isinstance(meta, dict):
        return False
    return bool(meta.pop(RESCHEDULED_META_KEY, False))


class MiddlewareManager:
    # Class-level flag to ensure middleware enabled log is printed only once
    _logged_enabled = False

    # 重试保护配置
    MAX_RETRY_DEPTH = 5  # 最大重试深度
    RETRY_BACKOFF_BASE = 1.0  # 基础退避时间（秒）
    RETRY_BACKOFF_MAX = 30.0  # 最大退避时间（秒）

    def __init__(self, crawler, download_func: Optional[Callable] = None):
        self.crawler = crawler
        self.logger = get_logger(self.__class__.__name__)
        self.middlewares: List = []
        self.methods: Dict[str, List[MethodType]] = defaultdict(list)
        self._initialized = False  # 生命周期状态标记

        # Safely get MIDDLEWARES configuration
        middlewares = safe_get_config(self.crawler.settings, 'MIDDLEWARES') or []

        self._add_middleware(middlewares)
        self._add_method()

        # 使用延迟绑定避免循环依赖
        # 如果提供了 download_func，直接使用
        # 否则在首次调用时通过 crawler.engine.downloader 获取
        self._download_func: Optional[Callable]
        if download_func is not None:
            self._download_func = download_func
        else:
            self._download_func = None

        self._stats = crawler.stats
        self._background_tasks: set = set()  # Track fire-and-forget tasks
        # MW-03：True（1.8 默认）= 被状态码过滤的响应仍交给 callback（旧行为，每个状态码告警一次）；
        # False（2.0 默认）= 交给 errback(Failure(HttpError))
        self._response_passthrough = safe_get_config(
            self.crawler.settings, 'LEGACY_RESPONSE_PASSTHROUGH', True, bool
        )
        self._passthrough_warned: set = set()
        # MW-04：重试方式。'inline'（1.8 默认）同任务重新下载；'requeue' 经 RequestSink 以 retry 重新入队，
        # 退避写入 _not_before 由 Limiter 处理（只在新运行时生效）
        self._retry_queue_mode = str(
            safe_get_config(self.crawler.settings, 'RETRY_QUEUE_MODE', 'inline')
        ).lower()
        self._max_retry_times = safe_get_config(
            self.crawler.settings, 'MAX_RETRY_TIMES', 3, int
        )
        self._requeue_warned = False
        #: 退避等待钩子 ``async (request, delay)``：新运行时注入（先释放并发槽再等待）；
        #: 为 None 时在原任务内 sleep（现有引擎）
        self.backoff_hook = None

    def _create_background_task(self, coro):
        """创建带引用追踪的后台任务，防止 fire-and-forget 任务泄漏"""
        task = create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    @property
    def download_method(self) -> Callable:
        """
        获取下载方法（延迟绑定）

        避免在 __init__ 时直接引用 downloader.download，
        从而解决循环依赖问题
        """
        if self._download_func is not None:
            return self._download_func

        # 首次访问时获取下载方法
        if hasattr(self.crawler, 'engine') and self.crawler.engine is not None:
            downloader = getattr(self.crawler.engine, 'downloader', None)
            if downloader is not None:
                self._download_func = downloader.download
                return self._download_func

        raise RuntimeError(
            "无法获取下载方法: crawler.engine.downloader 未初始化。\n"
            "请确保在调用中间件之前先初始化下载器。"
        )

    @download_method.setter
    def download_method(self, func: Callable):
        """设置下载方法"""
        self._download_func = func

    async def open(self) -> None:
        """
        中间件管理器初始化（生命周期方法）

        在爬虫启动时调用，初始化所有中间件。
        支持中间件的 open() 生命周期钩子。
        """
        if self._initialized:
            self.logger.debug("MiddlewareManager already initialized")
            return

        self.logger.debug("Initializing %s middlewares...", len(self.middlewares))

        for middleware in self.middlewares:
            try:
                # 调用中间件的 open 生命周期方法（如果存在）
                if hasattr(middleware, 'open'):
                    open_method = middleware.open
                    if inspect.iscoroutinefunction(open_method):
                        await open_method()
                    else:
                        result = open_method()
                        if asyncio.iscoroutine(result):
                            await result

                    self.logger.debug(
                        "Middleware %s opened", middleware.__class__.__name__
                    )
            except Exception as e:
                self.logger.error(
                    f"Failed to open middleware {middleware.__class__.__name__}: {e}"
                )
                raise

        self._initialized = True
        self.logger.info(
            f"MiddlewareManager initialized with {len(self.middlewares)} middlewares"
        )

    async def close(self) -> None:
        """
        中间件管理器关闭（生命周期方法）

        在爬虫关闭时调用，清理所有中间件资源。
        支持中间件的 close() 生命周期钩子。
        """
        if not self._initialized:
            self.logger.debug("MiddlewareManager not initialized, skipping close")
            return

        self.logger.debug("Closing %s middlewares...", len(self.middlewares))

        # 反向关闭（与初始化顺序相反）
        for middleware in reversed(self.middlewares):
            try:
                # 调用中间件的 close 生命周期方法（如果存在）
                if hasattr(middleware, 'close'):
                    close_method = middleware.close
                    if inspect.iscoroutinefunction(close_method):
                        await close_method()
                    else:
                        result = close_method()
                        if asyncio.iscoroutine(result):
                            await result

                    self.logger.debug(
                        "Middleware %s closed", middleware.__class__.__name__
                    )
            except Exception as e:
                self.logger.warning(
                    f"Error closing middleware {middleware.__class__.__name__}: {e}"
                )

        self._initialized = False
        self.logger.info("MiddlewareManager closed")

    async def _process_request(self, request: 'Request'):
        for idx, method in enumerate(self.methods['process_request']):
            try:
                result = await common_call(method, request, self.crawler.spider)

                if result is None:
                    continue
                if isinstance(result, (Request, Response)):
                    return result
                raise InvalidOutputError(
                    f"{self._get_method_class_name(method)}. must return None or Request or Response, got {type(result).__name__}"
                )
            except asyncio.CancelledError:
                # Handle cancellation properly（只打印一次，避免重复）
                if not getattr(self, '_cancel_logged', False):
                    self.logger.debug("Request processing cancelled")
                    self._cancel_logged = True
                raise
            except Exception as e:
                self.logger.error(f"Error processing request: {e}")
                raise

        # 使用属性获取下载方法，支持延迟绑定
        download_fn = self.download_method

        return await download_fn(request)

    async def _process_response(self, request: 'Request', response: 'Response'):
        for method in reversed(self.methods['process_response']):
            try:
                response = await common_call(
                    method, request, response, self.crawler.spider
                )
            except IgnoreRequestError as exp:
                self.crawler.subscriber.emit_nowait(
                    CrawlerEvent.IGNORE_REQUEST,
                    exp,
                    request,
                    self.crawler.spider,
                    _spawn=self._create_background_task,
                )
                if not (isinstance(exp, HttpError) and self._response_passthrough):
                    # 其他中间件在 process_response 中忽略请求：交给 errback（此前被吞掉，
                    # 响应照样进了 callback，[05 W9]）；关闭旧行为后状态码过滤同样走 errback
                    raise
                self._warn_passthrough(exp)
            if isinstance(response, Request):
                return response
            if isinstance(response, Response):
                continue
            raise InvalidOutputError(
                f"{self._get_method_class_name(method)}. must return Request or Response, got {type(response).__name__}"
            )
        return response

    def _warn_passthrough(self, exp: 'HttpError') -> None:
        """旧行为（被过滤的响应仍进 callback）：每个状态码只告警一次"""
        status = exp.status
        if status in self._passthrough_warned:
            return
        self._passthrough_warned.add(status)
        self.logger.warning(
            f"HTTP {status} 响应被 ResponseFilterMiddleware 过滤，但仍交给 callback（1.7 行为）。"
            f"2.0 起将改为交给 errback；需要在 callback 中处理该状态码时，在 Spider 上设置 "
            f"handle_httpstatus_list = [{status}]（或 meta['handle_httpstatus_list']），"
            "设置 LEGACY_RESPONSE_PASSTHROUGH = False 可提前启用新行为"
        )

    async def _process_exception(self, request: 'Request', exp: Exception):
        for method in self.methods['process_exception']:
            response = await common_call(method, request, exp, self.crawler.spider)
            if response is None:
                continue
            if isinstance(response, (Request, Response)):
                return response
            if response:
                # 返回非 Request/Response 的真值：视为中间件已处理该异常，请求静默结束，
                # 不再当作"下载返回空响应"走 errback（[05 B20]）
                self.logger.debug(
                    "%s handled %s for %s",
                    self._get_method_class_name(method),
                    type(exp).__name__,
                    request.url,
                )
                return _SWALLOWED
            raise InvalidOutputError(
                f"{self._get_method_class_name(method)}. must return None or Request or Response, got {type(response).__name__}"
            )
        else:
            raise exp

    async def download(self, request) -> 'Optional[Response]':
        """下载入口：请求处理 → 响应处理 → 重试/入队

        返回 None 有两种含义：中间件链产出了新请求并已重新入队（此时原请求
        meta 带 ``RESCHEDULED_META_KEY`` 标记），或确实没有拿到响应。
        """
        # 入口先清掉可能残留的旧标记（同一对象被重新入队后再次下载）
        pop_rescheduled_flag(request)
        result = await self._download(request)
        if result is _RESCHEDULED:
            meta = getattr(request, 'meta', None)
            if isinstance(meta, dict):
                meta[RESCHEDULED_META_KEY] = True
            return None
        return result

    async def _download(self, request):
        """download() 的实现；新请求重新入队时返回 _RESCHEDULED 哨兵。"""
        response = await self._try_fetch(request)
        if response is None:
            return None
        if response is _SWALLOWED:
            return _RESCHEDULED  # 静默结束（引擎按"无需 callback / errback"处理）

        if isinstance(response, Response):
            self._record_response(response)
            response = await self._process_response(request, response)

        if isinstance(response, Request):
            return await self._handle_request_result(response)

        return response

    async def _try_fetch(self, request):
        """执行请求处理链，统一异常处理"""
        try:
            return await self._process_request(request)
        except KeyError:
            raise RequestMethodError(f"{request.method.lower()} is not supported")
        except IgnoreRequestError as exp:
            self.crawler.subscriber.emit_nowait(
                CrawlerEvent.IGNORE_REQUEST,
                exp,
                request,
                self.crawler.spider,
                _spawn=self._create_background_task,
            )
            return await self._process_exception(request, exp)
        except Exception as exp:
            self._stats.inc_value(f'download_error/{exp.__class__.__name__}')
            return await self._process_exception(request, exp)

    def _record_response(self, response: 'Response') -> None:
        """记录响应统计（事件通知 + 状态码分类）"""
        self.crawler.subscriber.emit_nowait(
            CrawlerEvent.RESPONSE_RECEIVED,
            response,
            self.crawler.spider,
            _spawn=self._create_background_task,
        )
        self._stats.inc_value('response_received_count')
        status_code = response.status
        self._stats.inc_value(f'response_status_code/{status_code}')
        if 300 <= status_code < 400:
            self._stats.inc_value('response_status_code/3xx')
        elif 400 <= status_code < 500:
            self._stats.inc_value('response_status_code/4xx')
        elif 500 <= status_code < 600:
            self._stats.inc_value('response_status_code/5xx')

    async def _handle_request_result(self, request: 'Request'):
        """处理中间件链返回的 Request：重试（退避）或入队调度"""
        retry_times = request.meta.get('retry_times', 0)
        retry_depth = request.meta.get('_retry_depth', 0)

        if retry_times > 0:
            # 退避只由 RetryMiddleware 计算（meta['retry_backoff']）；第三方中间件未设置时按同一公式补算
            backoff_time = request.meta.get('retry_backoff')
            if backoff_time is None:
                backoff_time = min(
                    self.RETRY_BACKOFF_BASE * (2 ** (retry_times - 1)),
                    self.RETRY_BACKOFF_MAX,
                )
                request.meta['retry_backoff'] = backoff_time

            if self._retry_queue_mode == 'requeue':
                if self.backoff_hook is not None:
                    # 重新入队：原请求静默结束，副本带 _not_before 与 RETRY_PRIORITY 排队
                    await request_sink_of(self.crawler).enqueue(
                        request, origin="retry", delay=backoff_time
                    )
                    return _RESCHEDULED
                if not self._requeue_warned:
                    self._requeue_warned = True
                    self.logger.warning(
                        "RETRY_QUEUE_MODE='requeue' 需要新运行时（LEGACY_ENGINE=False）："
                        "现有引擎没有处理 _not_before 的 Limiter，改按 'inline' 重试"
                    )

            # inline：深度上限至少覆盖 MAX_RETRY_TIMES（此前固定 5，MAX_RETRY_TIMES>5 时第 6 次
            # 重试直接失败，[05 B3]）；仍保留上限以防中间件无限产出重试请求
            depth_limit = max(self.MAX_RETRY_DEPTH, self._max_retry_times + 1)
            if retry_depth >= depth_limit:
                self.logger.error(
                    f"达到最大重试深度 ({depth_limit})，放弃重试: {request.url}"
                )
                raise RuntimeError(
                    f"Maximum retry depth ({depth_limit}) exceeded for: {request.url}"
                )
            if backoff_time > 0:
                self.logger.debug(
                    "重试请求（退避 %.1fs）: %s (retry_times=%s)",
                    backoff_time,
                    request.url,
                    retry_times,
                )
                if self.backoff_hook is not None:
                    await self.backoff_hook(request, backoff_time)
                else:
                    await asyncio.sleep(backoff_time)
            request.meta['_retry_depth'] = retry_depth + 1
            return await self._download(request)
        else:
            # 普通新请求，入队调度。中间件重新调度的请求（如 CF 绕过副本）通常与
            # 原请求指纹相同，必须跳过去重，否则会被调度器静默丢弃（MW-B2）
            request.dont_filter = True
            await request_sink_of(self.crawler).enqueue(request, origin="reschedule")
            return _RESCHEDULED

    @classmethod
    def create_instance(cls, *args, **kwargs):
        return cls(*args, **kwargs)

    def _add_middleware(self, middlewares):
        # 支持中间件优先级：中间件可以是字符串、元组 (middleware_path, priority) 或字典 {'middleware_path': priority}
        processed_middlewares = []

        # 检查是否是字典格式
        if isinstance(middlewares, dict):
            # 字典格式: {'middleware_path': priority}
            for middleware_path, priority in middlewares.items():
                processed_middlewares.append((middleware_path, priority))
        else:
            # 传统格式：列表中包含字符串或元组
            for item in middlewares:
                if isinstance(item, (list, tuple)) and len(item) == 2:
                    middleware_path, priority = item
                    processed_middlewares.append((middleware_path, priority))
                elif isinstance(item, str):
                    # 默认优先级为0
                    processed_middlewares.append((item, 0))
                else:
                    # 跳过无效条目
                    continue

        # 按优先级排序（高优先级在前）
        processed_middlewares.sort(key=lambda x: x[1], reverse=True)

        enabled_middlewares = []
        for middleware_path, priority in processed_middlewares:
            if self._validate_middleware(middleware_path):
                enabled_middlewares.append((middleware_path, priority))

        if enabled_middlewares:
            # 只打印一次中间件启用日志（避免多个下载器实例重复打印）
            if not MiddlewareManager._logged_enabled:
                MiddlewareManager._logged_enabled = True
                # 恢复INFO级别日志，保留关键的启用信息
                # 格式化中间件列表，使其更像字典格式，更易读
                if len(enabled_middlewares) == 1:
                    # 只有一个中间件时，单行显示
                    middleware_path, priority = enabled_middlewares[0]
                    self.logger.info(
                        f'Enabled middlewares: {{{middleware_path!r}: {priority}}}'
                    )
                else:
                    # 多个中间件时，多行显示，类似字典格式
                    formatted_output = '{\n'
                    for i, (middleware_path, priority) in enumerate(
                        enabled_middlewares
                    ):
                        is_last = i == len(enabled_middlewares) - 1
                        comma = ',' if not is_last else ''
                        formatted_output += (
                            f"  {middleware_path!r}: {priority}{comma}\n"
                        )
                    formatted_output += '}'
                    self.logger.info(f'Enabled middlewares:\n{formatted_output}')

    def _validate_middleware(self, middleware):
        middleware_cls = load_object(middleware)
        if not hasattr(middleware_cls, 'create_instance'):
            raise MiddlewareInitError(
                "Middleware init failed, must inherit from `BaseMiddleware` or have a `create_instance` method"
            )
        try:
            instance = middleware_cls.create_instance(self.crawler)
            self.middlewares.append(instance)
            return True
        except NotConfiguredError:
            return False

    def _add_method(self):
        for middleware in self.middlewares:
            if hasattr(middleware, 'process_request'):
                if self._validate_middleware_method(
                    method_name='process_request', middleware=middleware
                ):
                    self.methods['process_request'].append(middleware.process_request)
            if hasattr(middleware, 'process_response'):
                if self._validate_middleware_method(
                    method_name='process_response', middleware=middleware
                ):
                    self.methods['process_response'].append(middleware.process_response)
            if hasattr(middleware, 'process_exception'):
                if self._validate_middleware_method(
                    method_name='process_exception', middleware=middleware
                ):
                    self.methods['process_exception'].append(
                        middleware.process_exception
                    )

    @staticmethod
    def _validate_middleware_method(method_name, middleware) -> bool:
        """检查中间件方法是否被子类覆盖（基类默认实现不算）"""
        method = getattr(type(middleware), method_name)
        base_method = getattr(BaseMiddleware, method_name)
        return method is not base_method

    def _get_method_class_name(self, method):
        """安全地获取方法所属的类名"""
        if hasattr(method, '__self__'):
            return method.__self__.__class__.__name__
        else:
            return str(method)
