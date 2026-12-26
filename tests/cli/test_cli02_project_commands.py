# -*- coding: UTF-8 -*-
"""
CLI-02 / TEST-03：不 mock initialize_framework 的命令测试（子进程 + 临时项目）

- ``crawlo run -L DEBUG --concurrency 3 --no-stats``：项目 settings（PROJECT_NAME /
  DOWNLOADER / QUEUE_TYPE …）仍然生效，命令行覆盖项叠加其上（[11 B1/W1]）；
- 自定义 ``SPIDER_MODULES`` 时 list / check / run 看到同一组爬虫（[11 X2]）；
- 非项目目录下 run / check / list 的错误输出与退出码保持不变。
"""

import json

import pytest

from .conftest import run_crawlo

PROBE_SPIDER = '''
import json
from crawlo.spider import Spider


class ProbeSpider(Spider):
    name = 'probe'
    start_urls = [{url!r}]

    def parse(self, response):
        s = self.crawler.settings
        keys = ('PROJECT_NAME', 'DOWNLOADER', 'QUEUE_TYPE', 'CONCURRENCY',
                'LOG_LEVEL', 'STATS_DUMP', 'SPIDER_MODULES')
        with open({out!r}, 'w', encoding='utf-8') as f:
            json.dump({{k: s.get(k) for k in keys}}, f)
        return []
'''


@pytest.fixture
def custom_modules_project(tmp_path, local_server):
    pkg = 'probe_proj'
    run_crawlo('startproject', pkg, 'simple', cwd=tmp_path)
    project = tmp_path / pkg
    settings = project / pkg / 'settings.py'
    text = settings.read_text('utf-8')
    assert f"SPIDER_MODULES = ['{pkg}.spiders']" in text
    text = text.replace(
        f"SPIDER_MODULES = ['{pkg}.spiders']", f"SPIDER_MODULES = ['{pkg}.crawlers']"
    ).replace('DOWNLOAD_DELAY = 1.0', 'DOWNLOAD_DELAY = 0')
    settings.write_text(text, encoding='utf-8')
    crawlers = project / pkg / 'crawlers'
    crawlers.mkdir()
    (crawlers / '__init__.py').write_text('', encoding='utf-8')
    out = tmp_path / 'probe.json'
    (crawlers / 'probe.py').write_text(
        PROBE_SPIDER.format(url=local_server.url + '/probe', out=str(out)),
        encoding='utf-8',
    )
    return project, pkg, out


def test_custom_spider_modules_seen_by_list_check_run(custom_modules_project):
    project, pkg, out = custom_modules_project

    listed = json.loads(run_crawlo('list', '--json', cwd=project).stdout)
    assert [s['name'] for s in listed['spiders']] == ['probe']
    assert listed['spiders'][0]['module'] == 'crawlers.probe'

    checked = json.loads(run_crawlo('check', '--json', cwd=project).stdout)
    assert checked == {
        'success': True,
        'total_spiders': 1,
        'import_errors': [],
        'issues': [],
    }

    proc = run_crawlo(
        'run',
        'probe',
        '--json',
        '-L',
        'DEBUG',
        '--concurrency',
        '3',
        '--no-stats',
        cwd=project,
    )
    result = json.loads(proc.stdout)
    assert (
        result['success'] is True
        and result['spider'] == 'probe'
        and result['reason'] == 'finished'
    )
    seen = json.loads(out.read_text('utf-8'))
    # 项目配置未丢失（initialize_framework 未被 mock）
    assert seen['PROJECT_NAME'] == pkg
    assert seen['DOWNLOADER'] == 'crawlo.downloader.AioHttpDownloader'
    assert seen['QUEUE_TYPE'] == 'memory'
    assert seen['SPIDER_MODULES'] == [f'{pkg}.crawlers']
    # 命令行覆盖项生效
    assert seen['CONCURRENCY'] == 3
    assert seen['LOG_LEVEL'] == 'DEBUG'
    assert seen['STATS_DUMP'] is False


def test_genspider_and_stats_inside_package_dir(custom_modules_project):
    """在项目子目录里执行：ProjectContext 向上找到项目根"""
    project, pkg, _ = custom_modules_project
    run_crawlo('genspider', 'extra', 'example.com', cwd=project / pkg)
    assert (project / pkg / 'spiders' / 'extra.py').is_file()
    proc = run_crawlo('stats', cwd=project / pkg)
    assert str(project / 'logs' / 'stats') in proc.stdout.replace('\n', '')


def test_project_errors_outside_project(tmp_path):
    proc = run_crawlo('run', 'x', '--json', cwd=tmp_path, check=False)
    assert proc.returncode == 1
    assert json.loads(proc.stdout) == {'success': False, 'error': '未找到项目根目录'}

    proc = run_crawlo('check', '--ci', cwd=tmp_path, check=False)
    assert proc.returncode == 1
    assert proc.stdout.strip() == '未找到项目根目录。缺少 crawlo.cfg。'

    proc = run_crawlo('list', '--json', cwd=tmp_path, check=False)
    assert proc.returncode == 1
    assert json.loads(proc.stdout) == {
        'success': False,
        'error': "Cannot find 'crawlo.cfg'. Please run this command in project directory.",
    }

    proc = run_crawlo('genspider', 'abc', 'example.com', cwd=tmp_path, check=False)
    assert proc.returncode == 1
    assert '非Crawlo项目' in proc.stdout


def test_invalid_cfg_and_import_error(tmp_path):
    (tmp_path / 'crawlo.cfg').write_text('[settings]\n', encoding='utf-8')
    proc = run_crawlo('run', 'x', '--json', cwd=tmp_path, check=False)
    assert (proc.returncode, json.loads(proc.stdout)['error']) == (
        1,
        'crawlo.cfg 无效或不存在',
    )

    (tmp_path / 'crawlo.cfg').write_text(
        '[settings]\ndefault = missing_pkg_xyz.settings\n', encoding='utf-8'
    )
    proc = run_crawlo('check', '--json', cwd=tmp_path, check=False)
    assert proc.returncode == 1
    assert json.loads(proc.stdout)['error'].startswith(
        "导入项目包 'missing_pkg_xyz' 失败"
    )


def test_spider_name_with_markup_is_not_swallowed(custom_modules_project):
    """[11 B9]：用户输入里的 rich 标记不再导致 MarkupError / 被吞"""
    project, _, _ = custom_modules_project
    proc = run_crawlo('run', '[/tmp]', cwd=project, check=False)
    assert proc.returncode == 1
    assert '[/tmp]' in proc.stdout and 'MarkupError' not in proc.stdout + proc.stderr
