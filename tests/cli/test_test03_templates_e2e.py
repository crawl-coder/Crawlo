# -*- coding: UTF-8 -*-
"""
TEST-03：每个项目模板端到端（不 mock initialize_framework）

startproject → genspider → 断言渲染后无 ``{{`` 且 settings 来自所选模板 →
``collect_issues`` 为空 → 导入项目各模块 → ``crawlo list/check`` →
``crawlo run`` 抓取本地 aiohttp 服务器并产出 1 条 item。

全部在 tmp_path 下进行，命令以 ``sys.executable -W error::DeprecationWarning -m crawlo.cli``
子进程运行、cwd 为临时项目，并断言输出中没有 WARNING。
``test_template_end_to_end`` 的 ``crawlo run`` 统一加 ``--mode standalone``：不依赖本机 Redis；
default / distributed 连 Redis 的用例在 ``test_redis_templates_*``（6379 不可用时跳过）。
"""

import json
import re
import socket
import subprocess
import sys

import pytest

from crawlo.commands.startproject import TEMPLATE_TYPES, TEMPLATES_DIR

from .conftest import STRICT_WARNINGS, cli_env, run_crawlo, run_python

TEMPLATES = list(TEMPLATE_TYPES)

# 可以解释的 WARNING：fakeredis 不返回 INFO server 的 redis_version（真实 Redis 不出现）
_ALLOWED_WARNINGS = (re.compile(r'Failed to detect Redis version'),)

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

