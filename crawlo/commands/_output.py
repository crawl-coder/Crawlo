#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
命令行输出（CLI-02）
====================

``Reporter`` 统一命令的三种输出形态：rich 面板（默认）、``--json``（stdout 上一个
JSON 对象）、``--ci``（纯文本）。命令只描述"发生了什么"，由 Reporter 决定怎么输出，
避免每个错误分支都写一遍 ``if show_json ... elif show_ci ... else Panel(...)``。

动态内容（异常信息、路径、用户输入）用 ``Text``/``escape`` 输出，不按 rich 标记解析
（[11 B9]：异常信息含 ``[/tmp]`` 时错误处理本身抛 MarkupError、原始错误丢失）。
"""

from typing import Any, Optional

from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.text import Text

from crawlo.commands._project import IMPORT_FAILED, INVALID_CFG, NOT_FOUND, ProjectError

_default_console: Optional[Console] = None


def default_console() -> Console:
    global _default_console
    if _default_console is None:
        _default_console = Console()
    return _default_console


class Reporter:
    """命令输出：``json`` / ``ci`` 决定输出形态"""

    def __init__(
        self, *, json: bool = False, ci: bool = False, console: Optional[Console] = None
    ):
        self.json_mode = bool(json)
        self.ci_mode = bool(ci)
        self.console = console or default_console()

    @property
    def rich_mode(self) -> bool:
        return not self.json_mode and not self.ci_mode

    # ------------------------------------------------------------------ 基础

    def print(self, *args, **kwargs) -> None:
        self.console.print(*args, **kwargs)

    def emit_json(self, data: Any) -> None:
        self.console.print_json(data=data)

    def panel(self, content, *, title: str, border_style: str, padding=(1, 2)) -> None:
        if isinstance(content, str):
            content = Text.from_markup(content)
        self.console.print(
            Panel(content, title=title, border_style=border_style, padding=padding)
        )

    # ------------------------------------------------------------------ 失败

    def fail(
        self,
        message: str,
        *,
        title: str,
        rich_message=None,
        json_extra: Optional[dict] = None,
        padding=(1, 2),
        code: int = 1,
    ) -> int:
        """输出失败并返回退出码

        Args:
            message: 纯文本消息（JSON 的 ``error`` 字段、CI 模式的输出）
            title: rich 面板标题
            rich_message: rich 面板内容（rich 标记字符串或 Text）；缺省为转义后的 message
            json_extra: JSON 输出的附加字段
        """
        if self.json_mode:
            data = {"success": False, "error": message}
            data.update(json_extra or {})
            self.emit_json(data)
        elif self.ci_mode:
            self.console.print(Text(message))
        else:
            content = rich_message if rich_message is not None else Text(message)
            if isinstance(content, str):
                content = Text.from_markup(content)
            self.console.print(
                Panel(content, title=title, border_style="red", padding=padding)
            )
        return code

    def project_error(self, err: ProjectError) -> int:
        """run / check 风格的项目定位错误"""
        if err.kind == NOT_FOUND:
            if self.ci_mode:
                self.console.print("未找到项目根目录。缺少 crawlo.cfg。")
                return 1
            return self.fail(
                err.message,
                title="非Crawlo项目",
                rich_message="[bold red]找不到 'crawlo.cfg'[/bold red]\n请在项目目录中运行此命令。",
            )
        if err.kind in (INVALID_CFG, IMPORT_FAILED):
            title = "无效配置" if err.kind == INVALID_CFG else "导入错误"
            return self.fail(err.message, title=title, padding=(0, 1))
        return self.fail(err.message, title="错误")

    def legacy_project_error(self, err: ProjectError) -> int:
        """list / genspider 风格的项目定位错误（英文提示，历史输出）"""
        if self.json_mode:
            self.emit_json({"success": False, "error": err.legacy_message})
        else:
            self.console.print(
                Panel(
                    Text(err.legacy_message, style="bold red"),
                    title="非Crawlo项目",
                    border_style="red",
                    padding=(1, 2),
                )
            )
        return 1

    def unexpected(self, prefix: str, exc: BaseException) -> int:
        """未预期异常：JSON 给 ``str(exc)``，其余输出 ``prefix + exc``（转义）"""
        if self.json_mode:
            self.emit_json({"success": False, "error": str(exc)})
        elif self.ci_mode:
            self.console.print(Text(f"{prefix}{exc}"))
        else:
            self.console.print(f"[bold red]{prefix}[/bold red]{escape(str(exc))}")
        return 1


__all__ = ['Reporter', 'default_console', 'escape']
