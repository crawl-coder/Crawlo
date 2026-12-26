#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
TEST-11 开关矩阵：LEGACY_RESPONSE_PASSTHROUGH 新旧两种取值的行为用例（MW-03）

MiddlewareManager 只挂 ResponseFilterMiddleware，下载桩返回 404：

- True（1.8 默认，1.7 行为）：被过滤的响应仍返回给调用方（交给 callback），同一状态码只告警一次；
- False（2.0 默认）：抛出 HttpError（交给 errback）。
两种取值下 ``handle_httpstatus_list`` 声明的状态码都直接放行。
"""

from unittest.mock import Mock

import pytest

from crawlo.http import Request, Response
from crawlo.http.exceptions import HttpError
from crawlo.middleware.middleware_manager import MiddlewareManager
from crawlo.settings.setting_manager import SettingManager

URL = 'http://passthrough.test/'


class _Spider:
    name = 'passthrough'


def _manager(legacy, status=404):
    async def _download(request):
        return Response(url=request.url, status=status, request=request)

    crawler = Mock()
    crawler.settings = SettingManager(
        {
            'MIDDLEWARES': {'crawlo.middleware.ResponseFilterMiddleware': 100},
            'LEGACY_RESPONSE_PASSTHROUGH': legacy,
        }
    )
    crawler.stats = Mock()
    crawler.spider = _Spider()
    return MiddlewareManager(crawler, download_func=_download)


async def test_old_true_filtered_response_passes_to_callback(monkeypatch):
    manager = _manager(True)
    warnings = []
    monkeypatch.setattr(manager.logger, 'warning', lambda msg: warnings.append(msg))

    first = await manager.download(Request(URL))
    second = await manager.download(Request(URL + '2'))

    assert isinstance(first, Response) and first.status == 404
    assert isinstance(second, Response) and second.status == 404
    assert len(warnings) == 1


async def test_new_false_filtered_response_raises_http_error():
    manager = _manager(False)
    with pytest.raises(HttpError) as exc_info:
        await manager.download(Request(URL))
    assert exc_info.value.status == 404


@pytest.mark.parametrize('legacy', [True, False])
async def test_handle_httpstatus_list_allows_in_both_modes(legacy):
    manager = _manager(legacy)
    request = Request(URL, meta={'handle_httpstatus_list': [404]})
    response = await manager.download(request)
    assert isinstance(response, Response) and response.status == 404
