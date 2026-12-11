# -*- coding: utf-8 -*-
"""1.7.5 P1 缺陷回归测试（utils_cli 组）

UTILA-B3 / UTILA-B4 / UTILA-B8 / UTILA-B11 / UTILB-A0 / UTILB-A1 / CLI-B3 / CLI-B8
"""

import asyncio
from datetime import datetime, timedelta

import pytest


# ---------------------------------------------------------------------------
# UTILA-B3: Redis URL 中的用户名/密码需要百分号编码，from_url 需要解码
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('password', ['p@ss/w:rd', 'a#b?c', 'x%y', 'simple'])
def test_utila_b3_redis_url_password_roundtrip(password):
    from redis.asyncio import ConnectionPool
    from crawlo.utils.redis.config import RedisConfig, generate_redis_url

    url = generate_redis_url(
        host='redis.example', port=6380, password=password, username='us@er', db=2
    )
    cfg = RedisConfig.from_url(url)
    assert cfg.password == password
    assert cfg.username == 'us@er'
    assert cfg.host == 'redis.example'
    assert cfg.port == 6380
    assert cfg.db == 2

    # redis-py 自己解析出来的也必须一致（框架通过 to_url() 建连）
    kwargs = ConnectionPool.from_url(
        RedisConfig(host='redis.example', port=6380, password=password, db=2).to_url()
    ).connection_kwargs
    assert kwargs['password'] == password
    assert kwargs['host'] == 'redis.example'
    assert kwargs['port'] == 6380


# ---------------------------------------------------------------------------
# UTILA-B4: Redis 集群 URL 解析（认证、/db、redis-cluster://）与认证透传
# ---------------------------------------------------------------------------


class _FakeClusterNode:
    def __init__(self, host, port):
        self.host, self.port = host, port


class _FakeRedisCluster:
    last_kwargs = None

    def __init__(self, **kwargs):
        _FakeRedisCluster.last_kwargs = kwargs


@pytest.fixture
def fake_cluster(monkeypatch):
    import crawlo.utils.redis.pool as pool_mod

    monkeypatch.setattr(pool_mod, 'RedisCluster', _FakeRedisCluster)
    monkeypatch.setattr(pool_mod, 'ClusterNode', _FakeClusterNode)
    monkeypatch.setattr(pool_mod, 'REDIS_CLUSTER_AVAILABLE', True)
    _FakeRedisCluster.last_kwargs = None
    return pool_mod


@pytest.mark.parametrize(
    'url, expected_nodes, expected_auth',
    [
        (
            'redis://:s3cret@h1:7000,h2:7001,h3:7002/0',
            [('h1', 7000), ('h2', 7001), ('h3', 7002)],
            {'password': 's3cret'},
        ),
        (
            'redis-cluster://user:p%40ss@h1:7000,h2:7001',
            [('h1', 7000), ('h2', 7001)],
            {'username': 'user', 'password': 'p@ss'},
        ),
        (
            'rediss-cluster://:pw@h1:7000,h2:7001/0?foo=bar',
            [('h1', 7000), ('h2', 7001)],
            {'password': 'pw', 'ssl': True},
        ),
        ('redis://h1:7000,h2:7001', [('h1', 7000), ('h2', 7001)], {}),
    ],
)
def test_utila_b4_cluster_url_parsing_and_auth(
    fake_cluster, url, expected_nodes, expected_auth
):
    pool = fake_cluster.RedisConnectionPool(url, is_cluster=True)
    nodes = [(n['host'], n['port']) for n in pool._parse_cluster_nodes()]
    assert nodes == expected_nodes

    kwargs = _FakeRedisCluster.last_kwargs
    assert kwargs is not None
    assert [(n.host, n.port) for n in kwargs['startup_nodes']] == expected_nodes
    for key in ('username', 'password', 'ssl'):
        assert kwargs.get(key) == expected_auth.get(key)


def test_utila_b4_single_node_cluster_url_with_db(fake_cluster):
    pool = fake_cluster.RedisConnectionPool('redis://:pw@h1:7000/0', is_cluster=True)
    assert pool._parse_cluster_nodes() == [{'host': 'h1', 'port': 7000}]
    assert _FakeRedisCluster.last_kwargs['host'] == 'h1'
    assert _FakeRedisCluster.last_kwargs['port'] == 7000
    assert _FakeRedisCluster.last_kwargs['password'] == 'pw'


