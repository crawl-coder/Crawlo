# -*- coding: utf-8 -*-
"""
K2：通知系统端到端投递回归

此前 ``apply_settings_config`` 用 ``dir(settings)`` 读取 SettingManager，只拿到类常量，
``DINGTALK_WEBHOOK`` 等从未加载，所有渠道都返回"Webhook URL 未配置"。

这里按文档在 settings 中配置三个 Webhook，指向本地 mock HTTP 服务（端口 192xx），
断言模板通知、``send_alert`` 内置告警与同步便捷函数都真正发出了请求；
并按钉钉 / 飞书官方算法校验签名。
"""

import asyncio
import base64
import hashlib
import hmac
import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _bind_server(handler):
    for port in range(19260, 19300):
        try:
            return ThreadingHTTPServer(('127.0.0.1', port), handler)
        except OSError:
            continue
    pytest.skip('19260-19299 无可用端口')


@pytest.fixture
def webhook_server():
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            length = int(self.headers.get('Content-Length', 0))
            received.append((self.path, json.loads(self.rfile.read(length) or b'{}')))
            body = json.dumps({'errcode': 0, 'code': 0}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = _bind_server(Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_address[1]}', received
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def project_settings(monkeypatch, webhook_server):
    """按 docs/guides/notification-guide.md 的写法配置，get_settings() 返回 SettingManager"""
    from crawlo.core.application import reset_global_context
    from crawlo.settings.setting_manager import SettingManager

    base, _ = webhook_server
    reset_global_context()
    settings = SettingManager(
        {
            'NOTIFICATION_ENABLED': True,
            'NOTIFICATION_CHANNELS': ['dingtalk', 'feishu', 'wecom'],
            'NOTIFICATION_ALERT_CHANNELS': ['dingtalk', 'feishu', 'wecom'],
            'DINGTALK_WEBHOOK': f'{base}/dingtalk/robot/send?access_token=tok',
            'DINGTALK_SECRET': 'ding-secret',
            'FEISHU_WEBHOOK': f'{base}/feishu/hook/abc',
            'FEISHU_SECRET': 'feishu-secret',
            'WECOM_WEBHOOK': f'{base}/wecom/send?key=k',
        }
    )
    monkeypatch.setattr('crawlo.project.get_settings', lambda *a, **k: settings)
    yield settings
    reset_global_context()


def _paths(received, prefix):
    return [(p, body) for p, body in received if p.startswith(prefix)]


def test_settings_to_dict_reads_setting_manager_instance_values():
    from crawlo.extensions.notifications.utils.config_loader import _settings_to_dict
    from crawlo.settings.setting_manager import SettingManager

    data = _settings_to_dict(SettingManager({'DINGTALK_WEBHOOK': 'http://x'}))
    assert data['DINGTALK_WEBHOOK'] == 'http://x'


def test_template_alert_and_sync_helpers_reach_all_channels(
    project_settings, webhook_server
):
    from crawlo.extensions.notifications import (
        ChannelType,
        async_send_template_notification,
        send_crawler_alert,
    )
    from crawlo.utils.alerting import send_alert

    _, received = webhook_server

    async def main():
        resp = await async_send_template_notification(
            'task_startup', ChannelType.DINGTALK, task_name='t', start_time='now'
        )
        assert resp.success, resp.error
        for channel in (ChannelType.FEISHU, ChannelType.WECOM):
            resp = await async_send_template_notification(
                'task_startup', channel, task_name='t', start_time='now'
            )
            assert resp.success, resp.error
        assert await send_alert('内置告警', '内容', project_settings) == 3

    asyncio.run(main())
    assert send_crawler_alert('同步告警', '内容', channel=ChannelType.WECOM).success

    assert len(_paths(received, '/dingtalk/')) == 2
    assert len(_paths(received, '/feishu/')) == 2
    assert len(_paths(received, '/wecom/')) == 3


def test_dingtalk_signature_is_url_encoded_and_valid(project_settings, webhook_server):
    from crawlo.extensions.notifications import ChannelType, send_crawler_status

    _, received = webhook_server
    assert send_crawler_status('状态', '内容', channel=ChannelType.DINGTALK).success

    path, _ = _paths(received, '/dingtalk/')[0]
    # parse_qs 会把未编码的 '+' 解码成空格；编码正确时才能还原出原始签名
    query = parse_qs(urlsplit(path).query)
    timestamp, sign = query['timestamp'][0], query['sign'][0]
    expected = base64.b64encode(
        hmac.new(
            b'ding-secret',
            f'{timestamp}\nding-secret'.encode(),
            digestmod=hashlib.sha256,
        ).digest()
    ).decode()
    assert sign == expected
    assert query['access_token'] == ['tok']


def test_feishu_signature_in_body_per_official_algorithm(
    project_settings, webhook_server
):
    from crawlo.extensions.notifications import ChannelType, send_crawler_status

    _, received = webhook_server
    assert send_crawler_status('状态', '内容', channel=ChannelType.FEISHU).success

    path, body = _paths(received, '/feishu/')[0]
    assert urlsplit(path).query == ''
    timestamp = body['timestamp']
    expected = base64.b64encode(
        hmac.new(
            f'{timestamp}\nfeishu-secret'.encode(), digestmod=hashlib.sha256
        ).digest()
    ).decode()
    assert body['sign'] == expected
    assert body['msg_type']


def test_ofweek_notification_demo_awaits_only_coroutines(project_settings):
    path = ROOT / 'examples/ofweek_standalone/ofweek_standalone/notification_demo.py'
    spec = importlib.util.spec_from_file_location('k2_notification_demo', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    # 此前对同步函数 send_crawler_status 使用 await，抛 TypeError
    asyncio.run(module.NotificationDemo().demo_basic_notifications())