# 记录 auto 模式探测的 Redis 地址（不真正连接），再导入项目 settings，输出最终 Redis 配置
_REDIS_SETTINGS_PROBE = r'''
import importlib, json, sys
from crawlo.core.config import factories
probed = []
def _fake_probe(host, port, password, db, username=None):
    probed.append([host, port, password, db])
    return True
factories._probe_redis = _fake_probe
settings = importlib.import_module(sys.argv[1] + '.settings')
print(json.dumps({'REDIS_URL': getattr(settings, 'REDIS_URL', None),
                  'FILTER_CLASS': getattr(settings, 'FILTER_CLASS', None),
                  'probed': probed}))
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


def _warnings(proc):
    """输出中不可解释的 WARNING / 警告 行"""
    lines = (proc.stdout + '\n' + proc.stderr).splitlines()
    return [
        line
        for line in lines
        if re.search(r'WARNING|Warning:|警告', line)
        and not any(p.search(line) for p in _ALLOWED_WARNINGS)
    ]


def _strict(*args, cwd, **kwargs):
    """-W error::DeprecationWarning 运行 crawlo 命令，并断言没有 WARNING"""
    proc = run_crawlo(*args, cwd=cwd, pyflags=STRICT_WARNINGS, **kwargs)
    assert not _warnings(proc), f'crawlo {" ".join(args)} warned: {_warnings(proc)}'
    return proc


def _run_file(script, *args, cwd, timeout=90):
    """以 -W error::DeprecationWarning 运行项目里的脚本（如 run.py）"""
    proc = subprocess.run(
        [sys.executable, *STRICT_WARNINGS, str(script), *args],
        cwd=str(cwd),
        env=cli_env(),
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=timeout,
    )
    assert proc.returncode == 0, (
        f'{script} {args} exited {proc.returncode}\n'
        f'--- stdout ---\n{proc.stdout[-4000:]}\n--- stderr ---\n{proc.stderr[-4000:]}'
    )
    assert not _warnings(proc), f'{script} warned: {_warnings(proc)}'
    return proc


def _make_project(tmp_path, template, local_server, *, pkg=None, page=None):
    """startproject + genspider demo，并把爬虫起始地址指向本地服务器"""
    pkg = pkg or 'p_' + template.replace('-', '_') + '_proj'
    _strict('startproject', pkg, template, cwd=tmp_path)
    project = tmp_path / pkg
    _strict('genspider', 'demo', '127.0.0.1', cwd=project)
    spider_file = project / pkg / 'spiders' / 'demo.py'
    spider_src = spider_file.read_text('utf-8')
    assert "start_urls = ['https://127.0.0.1/']" in spider_src
    page = page or f'/{template}/index.html'
    spider_file.write_text(
        spider_src.replace('https://127.0.0.1/', local_server.url + page),
        encoding='utf-8',
    )
    return project, pkg, page


def _latest_stats(project):
    stats_files = sorted((project / 'logs' / 'stats').glob('demo_*.json'))
    assert stats_files, 'crawlo run did not record stats'
    return json.loads(stats_files[-1].read_text('utf-8'))['stats']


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
    _strict('startproject', pkg, template, cwd=tmp_path)
    project = tmp_path / pkg
    assert (project / 'crawlo.cfg').is_file()
    assert f'default = {pkg}.settings' in (project / 'crawlo.cfg').read_text('utf-8')

    _strict('genspider', 'demo', '127.0.0.1', cwd=project)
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
    # 错误键 / 无人读取的键 / 示例密码不再出现（CLI-B16/B17）
    for stale in (
        'DYNAMIC_RENDER_DOMAIN_PATTERNS',
        'OUTPUT_DIR',
        "'kwargs'",
        '123456',
        'CustomPipeline',
        'CustomMiddleware',
        'REDIS_KEY',
        'MYSQL_INSERT_IGNORE = False',
    ):
        assert stale not in settings_text, stale
    # 注释示例里的类名与生成的 pipelines.py / middlewares.py 一致
    pipelines_text = (project / pkg / 'pipelines.py').read_text('utf-8')
    for cls_ref in re.findall(rf"{pkg}\.pipelines\.(\w+)", settings_text):
        assert f'class {cls_ref}(' in pipelines_text
    middlewares_text = (project / pkg / 'middlewares.py').read_text('utf-8')
    for cls_ref in re.findall(rf"{pkg}\.middlewares\.(\w+)", settings_text):
        assert f'class {cls_ref}(' in middlewares_text

    # 3. collect_issues 为空 + 项目各模块可导入
    out = run_python(
        _IMPORT_AND_VALIDATE.format(pkg=pkg), cwd=project, pyflags=STRICT_WARNINGS
    )
    report = json.loads(out.stdout.strip().splitlines()[-1])
    assert report['issues'] == []

    # 4. 让生成的爬虫抓本地服务器（带端口的地址不应被 allowed_domains 过滤）
    spider_src = spider_file.read_text('utf-8')
    assert "start_urls = ['https://127.0.0.1/']" in spider_src
    assert 'def start_requests' not in spider_src  # 用基类：允许域名过滤 + meta
    page = f'/{template}/index.html'
    spider_file.write_text(
        spider_src.replace('https://127.0.0.1/', local_server.url + page),
        encoding='utf-8',
    )

    # 5. list / check（真实初始化，读 SPIDER_MODULES）；check 无告警
    listed = json.loads(_strict('list', '--json', cwd=project).stdout)
    assert [s['name'] for s in listed['spiders']] == ['demo']
    checked = json.loads(_strict('check', '--json', cwd=project).stdout)
    assert checked['success'] is True and checked['total_spiders'] == 1
    _strict('check', 'demo', cwd=project)

    # 6. run：抓取本地服务器，产出 1 条 item，统计写入 logs/stats
    proc = _strict(
        'run', 'demo', '--json', '--mode', 'standalone', cwd=project, timeout=90
    )
    result = json.loads(proc.stdout)  # --json：stdout 只有一个 JSON 对象，日志在 stderr
    assert (
        result['success'] is True
        and result['spider'] == 'demo'
        and result['reason'] == 'finished'
    )
    assert isinstance(result['stats'], dict)
    assert page in local_server.paths
    stats = _latest_stats(project)
    assert stats.get('response_received_count') == 1
    assert stats.get('item_successful_count') == 1


def test_run_py_runs_spider_by_name(tmp_path, local_server):
    """CLI-B10：生成的 run.py 按命令行给出的爬虫名运行；不给时列出可用爬虫"""
    project, pkg, page = _make_project(
        tmp_path, 'simple', local_server, pkg='p_runpy_proj', page='/runpy/index.html'
    )
    listed = _run_file(project / 'run.py', cwd=project)
    assert 'python run.py <爬虫名>' in listed.stdout
    assert 'demo' in listed.stdout

    # 从其他目录执行也能定位项目
    _run_file(project / 'run.py', 'demo', '-L', 'INFO', cwd=tmp_path)
    assert page in local_server.paths
    stats = _latest_stats(project)
    assert stats.get('item_successful_count') == 1


def test_startproject_modules_keeps_all_files(tmp_path):
    """CLI-B11：--modules 不丢 pipelines.py；没有专属模板文件的模块给出提示"""
    _strict('startproject', 'p_plain_proj', 'distributed', cwd=tmp_path)
    proc = _strict(
        'startproject',
        'p_mods_proj',
        'distributed',
        '--modules',
        'mysql,proxy',
        cwd=tmp_path,
    )
    assert '没有专属模板文件' in proc.stdout

    def files(name):
        root = tmp_path / name
        return sorted(
            str(p.relative_to(root)).replace(name, 'PKG')
            for p in root.rglob('*')
            if p.is_file()
        )

    assert files('p_mods_proj') == files('p_plain_proj')
    assert (tmp_path / 'p_mods_proj' / 'p_mods_proj' / 'pipelines.py').is_file()


# ---------------------------------------------------------------------------
# default / distributed 连 Redis（本机 6379，CI 为 redis service，本地可用 fakeredis）
# ---------------------------------------------------------------------------


def _redis_available(port=6379):
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=0.5):
            return True
    except OSError:
        return False


requires_redis = pytest.mark.skipif(
    not _redis_available(), reason='需要 127.0.0.1:6379 上的 Redis'
)


def _redis_keys(pkg, db):
    import redis

    client = redis.Redis(host='127.0.0.1', port=6379, db=db)
    try:
        return sorted(k.decode() for k in client.scan_iter(f'crawlo:{pkg}:*'))
    finally:
        client.close()


def _clear_redis_keys(pkg, *dbs):
    import redis

    for db in dbs:
        client = redis.Redis(host='127.0.0.1', port=6379, db=db)
        try:
            keys = list(client.scan_iter(f'crawlo:{pkg}:*'))
            if keys:
                client.delete(*keys)
        finally:
            client.close()


@pytest.mark.parametrize('template', ['default', 'distributed'])
def test_redis_settings_follow_edited_address(template, tmp_path):
    """第 1 节修改 Redis 地址后，最终 REDIS_URL 与 auto 模式探测的地址随之改变（不连 Redis）"""
    pkg = f'p_{template}_addr_proj'
    _strict('startproject', pkg, template, cwd=tmp_path)
    project = tmp_path / pkg
    settings_file = project / pkg / 'settings.py'
    text = settings_file.read_text('utf-8')
    for old, new in (
        ("redis_host='127.0.0.1'", "redis_host='10.9.8.7'"),
        ('redis_port=6379', 'redis_port=6400'),
        ("redis_password=''", "redis_password='s3cret'"),
        ('redis_db=0', 'redis_db=4'),
    ):
        assert text.count(old) == 1, old
        text = text.replace(old, new)
    settings_file.write_text(text, encoding='utf-8')

    out = run_python(_REDIS_SETTINGS_PROBE, pkg, cwd=project, pyflags=STRICT_WARNINGS)
    report = json.loads(out.stdout.strip().splitlines()[-1])
    assert report['REDIS_URL'] == 'redis://:s3cret@10.9.8.7:6400/4'
    if template == 'default':
        assert report['probed'] == [['10.9.8.7', 6400, 's3cret', 4]]
        assert report['FILTER_CLASS'] == 'crawlo.filters.AioRedisFilter'


@requires_redis
@pytest.mark.parametrize('template', ['default', 'distributed'])
def test_redis_templates_run_against_local_redis(template, tmp_path, local_server):
    """default（auto）/ distributed 不加 --mode 直接连本机 Redis 运行；改 redis_db 后写入新库"""
    pkg = f'p_{template}_redis_proj'
    project, pkg, page = _make_project(
        tmp_path, template, local_server, pkg=pkg, page=f'/redis-{template}/'
    )
    settings_file = project / pkg / 'settings.py'
    text = settings_file.read_text('utf-8')
    assert text.count('redis_db=0') == 1
    settings_file.write_text(text.replace('redis_db=0', 'redis_db=3'), encoding='utf-8')
    _clear_redis_keys(pkg, 0, 3)
    try:
        proc = _strict('run', 'demo', '--json', cwd=project, timeout=120)
        out = json.loads(proc.stdout)
        assert (
            out['success'] is True
            and out['spider'] == 'demo'
            and out['reason'] == 'finished'
        )
        assert page in local_server.paths
        assert _latest_stats(project).get('item_successful_count') == 1
        # 用的是第 1 节填写的库（db 3），而不是默认 db 0
        assert _redis_keys(pkg, 3), 'no keys written to the configured Redis db'
        assert _redis_keys(pkg, 0) == []

        if template == 'default':
            # auto 模式 Redis 去重跨运行保留（模板 docstring 与 genspider 提示中的说明）
            _strict('run', 'demo', '--json', cwd=project, timeout=120)
            assert _latest_stats(project).get('item_successful_count') is None
            _strict(
                'run',
                'demo',
                '--json',
                '--mode',
                'standalone',
                cwd=project,
                timeout=120,
            )
            assert _latest_stats(project).get('item_successful_count') == 1
    finally:
        _clear_redis_keys(pkg, 0, 3)


def test_genspider_hints_cross_run_dedup_for_auto_projects(tmp_path):
    _strict('startproject', 'p_hint_proj', 'default', cwd=tmp_path)
    proc = _strict('genspider', 'demo', 'example.com', cwd=tmp_path / 'p_hint_proj')
    assert '--mode standalone' in proc.stdout
    _strict('startproject', 'p_nohint_proj', 'simple', cwd=tmp_path)
    proc = _strict('genspider', 'demo', 'example.com', cwd=tmp_path / 'p_nohint_proj')
    assert '--mode standalone' not in proc.stdout