def test_utila_b4_cluster_nodes_list_takes_auth_from_url(fake_cluster):
    pool = fake_cluster.RedisConnectionPool(
        'redis://:pw@h1:7000', is_cluster=True, cluster_nodes=['h1:7000', 'h2:7001']
    )
    assert [
        (n.host, n.port) for n in _FakeRedisCluster.last_kwargs['startup_nodes']
    ] == [('h1', 7000), ('h2', 7001)]
    assert _FakeRedisCluster.last_kwargs['password'] == 'pw'
    assert pool._parse_cluster_nodes()[1] == {'host': 'h2', 'port': 7001}


def test_utila_b4_explicit_kwargs_win_over_url(fake_cluster):
    fake_cluster.RedisConnectionPool(
        'redis://:urlpw@h1:7000,h2:7001', is_cluster=True, password='kwpw'
    )
    assert _FakeRedisCluster.last_kwargs['password'] == 'kwpw'


# ---------------------------------------------------------------------------
# UTILA-B8: 共享 MySQL 池 key 必须区分账号
# ---------------------------------------------------------------------------


def test_utila_b8_mysql_shared_pool_key_includes_credentials(monkeypatch):
    from crawlo.utils.db.mysql_connection_pool import MySQLConnectionPoolManager as M

    async def fake_ensure(self):
        if self.pool is None:
            self.pool = object()
        self._pool_initialized = True

    async def fake_close(self):
        self.pool = None

    monkeypatch.setattr(M, '_ensure_pool', fake_ensure)
    if hasattr(M, 'close'):
        monkeypatch.setattr(M, 'close', fake_close)
    monkeypatch.setattr(M, '_instances', {})
    monkeypatch.setattr(M, '_ref_counts', {})

    async def run():
        common = dict(host='db.local', port=3306, db='shop')
        p_alice = await M.get_pool(user='alice', password='a', **common)
        p_bob = await M.get_pool(user='bob', password='b', **common)
        p_alice2 = await M.get_pool(user='alice', password='a', **common)
        p_alice_other_pw = await M.get_pool(user='alice', password='changed', **common)
        assert p_alice is not p_bob
        assert p_alice is p_alice2
        assert p_alice is not p_alice_other_pw
        assert len(M._instances) == 3
        # 密码不得以明文出现在 key（会写进日志/统计）
        assert all('changed' not in k for k in M._instances)

        await M.release_pool(user='bob', password='b', **common)
        assert len(M._instances) == 2
        await M.release_pool(user='alice', password='a', **common)
        assert len(M._instances) == 2  # 还剩一个引用
        await M.release_pool(user='alice', password='a', **common)
        assert len(M._instances) == 1

    asyncio.run(run())


# ---------------------------------------------------------------------------
# UTILA-B11: 无更新列时 UPSERT 不得生成非法 SQL；MySQL 不能用 EXCLUDED
# ---------------------------------------------------------------------------


def test_utila_b11_pg_upsert_without_update_cols_is_valid():
    from crawlo.utils.db.dialect import PostgreSQLDialect

    sql, params = PostgreSQLDialect.build_upsert(
        't', {'id': 1, 'name': 'x'}, conflict_cols=('id',), update_cols=()
    )
    assert 'DO UPDATE SET' not in sql
    assert 'ON CONFLICT' in sql and sql.endswith('DO NOTHING')
    assert params == (1, 'x')


def test_utila_b11_pg_upsert_with_update_cols_unchanged():
    from crawlo.utils.db.dialect import PostgreSQLDialect

    sql, _ = PostgreSQLDialect.build_upsert(
        't', {'id': 1, 'name': 'x'}, conflict_cols=('id',), update_cols=('name',)
    )
    assert sql == (
        'INSERT INTO "t" ("id", "name") VALUES ($1, $2) '
        'ON CONFLICT ("id") DO UPDATE SET "name" = EXCLUDED."name"'
    )


def test_utila_b11_mysql_upsert_uses_values_not_excluded():
    from crawlo.utils.db.dialect import MySQLDialect

    sql, _ = MySQLDialect.build_upsert(
        't', {'id': 1, 'name': 'x'}, update_cols=('name',)
    )
    assert 'EXCLUDED' not in sql
    assert sql.endswith('ON DUPLICATE KEY UPDATE `name` = VALUES(`name`)')

    sql2, _ = MySQLDialect.build_upsert('t', {'id': 1, 'name': 'x'}, update_cols=())
    assert not sql2.rstrip().endswith('UPDATE')
    assert sql2.startswith('INSERT IGNORE INTO `t`')


