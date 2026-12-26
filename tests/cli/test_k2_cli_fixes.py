# -*- coding: UTF-8 -*-
"""
K2：CLI 回归（子进程 + 临时项目，不 mock 框架初始化）

- ``crawlo check --ci --json`` / ``check --ci``：爬虫文件导入失败（ImportError / SyntaxError）
  计为错误，非零退出，JSON 中列出模块、文件与异常；``list --json`` 给出 ``import_errors``
  并在文本模式告警（退出码不变）；
- ``crawlo run x --json --concurrency 0|abc|-5``：stdout 是合法 JSON，警告写 stderr；
- ``crawlo run <不存在的爬虫>``：报错面板不再显示 ``[cyan]`` 原文；
- 命令行覆盖项与 ``custom_settings`` 的优先级：``custom_settings`` 优先（与 1.7.5 一致，
  文档与 ``run -h`` 已按此更正），两种引擎都验证。
"""

import json

import pytest

from .conftest import run_crawlo

GOOD_SPIDER = '''
import json
from crawlo.spider import Spider


class GoodSpider(Spider):
    name = 'good'
    start_urls = [{url!r}]
    custom_settings = {{'CONCURRENCY': 2, 'LOG_LEVEL': 'WARNING'}}

    def parse(self, response):
        s = self.crawler.settings
        keys = ('CONCURRENCY', 'LOG_LEVEL', 'DOWNLOAD_DELAY', 'LEGACY_ENGINE')
        with open({out!r}, 'w', encoding='utf-8') as f:
            json.dump({{k: s.get(k) for k in keys}}, f)
        return []
'''

BAD_IMPORT = '''
import k2_module_that_does_not_exist  # noqa: F401
from crawlo.spider import Spider


class BadImportSpider(Spider):
    name = 'bad_import'
'''

BAD_SYNTAX = '''
from crawlo.spider import Spider


class BadSyntaxSpider(Spider):
    name = 'bad_syntax'
    def parse(self, response)
        return []
'''


@pytest.fixture
def project(tmp_path, local_server):
    pkg = 'k2_proj'
    run_crawlo('startproject', pkg, 'simple', cwd=tmp_path)
    root = tmp_path / pkg
    settings = root / pkg / 'settings.py'
    settings.write_text(
        settings.read_text('utf-8').replace(
            'DOWNLOAD_DELAY = 1.0', 'DOWNLOAD_DELAY = 0'
        ),
        encoding='utf-8',
    )
    out = tmp_path / 'probe.json'
    (root / pkg / 'spiders' / 'good.py').write_text(
        GOOD_SPIDER.format(url=local_server.url + '/k2', out=str(out)),
        encoding='utf-8',
    )
    return root, pkg, out


def _add_broken_spiders(root, pkg):
    spiders = root / pkg / 'spiders'
    (spiders / 'bad_import.py').write_text(BAD_IMPORT, encoding='utf-8')
    (spiders / 'bad_syntax.py').write_text(BAD_SYNTAX, encoding='utf-8')


# ---------------------------------------------------------------- check / list


def test_check_ci_json_fails_on_spider_import_errors(project):
    root, pkg, _ = project
    _add_broken_spiders(root, pkg)

    proc = run_crawlo('check', '--ci', '--json', cwd=root, check=False)
    assert proc.returncode == 1
    report = json.loads(proc.stdout)
    assert report['success'] is False
    errors = {e['module']: e for e in report['import_errors']}
    assert set(errors) == {f'{pkg}.spiders.bad_import', f'{pkg}.spiders.bad_syntax'}
    assert errors[f'{pkg}.spiders.bad_import']['error'].startswith(
        'ModuleNotFoundError'
    )
    assert errors[f'{pkg}.spiders.bad_syntax']['error'].startswith('SyntaxError')
    assert errors[f'{pkg}.spiders.bad_syntax']['file'].endswith('bad_syntax.py')

    proc = run_crawlo('check', '--ci', cwd=root, check=False)
    assert proc.returncode == 1
    assert '合规性检查失败' in proc.stdout and 'bad_syntax.py' in proc.stdout


