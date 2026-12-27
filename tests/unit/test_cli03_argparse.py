#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
CLI-03：命令行 argparse 化的行为测试

- cli 只看 argv[0]，``crawlo <cmd> -h`` 显示该命令自己的帮助（修 [11 B13]）；
- 未知参数打印警告而不是静默忽略 / 被当成位置参数（修 [11 B12]）；
- 现有调用形式（任意位置的 ``--redis-url``、``--modules=``、``-f``、``stats -a`` 等）保持可用；
- 落地 ``run -s/--set``、``-a``、``-L``、``--mode``。
"""

import os
from importlib import import_module
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from crawlo import cli
from crawlo.commands import get_commands
from crawlo.commands._cli_parser import parse_known

# 带子命令的命令：-h 打印总帮助并返回（历史上打印用法后返回 None）
_SUBCOMMAND_COMMANDS = {"cluster", "dead-letter"}


def _load(name):
    return import_module(get_commands()[name])


def _parse(module, argv):
    # 与命令实际入口一致：交错解析（Python 3.10/3.11 的 parse_args 不支持
    # 可选位置参数写在选项之后）
    ns, unknown = parse_known(module.build_parser(), argv)
    assert unknown == []
    return ns


# ---------------------------------------------------------------------------
# -h / --help
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(set(get_commands()) - {"help"}))
@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_every_command_has_own_help(name, flag, capsys):
    module = _load(name)
    assert callable(getattr(module, "build_parser", None)), name
    assert module.build_parser().prog == f"crawlo {name}"

    if name in _SUBCOMMAND_COMMANDS:
        assert module.main([flag]) is None
    else:
        with pytest.raises(SystemExit) as exc:
            module.main([flag])
        assert exc.value.code == 0
    assert f"usage: crawlo {name}" in capsys.readouterr().out


@pytest.mark.parametrize("name", sorted(set(get_commands()) - {"help"}))
def test_cli_routes_help_flag_to_command(name, capsys):
    """crawlo <cmd> --help 不再被顶层吃掉显示总帮助"""
    with pytest.raises(SystemExit) as exc:
        cli.main([name, "--help"])
    assert exc.value.code in (0, None)
    assert f"usage: crawlo {name}" in capsys.readouterr().out


@pytest.mark.parametrize(
    "argv",
    [
        ["cluster", "state", "-h"],
        ["cluster", "shutdown", "--help"],
        ["dead-letter", "replay", "-h"],
    ],
)
def test_subcommand_help(argv, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 0
    assert f"usage: crawlo {argv[0]} {argv[1]}" in capsys.readouterr().out


def test_help_command_shows_command_help(capsys):
    help_mod = _load("help")
    assert help_mod.main(["run"]) == 0
    assert "usage: crawlo run" in capsys.readouterr().out


def test_global_help_and_version_still_work(capsys):
    for argv in ([], ["-h"], ["--help"]):
        with pytest.raises(SystemExit) as exc:
            cli.main(argv)
        assert exc.value.code == 0
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert "Crawlo " in capsys.readouterr().out


def test_unknown_command_exit_code(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["no-such-command"])
    assert exc.value.code == 1
    assert "Unknown command: no-such-command" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# 未知参数警告
# ---------------------------------------------------------------------------


def test_unknown_option_warns_stats(capsys):
    stats = _load("stats")
    with patch.object(stats, "load_all_stats", return_value={}):
        assert stats.main(["--bogus"]) == 0
    err = capsys.readouterr().err
    assert "警告" in err and "--bogus" in err and "crawlo stats" in err


def test_unknown_option_warns_subcommand(capsys):
    cluster = _load("cluster")
    with patch.object(cluster, "_show_state", new=AsyncMock()) as show:
        cluster.main(["state", "p", "s", "--bogus"])
    show.assert_awaited_once()
    err = capsys.readouterr().err
    assert "--bogus" in err and "crawlo cluster state" in err


def test_unknown_option_warns_run(capsys):
    run = _load("run")
    # 无爬虫名：打印用法返回 1，但未知参数先被警告
    assert run.main(["--bogus"]) == 1
    assert "--bogus" in capsys.readouterr().err


def test_check_keeps_strict_unknown_option_error(capsys):
    """check 历来对未知选项报错退出 1，保持不变"""
    check = _load("check")
    assert check.main(["--bogus"]) == 1
    assert check.main(["a", "b"]) == 1


def test_list_extra_positional_still_errors(capsys):
    list_mod = _load("list")
    assert list_mod.main(["extra"]) == 1


# ---------------------------------------------------------------------------
# 兼容映射：现有调用形式
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv,expected",
    [
        (["--all"], (None, True)),  # 此前 '--all' 被当成爬虫名
        (["sp"], ("sp", False)),
        (["sp", "--all"], ("sp", True)),
        (["sp", "-a"], ("sp", True)),
        (["-a", "sp"], ("sp", True)),
    ],
)
def test_stats_forms(argv, expected):
    ns = _parse(_load("stats"), argv)
    assert (ns.spider, ns.show_all) == expected


@pytest.mark.parametrize(
    "argv,expected",
    [
        (["proj"], ("proj", "default", None)),
        (["proj", "simple"], ("proj", "simple", None)),
        (
            ["proj", "distributed", "--modules", "mysql,proxy"],
            ("proj", "distributed", ["mysql", "proxy"]),
        ),
        (
            ["proj", "--modules=mysql, redis", "gentle"],
            ("proj", "gentle", ["mysql", "redis"]),
        ),
    ],
)
def test_startproject_forms(argv, expected):
    ns = _parse(_load("startproject"), argv)
    assert (ns.name, ns.template, ns.modules) == expected


def test_startproject_unknown_template_errors(capsys):
    """未知模板不再静默回退 default（[11 B12]）"""
    startproject = _load("startproject")
    assert startproject.main(["proj_x", "nosuch"]) == 1


@pytest.mark.parametrize(
    "argv,expected",
    [
        ([], (None, False, False, False, False)),
        (["sp", "-f"], ("sp", True, False, False, False)),
        (["--fix", "--ci", "--json", "sp"], ("sp", True, True, True, False)),
        (["--watch"], (None, False, False, False, True)),
    ],
)
def test_check_forms(argv, expected):
    ns = _parse(_load("check"), argv)
    assert (ns.spider, ns.fix, ns.ci, ns.json, ns.watch) == expected


@pytest.mark.parametrize(
    "argv",
    [
        ["state", "p", "s", "--redis-url", "redis://h:1/0"],
        ["state", "--redis-url", "redis://h:1/0", "p", "s"],
        ["state", "p", "--redis-url", "redis://h:1/0", "s"],
        ["--redis-url", "redis://h:1/0", "state", "p", "s"],
        ["state", "p", "s", "--redis-url=redis://h:1/0"],
    ],
)
def test_cluster_redis_url_any_position(argv):
    cluster = _load("cluster")
    with patch.object(cluster, "_show_state", new=AsyncMock()) as show:
        cluster.main(argv)
    show.assert_awaited_once_with("p", "s", "redis://h:1/0")


def test_cluster_shutdown_no_cleanup_and_missing_args(capsys):
    cluster = _load("cluster")
    with patch.object(cluster, "_shutdown", new=AsyncMock()) as shutdown:
        cluster.main(["shutdown", "p", "s", "--no-cleanup"])
    assert shutdown.await_args.kwargs == {"cleanup": False}
    with pytest.raises(SystemExit) as exc:
        cluster.main(["state", "p"])
    assert exc.value.code == 1
    with pytest.raises(SystemExit) as exc:
        cluster.main(["nosuch", "p", "s"])
    assert exc.value.code == 1
    assert cluster.main([]) is None


@pytest.mark.parametrize(
    "argv",
    [
        [
            "replay",
            "p",
            "s",
            "--max-per-round",
            "7",
            "--interval",
            "1.5",
            "--rounds",
            "3",
            "--redis-url",
            "redis://h:1/0",
        ],
        [
            "replay",
            "--redis-url",
            "redis://h:1/0",
            "p",
            "--rounds",
            "3",
            "s",
            "--interval",
            "1.5",
            "--max-per-round",
            "7",
        ],
    ],
)
def test_dead_letter_replay_forms(argv):
    dead_letter = _load("dead-letter")
    with patch.object(dead_letter, "_replay_dead_letters", new=AsyncMock()) as replay:
        dead_letter.main(argv)
    replay.assert_awaited_once_with(
        "p", "s", max_per_round=7, interval=1.5, rounds=3, redis_url="redis://h:1/0"
    )


def test_dead_letter_list_limit_and_defaults():
    dead_letter = _load("dead-letter")
    with patch.object(dead_letter, "_list_dead_letters", new=AsyncMock()) as listing:
        dead_letter.main(["list", "--limit", "5"])
    args = listing.await_args
    assert args.args[:2] == ("default", "default")
    assert args.kwargs == {"limit": 5}


def test_dead_letter_invalid_number_exit_code(capsys):
    dead_letter = _load("dead-letter")
    with pytest.raises(SystemExit) as exc:
        dead_letter.main(["retry", "p", "s", "--count", "abc"])
    assert exc.value.code == 1
    assert "无效的 --count 值" in capsys.readouterr().out


def test_migrate_queue_forms_and_codes(capsys):
    migrate_queue = _load("migrate-queue")
    with patch.object(migrate_queue, "_run", new=AsyncMock(return_value=0)) as run:
        assert migrate_queue.main(["--dry-run", "proj", "--format", "json", "spi"]) == 0
    run.assert_awaited_once()
    assert run.await_args.args[:4] == ("proj", "spi", "json", True)
    assert migrate_queue.main(["proj"]) == 0  # 缺参数：打印用法
    assert migrate_queue.main(["p", "s", "--format", "xml"]) == 2


def test_shell_forms():
    parser = _load("shell").build_parser()
    ns = parser.parse_args(["https://example.com"])
    assert (ns.url, ns.curl) == ("https://example.com", None)
    ns = parser.parse_args(["--curl", "curl https://example.com -H 'A: b'"])
    assert ns.url is None and ns.curl.startswith("curl ")


def test_genspider_missing_domain_exit_code(capsys):
    assert _load("genspider").main(["only_name"]) == 1


# ---------------------------------------------------------------------------
# run：-s / -a / -L / --mode
# ---------------------------------------------------------------------------


def test_run_parser_options():
    run = _load("run")
    ns = _parse(
        run,
        [
            "--json",
            "sp",
            "-L",
            "DEBUG",
            "-s",
            "CONCURRENCY=4",
            "--set",
            "X=a=b",
            "-a",
            "category=books",
            "--mode",
            "distributed",
            "--no-resume",
        ],
    )
    assert ns.spider == "sp" and ns.json and ns.no_resume
    assert ns.log_level == "DEBUG"
    assert ns.settings == [("CONCURRENCY", "4"), ("X", "a=b")]
    assert ns.spider_args == [("category", "books")]
    assert ns.mode == "distributed"


@pytest.mark.parametrize(
    "argv", [["sp", "-s", "NOEQUALS"], ["sp", "-a", "=v"], ["sp", "--mode", "cluster"]]
)
def test_run_invalid_new_options_rejected(argv, capsys):
    with pytest.raises(SystemExit) as exc:
        _load("run").main(argv)
    assert exc.value.code == 2


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("4", 4),
        ("1.5", 1.5),
        ("True", True),
        ("false", False),
        ("None", None),
        ("[1, 2]", [1, 2]),
        ('"123"', "123"),
        ("redis://h:1/0", "redis://h:1/0"),
        ("DEBUG", "DEBUG"),
    ],
)
def test_run_setting_value_parsing(raw, expected):
    assert _load("run")._setting_value(raw) == expected


@pytest.fixture
def run_env():
    """mock 掉项目环境与实际爬取，只观察参数如何传给框架"""
    run = _load("run")

    class FakeSpider:
        name = "sp"

    process = MagicMock()
    process.get_spider_names.return_value = ["sp"]
    process.is_spider_registered.return_value = True
    process.get_spider_class.return_value = FakeSpider

    with (
        patch.object(run, "_find_project_root", return_value=os.getcwd()),
        patch.object(run, "read_crawlo_cfg", return_value="proj.settings"),
        patch.object(run, "import_module"),
        patch.object(run, "check_redis_connection", return_value=True),
        patch.object(run, "run_with_cleanup"),
        patch.object(run, "CrawlerProcess", return_value=process),
        patch.object(run, "initialize_framework", return_value={}) as init,
        patch.object(run, "_apply_run_mode") as apply_mode,
    ):
        yield run, init, apply_mode, FakeSpider


def test_run_set_and_log_level_reach_framework(run_env):
    run, init, apply_mode, _ = run_env
    assert (
        run.main(
            [
                "sp",
                "-L",
                "DEBUG",
                "-s",
                "CONCURRENCY=4",
                "-s",
                "LOG_LEVEL=INFO",
                "--concurrency",
                "8",
            ]
        )
        == 0
    )
    overrides = init.call_args.args[0]
    # -s 优先于快捷选项
    assert overrides["LOG_LEVEL"] == "INFO"
    assert overrides["CONCURRENCY"] == 4
    apply_mode.assert_not_called()


def test_run_mode_applies_mode_settings(run_env):
    run, init, apply_mode, _ = run_env
    assert run.main(["sp", "--mode", "distributed", "-s", "QUEUE_TYPE=redis"]) == 0
    overrides = init.call_args.args[0]
    assert overrides["RUN_MODE"] == "distributed"
    assert overrides["QUEUE_TYPE"] == "redis"  # -s 优先于模式默认值
    # 去重组件由配置加载按实际生效的 QUEUE_TYPE 推导，与写在 settings.py 相同（STAB-09）
    assert "FILTER_CLASS" not in overrides
    assert "DEFAULT_DEDUP_PIPELINE" not in overrides
    settings, mode, overrides = apply_mode.call_args.args
    assert mode == "distributed" and overrides == {"QUEUE_TYPE": "redis"}


def test_run_spider_args_set_on_spider_class(run_env):
    run, _, _, spider_cls = run_env
    assert run.main(["sp", "-a", "category=books", "-a", "page=2"]) == 0
    assert spider_cls.category == "books" and spider_cls.page == "2"


def test_run_spider_args_cannot_override_name(run_env):
    run, init, _, _ = run_env
    assert run.main(["sp", "-a", "name=other"]) == 1
    init.assert_not_called()


def test_run_json_before_spider_name(run_env):
    """此前 `crawlo run --json x` 会把 --json 当成爬虫名（[11 B12]）"""
    run, _, _, _ = run_env
    with patch.object(run.console, "print_json") as print_json:
        assert run.main(["--json", "sp"]) == 0
    print_json.assert_called_once()
    data = print_json.call_args.kwargs["data"]
    assert data["success"] is True and set(data) == {
        "spider",
        "success",
        "reason",
        "stats",
    }


def test_apply_run_mode_switches_queue_settings():
    """--mode 与在 settings.py 中设置 RUN_MODE 等价，-s 覆盖项仍优先"""
    from crawlo.settings.setting_manager import SettingManager

    run = _load("run")
    settings = SettingManager()
    settings.set("RUN_MODE", "standalone")
    settings.set("QUEUE_TYPE", "memory")
    run._apply_run_mode(settings, "distributed", {"FILTER_CLASS": "x.Filter"})
    assert settings.get("RUN_MODE") == "distributed"
    assert settings.get("QUEUE_TYPE") == "redis_stream"
    assert settings.get("FILTER_CLASS") == "x.Filter"