# ---------------------------------------------------------------------------
# UTILB-A0: crawlo.utils 懒导出的 batch 符号不能是 None
# ---------------------------------------------------------------------------


# 1.8（UTIL-05）：batch 已弃用，取用这些符号会发 DeprecationWarning
@pytest.mark.filterwarnings('ignore::DeprecationWarning')
@pytest.mark.parametrize(
    'name',
    ['BatchProcessor', 'RedisBatchProcessor', 'batch_process', 'process_in_batches'],
)
def test_utilb_a0_lazy_batch_exports(name):
    import crawlo.utils
    import crawlo.utils.batch as batch_mod

    obj = getattr(crawlo.utils, name)
    assert obj is not None
    assert obj is getattr(batch_mod, name)


@pytest.mark.filterwarnings('ignore::DeprecationWarning')
def test_utilb_a0_from_import_batch_processor():
    from crawlo.utils import BatchProcessor

    assert callable(BatchProcessor)


# ---------------------------------------------------------------------------
# UTILB-A1: 多结果指纹 base_0 能被找回；configure_adaptive 不被默认配置覆盖
# ---------------------------------------------------------------------------

ADP_ORIGINAL = """
<html><body><ul class="news">
  <li class="item"><a href="/a1">Alpha headline first</a></li>
  <li class="item"><a href="/a2">Bravo second story</a></li>
  <li class="item"><a href="/a3">Charlie third report</a></li>
</ul></body></html>
"""
ADP_CHANGED = """
<html><body><ul class="feed">
  <li class="entry"><a href="/a1">Alpha headline first</a></li>
  <li class="entry"><a href="/a2">Bravo second story</a></li>
  <li class="entry"><a href="/a3">Charlie third report</a></li>
</ul></body></html>
"""


@pytest.fixture
def adaptive_env(tmp_path, monkeypatch):
    from crawlo.http.response import Response

    monkeypatch.chdir(tmp_path)
    Response._cleanup_adaptive()
    db = str(tmp_path / 'fp.db')
    Response.configure_adaptive(backend='sqlite', storage_file=db, threshold=0.0)
    yield Response, db
    Response._cleanup_adaptive()


def test_utilb_a1_first_of_multiple_results_is_retrieved(adaptive_env):
    Response, _ = adaptive_env
    url = 'https://adp.example/list.html'
    r1 = Response(url=url, body=ADP_ORIGINAL.encode())
    assert len(r1.css('li.item', adaptive=True, identifier='news')) == 3

    r2 = Response(url=url, body=ADP_CHANGED.encode())
    assert len(r2.css('li.item')) == 0

    looked_up = []
    original = Response._retrieve_element_fingerprint

    def spy(self, identifier):
        data = original(self, identifier)
        looked_up.append((identifier, data is not None))
        return data

    Response._retrieve_element_fingerprint = spy
    try:
        relocated = r2.css('li.item', adaptive=True, identifier='news')
        similar = r2.find_similar('news', threshold=10)
    finally:
        Response._retrieve_element_fingerprint = original

    # 三个指纹（news_0/news_1/news_2）都被取回
    found = {ident for ident, ok in looked_up if ok}
    assert {'news_0', 'news_1', 'news_2'} <= found
    assert len(relocated) >= 3
    texts = {t.strip() for t in relocated.css('a::text').getall()}
    assert 'Alpha headline first' in texts
    # find_similar 对多结果的 identifier 也能工作
    assert len(similar) > 0


def test_utilb_a1_configure_adaptive_not_overridden(adaptive_env, tmp_path):
    Response, db = adaptive_env
    storage = Response._adaptive_storage
    matcher = Response._adaptive_matcher
    r = Response(url='https://adp.example/x.html', body=ADP_ORIGINAL.encode())
    r.css('li.item', adaptive=True, identifier='keep')
    assert Response._adaptive_storage is storage
    assert Response._adaptive_matcher is matcher
    assert not (tmp_path / 'adaptive_fingerprints.db').exists()


# ---------------------------------------------------------------------------
# CLI-B3: crawlo schedule 必须读取项目 settings
# ---------------------------------------------------------------------------


