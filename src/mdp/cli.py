from __future__ import annotations

import argparse
from collections.abc import Sequence
from importlib.metadata import version
from pathlib import Path

from mdp import DEFAULT_WIDTH, render_markdown


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mdp",
        description="Render Markdown to the terminal with Rich.",
    )
    parser.add_argument(
        "path",
        metavar="PATH",
        help="Path to a Markdown file.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {version('markdown-print')}",
    )
    parser.add_argument(
        "--page",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Use the interactive reader with text selection (default).",
    )
    parser.add_argument(
        "--pager",
        choices=("reader", "less"),
        default="reader",
        help="Choose the selectable reader or the original less pager.",
    )
    parser.add_argument(
        "--center",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Center the rendered markdown horizontally on the terminal.",
    )
    parser.add_argument(
        "--width",
        type=int,
        default=DEFAULT_WIDTH,
        help="Maximum width for rendering.",
    )
    args = parser.parse_args(argv)
    if args.width < 1:
        parser.error("--width must be greater than zero")

    markdown_path = Path(args.path)
    try:
        markdown_body = markdown_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        parser.error(f"File not found: {markdown_path}")
    except OSError as exc:
        parser.error(f"Failed to read {markdown_path}: {exc}")

    render_markdown(
        markdown_body,
        width=args.width,
        center=args.center,
        page=args.page,
        pager="less" if args.pager == "less" else None,
        path=markdown_path,
    )
    return 0
