# -*- coding: utf-8 -*-
"""
STAB-10：通知按爬虫配置

- 爬虫 ``custom_settings`` 中的通知配置（``NOTIFICATION_ENABLED`` / ``DINGTALK_WEBHOOK`` 等）
  此前不生效：通知处理器与渠道只读项目 settings（``crawlo.project.get_settings()``）；
- ``ensure_config_loaded`` 在钉钉已用代码配置时直接跳过，飞书 / 企业微信等不再从 settings 加载。

沿用 test_k2_notification_delivery.py 的本地 mock webhook（端口 19600–19649）。
"""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from crawlo import Spider


def _bind_server(handler):
    for port in range(19600, 19650):
        try:
            return ThreadingHTTPServer(('127.0.0.1', port), handler)
        except OSError:
            continue
    pytest.skip('19600-19649 无可用端口')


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
def clean_state(monkeypatch):
    """项目 settings 不含任何通知配置；前后重置进程级通知状态"""
    from crawlo.core.application import reset_global_context
    from crawlo.settings.setting_manager import SettingManager

    reset_global_context()
    project = SettingManager({'PROJECT_NAME': 'stab10'})
    monkeypatch.setattr('crawlo.project.get_settings', lambda *a, **k: project)
    yield project
    reset_global_context()


def _paths(received, prefix):
    return [p for p, _ in received if p.startswith(prefix)]


def _run(spider_classes, settings=None):
    from crawlo.crawler import CrawlerProcess
    from crawlo.settings.setting_manager import SettingManager

    base = {
        'PROJECT_NAME': 'stab10',
        'LOG_LEVEL': 'WARNING',
        'EXTENSIONS': [],
        'TELNET_ENABLED': False,
    }
    base.update(settings or {})
    process = CrawlerProcess(SettingManager(base))

    async def main():
        for cls in spider_classes:
            await process.crawl(cls)

    asyncio.run(main())


def _notify_spider(name, custom, results):
    async def start_requests(self):
        from crawlo.extensions.notifications import (
            ChannelType,
            async_send_crawler_status,
        )

        resp = await async_send_crawler_status(
            f'{self.name} 启动', '内容', channel=ChannelType.DINGTALK
        )
        results.append((self.name, resp))
        return
        yield  # pragma: no cover

    return type(
        f'Spider_{name}',
        (Spider,),
        {'name': name, 'custom_settings': custom, 'start_requests': start_requests},
    )


def test_spider_custom_settings_webhook_is_used(clean_state, webhook_server):
    base, received = webhook_server
    results = []
    spider = _notify_spider(
        'stab10_custom',
        {
            'NOTIFICATION_ENABLED': True,
            'NOTIFICATION_CHANNELS': ['dingtalk'],
            'DINGTALK_WEBHOOK': f'{base}/dingtalk/custom?access_token=c',
        },
        results,
    )
    _run([spider])

    assert results, 'start_requests 未执行'
    _, resp = results[0]
    assert resp.success and resp.sent_count == 1, (resp.message, resp.error)
    assert _paths(received, '/dingtalk/custom') == ['/dingtalk/custom?access_token=c']


def test_two_spiders_in_one_process_use_own_webhooks(clean_state, webhook_server):
    base, received = webhook_server
    results = []
    spiders = [
        _notify_spider(
            name,
            {
                'NOTIFICATION_ENABLED': True,
                'DINGTALK_WEBHOOK': f'{base}/dingtalk/{name}',
            },
            results,
        )
        for name in ('stab10_a', 'stab10_b')
    ]
    _run(spiders)

    assert [r.sent_count for _, r in results] == [1, 1]
    assert sorted(_paths(received, '/dingtalk/')) == [
        '/dingtalk/stab10_a',
        '/dingtalk/stab10_b',
    ]


def test_spider_can_disable_notifications_enabled_in_project(
    clean_state, webhook_server
):
    base, received = webhook_server
    results = []
    spider = _notify_spider('stab10_off', {'NOTIFICATION_ENABLED': False}, results)
    _run(
        [spider],
        {
            'NOTIFICATION_ENABLED': True,
            'DINGTALK_WEBHOOK': f'{base}/dingtalk/project',
        },
    )
    assert results and results[0][1].message == '通知系统已禁用'
    assert received == []


def test_builtin_alert_uses_passed_crawler_settings(
    clean_state, webhook_server, monkeypatch
):
    """send_alert(settings=crawler.settings)：内置告警按该爬虫的配置发送"""
    from crawlo.extensions.notifications import NotificationAlertSink
    from crawlo.settings.setting_manager import SettingManager
    from crawlo.utils import alerting
    from crawlo.utils.alerting import send_alert

    # 其他用例可能清除过进程内的告警出口，这里显式使用通知系统的实现
    monkeypatch.setattr(alerting, '_sink', NotificationAlertSink())

    base, received = webhook_server
    settings = SettingManager(
        {
            'NOTIFICATION_ENABLED': True,
            'NOTIFICATION_ALERT_CHANNELS': ['feishu'],
            'FEISHU_WEBHOOK': f'{base}/feishu/hook',
        }
    )
    assert asyncio.run(send_alert('告警', '内容', settings)) == 1
    assert _paths(received, '/feishu/hook') == ['/feishu/hook']


def test_code_configured_dingtalk_does_not_block_other_channels(
    clean_state, webhook_server, monkeypatch
):
    from crawlo.extensions.notifications import ChannelType, send_crawler_status
    from crawlo.extensions.notifications.channels import get_dingtalk_channel
    from crawlo.settings.setting_manager import SettingManager

    base, received = webhook_server
    project = SettingManager(
        {
            'NOTIFICATION_ENABLED': True,
            'DINGTALK_WEBHOOK': f'{base}/dingtalk/settings',
            'FEISHU_WEBHOOK': f'{base}/feishu/settings',
        }
    )
    monkeypatch.setattr('crawlo.project.get_settings', lambda *a, **k: project)

    # 代码配置钉钉
    get_dingtalk_channel().set_config(webhook_url=f'{base}/dingtalk/code')

    assert send_crawler_status('s', 'c', channel=ChannelType.FEISHU).success
    assert send_crawler_status('s', 'c', channel=ChannelType.DINGTALK).success
    # 飞书从 settings 加载；钉钉保留代码配置，不被 settings 覆盖
    assert _paths(received, '/feishu/') == ['/feishu/settings']
    assert _paths(received, '/dingtalk/') == ['/dingtalk/code']


def test_code_configured_channel_wins_over_crawler_settings(
    clean_state, webhook_server
):
    from crawlo.extensions.notifications.channels import get_dingtalk_channel

    base, received = webhook_server
    get_dingtalk_channel().set_config(webhook_url=f'{base}/dingtalk/code')
    results = []
    spider = _notify_spider(
        'stab10_code',
        {
            'NOTIFICATION_ENABLED': True,
            'DINGTALK_WEBHOOK': f'{base}/dingtalk/custom',
        },
        results,
    )
    _run([spider])
    assert _paths(received, '/dingtalk/') == ['/dingtalk/code']
