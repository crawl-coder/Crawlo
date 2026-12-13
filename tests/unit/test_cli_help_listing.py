#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""
CLI 帮助与命令注册表一致（1.8.0b1 退出标准：api-surface §18 CLI 与 ``crawlo --help`` 一致）

``crawlo --help`` 的"可用命令"表此前只列 9 个命令，漏掉 ``dead-letter`` / ``cluster`` /
``migrate-queue``。现在注册表中除弃用桩（``release``）外的每个命令都必须列出，
且 api-surface.md §18 列出每个注册命令。
"""

import io
import re
from pathlib import Path

from rich.console import Console

from crawlo.commands import get_commands
from crawlo.commands import help as help_cmd

ROOT = Path(__file__).resolve().parents[2]


def test_help_table_lists_every_registered_command():
    commands = set(get_commands())
    listed = set(help_cmd.COMMAND_DESCRIPTIONS)
    assert listed <= commands, f"帮助中列出了未注册的命令：{sorted(listed - commands)}"
    missing = commands - listed - help_cmd.HIDDEN_COMMANDS
    assert not missing, f"以下注册命令未出现在 crawlo --help 中：{sorted(missing)}"


def test_show_help_prints_all_listed_commands(monkeypatch):
    buffer = io.StringIO()
    monkeypatch.setattr(
        help_cmd, "console", Console(file=buffer, width=200, force_terminal=False)
    )
    help_cmd.show_help()
    output = buffer.getvalue()
    for name in help_cmd.COMMAND_DESCRIPTIONS:
        assert name in output


def test_api_surface_cli_section_lists_every_registered_command():
    text = (ROOT / "docs" / "reference" / "api-surface.md").read_text(encoding="utf-8")
    section = text.split("## 18. CLI", 1)[1].split("\n## ", 1)[0]
    documented = set(re.findall(r"`crawlo ([a-z-]+)", section))
    missing = set(get_commands()) - documented
    assert not missing, f"api-surface.md §18 缺少命令：{sorted(missing)}"
