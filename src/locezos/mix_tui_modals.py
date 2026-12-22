"""Terminal width helpers and reusable curses modal dialogs for Mix Studio (`locezos mix ui`)."""

from __future__ import annotations

import curses
import unicodedata

from . import mix_ops
from .context import Context
from .draft import HostDraft


def char_width(ch: str) -> int:
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def clip(text: str, max_cols: int) -> str:
    """Safely truncate text to terminal display columns (handles CJK & wide symbols)."""
    if max_cols <= 0:
        return ""
    out: list[str] = []
    width = 0
    for ch in text:
        if ch in ("\n", "\r", "\t"):
            ch = " "
        cw = char_width(ch)
        if width + cw > max_cols:
            if max_cols >= 2 and out:
                while out and width + 1 > max_cols:
                    width -= char_width(out.pop())
                out.append("…")
            break
        out.append(ch)
        width += cw
    return "".join(out)


def pad(text: str, cols: int) -> str:
    clipped = clip(text, cols)
    w = sum(char_width(ch) for ch in clipped)
    return clipped + (" " * max(0, cols - w))


def safe_add(win, y: int, x: int, text: str, attr: int = 0) -> None:
    max_y, max_x = win.getmaxyx()
    if y < 0 or y >= max_y or x < 0 or x >= max_x:
        return
    avail = max_x - x - (1 if y == max_y - 1 else 0)
    if avail <= 0:
        return
    try:
        win.addstr(y, x, clip(text, avail), attr)
    except curses.error:
        pass


