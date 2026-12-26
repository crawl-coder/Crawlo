#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
# @Time    : 2025-08-31 22:36
# @Author  : crawl-coder
# @Desc    : 命令行入口：crawlo genspider baidu，创建爬虫。
"""

import re
from pathlib import Path
import importlib
from rich.console import Console
from rich.markup import escape

from crawlo.commands._output import Reporter
from crawlo.commands._project import ProjectContext, ProjectError

from .utils import (
    show_error_panel,
    validate_spider_name,
    is_valid_domain,
)

# 初始化 rich 控制台
console = Console()

TEMPLATES_DIR = Path(__file__).parent.parent / 'templates'


def _render_template(tmpl_path, context):
    """读取模板文件，替换 {{key}} 为 context 中的值"""
    with open(tmpl_path, 'r', encoding='utf-8') as f:
        content = f.read()
    for key, value in context.items():
        content = content.replace(f'{{{{{key}}}}}', str(value))
    return content


def _uses_auto_mode(ctx) -> bool:
    """项目 settings 是否使用 auto 模式（只读源码判断，不加载 settings、不探测 Redis）"""
    try:
        settings_file = ctx.root / (ctx.settings_module.replace('.', '/') + '.py')
        text = settings_file.read_text(encoding='utf-8')
    except (OSError, ValueError):
        return False
    return bool(
        re.search(r'^[^#\n]*CrawloConfig\.auto\(', text, re.M)
        or re.search(r'''^\s*RUN_MODE\s*=\s*['"]auto['"]''', text, re.M)
    )


def generate_class_name(spider_name):
    """
    根据爬虫名称生成类名
    规则：蛇形命名 → 大驼峰命名 + 'Spider'
    示例：
        'news_spider' → 'NewsSpider'
        'ofweek_standalone' → 'OfweekStandaloneSpider'
        'baidu' → 'BaiduSpider'
    """
    # 如果名称已包含 'spider' 后缀，先去除
    name_clean = spider_name

    # 定义要移除的后缀列表
    spider_suffixes = ['_spider', 'spider']

    # 检查并移除后缀
    for suffix in spider_suffixes:
        if spider_name.endswith(suffix):
            name_clean = spider_name[: -len(suffix)]
            break

    # 按分隔符拆分单词
    words = re.split(r'[_-]', name_clean)

    # 将每个单词首字母大写
    capitalized_words = [word.capitalize() for word in words if word]

    # 组合成类名
    class_name = ''.join(capitalized_words) + 'Spider'

    return class_name


def build_parser():
    """``crawlo genspider`` 的 parser（CLI-03）"""
    from crawlo.commands._cli_parser import build_command_parser

    parser = build_command_parser(
        "genspider",
        "在当前项目中生成爬虫模板",
        "示例:\n  crawlo genspider news_spider news.example.com",
    )
    parser.add_argument("name", nargs="?", help="爬虫名称")
    parser.add_argument("domain", nargs="?", help="目标域名，如 example.com")
    return parser


def main(args):
    from crawlo.commands._cli_parser import parse_command_args

    ns = parse_command_args(build_parser(), args)
    if not ns.name or not ns.domain:
        console.print(
            "[bold red]错误:[/bold red] 用法: [blue]crawlo genspider[/blue] <爬虫名称> <域名>"
        )
        console.print("示例:")
        console.print("   [blue]crawlo genspider[/blue] news_spider news.example.com")
        console.print(
            "   [blue]crawlo genspider[/blue] product_spider shop.example.com"
        )
        return 1

    spider_name = ns.name
    domain = ns.domain

    # 验证爬虫名称
    if not validate_spider_name(spider_name):
        show_error_panel(
            "无效的爬虫名称",
            f"爬虫名称 '[cyan]{spider_name}[/cyan]' 无效。\n"
            "爬虫名称应:\n"
            "  • 以小写字母开头\n"
            "  • 只能包含小写字母、数字和下划线\n"
            "  • 是有效的Python标识符",
        )
        return 1

    # 验证域名格式
    if not is_valid_domain(domain):
        show_error_panel(
            "无效的域名",
            f"域名 '[cyan]{domain}[/cyan]' 格式无效。\n"
            "请提供有效的域名，如 'example.com'",
        )
        return 1

    # 定位项目（CLI-02）
    try:
        ctx = ProjectContext.discover()
    except ProjectError as e:
        return Reporter(console=console).legacy_project_error(e)
    project_package = ctx.package

    # 确定 items 模块的路径
    items_module_path = f"{project_package}.items"

    # 尝试导入 items 模块
    default_item_class = "ExampleItem"  # 默认回退
    try:
        items_module = importlib.import_module(items_module_path)
        # 获取模块中所有大写开头的类
        item_classes = [
            cls
            for cls in items_module.__dict__.values()
            if isinstance(cls, type)
            and cls.__name__[0].isupper()  # 首字母大写
            and cls.__module__ == items_module.__name__  # 仅本项目定义的类
        ]

        if item_classes:
            default_item_class = item_classes[0].__name__
        else:
            console.print(
                "[yellow]警告:[/yellow] 在 [cyan]items.py[/cyan] 中未找到项目类，使用 [green]ExampleItem[/green]。"
            )

    except ImportError as e:
        console.print(
            f"[yellow]警告:[/yellow] 导入 [cyan]{items_module_path}[/cyan] 失败: {e}"
        )
        # 仍使用默认 ExampleItem，不中断流程

    # 创建爬虫文件
    spiders_dir = ctx.spiders_dir
    spiders_dir.mkdir(parents=True, exist_ok=True)

    spider_file = spiders_dir / f'{spider_name}.py'
    if spider_file.exists():
        show_error_panel(
            "爬虫已存在",
            f"爬虫 '[cyan]{spider_name}[/cyan]' 已存在于\n[green]{spider_file}[/green]",
        )
        return 1

    # 模板路径
    tmpl_path = TEMPLATES_DIR / 'spider' / 'spider.py.tmpl'
    if not tmpl_path.exists():
        show_error_panel("模板未找到", f"模板文件未找到于 [cyan]{tmpl_path}[/cyan]")
        return 1

    # 生成类名（使用新的转换函数）
    class_name = generate_class_name(spider_name)

    context = {
        'spider_name': spider_name,
        'domain': domain,
        'project_name': project_package,
        'item_class': default_item_class,
        'class_name': class_name,
    }

    try:
        content = _render_template(tmpl_path, context)
        with open(spider_file, 'w', encoding='utf-8') as f:
            f.write(content)

        console.print(f"[green]爬虫 '[bold]{spider_name}[/bold]' 创建成功！[/green]")
        console.print(f"  → 位置: [cyan]{spider_file}[/cyan]")
        console.print(f"  → 类名: [yellow]{class_name}[/yellow]")
        console.print(f"  → 域名: [blue]{domain}[/blue]")
        console.print("\n[bold]下一步操作:[/bold]")
        console.print(f"  [blue]crawlo run[/blue] {spider_name}")
        console.print(f"  [blue]crawlo check[/blue] {spider_name}")
        if _uses_auto_mode(ctx):
            console.print(
                "\n[yellow]提示:[/yellow] 本项目使用 auto 模式：Redis 可用时请求去重指纹保存在 Redis、"
                "跨运行保留，再次运行可能抓到 0 条。\n"
                f"  需要重新抓取时: [blue]crawlo run[/blue] {spider_name} --mode standalone"
                "（本次改用内存去重；--fresh 只清除检查点，不清除去重指纹）"
            )

        return 0

    except Exception as e:
        show_error_panel("创建失败", f"创建爬虫失败: {escape(str(e))}")
        return 1
