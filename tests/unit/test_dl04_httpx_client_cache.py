# -*- coding: utf-8 -*-
"""DL-04：httpx 按 (proxy, verify, timeout) LRU 缓存 client。

本地起一个最小 HTTP/1.1 服务（同时充当“正向代理”：httpx 对 http 目标走代理时
发送 absolute-form 请求行，服务端一律回 200），统计 TCP 连接数验证连接复用。
"""

import asyncio
from types import SimpleNamespace

import pytest

httpx = pytest.importorskip('httpx')

import crawlo.downloader as downloader_pkg  # noqa: E402
from crawlo import Request  # noqa: E402
from crawlo.settings.setting_manager import SettingManager  # noqa: E402


class _FakeManager:
    async def open(self):
        pass

    async def close(self):
        pass


@pytest.fixture
def fake_mw(monkeypatch):
    monkeypatch.setattr(
        downloader_pkg.MiddlewareManager,
        'create_instance',
        staticmethod(lambda crawler: _FakeManager()),
    )


class _Server:
    def __init__(self):
        self.connections = 0
        self.request_lines = []
        self.server = None
        self.port = None

    async def _handle(self, reader, writer):
        self.connections += 1
        try:
            while True:
                head = await reader.readuntil(b'\r\n\r\n')
                self.request_lines.append(head.split(b'\r\n', 1)[0].decode())
                writer.write(
                    b'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n'
                    b'Content-Length: 2\r\nConnection: keep-alive\r\n\r\nok'
                )
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._handle, '127.0.0.1', 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        await self.server.wait_closed()


def _downloader(cache_size=None, **settings):
    from crawlo.downloader.httpx_downloader import HttpXDownloader

    s = SettingManager()
    for k, v in settings.items():
        s.set(k, v)
    dl = HttpXDownloader(SimpleNamespace(settings=s, spider=None))
    dl.open()
    if cache_size is not None:
        dl._client_cache_size = cache_size
    return dl


@pytest.fixture
def client_spy(monkeypatch):
    import crawlo.downloader.httpx_downloader as mod

    created = []
    real = mod.AsyncClient

    def _factory(**kwargs):
        client = real(**kwargs)
        created.append((kwargs, client))
        return client

    monkeypatch.setattr(mod, 'AsyncClient', _factory)
    return created


async def test_same_proxy_reuses_one_client_and_connection(fake_mw, client_spy):
    async with _Server() as srv:
        dl = _downloader()
        proxy = f'http://127.0.0.1:{srv.port}'
        try:
            for i in range(10):
                resp = await dl.download(
                    Request(url=f'http://target.example/p/{i}', proxy=proxy)
                )
                assert resp.status == 200 and resp.body == b'ok'
        finally:
            await dl.close()
        # 主 client + 1 个代理 client（旧实现：每个请求新建一个代理 client）
        assert len(client_spy) == 2
        assert client_spy[1][0]['proxy'] == proxy
        # 代理连接被复用（旧实现：10 次请求 10 个连接 / 10 次握手）
        assert srv.connections == 1
        assert srv.request_lines[0].startswith('GET http://target.example/p/0')
        assert dl._client_cache_stats()['hits'] == 9


async def test_verify_false_and_retry_requests_reuse_cached_client(fake_mw, client_spy):
    async with _Server() as srv:
        dl = _downloader()
        url = f'http://127.0.0.1:{srv.port}/x'
        try:
            for _ in range(5):
                resp = await dl.download(Request(url=url, verify=False))
                assert resp.status == 200
            for _ in range(5):
                resp = await dl.download(Request(url=url, meta={'retry_times': 1}))
                assert resp.status == 200
        finally:
            await dl.close()
        # 主 client + verify=False client + 重试严格超时 client
        assert len(client_spy) == 3
        assert client_spy[1][0]['verify'] is False
        assert client_spy[2][0]['timeout'].read == pytest.approx(15 * 0.33)
        assert srv.connections == 2


async def test_lru_is_bounded_and_evicted_clients_are_closed(fake_mw, client_spy):
    async with _Server() as srv:
        dl = _downloader(cache_size=2)
        try:
            for user in ('u1', 'u2', 'u3'):
                proxy = f'http://{user}:pw@127.0.0.1:{srv.port}'
                resp = await dl.download(Request(url='http://t.example/', proxy=proxy))
                assert resp.status == 200
            assert len(dl._client_cache) == 2
            proxy_clients = [c for kw, c in client_spy if 'proxy' in kw]
            assert proxy_clients[0].is_closed  # u1 被淘汰并关闭
            assert not proxy_clients[1].is_closed
            assert not proxy_clients[2].is_closed
        finally:
            await dl.close()
        # 关闭下载器：主 client 与缓存中所有 client 都关闭，无泄漏
        assert all(c.is_closed for _, c in client_spy)
        assert len(dl._client_cache) == 0


async def test_in_use_client_is_not_closed_on_eviction(fake_mw):
    dl = _downloader(cache_size=1)
    timeout = httpx.Timeout(5.0)
    try:
        busy = await dl._acquire_client('http://p1:1', True, timeout)
        other = await dl._acquire_client('http://p2:1', True, timeout)
        # busy 已被淘汰，但仍在使用中，不能关闭
        assert busy.evicted and not busy.client.is_closed
        await dl._release_client(busy)
        assert busy.client.is_closed
        await dl._release_client(other)
        assert not other.client.is_closed  # 仍在缓存中
    finally:
        await dl.close()
    assert other.client.is_closed


async def test_cache_disabled_closes_client_after_each_request(fake_mw, client_spy):
    async with _Server() as srv:
        dl = _downloader(cache_size=0)
        proxy = f'http://127.0.0.1:{srv.port}'
        try:
            for _ in range(3):
                resp = await dl.download(Request(url='http://t.example/', proxy=proxy))
                assert resp.status == 200
            proxy_clients = [c for kw, c in client_spy if 'proxy' in kw]
            assert len(proxy_clients) == 3
            assert all(c.is_closed for c in proxy_clients)
            assert len(dl._client_cache) == 0
        finally:
            await dl.close()


async def test_concurrent_requests_share_cached_client(fake_mw, client_spy):
    async with _Server() as srv:
        dl = _downloader(CONCURRENCY=8)
        proxy = f'http://127.0.0.1:{srv.port}'
        try:
            results = await asyncio.gather(
                *(
                    dl.download(Request(url=f'http://t.example/{i}', proxy=proxy))
                    for i in range(20)
                )
            )
            assert [r.status for r in results] == [200] * 20
            assert len([1 for kw, _ in client_spy if 'proxy' in kw]) == 1
            entry = next(iter(dl._client_cache.values()))
            assert entry.in_use == 0
            assert dl._active_requests == 0
        finally:
            await dl.close()