def test_cli_b3_schedule_uses_project_settings(monkeypatch):
    import crawlo.project
    import crawlo.commands.scheduler as scheduler_mod
    from crawlo.commands import schedule
    from crawlo.settings.setting_manager import SettingManager

    project_settings = SettingManager()
    project_settings.set('SCHEDULER_ENABLED', True)
    monkeypatch.setattr(
        crawlo.project, 'get_settings', lambda *a, **k: project_settings
    )
    started = []
    monkeypatch.setattr(
        scheduler_mod, 'start_scheduler', lambda *a, **k: started.append(1)
    )

    assert schedule.main([]) == 0
    assert started == [1]


def test_cli_b3_schedule_disabled_still_reports(monkeypatch):
    import crawlo.project
    import crawlo.commands.scheduler as scheduler_mod
    from crawlo.commands import schedule
    from crawlo.settings.setting_manager import SettingManager

    monkeypatch.setattr(
        crawlo.project, 'get_settings', lambda *a, **k: SettingManager()
    )
    monkeypatch.setattr(
        scheduler_mod,
        'start_scheduler',
        lambda *a, **k: pytest.fail('should not start'),
    )
    assert schedule.main([]) == 1


# ---------------------------------------------------------------------------
# CLI-B8: cron 解析/匹配
# ---------------------------------------------------------------------------


def _trigger(expr):
    from crawlo.commands.trigger import TimeTrigger

    return TimeTrigger(cron=expr)


def _field_values(trigger, index, lo, hi):
    """通过公开的匹配行为求出某字段允许的取值（不依赖内部数据结构）"""
    base = datetime(2026, 1, 5, 0, 0, 0)  # 周一

    def at(v):
        if index == 0:
            return base.replace(second=v)
        if index == 1:
            return base.replace(minute=v)
        if index == 2:
            return base.replace(hour=v)
        raise AssertionError

    fields = list(trigger._cron_parts)
    out = set()
    for v in range(lo, hi + 1):
        probe = list(fields)
        for i in range(3):
            if i != index:
                probe[i] = '*'
        trigger._cron_parts = probe
        trigger._parse_cron(' '.join(probe))
        if trigger._match_cron(at(v)):
            out.add(v)
    trigger._parse_cron(' '.join(fields))
    return out


def _brute_force_next(trigger, start):
    """逐秒级别的暴力扫描（按分钟步进 + 该分钟内逐秒），作为 get_next_time 的对照"""
    dt = datetime.fromtimestamp(start).replace(microsecond=0) + timedelta(seconds=1)
    end = dt + timedelta(days=400)
    while dt < end:
        if trigger._match_cron(dt):
            return dt.timestamp()
        dt += (
            timedelta(seconds=1)
            if dt.second or trigger._cron_parts[0] != '0'
            else timedelta(minutes=1)
        )
    return float('inf')


@pytest.mark.parametrize(
    'expr, index, lo, hi, expected',
    [
        ('1-5,10 * * * *', 1, 0, 59, {1, 2, 3, 4, 5, 10}),
        ('1-10/2 * * * *', 1, 0, 59, {1, 3, 5, 7, 9}),
        ('*/15,7 * * * *', 1, 0, 59, {0, 7, 15, 30, 45}),
        ('5/10 * * * *', 1, 0, 59, {5, 15, 25, 35, 45, 55}),
        ('0 */6 * * *', 2, 0, 23, {0, 6, 12, 18}),
        ('0 1-23/5 * * *', 2, 0, 23, {1, 6, 11, 16, 21}),
        ('*/20 * * * * *', 0, 0, 59, {0, 20, 40}),
        ('0,30 * * * * *', 0, 0, 59, {0, 30}),
        ('7-9,20-22/2,40 * * * *', 1, 0, 59, {7, 8, 9, 20, 22, 40}),
    ],
)
def test_cli_b8_time_field_values(expr, index, lo, hi, expected):
    assert _field_values(_trigger(expr), index, lo, hi) == expected


@pytest.mark.parametrize(
    'expr',
    [
        '99 * * * *',  # 分钟越界
        '0 24 * * *',  # 小时越界
        '0 0 0 * *',  # 日为 0
        '0 0 32 * *',  # 日越界
        '0 0 * 13 *',  # 月越界
        '0 0 * 0 *',  # 月为 0
        '0 0 * * 8',  # 星期越界
        '60 * * * * *',  # 秒越界
        '10-5 * * * *',  # 反向区间
        '*/0 * * * *',  # 步长 0
        '1-5/0 * * * *',
        '1-70 * * * *',
        'a * * * *',
        '1,,2 * * * *',
        '* * * *',  # 字段数不对
        '* * * * * * *',
    ],
)
def test_cli_b8_invalid_expressions_rejected(expr):
    with pytest.raises(ValueError):
        _trigger(expr)


