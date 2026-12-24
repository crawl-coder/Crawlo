"""SCN-A 网络与 HTTP 层场景测试的公共 fixture。

端口固定在 19100-19199 段（与其他并行测试组隔离）：

=======  =====================================
19100    mock 站点（HTTP）
19102    mock 站点（HTTPS，openssl 生成的测试 CA 签发）
19103    最小 HTTP 代理
19104    无服务端口（代理不可用）
19105    无服务端口（拒绝连接）
=======  =====================================
"""

from __future__ import annotations

import socket
import ssl

import pytest

from .harness import COMBO_IDS, COMBOS, Combo
from .mock_site import ServerThread, make_test_certs

HTTP_PORT = 19100
HTTPS_PORT = 19102
PROXY_PORT = 19103
DEAD_PROXY_PORT = 19104
REFUSED_PORT = 19105


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "scenario: 场景 / 边界 / 极限测试（tests/scenarios，CI 默认不跑）"
    )


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


@pytest.fixture(scope="session")
def servers(tmp_path_factory):
    for port in (HTTP_PORT, HTTPS_PORT, PROXY_PORT):
        if not _port_free(port):
            pytest.fail(f"端口 {port} 已被占用，SCN-A 场景测试需要 19100-19105")
    for port in (DEAD_PROXY_PORT, REFUSED_PORT):
        if not _port_free(port):
            pytest.fail(f"端口 {port} 应当无服务（用于拒绝连接场景），但已被占用")

    certs = make_test_certs(str(tmp_path_factory.mktemp("certs")))
    srv = ServerThread()
    srv.start_http(HTTP_PORT)
    if certs:
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ctx.load_cert_chain(certs["cert"], certs["key"])
        srv.start_http(HTTPS_PORT, ssl_context=ctx)
    srv.start_proxy(PROXY_PORT)
    srv.base = f"http://127.0.0.1:{HTTP_PORT}"
    srv.alt_base = f"http://localhost:{HTTP_PORT}"  # 同一站点、不同域名（跨域场景）
    srv.https_base = f"https://localhost:{HTTPS_PORT}" if certs else None
    srv.proxy_url = f"http://127.0.0.1:{PROXY_PORT}"
    srv.dead_proxy_url = f"http://127.0.0.1:{DEAD_PROXY_PORT}"
    srv.refused_base = f"http://127.0.0.1:{REFUSED_PORT}"
    srv.certs = certs
    yield srv
    srv.stop()


@pytest.fixture(autouse=True)
def _no_env_proxy(monkeypatch):
    """httpx / curl_cffi 会读取环境代理变量：场景测试一律直连本机（代理场景显式传 proxy=）"""
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost,::1")


@pytest.fixture
def site(servers):
    return servers.site


@pytest.fixture(params=COMBOS, ids=COMBO_IDS)
def combo(request):
    downloader, engine, legacy = request.param
    if downloader == "curl_cffi":
        pytest.importorskip("curl_cffi")
    if downloader == "httpx":
        pytest.importorskip("httpx")
    return Combo(downloader, engine, legacy)
