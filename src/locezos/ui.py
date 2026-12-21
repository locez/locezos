"""Sakura TrueColor / 16-color terminal output and unified diff formatting."""

from __future__ import annotations

import difflib
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .context import Context

IS_TTY = sys.stdout.isatty() and "NO_COLOR" not in os.environ
IS_TRUECOLOR = IS_TTY and (
    os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit")
    or os.environ.get("TERM", "") not in ("", "dumb", "linux")
)

PALETTE_TC = {
    "sakura": "\033[1;38;2;255;158;199m",   # #FF9EC7
    "petal":  "\033[38;2;255;194;220m",     # #FFC2DC
    "star":   "\033[1;38;2;200;162;255m",   # #C8A2FF
    "mint":   "\033[38;2;127;229;200m",     # #7FE5C8
    "gold":   "\033[38;2;255;224;130m",     # #FFE082
    "coral":  "\033[1;38;2;255;123;147m",   # #FF7B93
    "mist":   "\033[38;2;154;165;206m",     # #9AA5CE
    "bold":   "\033[1m",
}
PALETTE_16 = {
    "sakura": "\033[1;35m",
    "petal":  "\033[35m",
    "star":   "\033[1;36m",
    "mint":   "\033[32m",
    "gold":   "\033[33m",
    "coral":  "\033[1;31m",
    "mist":   "\033[37m",
    "bold":   "\033[1m",
}


def paint(style: str, text: str) -> str:
    if not IS_TTY:
        return text
    seq = (PALETTE_TC if IS_TRUECOLOR else PALETTE_16).get(style, "")
    return f"{seq}{text}\033[0m" if seq else text


def banner(text: str) -> None:
    inner = f"  {text}  "
    bar = "─" * len(inner)
    print(paint("petal", f"╭{bar}╮"))
    print(paint("petal", "│") + paint("sakura", inner) + paint("petal", "│"))
    print(paint("petal", f"╰{bar}╯"))


def heading(title: str) -> None:
    print(paint("sakura", f"✦ {title}"))


def ok(msg: str) -> None:
    print(f"  {paint('mint', '✦ ok  ')}  {msg}")


def warn(msg: str) -> None:
    print(f"  {paint('gold', '✿ diff')}  {msg}")


def fail(msg: str) -> None:
    print(f"  {paint('coral', '✖ fail')}  {msg}")


def info(msg: str) -> None:
    print(f"  {paint('star', '✧ info')}  {msg}")


def die(msg: str, code: int = 1) -> None:
    print(paint("coral", f"✖ Error: {msg}"), file=sys.stderr)
    sys.exit(code)


def print_unified_diff(from_lines: list[str], to_lines: list[str], fromfile: str, tofile: str) -> None:
    for line in difflib.unified_diff(from_lines, to_lines, fromfile=fromfile, tofile=tofile):
        if line.startswith(("+++", "---")):
            print(paint("bold", line), end="")
        elif line.startswith("+"):
            print(paint("mint", line), end="")
        elif line.startswith("-"):
            print(paint("coral", line), end="")
        elif line.startswith("@@"):
            print(paint("star", line), end="")
        else:
            print(line, end="")


def show_unified_diff(ctx: Context, src: Path, dst: Path) -> None:
    src_lines = src.read_text(errors="replace").splitlines(keepends=True)
    if dst.is_file():
        dst_lines = dst.read_text(errors="replace").splitlines(keepends=True)
        fromfile = str(dst)
    else:
        dst_lines = []
        fromfile = f"{dst} (missing)"
    print_unified_diff(dst_lines, src_lines, fromfile, ctx.rel_display(src))
