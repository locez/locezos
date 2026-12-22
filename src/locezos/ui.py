"""Sakura TrueColor / 16-color terminal output and unified diff formatting."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .context import Context

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
IS_TTY = sys.stdout.isatty() and "NO_COLOR" not in os.environ
IS_TRUECOLOR = IS_TTY and (os.environ.get("COLORTERM", "").lower() in ("truecolor", "24bit") or os.environ.get("TERM", "") not in ("", "dumb", "linux"))
PALETTE: dict[str, tuple[str, str]] = {
    "sakura": ("\033[1;38;2;255;158;199m", "\033[1;35m"), "petal": ("\033[38;2;255;194;220m", "\033[35m"),
    "star":   ("\033[1;38;2;200;162;255m", "\033[1;36m"), "mint":  ("\033[38;2;127;229;200m", "\033[32m"),
    "gold":   ("\033[38;2;255;224;130m",   "\033[33m"),   "coral": ("\033[1;38;2;255;123;147m", "\033[1;31m"),
    "mist":   ("\033[38;2;154;165;206m",   "\033[37m"),   "bold":  ("\033[1m", "\033[1m"),
}

def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text) if "\x1b" in text else text
def visible_len(text: str) -> int:
    plain = strip_ansi(text)
    if plain.isascii():
        return len(plain)
    import unicodedata
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in plain)
def rule_width(text: str = "", *, min_width: int = 48, pad: int = 2, margin: int = 0) -> int:
    cols = 80
    try:
        cols = os.get_terminal_size(sys.stdout.fileno()).columns
    except (OSError, ValueError):
        if (env_c := os.environ.get("COLUMNS", "").strip()).isdigit() and int(env_c) > 0:
            cols = int(env_c)
    target = max(min_width, visible_len(text) + pad) if text else min_width
    return min(target, max(20, cols - margin)) if cols > 0 else target
def paint(style: str, text: str) -> str:
    return f"{PALETTE[style][0 if IS_TRUECOLOR else 1]}{text}\033[0m" if IS_TTY and style in PALETTE else text
def banner(text: str) -> None:
    print(f"{paint('sakura', text)}\n{paint('petal', '─' * rule_width(text))}")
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
    import difflib
    for line in difflib.unified_diff(from_lines, to_lines, fromfile=fromfile, tofile=tofile):
        st = "bold" if line.startswith(("+++", "---")) else ("mint" if line.startswith("+") else ("coral" if line.startswith("-") else ("star" if line.startswith("@@") else "")))
        print(paint(st, line) if st else line, end="")
def show_unified_diff(ctx: Context, src: Path, dst: Path) -> None:
    src_l = src.read_text(errors="replace").splitlines(keepends=True)
    dst_l, ff = (dst.read_text(errors="replace").splitlines(keepends=True), str(dst)) if dst.is_file() else ([], f"{dst} (missing)")
    print_unified_diff(dst_l, src_l, ff, ctx.rel_display(src))