@pytest.mark.parametrize(
    'expr, dt, expected',
    [
        ('1-5,10 * * * *', datetime(2026, 3, 2, 8, 10), True),
        ('1-5,10 * * * *', datetime(2026, 3, 2, 8, 6), False),
        ('1-10/2 * * * *', datetime(2026, 3, 2, 8, 3), True),
        ('1-10/2 * * * *', datetime(2026, 3, 2, 8, 4), False),
        ('*/15,7 * * * *', datetime(2026, 3, 2, 8, 7), True),
        ('*/15,7 * * * *', datetime(2026, 3, 2, 8, 8), False),
        ('5/10 * * * *', datetime(2026, 3, 2, 8, 25), True),
        ('5/10 * * * *', datetime(2026, 3, 2, 8, 20), False),
        ('0 0 */10 * *', datetime(2026, 3, 11, 0, 0), True),  # 标准语义：1,11,21,31
        ('0 0 */10 * *', datetime(2026, 3, 10, 0, 0), False),
        ('0 0 1 */3 *', datetime(2026, 4, 1, 0, 0), True),  # 1,4,7,10 月
        ('0 0 1 */3 *', datetime(2026, 3, 1, 0, 0), False),
        ('0 0 * * 0', datetime(2026, 3, 1, 0, 0), True),  # 2026-03-01 周日
        ('0 0 * * 7', datetime(2026, 3, 1, 0, 0), True),  # 7 也表示周日
        ('0 0 * * 5-7', datetime(2026, 3, 1, 0, 0), True),
        ('0 0 * * 1', datetime(2026, 3, 1, 0, 0), False),
        ('0 0 * * 1-5', datetime(2026, 3, 2, 0, 0), True),
        ('0 0 * * 1-5', datetime(2026, 3, 7, 0, 0), False),  # 周六
        # 日与星期都受限：OR 语义（每月 13 日 或 每周五）
        ('0 0 13 * 5', datetime(2026, 3, 13, 0, 0), True),  # 13 日（周五）
        ('0 0 13 * 5', datetime(2026, 4, 13, 0, 0), True),  # 13 日（周一）
        ('0 0 13 * 5', datetime(2026, 4, 17, 0, 0), True),  # 周五（17 日）
        ('0 0 13 * 5', datetime(2026, 4, 14, 0, 0), False),
        # 其中一个以 * 开头：AND 语义
        ('0 0 * * 5', datetime(2026, 4, 14, 0, 0), False),
        ('0 0 13 * *', datetime(2026, 4, 14, 0, 0), False),
        ('0 0 */2 * 1', datetime(2026, 4, 13, 0, 0), True),  # 奇数日且周一
        ('0 0 */2 * 1', datetime(2026, 4, 20, 0, 0), False),  # 周一但为偶数日
        ('0 0 * 2 *', datetime(2026, 3, 2, 0, 0), False),
    ],
)
def test_cli_b8_match(expr, dt, expected):
    assert _trigger(expr)._match_cron(dt) is expected


@pytest.mark.parametrize(
    'expr',
    [
        '1-5,10 * * * *',
        '1-10/2 9-17 * * 1-5',
        '*/15,7 * * * *',
        '5/10 * * * *',
        '0 0 13 * 5',
        '30 4 1,15 * 5',
        '0 12 * * 7',
        '0 0 31 * *',
        '0 0 1 */3 *',
        '15 3 * * 6,0',
        '*/20 * * * * *',
        '45 59 23 * * *',
    ],
)
def test_cli_b8_next_time_matches_brute_force(expr):
    trigger = _trigger(expr)
    start = datetime(2026, 1, 30, 22, 47, 13).timestamp()
    nxt = trigger.get_next_time(start)
    assert nxt != float('inf')
    assert nxt == _brute_force_next(trigger, start)


def test_cli_b8_next_time_sparse_date():
    trigger = _trigger('0 0 29 2 *')
    nxt = trigger.get_next_time(datetime(2026, 3, 1).timestamp())
    assert datetime.fromtimestamp(nxt) == datetime(2028, 2, 29)


def test_cli_b8_next_time_seconds_field():
    trigger = _trigger('*/20 * * * * *')
    nxt = trigger.get_next_time(datetime(2026, 1, 1, 10, 0, 5).timestamp())
    assert datetime.fromtimestamp(nxt) == datetime(2026, 1, 1, 10, 0, 20)
