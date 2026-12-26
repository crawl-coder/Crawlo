#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
# @Time    : 2025-08-31 22:33
# @Author  : crawl-coder
# @Desc    : 命令行入口：crawlo list，用于列出所有已注册的爬虫
"""

from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich.text import Text
from rich import box

from crawlo.crawler import CrawlerProcess
from crawlo.logging import get_logger
from crawlo.commands._output import Reporter
from crawlo.commands._project import (
    ProjectContext,
    ProjectError,
    spider_import_errors,
)

logger = get_logger(__name__)
console = Console()


def _warn_import_errors(import_errors) -> None:
    """文本模式下告警导入失败的爬虫文件（异常信息按纯文本输出）"""
    if not import_errors:
        return
    console.print(
        Text(
            f"警告: {len(import_errors)} 个爬虫模块导入失败，其中的爬虫未列出:",
            style="bold yellow",
        )
    )
    for err in import_errors:
        console.print(Text(f"  • {err['file'] or err['module']}: {err['error']}"))


def build_parser():
    """``crawlo list`` 的 parser（CLI-03）"""
    from crawlo.commands._cli_parser import build_command_parser

    parser = build_command_parser("list", "列出当前项目中的所有爬虫")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出")
    return parser


def main(args):
    """
    主函数：列出所有可用爬虫
    用法: crawlo list [--json]
    """
    from crawlo.commands._cli_parser import parse_known, warn_unknown_args

    parser = build_parser()
    ns, unknown = parse_known(parser, args)
    show_json = ns.json

    # list 不接受位置参数（历史行为：报错退出 1）；未知选项仅警告
    extra_positionals = [arg for arg in unknown if not arg.startswith('-')]
    if extra_positionals:
        if show_json:
            console.print_json(
                data={"success": False, "error": "用法: crawlo list [--json]"}
            )
        else:
            console.print(
                "[bold red]错误:[/bold red] 用法: [blue]crawlo list[/blue] [--json]"
            )
        return 1
    warn_unknown_args(parser.prog, unknown)

    reporter = Reporter(json=show_json, console=console)
    try:
        # 定位项目（CLI-02）
        try:
            ctx = ProjectContext.discover()
        except ProjectError as e:
            return reporter.legacy_project_error(e)
        project_package = ctx.package

        # 爬虫模块读 SPIDER_MODULES（与 crawlo run 一致，[11 X2]），为空时回退 <包>.spiders
        settings = ctx.settings
        spider_modules = ctx.spider_modules(settings)
        process = CrawlerProcess(settings=settings, spider_modules=spider_modules)

        # 获取所有爬虫名称
        spider_names = process.get_spider_names()
        # 导入失败的爬虫文件：JSON 中给出 import_errors，文本模式告警（不改变退出码）
        import_errors = spider_import_errors(spider_modules)
        if not spider_names:
            if show_json:
                console.print_json(
                    data={
                        "success": True,
                        "spiders": [],
                        "message": "项目中未找到爬虫",
                        "import_errors": import_errors,
                    }
                )
            else:
                _warn_import_errors(import_errors)
                console.print(
                    Panel(
                        Text.from_markup(
                            "[bold]未找到爬虫[/bold] 于 '[cyan]spiders/[/cyan]' 目录。\n\n"
                            "[bold]确保:[/bold]\n"
                            "  • 爬虫类继承自 [blue]`crawlo.spider.Spider`[/blue]\n"
                            "  • 每个爬虫都有 [green]`name`[/green] 属性\n"
                            "  • 爬虫已在 [cyan]`spiders/__init__.py`[/cyan] 中导入 (如果使用包)"
                        ),
                        title="未找到爬虫",
                        border_style="yellow",
                        padding=(1, 2),
                    )
                )
            return 0

        # 准备爬虫信息
        spider_info = []
        for name in sorted(spider_names):
            spider_cls = process.get_spider_class(name)
            module_name = spider_cls.__module__.replace(f"{project_package}.", "")

            # 获取额外信息
            start_urls_count = len(getattr(spider_cls, 'start_urls', []))
            allowed_domains = getattr(spider_cls, 'allowed_domains', [])
            custom_settings = getattr(spider_cls, 'custom_settings', {})

            spider_info.append(
                {
                    "name": name,
                    "class": spider_cls.__name__,
                    "module": module_name,
                    "start_urls_count": start_urls_count,
                    "allowed_domains": allowed_domains,
                    "has_custom_settings": bool(custom_settings),
                }
            )

        # JSON 输出
        if show_json:
            console.print_json(
                data={
                    "success": True,
                    "count": len(spider_info),
                    "spiders": spider_info,
                    "import_errors": import_errors,
                }
            )
            return 0

        # 表格输出
        table = Table(
            title=f"找到 {len(spider_names)} 个爬虫",
            box=box.ROUNDED,
            show_header=True,
            header_style="bold magenta",
            title_style="bold green",
        )
        table.add_column("名称", style="cyan", no_wrap=True)
        table.add_column("类名", style="green")
        table.add_column("模块", style="dim")
        table.add_column("URL数", style="blue", justify="center")
        table.add_column("域名", style="yellow")
        table.add_column("自定义设置", style="magenta", justify="center")

        for info in spider_info:
            domains_display = ", ".join(info["allowed_domains"][:2])  # 显示前2个域名
            if len(info["allowed_domains"]) > 2:
                domains_display += f" (+{len(info['allowed_domains']) - 2})"
            elif not domains_display:
                domains_display = "-"

            table.add_row(
                info["name"],
                info["class"],
                info["module"],
                str(info["start_urls_count"]),
                domains_display,
                "✓" if info["has_custom_settings"] else "-",
            )

        console.print(table)
        _warn_import_errors(import_errors)

        # 显示使用提示
        console.print("\n[bold]下一步操作:[/bold]")
        console.print("  [blue]crawlo run[/blue] <爬虫名称>    # 运行指定爬虫")
        console.print("  [blue]crawlo run[/blue] all             # 运行所有爬虫")
        console.print("  [blue]crawlo check[/blue] <爬虫名称>  # 检查爬虫有效性")

        return 0

    except Exception as e:
        if show_json:
            console.print_json(data={"success": False, "error": str(e)})
        else:
            reporter.unexpected("意外错误: ", e)
        logger.exception("执行 'crawlo list' 时发生异常")
        return 1
