#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
无引擎抓取器（CLI-04）
======================

``crawlo shell`` 与 MCP ``QuickFetcher``（basic 模式）共用的 aiohttp 抓取实现：
不需要 Crawler / 中间件 / 引擎，直接把 ``Request`` 下载成 ``Response``。

- ``StandaloneConfig``：超时、连接池、最大响应体等参数，可从项目 settings 读取
  （dict / SettingManager / 带属性的对象均可；此前 shell 用 ``getattr`` 读
  SettingManager，项目的 ``DOWNLOAD_TIMEOUT`` / ``DOWNLOAD_MAXSIZE`` 恒不生效，[11 B18]）；
- ``create_session``：按配置创建 ``aiohttp.ClientSession``；
- ``StandaloneFetcher``：持有一个惰性创建的 session（Cookie 在多次请求间保持）。

aiohttp session 绑定创建它的事件循环：同一个 ``StandaloneFetcher`` 必须始终在同一个
loop 中使用（``crawlo shell`` 用后台线程里常驻的 loop 保证这一点）。
"""

from dataclasses import dataclass
from typing import Any, Mapping, Optional

import aiohttp
from yarl import URL

from crawlo.http.request import Request
from crawlo.http.response import Response

DEFAULT_TIMEOUT = 30.0
DEFAULT_MAXSIZE = 10 * 1024 * 1024
DEFAULT_POOL_LIMIT = 10

_MISSING = object()


def setting_value(settings: Any, key: str, default: Any = None) -> Any:
    """从 dict / SettingManager / 带属性的对象读取配置项，缺失或为 None 时返回 default"""
    if settings is None:
        return default
    value = _MISSING
    if isinstance(settings, Mapping) or _is_setting_manager(settings):
        try:
            value = settings.get(key, _MISSING)
        except Exception:
            value = _MISSING
    else:
        value = getattr(settings, key, _MISSING)
    return default if value is _MISSING or value is None else value


def _is_setting_manager(obj: Any) -> bool:
    from crawlo.settings.setting_manager import SettingManager

    return isinstance(obj, SettingManager)


def _as_number(value: Any, default, cast):
    try:
        number = cast(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


@dataclass
class StandaloneConfig:
    """独立抓取器配置"""

    timeout: float = DEFAULT_TIMEOUT
    connect_timeout: Optional[float] = None
    max_size: int = DEFAULT_MAXSIZE
    pool_limit: int = DEFAULT_POOL_LIMIT
    pool_limit_per_host: int = 0
    verify_ssl: bool = True
    ttl_dns_cache: int = 300

    @classmethod
    def from_settings(cls, settings: Any = None) -> 'StandaloneConfig':
        """从项目 settings 读取 DOWNLOAD_TIMEOUT / DOWNLOAD_MAXSIZE / VERIFY_SSL 等"""
        verify = setting_value(settings, 'VERIFY_SSL', True)
        if isinstance(verify, str):
            verify = verify.strip().lower() not in ('0', 'false', 'no', 'off')
        return cls(
            timeout=_as_number(
                setting_value(settings, 'DOWNLOAD_TIMEOUT', DEFAULT_TIMEOUT),
                DEFAULT_TIMEOUT,
                float,
            ),
            max_size=_as_number(
                setting_value(settings, 'DOWNLOAD_MAXSIZE', DEFAULT_MAXSIZE),
                DEFAULT_MAXSIZE,
                int,
            ),
            pool_limit=_as_number(
                setting_value(settings, 'CONCURRENT_REQUESTS', DEFAULT_POOL_LIMIT),
                DEFAULT_POOL_LIMIT,
                int,
            ),
            verify_ssl=bool(verify),
        )


def create_session(
    config: Optional[StandaloneConfig] = None, **session_kwargs
) -> aiohttp.ClientSession:
    """按配置创建 ClientSession（Cookie 不区分 IP 站点，与框架下载器一致）"""
    config = config or StandaloneConfig()
    connector_kwargs = {
        'limit': config.pool_limit,
        'limit_per_host': config.pool_limit_per_host,
        'ttl_dns_cache': config.ttl_dns_cache,
    }
    if not config.verify_ssl:
        connector_kwargs['ssl'] = False
    session_kwargs.setdefault(
        'timeout',
        aiohttp.ClientTimeout(total=config.timeout, connect=config.connect_timeout),
    )
    session_kwargs.setdefault('cookie_jar', aiohttp.CookieJar(unsafe=True))
    return aiohttp.ClientSession(
        connector=aiohttp.TCPConnector(**connector_kwargs), **session_kwargs
    )


def _final_url(resp, request) -> str:
    """跟随重定向后的最终 URL（取不到时用请求 URL）"""
    final = getattr(resp, 'url', None)
    if isinstance(final, (str, URL)) and str(final):
        return str(final)
    return request.url


class StandaloneFetcher:
    """不依赖引擎的 HTTP 抓取器（支持任意方法、headers、cookies、body）"""

    def __init__(
        self, settings: Any = None, *, config: Optional[StandaloneConfig] = None
    ):
        self.config = config or StandaloneConfig.from_settings(settings)
        self._session: Optional[aiohttp.ClientSession] = None

    @property
    def session(self) -> Optional[aiohttp.ClientSession]:
        return self._session

    async def get_session(self) -> aiohttp.ClientSession:
        """获取（必要时创建）session；必须在使用它的事件循环中调用"""
        if self._session is None or self._session.closed:
            self._session = create_session(self.config)
        return self._session

    async def fetch(self, request: Request) -> Response:
        """下载请求；网络错误原样抛出，响应体超过 max_size 抛 ValueError"""
        session = await self.get_session()
        method = (getattr(request, 'method', None) or 'GET').upper()
        headers = dict(getattr(request, 'headers', None) or {})
        cookies = getattr(request, 'cookies', None) or {}
        body = getattr(request, 'body', None) or None
        async with session.request(
            method,
            request.url,
            headers=headers,
            cookies=cookies,
            data=body,
        ) as resp:
            length = resp.headers.get('Content-Length') if resp.headers else None
            if length and str(length).isdigit() and int(length) > self.config.max_size:
                raise ValueError(
                    f"响应体 {length} 字节超过 DOWNLOAD_MAXSIZE={self.config.max_size}"
                )
            resp_body = await resp.read()
            if len(resp_body) > self.config.max_size:
                raise ValueError(
                    f"响应体 {len(resp_body)} 字节超过 DOWNLOAD_MAXSIZE={self.config.max_size}"
                )
            return Response(
                url=_final_url(resp, request),
                status=resp.status,
                headers=dict(resp.headers or {}),
                body=resp_body,
                request=request,
            )

    async def close(self) -> None:
        session, self._session = self._session, None
        if session is not None and not session.closed:
            await session.close()


__all__ = [
    'DEFAULT_TIMEOUT',
    'DEFAULT_MAXSIZE',
    'StandaloneConfig',
    'StandaloneFetcher',
    'create_session',
    'setting_value',
]
