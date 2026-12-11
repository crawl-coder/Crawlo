#!/usr/bin/python
# -*- coding: UTF-8 -*-
"""Command-line utility functions for Crawlo CLI"""

import re
import unicodedata
from pathlib import Path
from typing import Optional, Tuple, Dict

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

console = Console()


def get_project_root() -> Optional[Path]:
    """
    Automatically detect project root directory (upward search for crawlo.cfg)

    1.8 起转发 ``crawlo.commands._project.find_project_root``（CLI-02），保留到 2.0。

    Returns:
        Path: Project root directory path, or None if not found
    """
    from crawlo.commands._project import find_project_root

    return find_project_root()


def validate_project_environment() -> Tuple[bool, Optional[str], Optional[str]]:
    """
    Validate project environment to ensure running in proper Crawlo project

    1.8 起转发 ``ProjectContext.discover``（CLI-02），保留到 2.0。

    Returns:
        Tuple[bool, Optional[str], Optional[str]]:
        (is_valid, project_package_name, error_message)
    """
    from crawlo.commands._project import ProjectContext, ProjectError

    try:
        ctx = ProjectContext.discover()
    except ProjectError as e:
        return False, None, e.legacy_message
    return True, ctx.package, None


def show_error_panel(title: str, message: str, show_json: bool = False) -> None:
    """
    Display error panel or JSON format error

    Args:
        title: Error title
        message: Error message
        show_json: Whether to output in JSON format
    """
    if show_json:
        console.print_json(data={"success": False, "error": message})
    else:
        console.print(
            Panel(
                Text.from_markup(f"[bold red]{message}[/bold red]"),
                title=f"{title}",
                border_style="red",
                padding=(1, 2),
            )
        )


def show_success_panel(
    title: str, message: str, show_json: bool = False, data: Optional[Dict] = None
) -> None:
    """
    Display success panel or JSON format result

    Args:
        title: Success title
        message: Success message
        show_json: Whether to output in JSON format
        data: JSON data (when show_json=True)
    """
    if show_json:
        result = {"success": True, "message": message}
        if data:
            result.update(data)
        console.print_json(data=result)
    else:
        console.print(
            Panel(
                Text.from_markup(f"[bold green]{message}[/bold green]"),
                title=f"{title}",
                border_style="green",
                padding=(1, 2),
            )
        )


def validate_spider_name(spider_name: str) -> bool:
    """
    Validate spider name conforms to standards

    Args:
        spider_name: Spider name

    Returns:
        bool: Whether valid
    """
    # Clean invisible characters from spider name
    cleaned_name = ''.join(
        c for c in spider_name if not unicodedata.category(c).startswith('C')
    )

    # Spider name should be a valid Python identifier
    return cleaned_name.isidentifier() and re.match(r'^[a-z][a-z0-9_]*$', cleaned_name)


def format_file_size(size_bytes: int) -> str:
    """
    Format file size

    Args:
        size_bytes: Number of bytes

    Returns:
        str: Formatted size string
    """
    for unit in ['B', 'KB', 'MB', 'GB']:
        if size_bytes < 1024.0:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024.0
    return f"{size_bytes:.1f} TB"


def truncate_text(text: str, max_length: int = 80) -> str:
    """
    Truncate overly long text

    Args:
        text: Original text
        max_length: Maximum length

    Returns:
        str: Truncated text
    """
    if len(text) <= max_length:
        return text
    return text[: max_length - 3] + "..."


def is_valid_domain(domain: str) -> bool:
    """
    Validate domain name format

    Args:
        domain: Domain name

    Returns:
        bool: Whether valid
    """
    # Clean invisible characters from domain name
    cleaned_domain = ''.join(
        c for c in domain if not unicodedata.category(c).startswith('C')
    )

    pattern = re.compile(
        r'^(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)*[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$'
    )
    return bool(pattern.match(cleaned_domain))