def prompt_text(stdscr, title: str, prompt: str, initial: str = "") -> str | None:
    """Clean inline modal text box; returns entered string or None on Esc."""
    rows, cols = stdscr.getmaxyx()
    bw = min(cols - 4, 68)
    bh = 6
    by = max(1, (rows - bh) // 2)
    bx = max(1, (cols - bw) // 2)
    buf = list(initial)
    try:
        curses.curs_set(1)
    except curses.error:
        pass
    try:
        while True:
            win = curses.newwin(bh, bw, by, bx)
            win.keypad(True)
            win.box()
            safe_add(win, 1, 2, title, curses.color_pair(1) | curses.A_BOLD)
            safe_add(win, 2, 2, prompt, curses.color_pair(6))
            val = "".join(buf)
            shown = val[-(bw - 6) :] if len(val) > bw - 6 else val
            safe_add(win, 3, 2, f"> {shown}", curses.color_pair(5) | curses.A_BOLD)
            safe_add(win, 4, 2, "Enter: confirm · Esc: cancel", curses.color_pair(3))
            win.move(3, min(bw - 2, 4 + len(shown)))
            win.refresh()
            ch = win.get_wch()
            if ch in ("\n", "\r", curses.KEY_ENTER):
                return "".join(buf).strip()
            if ch == "\x1b":
                return None
            if ch in ("\x7f", "\b", curses.KEY_BACKSPACE):
                if buf:
                    buf.pop()
            elif isinstance(ch, str) and ch.isprintable():
                buf.append(ch)
    finally:
        try:
            curses.curs_set(0)
        except curses.error:
            pass


def search_and_add_package_modal(stdscr, ctx: Context, draft: HostDraft) -> str | None:
    """Interactive live Portage search modal inside curses (fast eix -A, zero screen flash!)."""
    rows, cols = stdscr.getmaxyx()
    bw = min(cols - 4, 86)
    bh = min(rows - 4, 22)
    by = max(1, (rows - bh) // 2)
    bx = max(1, (cols - bw) // 2)

    query = ""
    results: list[tuple[str, str]] = []
    sel = 0
    last_q = ""
    msg = "Type ≥2 chars to search Portage (or cat/pkg::overlay directly)"
    last_status: str | None = None

    while True:
        if len(query) >= 2 and query != last_q:
            results = mix_ops.search_packages(ctx, query.split("::", 1)[0], limit=60)
            sel = 0
            last_q = query
            msg = f"{len(results)} match(es) — ↑↓ select · Enter add · Tab add ::overlay · Esc close"
        elif len(query) < 2:
            results = []
            last_q = query

        win = curses.newwin(bh, bw, by, bx)
        win.keypad(True)
        win.box()
        safe_add(win, 1, 2, "✿ Search & Add Portage Package (live eix)", curses.color_pair(1) | curses.A_BOLD)
        safe_add(win, 2, 2, f"Search: {query}▏", curses.color_pair(5) | curses.A_BOLD)
        safe_add(win, 3, 1, "─" * (bw - 2), curses.color_pair(1))

        list_h = max(1, bh - 6)
        start = max(0, sel - list_h + 1)
        inh = draft.active_inherited_pkgs()
        for i in range(list_h):
            idx = start + i
            if idx >= len(results):
                break
            atom, desc = results[idx]
            is_cur = idx == sel
            mark = "[✓]" if (atom in draft.added or (atom in inh and atom not in draft.excluded)) else "[ ]"
            line = f"{'▸' if is_cur else ' '} {mark} {atom:<28} {desc}"
            attr = (curses.color_pair(7) | curses.A_BOLD) if is_cur else (curses.color_pair(2) if mark == "[✓]" else curses.color_pair(6))
            safe_add(win, 4 + i, 2, pad(line, bw - 4), attr)

        safe_add(win, bh - 2, 2, clip(msg, bw - 4), curses.color_pair(3))
        win.refresh()

        ch = win.get_wch()
        if ch == "\x1b":
            return last_status
        if ch == curses.KEY_UP:
            sel = max(0, sel - 1)
        elif ch == curses.KEY_DOWN:
            sel = min(max(0, len(results) - 1), sel + 1)
        elif ch in ("\n", "\r", curses.KEY_ENTER):
            if "::" in query and "/" in query:
                ok, info = draft.add_host_package(query)
                last_status = info
                msg = f"{'✦' if ok else '✖'} {info}  (add more or Esc to close)"
            elif results and 0 <= sel < len(results):
                ok, info = draft.add_host_package(results[sel][0])
                last_status = info
                msg = f"{'✦' if ok else '✖'} {info}  (add more or Esc to close)"
            elif "/" in query:
                ok, info = draft.add_host_package(query)
                last_status = info
                msg = f"{'✦' if ok else '✖'} {info}"
        elif ch == "\t":
            if results and 0 <= sel < len(results):
                atom = results[sel][0]
                ov = prompt_text(stdscr, f"Overlay for {atom}", "Overlay name (e.g. guru, locez):")
                if ov:
                    ok, info = draft.add_host_package(f"{atom}::{ov}")
                    last_status = info
                    msg = f"{'✦' if ok else '✖'} {info}"
        elif ch in ("\x7f", "\b", curses.KEY_BACKSPACE):
            query = query[:-1]
        elif isinstance(ch, str) and ch.isprintable():
            query += ch


def review_save_modal(stdscr, draft: HostDraft) -> tuple[str, str | None]:
    """Show exact pending diff and let user pick Save / Save & Apply / Cancel."""
    ops = draft.diff_lines()
    if not ops:
        return "cancel", "Nothing to save — no pending changes."

    rows, cols = stdscr.getmaxyx()
    bw = min(cols - 4, 82)
    bh = min(rows - 4, max(10, len(ops) + 7))
    by = max(1, (rows - bh) // 2)
    bx = max(1, (cols - bw) // 2)
    win = curses.newwin(bh, bw, by, bx)
    win.keypad(True)
    win.box()

    safe_add(win, 1, 2, f"✿ Review {len(ops)} Pending Change(s) for {draft.host}", curses.color_pair(1) | curses.A_BOLD)
    safe_add(win, 2, 1, "─" * (bw - 2), curses.color_pair(1))
    list_h = max(1, bh - 6)
    for i, (tag, desc) in enumerate(ops[:list_h]):
        cp = 2 if tag == "+" else (4 if tag == "-" else 3)
        safe_add(win, 3 + i, 2, f" {tag} {desc}", curses.color_pair(cp))
    if len(ops) > list_h:
        safe_add(win, 3 + list_h - 1, 2, f" … (+{len(ops) - list_h + 1} more)", curses.color_pair(3))
    safe_add(win, bh - 3, 1, "─" * (bw - 2), curses.color_pair(1))
    safe_add(win, bh - 2, 2, " [Enter/s] Save to repo   [a] Save & Apply now   [Esc] Back ", curses.color_pair(5) | curses.A_BOLD)
    win.refresh()

    while True:
        ch = win.get_wch()
        if ch in ("\n", "\r", curses.KEY_ENTER, "s", "S"):
            return "save", None
        if ch in ("a", "A"):
            return "save_apply", None
        if ch in ("\x1b", "c", "C", "q", "Q"):
            return "cancel", None


def confirm_quit_modal(stdscr, draft: HostDraft) -> str:
    ops = draft.diff_lines()
    if not ops:
        return "discard"
    rows, cols = stdscr.getmaxyx()
    bw = min(cols - 4, 62)
    bh = 6
    by = max(1, (rows - bh) // 2)
    bx = max(1, (cols - bw) // 2)
    win = curses.newwin(bh, bw, by, bx)
    win.keypad(True)
    win.box()
    safe_add(win, 1, 2, f"You have {len(ops)} unsaved change(s)!", curses.color_pair(3) | curses.A_BOLD)
    safe_add(win, 3, 2, " [s] Review & Save   [d] Discard & Quit   [Esc] Cancel", curses.color_pair(5))
    win.refresh()
    while True:
        ch = win.get_wch()
        if ch in ("s", "S"):
            return "save"
        if ch in ("d", "D", "y", "Y"):
            return "discard"
        if ch in ("\x1b", "c", "C", "n", "N"):
            return "cancel"
