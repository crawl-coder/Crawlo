# -*- coding: UTF-8 -*-
"""
TEST-03：每个项目模板端到端（不 mock initialize_framework）

startproject → genspider → 断言渲染后无 ``{{`` 且 settings 来自所选模板 →
``collect_issues`` 为空 → 导入项目各模块 → ``crawlo list/check --json`` →
``crawlo run`` 抓取本地 aiohttp 服务器并产出 1 条 item。

全部在 tmp_path 下进行，命令以 ``sys.executable -m crawlo.cli`` 子进程运行、cwd 为临时项目。
``crawlo run`` 统一加 ``--mode standalone``：default（auto）/ distributed 模板不依赖本机 Redis。
"""

import json
import re

import pytest

from crawlo.commands.startproject import TEMPLATE_TYPES, TEMPLATES_DIR

from .conftest import run_crawlo, run_python

TEMPLATES = list(TEMPLATE_TYPES)

_IMPORT_AND_VALIDATE = r'''
import importlib, json, sys
pkg = sys.argv[1] if len(sys.argv) > 1 else {pkg!r}
from crawlo.settings.validation import collect_issues
settings = importlib.import_module(pkg + '.settings')
values = {{k: getattr(settings, k) for k in dir(settings) if k.isupper()}}
issues = [i.message for i in collect_issues(values)]
for mod in ('items', 'pipelines', 'middlewares', 'spiders', 'spiders.demo'):
    importlib.import_module(pkg + '.' + mod)
print(json.dumps({{'issues': issues, 'spider_modules': values.get('SPIDER_MODULES')}}))
'''


def _template_marker(template):
    """所选模板 settings 文件 docstring 的标题行（渲染前），用于确认没有静默回退到 default"""
    name = (
        'settings.py.tmpl'
        if template == 'default'
        else f"settings_{template.replace('-', '_')}.py.tmpl"
    )
    text = (TEMPLATES_DIR / 'project' / name).read_text(encoding='utf-8')
    return next(line for line in text.splitlines() if '{{project_name}}' in line)


def test_all_six_templates_are_covered():
    assert TEMPLATES == [
        'default',
        'simple',
        'minimal',
        'distributed',
        'high-performance',
        'gentle',
    ]


@pytest.mark.parametrize('template', TEMPLATES)
def test_template_end_to_end(template, tmp_path, local_server):
    pkg = 'p_' + template.replace('-', '_') + '_proj'
    run_crawlo('startproject', pkg, template, cwd=tmp_path)
    project = tmp_path / pkg
    assert (project / 'crawlo.cfg').is_file()

    run_crawlo('genspider', 'demo', '127.0.0.1', cwd=project)
    spider_file = project / pkg / 'spiders' / 'demo.py'
    assert spider_file.is_file()

    # 1. 所有渲染产物无未替换占位符
    leftovers = {
        str(p.relative_to(project)): re.findall(r'\{\{[^}]*\}\}', p.read_text('utf-8'))
        for p in project.rglob('*')
        if p.is_file() and p.suffix in ('.py', '.cfg')
    }
    leftovers = {k: v for k, v in leftovers.items() if v}
    assert not leftovers, f'unrendered placeholders: {leftovers}'

    # 2. settings.py 来自所选模板（[11 B4]：high-performance 曾静默回退为 default）
    settings_text = (project / pkg / 'settings.py').read_text('utf-8')
    assert _template_marker(template).replace('{{project_name}}', pkg) in settings_text

    # 3. collect_issues 为空 + 项目各模块可导入
    out = run_python(_IMPORT_AND_VALIDATE.format(pkg=pkg), cwd=project)
    report = json.loads(out.stdout.strip().splitlines()[-1])
    assert report['issues'] == []

    # 4. 让生成的爬虫抓本地服务器
    spider_src = spider_file.read_text('utf-8')
    assert "start_urls = ['https://127.0.0.1/']" in spider_src
    page = f'/{template}/index.html'
    spider_file.write_text(
        spider_src.replace('https://127.0.0.1/', local_server.url + page),
        encoding='utf-8',
    )

    # 5. list / check（真实初始化，读 SPIDER_MODULES）
    listed = json.loads(run_crawlo('list', '--json', cwd=project).stdout)
    assert [s['name'] for s in listed['spiders']] == ['demo']
    checked = json.loads(run_crawlo('check', '--json', cwd=project).stdout)
    assert checked['success'] is True and checked['total_spiders'] == 1

    # 6. run：抓取本地服务器，产出 1 条 item，统计写入 logs/stats
    proc = run_crawlo(
        'run', 'demo', '--json', '--mode', 'standalone', cwd=project, timeout=90
    )
    result = json.loads(proc.stdout)  # --json：stdout 只有一个 JSON 对象，日志在 stderr
    assert result == {'success': True, 'spider': 'demo'}
    assert page in local_server.paths
    stats_files = sorted((project / 'logs' / 'stats').glob('demo_*.json'))
    assert stats_files, 'crawlo run did not record stats'
    stats = json.loads(stats_files[-1].read_text('utf-8'))['stats']
    assert stats.get('response_received_count') == 1
    assert stats.get('item_successful_count') == 1
