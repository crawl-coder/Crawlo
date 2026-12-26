#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
# @Time    : 2025-09-12
# @Author  : crawl-coder
# @Desc    : 命令行入口：crawlo -h|--help，显示帮助信息。
"""

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich.text import Text
from rich import box
from rich.markup import escape
from crawlo.settings.setting_manager import EnvConfigManager
from crawlo.commands import get_commands

# 获取框架版本号
VERSION = EnvConfigManager.get_version()

console = Console()


def build_parser():
    """``crawlo help [command]`` 的 parser（CLI-03）"""
    from crawlo.commands._cli_parser import build_command_parser

    parser = build_command_parser(
        "help",
        "显示总帮助；指定命令名时显示该命令的帮助（等价于 crawlo <command> -h）",
    )
    parser.add_argument(
        "command", nargs="?", help="命令名，如 run / cluster / dead-letter"
    )
    return parser


def main(args):
    """
    主函数：显示帮助信息
    用法:
        crawlo -h|--help
        crawlo help [command]
    """
    args = list(args)
    commands = get_commands()

    # crawlo help <command>：交给该命令自己的 parser 显示帮助
    if args and args[0] in commands and args[0] != 'help':
        return _show_command_help(commands[args[0]])

    # 检查是否有无效参数
    if args and args[0] not in ['-h', '--help', 'help']:
        console.print(
            "[bold red]无效参数:[/bold red] [yellow]{}[/yellow]".format(escape(args[0]))
        )
        console.print(
            "[bold blue]提示:[/bold blue] 使用 [green]crawlo -h[/green] 或 [green]crawlo --help[/green] 查看帮助信息"
        )
        return 1

    # 显示帮助信息
    show_help()
    return 0


def _show_command_help(module_path):
    from importlib import import_module

    module = import_module(module_path)
    try:
        result = module.main(['--help'])
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 0
    return result or 0


# "可用命令"表：命令注册表中除弃用桩（release）外的每个命令都要列出
# （tests/unit/test_cli_help_listing.py 守护）
COMMAND_DESCRIPTIONS = {
    'startproject': ('创建新项目', 'crawlo startproject <project_name> [template]'),
    'genspider': ('生成爬虫模板', 'crawlo genspider <spider_name> [domain]'),
    'run': (
        '运行爬虫或定时调度',
        'crawlo run <spider_name>|all|schedule [options]',
    ),
    'check': ('检查爬虫代码', 'crawlo check [spider_name] [options]'),
    'list': ('列出所有爬虫', 'crawlo list [--json]'),
    'stats': ('查看统计信息', 'crawlo stats [spider_name] [--all]'),
    'help': ('显示帮助信息', 'crawlo -h|--help'),
    'schedule': (
        '启动定时任务守护进程 (也可用 crawlo run schedule)',
        'crawlo schedule',
    ),
    'shell': ('交互式终端', 'crawlo shell [url] [--curl CMD]'),
    'dead-letter': (
        '死信队列管理（list / retry / replay / stats）',
        'crawlo dead-letter <action> [project] [spider]',
    ),
    'cluster': (
        '分布式集群管理（state / reset / pause / resume / shutdown）',
        'crawlo cluster <action> [project] [spider]',
    ),
    'migrate-queue': (
        '旧版 pickle 队列数据迁移',
        'crawlo migrate-queue <project> <spider> [--dry-run]',
    ),
}

# 不在"可用命令"表中列出的注册命令（弃用桩，2.0 删除）
HIDDEN_COMMANDS = frozenset({'release'})


def show_help():
    """显示完整的帮助信息"""
    # 显示框架标题和版本
    console.print(
        Panel(
            Text.from_markup(
                f"[bold blue]Crawlo[/bold blue] [bold white]v{VERSION}[/bold white] - 异步爬虫框架"
            ),
            expand=False,
            border_style="blue",
        )
    )

    # 显示基本用法
    console.print("[bold green]基本用法:[/bold green]")
    console.print("  [blue]crawlo[/blue] [cyan]<command>[/cyan] [options]")
    console.print()

    # 获取所有可用命令
    commands = get_commands()

    # 显示可用命令
    console.print("[bold green]可用命令:[/bold green]")
    table = Table(box=box.SIMPLE, show_header=True, header_style="bold magenta")
    table.add_column("命令", style="cyan", width=15)
    table.add_column("描述", style="white")
    table.add_column("用法", style="yellow")

    for cmd, (desc, usage) in COMMAND_DESCRIPTIONS.items():
        if cmd in commands:
            table.add_row(cmd, desc, usage)

    console.print(table)
    console.print()

    # 显示全局选项
    console.print("[bold green]全局选项:[/bold green]")
    table = Table(box=box.SIMPLE, show_header=False)
    table.add_column("选项", style="cyan", width=15)
    table.add_column("描述", style="white")

    table.add_row("-h, --help", "显示帮助信息")
    table.add_row("-v, --version", "显示版本信息")

    console.print(table)
    console.print(
        "各命令的完整参数: [blue]crawlo[/blue] [cyan]<command>[/cyan] -h"
        "（或 [blue]crawlo help[/blue] [cyan]<command>[/cyan]）"
    )
    console.print()

    # 显示各命令的详细用法
    console.print("[bold green]命令详细用法:[/bold green]")

    # run 命令
    console.print("[bold cyan]run[/bold cyan] - 运行爬虫或启动定时任务调度器")
    console.print(
        "  用法: crawlo run <spider_name>|all|schedule [--json] [--no-stats] [-L/--log-level LEVEL] [--concurrency NUM]"
        " [-s KEY=VALUE ...] [-a KEY=VALUE ...] [--mode standalone|distributed|auto] [--fresh] [--clean-checkpoint]"
    )
    console.print("  示例:")
    console.print("    crawlo run myspider")
    console.print("    crawlo run all")
    console.print("    crawlo run schedule    # 启动定时任务调度器")
    console.print("    crawlo run all --json --no-stats")
    console.print("    crawlo run myspider --log-level DEBUG")
    console.print("    crawlo run myspider --concurrency 32")
    console.print("    crawlo run myspider -s DOWNLOAD_DELAY=1 -a category=books")
    console.print("    crawlo run myspider --mode distributed")
    console.print()

    # schedule 命令
    console.print("[bold cyan]schedule[/bold cyan] - 启动定时任务守护进程")
    console.print("  用法: crawlo schedule")
    console.print("  示例:")
    console.print("    crawlo schedule")
    console.print()

    # check 命令
    console.print("[bold cyan]check[/bold cyan] - 检查爬虫代码")
    console.print("  用法: crawlo check [--fix] [--ci] [--json] [--watch]")
    console.print("  示例:")
    console.print("    crawlo check")
    console.print("    crawlo check --fix")
    console.print("    crawlo check --ci --json")
    console.print()

    # startproject 命令
    console.print("[bold cyan]startproject[/bold cyan] - 创建新项目")
    console.print("  用法: crawlo startproject <project_name>")
    console.print("  示例:")
    console.print("    crawlo startproject myproject")
    console.print()

    # genspider 命令
    console.print("[bold cyan]genspider[/bold cyan] - 生成爬虫模板")
    console.print("  用法: crawlo genspider <spider_name> [domain]")
    console.print("  示例:")
    console.print("    crawlo genspider myspider example.com")
    console.print()

    # list 命令
    console.print("[bold cyan]list[/bold cyan] - 列出所有爬虫")
    console.print("  用法: crawlo list")
    console.print("  示例:")
    console.print("    crawlo list")
    console.print()

    # stats 命令
    console.print("[bold cyan]stats[/bold cyan] - 查看统计信息")
    console.print("  用法: crawlo stats [spider_name]")
    console.print("  示例:")
    console.print("    crawlo stats")
    console.print("    crawlo stats myspider")
    console.print()

    # shell 命令
    console.print("[bold cyan]shell[/bold cyan] - 交互式终端")
    console.print("  用法: crawlo shell [url]")
    console.print("  示例:")
    console.print("    crawlo shell")
    console.print("    crawlo shell https://example.com")
    console.print()
