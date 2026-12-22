"""Zero-dependency full-screen curses Mix Studio TUI (`locezos mix ui`) with transactional draft & modals."""

from __future__ import annotations

import contextlib
import curses
import importlib
import locale
import os
import re
import unicodedata

from . import mix_ops, mixins as mixin_lib, portage, system, ui
from .context import Context, HostSpec
from .draft import HostDraft

TABS = ("Mixins", "Packages", "USE Flags", "Services", "Network", "Overlays")
_CTRL_TRANS, _EAW = str.maketrans("\n\r\t", "   "), unicodedata.east_asian_width
_WIDE_RE = re.compile(r"[^\x00-\u10ff\u2000-\u2319\u2500-\u25fc\u2710-\u2727\u2729-\u274b]")
_ENTER, _BS = ("\n", "\r", curses.KEY_ENTER), ("\x7f", "\b", curses.KEY_BACKSPACE)
_SEC_MAP = {"find": 1, "search": 1, "packages": 1, "pkgs": 1, "use": 2, "services": 3, "service": 3, "network": 4, "net": 4, "ports": 4, "firewall": 4, "overlays": 5, "overlay": 5}
_FOOTERS = (
    " ↑↓ Move · Space Toggle · Enter Open pkgs · ←→/Tab Tabs · / Filter · s Save · q Quit",
    " ↑↓ Move · a Add/Search pkg · Enter Edit USE · Space Keep/Remove · ←→/Tab Tabs · s Save · q Quit",
    " ↑↓ Move · a Add rule · Enter Edit flags · Space/d Delete/Undo · ←→/Tab Tabs · s Save · q Quit",
    " ↑↓ Move · Space Toggle · u System/User · x Force-disable · d Clear · ←→/Tab Tabs · s Save · q Quit",
    " ↑↓ Move · Enter Edit · Space Toggle forward · d Reset default · ←→/Tab Tabs · s Save · q Quit",
    " ↑↓ Move · Space Toggle overlay · a Custom Git URL · ←→/Tab Tabs · / Filter · s Save · q Quit",
)

def _fit(text: str, max_cols: int) -> tuple[str, int]:
    if max_cols <= 0:
        return "", 0
    text = text.translate(_CTRL_TRANS) if ("\n" in text or "\r" in text or "\t" in text) else text
    if text.isascii() or not _WIDE_RE.search(text):
        return (text, len(text)) if len(text) <= max_cols else ((f"{text[:max_cols - 1]}…", max_cols) if max_cols >= 2 else (text[:1], 1))
    out, w, eaw = [], 0, _EAW
    for ch in text:
        if w + (cw := 2 if eaw(ch) in ("W", "F") else 1) > max_cols:
            while max_cols >= 2 and out and w + 1 > max_cols:
                w -= 2 if eaw(out.pop()) in ("W", "F") else 1
            return ("".join(out) + "…", w + 1) if (max_cols >= 2 and out) else ("".join(out), w)
        out.append(ch)
        w += cw
    return "".join(out), w
def clip(text: str, max_cols: int) -> str:
    return _fit(text, max_cols)[0]
def pad(text: str, cols: int) -> str:
    s, w = _fit(text, cols)
    return s + (" " * (cols - w)) if cols > w else s
def safe_add(win, y: int, x: int, text: str, attr: int = 0, *, fitted: bool = False, max_yx: tuple[int, int] | None = None) -> None:
    my, mx = max_yx or win.getmaxyx()
    if 0 <= y < my and 0 <= x < mx and (avail := mx - x - (1 if y == my - 1 else 0)) > 0:
        try:
            win.addstr(y, x, text if (fitted and len(text) <= avail) else clip(text, avail), attr)
        except curses.error:
            pass
def cycle_use_override(cur: bool | None, default_on: bool) -> bool | None:
    return (False if cur is None else (True if cur is False else None)) if default_on else (True if cur is None else (False if cur is True else None))