def test_check_fails_when_all_spiders_broken(project):
    """唯一的爬虫文件导入失败时不能当作"未找到爬虫"而通过"""
    root, pkg, _ = project
    (root / pkg / 'spiders' / 'good.py').write_text(BAD_SYNTAX, encoding='utf-8')
    proc = run_crawlo('check', '--json', cwd=root, check=False)
    assert proc.returncode == 1
    report = json.loads(proc.stdout)
    assert report['success'] is False and report['import_errors']


def test_check_passes_and_reports_empty_import_errors(project):
    root, _, _ = project
    report = json.loads(run_crawlo('check', '--ci', '--json', cwd=root).stdout)
    assert report == {
        'success': True,
        'total_spiders': 1,
        'import_errors': [],
        'issues': [],
    }


def test_list_reports_import_errors_without_changing_exit_code(project):
    root, pkg, _ = project
    _add_broken_spiders(root, pkg)

    proc = run_crawlo('list', '--json', cwd=root)
    listed = json.loads(proc.stdout)
    assert [s['name'] for s in listed['spiders']] == ['good']
    assert {e['module'] for e in listed['import_errors']} == {
        f'{pkg}.spiders.bad_import',
        f'{pkg}.spiders.bad_syntax',
    }

    proc = run_crawlo('list', cwd=root)
    assert '导入失败' in proc.stdout and 'bad_import.py' in proc.stdout


# ---------------------------------------------------------------- run --json


@pytest.mark.parametrize('value', ['0', 'abc', '-5'])
def test_run_json_invalid_concurrency_keeps_stdout_json(project, value):
    root, _, _ = project
    proc = run_crawlo(
        'run', 'nope', '--json', f'--concurrency={value}', cwd=root, check=False
    )
    assert proc.returncode == 1
    data = json.loads(proc.stdout)  # stdout 只有一个 JSON 对象
    assert data['success'] is False and data['available'] == ['good']
    assert '需要正整数' in proc.stderr


def test_run_json_usage_error_is_json(project):
    root, _, _ = project
    proc = run_crawlo('run', '--json', cwd=root, check=False)
    assert proc.returncode == 1
    assert json.loads(proc.stdout)['success'] is False


def test_run_unknown_spider_panel_renders_markup(project):
    root, _, _ = project
    proc = run_crawlo('run', 'nope', cwd=root, check=False)
    assert proc.returncode == 1
    assert '[cyan]' not in proc.stdout and '[green]' not in proc.stdout
    assert "爬虫 'nope' 未找到" in proc.stdout
    assert 'good (GoodSpider)' in proc.stdout


# ---------------------------------------------------------------- 优先级


@pytest.mark.parametrize('legacy', ['False', 'True'], ids=['runtime', 'legacy'])
def test_custom_settings_take_precedence_over_cli_overrides(project, legacy):
    """命令行覆盖项作用于项目配置层：覆盖 settings.py，但不覆盖 custom_settings（同 1.7.5）"""
    root, _, out = project
    run_crawlo(
        'run',
        'good',
        '--json',
        '--no-stats',
        '--concurrency',
        '5',
        '-L',
        'INFO',
        '-s',
        'DOWNLOAD_DELAY=0.25',
        '-s',
        f'LEGACY_ENGINE={legacy}',
        cwd=root,
    )
    seen = json.loads(out.read_text('utf-8'))
    assert seen['LEGACY_ENGINE'] is (legacy == 'True')
    # custom_settings 中的键：以 custom_settings 为准
    assert seen['CONCURRENCY'] == 2
    assert seen['LOG_LEVEL'] == 'WARNING'
    # custom_settings 未设置的键：命令行覆盖 settings.py
    assert seen['DOWNLOAD_DELAY'] == 0.25


def test_run_help_describes_actual_precedence(project):
    root, _, _ = project
    proc = run_crawlo('run', '-h', cwd=root)
    text = proc.stdout
    assert '优先级最高' not in text
    assert 'custom_settings' in text