def _modal_box(stdscr, max_w: int, max_h: int):
    rows, cols = stdscr.getmaxyx()
    bw, bh = max(24, min(cols - 4, max_w)), max(6, min(rows - 4, max_h))
    (win := curses.newwin(bh, bw, max(1, (rows - bh) // 2), max(1, (cols - bw) // 2))).keypad(True)
    return win, bw, bh
def _modal_frame(win, bw: int, bh: int, title: str, sub: str, foot: str, *, title_cp: int = 1, sub_cp: int = 5, foot_cp: int = 3) -> None:
    win.erase()
    win.box()
    yx = (bh, bw)
    safe_add(win, 1, 2, title, curses.color_pair(title_cp) | curses.A_BOLD, max_yx=yx)
    if sub:
        safe_add(win, 2, 2, sub, curses.color_pair(sub_cp) | (curses.A_BOLD if sub_cp == 5 else 0), max_yx=yx)
    if bh > 6:
        safe_add(win, 3 if sub else 2, 1, "─" * (bw - 2), curses.color_pair(1), fitted=True, max_yx=yx)
    safe_add(win, bh - 2 if bh > 6 or sub else 3, 2, clip(foot, bw - 4), curses.color_pair(foot_cp) | (curses.A_BOLD if foot_cp == 5 and bh > 6 else 0), fitted=True, max_yx=yx)
def _step_nav(ch: object, cur: int, n: int) -> int | None:
    hi = max(0, n - 1)
    return {curses.KEY_UP: max(0, cur - 1), "k": max(0, cur - 1), curses.KEY_DOWN: min(hi, cur + 1), "j": min(hi, cur + 1), curses.KEY_PPAGE: max(0, cur - 10), curses.KEY_NPAGE: min(hi, cur + 10), curses.KEY_HOME: 0, "g": 0, curses.KEY_END: hi, "G": hi}.get(ch)
def _step_filter(ch: object, flt: str) -> tuple[bool, str]:
    return (False, flt) if ch in _ENTER else ((False, "") if ch == "\x1b" else ((True, flt[:-1]) if ch in _BS else ((True, flt + ch) if isinstance(ch, str) and ch.isprintable() else (True, flt))))
def _draw_list(win, top: int, x: int, w: int, h: int, items: list, cur: int, scroll: int, fmt_row, *, max_yx: tuple[int, int] | None = None) -> int:
    scroll = cur if cur < scroll else (cur - h + 1 if cur >= scroll + h else scroll)
    sel_attr, yx = curses.color_pair(7) | curses.A_BOLD, max_yx or win.getmaxyx()
    for i in range(min(h, len(items) - scroll)):
        text, cpair = fmt_row(items[scroll + i], scroll + i == cur)
        safe_add(win, top + i, x, pad(text, w), sel_attr if scroll + i == cur else curses.color_pair(cpair), fitted=True, max_yx=yx)
    return scroll
def _choice_modal(stdscr, max_w: int, max_h: int, title: str, title_cp: int, body: list[tuple[str, int]], foot: str, key_map: dict[object, str], *, warn: str = "") -> str:
    win, bw, bh = _modal_box(stdscr, max_w, max_h)
    while True:
        _modal_frame(win, bw, bh, title, "", foot, title_cp=title_cp, foot_cp=5)
        yx, lh = (bh, bw), max(1, bh - 6 - bool(warn))
        for i, (ln, cp) in enumerate(body[:lh]):
            safe_add(win, 3 + i, 2, ln, curses.color_pair(cp), max_yx=yx)
        if len(body) > lh:
            safe_add(win, 3 + lh - 1, 2, f" … (+{len(body) - lh + 1} more)", curses.color_pair(3), max_yx=yx)
        if body:
            warn and safe_add(win, bh - 4, 2, warn, curses.color_pair(3) | curses.A_BOLD, max_yx=yx)
            safe_add(win, bh - 3, 1, "─" * (bw - 2), curses.color_pair(1), fitted=True, max_yx=yx)
        win.refresh()
        if (ch := win.get_wch()) == curses.KEY_RESIZE:
            win, bw, bh = _modal_box(stdscr, max_w, max_h)
        elif ch in key_map:
            return key_map[ch]
def prompt_text(stdscr, title: str, prompt: str, initial: str = "") -> str | None:
    win, bw, bh, buf = *_modal_box(stdscr, 68, 6), list(initial)
    with contextlib.suppress(curses.error):
        curses.curs_set(1)
    try:
        while True:
            shown = (val := "".join(buf))[-(bw - 6) :] if len(buf) > bw - 6 else val
            _modal_frame(win, bw, bh, title, prompt, "Enter: confirm · Esc: cancel", sub_cp=6)
            safe_add(win, 3, 2, f"> {shown}", curses.color_pair(5) | curses.A_BOLD, max_yx=(bh, bw))
            win.move(3, min(bw - 2, 4 + len(shown)))
            win.refresh()
            if (ch := win.get_wch()) == curses.KEY_RESIZE:
                win, bw, bh = _modal_box(stdscr, 68, 6)
            elif ch in _ENTER or ch == "\x1b":
                return None if ch == "\x1b" else val.strip()
            elif ch in _BS or (isinstance(ch, str) and ch.isprintable()):
                buf.pop() if (ch in _BS and buf) else (buf.append(ch) if ch not in _BS else None)
    finally:
        with contextlib.suppress(curses.error):
            curses.curs_set(0)
def search_and_add_package_modal(stdscr, ctx: Context, draft: HostDraft) -> str | None:
    win, bw, bh = _modal_box(stdscr, 86, 22)
    query, last_q, sel, scroll, results, last_st, msg = "", "", 0, 0, [], None, "Type ≥2 chars to search Portage (or cat/pkg::overlay directly)"
    while True:
        if query != last_q:
            results, sel, scroll, last_q = (mix_ops.search_packages(ctx, query.split("::", 1)[0], limit=60), 0, 0, query) if len(query) >= 2 else ([], 0, 0, query)
            msg = f"{len(results)} match(es) — ↑↓ select · Enter add · Tab add ::overlay · Esc close" if len(query) >= 2 else msg
        _modal_frame(win, bw, bh, "✿ Search & Add Portage Package (live eix)", f"Search: {query}▏", msg)
        inh = draft.active_inherited_pkgs()
        scroll = _draw_list(win, 4, 2, bw - 4, max(1, bh - 6), results, sel, scroll, lambda r, s: (f"{'▸' if s else ' '} {'[✓]' if (r[0] in draft.added or (r[0] in inh and r[0] not in draft.excluded)) else '[ ]'} {r[0]:<28} {r[1]}", 2 if (r[0] in draft.added or (r[0] in inh and r[0] not in draft.excluded)) else 6), max_yx=(bh, bw))
        win.refresh()
        if (ch := win.get_wch()) == curses.KEY_RESIZE:
            win, bw, bh = _modal_box(stdscr, 86, 22)
        elif ch == "\x1b":
            return last_st
        elif ch in (curses.KEY_UP, curses.KEY_DOWN):
            sel = max(0, sel - 1) if ch == curses.KEY_UP else min(max(0, len(results) - 1), sel + 1)
        elif ch in _ENTER and (tgt := query if ("::" in query and "/" in query) else (results[sel][0] if results and 0 <= sel < len(results) else (query if "/" in query else ""))):
            ok, info = draft.add_host_package(tgt)
            last_st, msg = info, f"{'✦' if ok else '✖'} {info}  (add more or Esc to close)"
        elif ch == "\t" and results and 0 <= sel < len(results) and (ov := prompt_text(stdscr, f"Overlay for {results[sel][0]}", "Overlay name (e.g. guru, locez):")):
            ok, info = draft.add_host_package(f"{results[sel][0]}::{ov}")
            last_st, msg = info, f"{'✦' if ok else '✖'} {info}"
        elif ch in _BS or (isinstance(ch, str) and ch.isprintable()):
            query = query[:-1] if ch in _BS else query + ch
def review_save_modal(stdscr, draft: HostDraft, *, missing_overlays: list[str] = ()) -> tuple[str, str | None]:  # type: ignore[assignment]
    if not (ops := draft.diff_lines()):
        return "cancel", "Nothing to save — no pending changes."
    body = [(f" {t} {d}", 2 if t == "+" else (4 if t == "-" else 3)) for t, d in ops]
    warn = f" ⚠ Missing overlay(s): {', '.join(missing_overlays)}" if missing_overlays else ""
    km = {**dict.fromkeys((*_ENTER, "s", "S"), "save"), "a": "save_apply", "A": "save_apply", **dict.fromkeys(("\x1b", "c", "C", "q", "Q"), "cancel")}
    return _choice_modal(stdscr, 82, max(10, len(ops) + 7 + bool(warn)), f"✿ Review {len(ops)} Pending Change(s) for {draft.host}", 1, body, " [Enter/s] Save to repo   [a] Save & Apply now   [Esc] Back ", km, warn=warn), None
def confirm_quit_modal(stdscr, draft: HostDraft) -> str:
    return "discard" if not (ops := draft.diff_lines()) else _choice_modal(stdscr, 62, 6, f"You have {len(ops)} unsaved change(s)!", 3, [], " [s] Review & Save   [d] Discard & Quit   [Esc] Cancel", {"s": "save", "S": "save", **dict.fromkeys(("d", "D", "y", "Y"), "discard"), **dict.fromkeys(("\x1b", "c", "C", "n", "N"), "cancel")})
def pick_use_flags_modal(stdscr, atom: str, current_flags: list[str], available_flags: list[tuple[str, bool, str]] | None = None) -> list[str] | None:
    manual = lambda fl: None if (v := prompt_text(stdscr, f"USE flags for {atom}", "Space-separated flags (e.g. 'vaapi -dvd'):", initial=" ".join(fl))) is None else v.split()
    if not (avail := available_flags if available_flags is not None else portage.query_package_use_flags(atom)):
        return manual(current_flags)
    ov = {fl.lstrip("-"): not fl.startswith("-") for fl in current_flags if fl}
    all_rows = sorted([*avail, *((n, False, "(existing host override)") for n in sorted(ov) if n not in {x[0] for x in avail})], key=lambda r: (r[0] not in set(ov), r[0]))
    win, bw, bh, cur, scroll, flt, filtering = *_modal_box(stdscr, 96, 24), 0, 0, "", False
    while True:
        shown = [r for r in all_rows if not (q := flt.lower()) or q in r[0].lower() or q in r[2].lower()]
        cur = max(0, min(cur, len(shown) - 1)) if shown else 0
        _modal_frame(win, bw, bh, f"✿ USE Flags · {atom} ({len(shown)}/{len(all_rows)} flags · {len(ov)} override(s))", f"Filter: / {flt}{'▏' if filtering else ''}" if (filtering or flt) else "[+] enable  [-] disable  [·] ebuild default  (/ filter · t manual)", " Type to filter · Enter: done · Esc: clear" if filtering else " Space: toggle [+/-] · d: reset default · /: filter · t: manual · Enter: apply · Esc: cancel", sub_cp=5 if (filtering or flt) else 6)
        if not shown:
            safe_add(win, 5, 3, "(No matching USE flags — press Esc to clear filter)", curses.color_pair(3), max_yx=(bh, bw))
        else:
            scroll = _draw_list(win, 4, 2, bw - 4, max(1, bh - 6), shown, cur, scroll, lambda r, s: (f"{'▸' if s else ' '} {'[+]' if ov.get(r[0]) is True else ('[-]' if ov.get(r[0]) is False else '[·]')} {r[0]:<18} {'(+)' if r[1] else '   '} {r[2]}", 2 if ov.get(r[0]) is True else (4 if ov.get(r[0]) is False else (5 if r[1] else 6))), max_yx=(bh, bw))
        win.refresh()
        if (ch := win.get_wch()) == curses.KEY_RESIZE:
            win, bw, bh = _modal_box(stdscr, 96, 24)
        elif filtering:
            filtering, flt, cur = *_step_filter(ch, flt), 0
        elif (nxt := _step_nav(ch, cur, len(shown))) is not None:
            cur = nxt
        elif ch == "/":
            filtering = True
        elif ch in (" ", "d", "D") and shown:
            nv = None if ch in ("d", "D") else cycle_use_override(ov.get(shown[cur][0]), shown[cur][1])
            ov.pop(shown[cur][0], None) if nv is None else ov.__setitem__(shown[cur][0], nv)
        elif ch in ("t", "T", *_ENTER):
            out = [k if v else f"-{k}" for k, v in sorted(ov.items())]
            return manual(out) if ch in ("t", "T") else out
        elif ch in ("\x1b", "q", "Q"):
            if not flt:
                return None
            flt, cur = "", 0
class MixStudioApp:
    def __init__(self, ctx: Context, spec: HostSpec, *, start_section: str | None = None) -> None:
        self.ctx, self.spec, all_m = ctx, spec, mixin_lib.discover_mixins(ctx)
        self.draft = HostDraft.load(ctx, spec, available=all_m)
        self.available_mixins = {n: info for n, info in sorted(all_m.items()) if self.draft.host_arch in info.arches}
        self._det_cache, self._units_cache, self._reg, self._orig_eff_svc = {}, {}, None, {u: set(self.draft.effective_services(user=u)) for u in (False, True)}
        s = (start_section or "").lower()
        self.tab, self.open_find_on_start, self.drill_mixin = _SEC_MAP.get(s, 0), s in ("find", "search"), (start_section if (start_section and s not in _SEC_MAP and start_section in self.available_mixins) else None)
        self.service_user_mode, self.filtering, self.filter_text, self._items_key, self._prev_key = False, False, "", None, None
        self.saved_mixin_cursor = self.saved_mixin_scroll = self.cursor = self.scroll = self._gen = self._diff_count = 0
        self._items_cache, self._prev_cache, self._diff_gen = [], [], -1
        self.status_msg = "↑↓ Move · ←→/Tab Switch tabs · Space Toggle · Enter Open/Edit · s Save · q Quit"
    def _details(self, name: str) -> dict[str, list[str]]:
        if name not in self._det_cache:
            self._det_cache[name] = mix_ops.collect_mixin_details(self.ctx, self.available_mixins[name])
        return self._det_cache[name]
    def _registry(self):
        if self._reg is None:
            self._reg = (rows := mix_ops.load_overlay_registry()), {r[0]: r for r in rows}
        return self._reg
    def _switch_tab(self, tab_idx: int) -> None:
        self.tab, self.drill_mixin, self.filter_text, self.cursor, self.scroll = tab_idx % len(TABS), None, "", 0, 0
    def _edit_use(self, stdscr, atom: str) -> None:
        if (chosen := pick_use_flags_modal(stdscr, atom, self.draft.use_rules.get(atom, []))) is not None:
            _, self.status_msg = self.draft.set_use_flags(atom, " ".join(chosen), replace=True)
            self._gen += 1
    def _save_or_quit(self, stdscr, *, ask_quit: bool) -> str | None:
        if ask_quit and (ans := confirm_quit_modal(stdscr, self.draft)) != "save":
            return "quit" if ans == "discard" else None
        known = set(self.draft.overlays) | self.draft.common_overlays | self.draft.reserved_repos
        miss = sorted({ov for m in self.draft.mixins if m in self.available_mixins for ov in self.available_mixins[m].overlays if ov not in known})
        res, msg = review_save_modal(stdscr, self.draft, missing_overlays=miss)
        self.status_msg = msg or self.status_msg
        return res if res in ("save", "save_apply") else None

    def _current_items(self) -> list[tuple[str, str, str, int]]:
        if (key := (self.tab, self.drill_mixin, self.service_user_mode, self.filter_text, self._gen)) == self._items_key:
            return self._items_cache
        q, d = self.filter_text.lower(), self.draft
        if self.tab == 0 and self.drill_mixin:
            act = self.drill_mixin in d.mixins
            items = [((p, "[✖]", f"{p}  (excluded)", 4) if p in d.excluded else (p, "[✓]", p, 2)) if act else ((p, "[✓]", f"{p}  (picked)", 2) if p in d.added else (p, "[ ]", p, 6)) for p in d.mixin_pkgs.get(self.drill_mixin, ()) if not q or q in p.lower()]
        elif self.tab == 0:
            items = [((n, "[✓]", f"{n:<16} {len(pkgs)} pkgs{f', -{ex} excl' if (ex := sum(1 for p in pkgs if p in d.excluded)) else ''}", 2) if n in d.mixins else ((n, "[◐]", f"{n:<16} {pk}/{len(pkgs)} picked", 3) if (pk := sum(1 for p in pkgs if p in d.added)) else (n, "[ ]", f"{n:<16} {len(pkgs)} pkgs", 6))) for n, info in sorted(self.available_mixins.items(), key=lambda kv: (kv[0] not in d.orig_mixins, kv[1].tier, kv[0])) if (not q or q in n.lower() or q in info.summary.lower()) and (pkgs := d.mixin_pkgs.get(n, ())) is not None]
        elif self.tab == 1:
            items = [*((f"+:{a}", "[✓]", f"{a}{f'  (picked: {d.picked_from[a]})' if a in d.picked_from else (f'  (::{d.overlay_pkg_kw[a]})' if a in d.overlay_pkg_kw else ('  (new)' if a not in d.orig_added else ''))}", 2) if a in d.added else (f"+:{a}", "[✖]", f"{a}  (will remove — Space to keep)", 4) for a in sorted(d.orig_added | d.added) if not q or q in a.lower()), *((f"-:{a}", "[-]", f"{a}  (excluded from mixin)", 4) if a in d.excluded else (f"-:{a}", "[✓]", f"{a}  (will restore — Space to exclude)", 2) for a in sorted(d.orig_excluded | d.excluded) if not q or q in a.lower())]
        elif self.tab == 2:
            items = [(a, "[✖]", f"{a:<30} (will delete — Space to restore)", 4) if (fl := d.use_rules.get(a)) is None else (a, "[✓]", f"{a:<30} {' '.join(fl)}", 5) for a in sorted(set(d.orig_use) | set(d.use_rules)) if not q or q in a.lower() or q in " ".join(d.use_rules.get(a, d.orig_use.get(a, ()))).lower()]
        elif self.tab == 3:
            eff, units = d.effective_services(user=(um := self.service_user_mode)), self._units_cache.setdefault(self.service_user_mode, system.list_systemd_units(user=self.service_user_mode))
            items = [(u, "[✖]" if eff[u][0] else "[✓]", f"{u:<34} {'disabled' if eff[u][0] else 'enabled'} ({eff[u][1]})", 4 if eff[u][0] else 2) if u in eff else (u, "[ ]", u, 6) for u in sorted(set(eff) | set(units), key=lambda x: (x not in self._orig_eff_svc[um], x)) if not q or q in u.lower()]
        elif self.tab == 4:
            items = [r for r in (("ssh_port", "[✦]" if d.ssh_port != 22 else "[·]", f"{'SSH Port':<18} {d.ssh_port}", 2 if d.ssh_port != 22 else 6), ("open_tcp", "[✦]" if d.open_tcp else "[·]", f"{'Open TCP Ports':<18} {', '.join(d.open_tcp) or '(SSH only)'}", 2 if d.open_tcp else 6), ("open_udp", "[✦]" if d.open_udp else "[·]", f"{'Open UDP Ports':<18} {', '.join(d.open_udp) or '(mixins only)'}", 2 if d.open_udp else 6), ("forward_policy", "[✦]" if (d.explicit_fwd or d.fwd_policy != "drop") else "[·]", f"{'Forward Policy':<18} {d.fwd_policy}", 3 if d.fwd_policy == "accept" else 6)) if not q or q in r[0] or q in r[2].lower()]
        else:
            seen = set(pinned := sorted(set(d.orig_overlays) | d.common_overlays | set(d.overlays)))
            items = [*((ov, "[✓]", f"{ov:<20} (host{'' if ov in d.orig_overlays else ' · new'})", 2) if ov in d.overlays else ((ov, "[✦]", f"{ov:<20} (shared)", 5) if ov in d.common_overlays else (ov, "[ ]", f"{ov:<20} (removed)", 4)) for ov in pinned if not q or q in ov.lower()), *((n, "[ ]", f"{n:<20} {desc}", 6) for n, desc, _, _ in self._registry()[0] if n not in seen and (not q or q in n.lower() or q in desc.lower()))]
        self._items_key, self._items_cache = key, items
        return items

    def _preview_lines(self, items: list[tuple[str, str, str, int]]) -> list[tuple[str, int]]:
        sel = items[self.cursor][0] if items and 0 <= self.cursor < len(items) else None
        if (pkey := (self.tab, self.drill_mixin, self.service_user_mode, sel, self._gen)) == self._prev_key:
            return self._prev_cache
        d = self.draft
        if self.tab == 0 and self.drill_mixin:
            m, det, act = self.drill_mixin, self._details(self.drill_mixin), self.drill_mixin in d.mixins
            sel_l = [] if not sel else [(f"Selected: {sel}", 5), *([(f"Host USE: {' '.join(d.use_rules[sel])}", 2)] if sel in d.use_rules else []), *((f"Mixin USE: {r}", 3) for r in det["package.use"] if (t := r.split()[0]) == sel or t.startswith(f"{sel}-")), *((f"Mixin keyword: {r}", 3) for r in det["package.accept_keywords"] if (t := re.sub(r"^[<>=~]+", "", r.split()[0]).split(":", 1)[0]) == sel or re.match(rf"^{re.escape(sel)}-\d", t))]
            out = [(f"✿ {m}  ({'active' if act else 'inactive'})", 1), (self.available_mixins[m].summary, 6), ("", 6), *sel_l, ("", 6), ("Space: exclude/restore" if act else "Space: cherry-pick (+USE/kw)", 3), ("Enter: edit USE · t: toggle mixin · ←/Esc: back", 6)]
        elif self.tab == 0 and sel in self.available_mixins:
            info, det, act = self.available_mixins[sel], self._details(sel), sel in d.mixins
            out = [(f"✿ {info.name}  [{info.tier} · {info.source}]", 1), (info.summary, 6), (f"Arches: {', '.join(info.arches)}   Overlays: {', '.join(info.overlays) if info.overlays else '::gentoo (pure)'}", 5), ("", 6), (f"Packages ({len(det['packages'])}):", 1), *(((f"  ✖ {p} (excluded)", 4) if (act and p in d.excluded) else ((f"  ✦ {p} (picked)", 2) if (not act and p in d.added) else (f"  • {p}", 6))) for p in det["packages"][:18]), *([(f"  … (+{len(det['packages']) - 18} more)", 6)] if len(det["packages"]) > 18 else []), *([(f"Services: {', '.join(det['services'][:4])}", 5)] if det["services"] else []), *([(f"Managed /etc: {len(det['etc'])} file(s)", 5)] if det["etc"] else []), ("", 6), ("Tip: Press Enter to pick/exclude single packages!", 3)]
        elif self.tab == 1:
            sel_l = [] if not (sel and ":" in sel) else [("", 6), (f"Selected: {(a := sel.split(':', 1)[1])}", 5), (f"Status: {'kept (host)' if a in d.added else 'will remove'}", 2 if a in d.added else 4) if sel[0] == "+" else (f"Status: {'excluded (-)' if a in d.excluded else 'will restore'}", 4 if a in d.excluded else 2), *([(f"Host USE: {' '.join(d.use_rules[a])}", 2)] if a in d.use_rules else [])]
            out = [(f"✿ Host Package Overrides ({d.host})", 1), (f"Effective @profile pkgs: ~{len((set(d.active_inherited_pkgs()) - d.excluded) | d.added)}", 5), (f"Host added: {len(d.added)}  ·  Excluded: {len(d.excluded)}", 6), *sel_l, ("", 6), ("a: search & add · Enter: edit USE · Space: keep/remove", 3)]
        elif self.tab == 2:
            out = [(f"✿ Host package.use ({d.host})", 1), ("Declarative per-package USE flags (lint-validated).", 6), ("", 6), *([(f"Atom:  {sel}", 5), (f"Flags: {' '.join(d.use_rules[sel])}", 2), ("", 6)] if sel in d.use_rules else []), ("a: add rule · Enter: edit flags · Space/d: delete/undo", 3)]
        elif self.tab == 3:
            eff = d.effective_services(user=self.service_user_mode)
            out = [(f"✿ Systemd {'User (--user)' if self.service_user_mode else 'System'} Services ({d.host})", 1), ("Press 'u' to switch between System and User units.", 3), ("", 6), *([(f"Unit:  {sel}", 5), (f"State: {'disabled (-)' if eff[sel][0] else 'enabled'} ({eff[sel][1]})", 4 if eff[sel][0] else 2) if sel in eff else ("State: unmanaged", 6)] if sel else []), ("", 6), ("Space: toggle · u: System/User · x: force-disable · d: clear", 3)]
        elif self.tab == 4:
            eff = d.effective_network_summary()
            out = [(f"✿ Host Network & Firewall ({d.host})", 1), ("Writes hosts/<host>/host.toml -> live bloom etc/*.tmpl", 6), ("", 6), (f"Hardening: {'active (sshd + fail2ban + nftables)' if eff['hardening_active'] else 'inactive'}", 2 if eff["hardening_active"] else 3), (f"Effective TCP: {', '.join(eff['tcp_ports'])}", 5), (f"Effective UDP: {', '.join(eff['udp_ports']) or '(none)'}", 5), (f"Forwarding:    {eff['forward_policy']} ({eff['forward_source']})", 5), ("", 6), ("Enter: edit · Space: toggle forward · d: reset default", 3)]  # type: ignore[arg-type]
        else:
            rmap = self._registry()[1]
            sel_l = [] if not sel else [(f"Overlay: {sel}", 5), *(([(f"URI: {d.overlays[sel][1]}", 2), ("Status: declared in host repos.conf", 2)]) if sel in d.overlays else ([("Status: shared (hosts/common or eselect)", 5)] if sel in d.common_overlays else ([(f"Sync: {rmap[sel][2]} · {rmap[sel][3]}", 6), *([(rmap[sel][1], 6)] if rmap[sel][1] else [])] if sel in rmap else [])))]
            out = [(f"✿ Third-Party Overlays ({d.host})", 1), *sel_l, ("", 6), ("Space: toggle official overlay · a: custom Git URL", 3)]
        self._prev_key, self._prev_cache = pkey, out
        return out

    def _draw(self, stdscr, items: list[tuple[str, str, str, int]]) -> None:
        stdscr.erase()
        rows, cols = (yx := stdscr.getmaxyx())
        if rows < 10 or cols < 44:
            safe_add(stdscr, 0, 0, "Terminal too small — resize to at least 44x10 (press q to quit)", curses.color_pair(3), max_yx=yx)
            stdscr.refresh()
            return
        self.cursor = max(0, min(self.cursor, len(items) - 1)) if items else 0
        if self._diff_gen != self._gen:
            self._diff_count, self._diff_gen = len(self.draft.diff_lines()), self._gen
        title, badge = f" ✿ {self.ctx.brand} Mix Studio · {self.draft.host} ({self.draft.host_arch})", (f" ● {self._diff_count} unsaved " if self._diff_count else " ✦ saved ")
        safe_add(stdscr, 0, 0, title, curses.color_pair(1) | curses.A_BOLD, max_yx=yx)
        safe_add(stdscr, 0, max(len(title) + 1, cols - len(badge) - 1), badge, (curses.color_pair(3) if self._diff_count else curses.color_pair(2)) | curses.A_BOLD, max_yx=yx)
        tx = 1
        for i, lbl in enumerate(TABS):
            tag = f"[{i + 1} {lbl}]" if i == self.tab else f" {i + 1} {lbl} "
            safe_add(stdscr, 1, tx, tag, (curses.color_pair(7) | curses.A_BOLD) if i == self.tab else curses.color_pair(6), fitted=True, max_yx=yx)
            tx += len(tag) + 1
        safe_add(stdscr, 2, 0, "─" * cols, curses.color_pair(1), fitted=True, max_yx=yx)
        hdr = f" Mixins › {self.drill_mixin} ({len(items)} pkgs)" if (self.tab == 0 and self.drill_mixin) else (f" Services · {'User (--user)' if self.service_user_mode else 'System'} ({len(items)})" if self.tab == 3 else f" {TABS[self.tab]} ({len(items)})")
        safe_add(stdscr, 3, 0, hdr + (f"   / {self.filter_text}{'▏' if self.filtering else ''}" if (self.filtering or self.filter_text) else ""), curses.color_pair(5) | curses.A_BOLD, max_yx=yx)
        body_top, body_h, show_prev = 4, max(1, rows - 6), cols >= 78
        left_w = int(cols * 0.52) if show_prev else cols
        if items:
            self.scroll = _draw_list(stdscr, body_top, 0, left_w - (1 if show_prev else 0), body_h, items, self.cursor, self.scroll, lambda r, s: (f"{'▸' if s else ' '} {r[1]} {r[2]}", r[3]), max_yx=yx)
        else:
            empty = "  (No matches — press Esc to clear filter)" if self.filter_text else ("  (No host overrides yet — press 'a' to search & add!)" if self.tab == 1 else ("  (No USE rules yet — press 'a' to add!)" if self.tab == 2 else "  (Empty)"))
            safe_add(stdscr, body_top + 1, 1, empty, curses.color_pair(3), max_yx=yx)
            self.scroll = 0
        if show_prev:
            rw, plines = max(0, cols - left_w - 2), self._preview_lines(items)
            for ri in range(body_h):
                safe_add(stdscr, body_top + ri, left_w, "│", curses.color_pair(1), fitted=True, max_yx=yx)
                if ri < len(plines):
                    safe_add(stdscr, body_top + ri, left_w + 2, clip(plines[ri][0], rw), curses.color_pair(plines[ri][1]) | (curses.A_BOLD if ri == 0 else 0), fitted=True, max_yx=yx)
        foot = " Type to filter · Enter: done · Esc: clear filter" if self.filtering else (" ↑↓ Move · Space Pick/Exclude · Enter Edit USE · t Toggle mixin · ←/Esc Back · s Save · q Quit" if (self.tab == 0 and self.drill_mixin) else _FOOTERS[self.tab])
        safe_add(stdscr, rows - 2, 0, pad(f" ✧ {self.status_msg}", cols), curses.color_pair(3), fitted=True, max_yx=yx)
        safe_add(stdscr, rows - 1, 0, pad(foot, cols), curses.color_pair(1) | curses.A_REVERSE, fitted=True, max_yx=yx)
        stdscr.refresh()
    def _handle_tab_key(self, stdscr, ch: object, sel: str | None) -> None:
        d = self.draft
        if self.tab == 0 and self.drill_mixin:
            if (ch == " " and sel) or ch in ("t", "T"):
                self.status_msg = d.toggle_mixin_package(self.drill_mixin, sel) if (ch == " " and sel) else d.toggle_mixin(self.drill_mixin)
            elif ch in (*_ENTER, "u", "U") and sel:
                self._edit_use(stdscr, sel)
        elif self.tab == 0 and sel:
            if ch == " ":
                self.status_msg = d.toggle_mixin(sel)
            elif ch in _ENTER:
                self.saved_mixin_cursor, self.saved_mixin_scroll, self.drill_mixin, self.filter_text, self.cursor, self.scroll, self.status_msg = (self.cursor, self.scroll, sel, "", 0, 0, f"Customizing '{sel}' — Space to pick/exclude, Enter to edit USE") if d.mixin_pkgs.get(sel) else (self.saved_mixin_cursor, self.saved_mixin_scroll, None, self.filter_text, self.cursor, self.scroll, f"'{sel}' has no packages — press Space to toggle")
        elif self.tab == 1:
            if ch in ("a", "A") and (st := search_and_add_package_modal(stdscr, self.ctx, d)):
                self.status_msg = st
            elif ch in (*_ENTER, "u", "U") and sel:
                self._edit_use(stdscr, sel.split(":", 1)[1])
            elif ch in (" ", "d", "D") and sel:
                sign, atom = sel.split(":", 1)
                self.status_msg = (d.remove_or_restore_host_override(atom, is_excluded=False) if atom in d.added else (d.added.add(atom) or f"Kept '{atom}' (draft)")) if sign == "+" else (d.remove_or_restore_host_override(atom, is_excluded=True) if atom in d.excluded else (d.excluded.add(atom) or f"Re-excluded '-{atom}' (draft)"))
        elif self.tab == 2:
            if (ch in ("a", "A") and (atom := prompt_text(stdscr, "Add package.use rule", "Package atom (e.g. media-video/mpv):"))) or (ch in _ENTER and (atom := sel)):
                self._edit_use(stdscr, atom)
            elif ch in (" ", "d", "D") and sel:
                if sel in d.use_rules:
                    self.status_msg = d.remove_use_rule(sel)
                elif sel in d.orig_use:
                    d.use_rules[sel] = list(d.orig_use[sel])
                    self.status_msg = f"Restored USE rule for '{sel}' (draft)"
        elif self.tab == 3:
            if ch in ("u", "U"):
                self.service_user_mode, self.cursor, self.scroll, self.status_msg = not self.service_user_mode, 0, 0, f"Switched to {'User (--user)' if not self.service_user_mode else 'System'} systemd units"
            elif sel and ch in (" ", "x", "X", "d", "D"):
                self.status_msg = {" ": d.toggle_service, "x": d.disable_service, "X": d.disable_service, "d": d.clear_service_override, "D": d.clear_service_override}[ch](sel, user=self.service_user_mode)
        elif self.tab == 4 and sel:
            if ch in ("d", "D") or (sel == "forward_policy" and ch in (" ", *_ENTER)):
                self.status_msg = d.reset_network_field(sel) if ch in ("d", "D") else d.toggle_forward_policy()
            elif ch in _ENTER and (cfg := {"ssh_port": ("SSH Port (host.toml)", "Port (1-65535):", str(d.ssh_port), d.set_ssh_port), "open_tcp": ("Open TCP Ports", "Ports/ranges (e.g. '80, 443'):", ", ".join(d.open_tcp), lambda v: d.set_open_ports("tcp", v)), "open_udp": ("Open UDP Ports", "Ports/ranges (e.g. '51820, 61001-61999'):", ", ".join(d.open_udp), lambda v: d.set_open_ports("udp", v))}.get(sel)) and (val := prompt_text(stdscr, *cfg[:3])) is not None:
                _, self.status_msg = cfg[3](val)
        elif self.tab == 5:
            if ch in ("a", "A") and (name := prompt_text(stdscr, "Add Custom Overlay", "Overlay name (e.g. my-overlay):")) and (uri := prompt_text(stdscr, f"Git URI for '{name}'", "Git URL (blank to look up Gentoo XML):")) is not None:
                self.status_msg = d.add_overlay(name, found[0], found[1])[1] if (found := ("git", uri) if uri else mix_ops.lookup_gentoo_overlay(name)) else f"Overlay '{name}' not found — provide Git URL"
            elif sel and ch in (" ", "d", "D"):
                self.status_msg = d.toggle_overlay(sel, self._registry()[1]) if ch == " " else d.remove_overlay(sel)
        self._gen += 1
    def run(self, stdscr) -> str:
        with contextlib.suppress(curses.error):
            curses.curs_set(0)
        stdscr.keypad(True)
        curses.start_color()
        bg = curses.COLOR_BLACK
        with contextlib.suppress(curses.error):
            curses.use_default_colors()
            bg = -1
        for i, fg in enumerate((curses.COLOR_MAGENTA, curses.COLOR_GREEN, curses.COLOR_YELLOW, curses.COLOR_RED, curses.COLOR_CYAN, curses.COLOR_WHITE), 1):
            curses.init_pair(i, fg, bg)
        curses.init_pair(7, curses.COLOR_BLACK, curses.COLOR_MAGENTA)
        if self.open_find_on_start:
            self.open_find_on_start = False
            self._draw(stdscr, self._current_items())
            if st := search_and_add_package_modal(stdscr, self.ctx, self.draft):
                self.status_msg, self._gen = st, self._gen + 1
        while True:
            self._draw(stdscr, items := self._current_items())
            if (ch := stdscr.get_wch()) == curses.KEY_RESIZE:
                continue
            if self.filtering:
                self.filtering, self.filter_text, self.cursor = *_step_filter(ch, self.filter_text), 0
            elif (nxt := _step_nav(ch, self.cursor, len(items))) is not None:
                self.cursor = nxt
            elif ch == "/":
                self.filtering = True
            elif ch in ("1", "2", "3", "4", "5", "6", "\t", curses.KEY_BTAB) or (not self.drill_mixin and ch in (curses.KEY_RIGHT, "l", curses.KEY_LEFT, "h")):
                self._switch_tab(int(ch) - 1 if ch in ("1", "2", "3", "4", "5", "6") else self.tab + (1 if ch in ("\t", curses.KEY_RIGHT, "l") else -1))
            elif ch in ("\x1b", curses.KEY_LEFT, "h", *_BS):
                if self.filter_text:
                    self.filter_text, self.cursor = "", 0
                elif self.tab == 0 and self.drill_mixin:
                    self.drill_mixin, self.cursor, self.scroll, self.status_msg = None, self.saved_mixin_cursor, self.saved_mixin_scroll, "Back to Mixins"
                elif ch == "\x1b" and (ret := self._save_or_quit(stdscr, ask_quit=True)):
                    return ret
            elif ch in ("s", "S", "q", "Q") and (ret := self._save_or_quit(stdscr, ask_quit=ch in ("q", "Q"))):
                return ret
            else:
                self._handle_tab_key(stdscr, ch, items[self.cursor][0] if items and 0 <= self.cursor < len(items) else None)
def launch_mix_tui(ctx: Context, spec: HostSpec, *, section: str | None = None, with_overlays: bool = False, apply: bool = False, yes: bool = False) -> None:
    with contextlib.suppress(locale.Error):
        locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")
    app = MixStudioApp(ctx, spec, start_section=section)
    if (action := curses.wrapper(app.run)) == "quit":
        return ui.info("Exited Mix Studio — no files were modified.")
    ui.banner(f"✿ {ctx.brand} · Mix Studio Saved ✦ host: {spec.host}")
    res = app.draft.commit(ctx, spec, with_overlays=with_overlays)
    if apply or action == "save_apply":
        layers_mod, packages_mod, spec = importlib.import_module(".layers", __package__), importlib.import_module(".packages", __package__), system.resolve_host(ctx, spec.host)
        if res["changed_portage"]:
            portage.apply_portage(ctx, spec, dry_run=False)
            if res["new_overlays"]:
                mix_ops.sync_overlays(list(res["new_overlays"]))  # type: ignore[arg-type]
            if res["did_add_or_use"]:
                packages_mod.run_weave(ctx, spec, scope="profile", sync=False, yes=yes, dry_run=False)
            if res["did_remove"]:
                packages_mod.run_prune(ctx, spec, dry_run=False)
        for fl, n in (("changed_etc", "etc"), ("changed_services", "services")):
            if res[fl]:
                layers_mod.LAYER_MAP[n].reconcile(ctx, spec, dry_run=False, explicit=True)
    elif cmds := [c for cond, c in ((res["changed_portage"], f"{ctx.prog} bloom portage"), (res["changed_portage"] and res["did_add_or_use"], f"{ctx.prog} weave"), (res["changed_portage"] and res["did_remove"], f"{ctx.prog} prune"), (res["changed_etc"], f"{ctx.prog} bloom etc"), (res["changed_services"], f"{ctx.prog} bloom services")) if cond]:
        ui.info(f"\nNext: run '{' && '.join(cmds)}'")
