"""Zero-dependency full-screen curses TUI (`locezos mix ui`) with transactional draft & save/discard."""

from __future__ import annotations

import curses
import locale
import os
from pathlib import Path
import re
import unicodedata
import xml.etree.ElementTree as ET

from . import layers, mix, mix_ui, mixins as mixin_lib, packages, portage, system, ui
from .context import Context, HostSpec
from .draft import HostDraft

TABS = ("Mixins", "Packages", "USE Flags", "Services", "Overlays")


def _char_width(ch: str) -> int:
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _clip(text: str, max_cols: int) -> str:
    """Safely truncate text to terminal display columns (handles CJK & wide symbols)."""
    if max_cols <= 0:
        return ""
    out: list[str] = []
    width = 0
    for ch in text:
        if ch in ("\n", "\r", "\t"):
            ch = " "
        cw = _char_width(ch)
        if width + cw > max_cols:
            if max_cols >= 2 and out:
                while out and width + 1 > max_cols:
                    width -= _char_width(out.pop())
                out.append("…")
            break
        out.append(ch)
        width += cw
    return "".join(out)


def _pad(text: str, cols: int) -> str:
    clipped = _clip(text, cols)
    w = sum(_char_width(ch) for ch in clipped)
    return clipped + (" " * max(0, cols - w))


# ---------------------------------------------------------------------------
# Full-screen curses Mix Studio
# ---------------------------------------------------------------------------

def _load_overlay_registry() -> list[tuple[str, str, str, str]]:
    """Return [(name, desc, sync_type, sync_uri)] from cached Gentoo repositories.xml."""
    cache = mix._overlay_cache_path()
    if not cache.is_file():
        return []
    try:
        root = ET.fromstring(cache.read_text(encoding="utf-8", errors="replace"))
    except ET.ParseError:
        return []
    rows: list[tuple[str, str, str, str]] = []
    for repo in root.findall("repo"):
        name = (repo.findtext("name") or "").strip()
        desc = (repo.findtext("description") or "").strip().replace("\n", " ")
        sources = [(s.attrib.get("type", "").strip(), (s.text or "").strip()) for s in repo.findall("source")]
        chosen = next(((t, u) for pref in ("git", "mercurial", "rsync", "svn") for t, u in sources if t == pref and u), None)
        if not chosen:
            chosen = next(((t, u) for t, u in sources if t and u), None)
        if name and chosen:
            rows.append((name, desc, chosen[0], chosen[1]))
    return sorted(rows)


class MixStudioApp:
    def __init__(self, ctx: Context, spec: HostSpec, *, start_section: str | None = None) -> None:
        self.ctx = ctx
        self.spec = spec
        self.draft = HostDraft.load(ctx, spec)
        self.available_mixins = {
            name: info
            for name, info in sorted(mixin_lib.discover_mixins(ctx).items())
            if self.draft.host_arch in info.arches
        }
        self.mixin_details = {
            name: mix_ui.collect_mixin_details(ctx, info)
            for name, info in self.available_mixins.items()
        }
        self.installed_units = mix_ui._list_installed_system_units()
        self.orig_eff_services = set(self.draft.effective_services())
        self.registry_overlays = _load_overlay_registry()
        self.registry_map = {r[0]: r for r in self.registry_overlays}

        self.tab = 0
        self.drill_mixin: str | None = None
        self.saved_mixin_cursor = 0
        self.saved_mixin_scroll = 0
        self.open_find_on_start = False
        self.cursor = 0
        self.scroll = 0
        self.filter_text = ""
        self.filtering = False
        self.status_msg = "↑↓ Move · ←→/Tab Switch tabs · Space Toggle · Enter Open/Edit · s Save · q Quit"
        self.result_action: str = "quit"  # "quit" | "save" | "save_apply"

        if start_section:
            s = start_section.lower()
            if s in ("find", "search"):
                self.tab = 1
                self.open_find_on_start = True
            elif s in ("packages", "pkgs"):
                self.tab = 1
            elif s == "use":
                self.tab = 2
            elif s in ("services", "service"):
                self.tab = 3
            elif s in ("overlays", "overlay"):
                self.tab = 4
            elif start_section in self.available_mixins:
                self.tab = 0
                self.drill_mixin = start_section

    def _init_colors(self) -> None:
        curses.start_color()
        try:
            curses.use_default_colors()
            bg = -1
        except curses.error:
            bg = curses.COLOR_BLACK
        # 1=sakura/magenta, 2=mint/green, 3=gold/yellow, 4=coral/red, 5=cyan/star, 6=dim/white, 7=selected bar
        curses.init_pair(1, curses.COLOR_MAGENTA, bg)
        curses.init_pair(2, curses.COLOR_GREEN, bg)
        curses.init_pair(3, curses.COLOR_YELLOW, bg)
        curses.init_pair(4, curses.COLOR_RED, bg)
        curses.init_pair(5, curses.COLOR_CYAN, bg)
        curses.init_pair(6, curses.COLOR_WHITE, bg)
        curses.init_pair(7, curses.COLOR_BLACK, curses.COLOR_MAGENTA)

    def _safe_add(self, win, y: int, x: int, text: str, attr: int = 0) -> None:
        max_y, max_x = win.getmaxyx()
        if y < 0 or y >= max_y or x < 0 or x >= max_x:
            return
        avail = max_x - x - (1 if y == max_y - 1 else 0)
        if avail <= 0:
            return
        try:
            win.addstr(y, x, _clip(text, avail), attr)
        except curses.error:
            pass

    def _current_items(self) -> list[tuple[str, str, str, int]]:
        """Return list of (item_id, check_mark, label, color_pair_idx) for current view."""
        q = self.filter_text.lower()
        items: list[tuple[str, str, str, int]] = []

        if self.tab == 0 and self.drill_mixin:
            m = self.drill_mixin
            is_active = m in self.draft.mixins
            for p in self.mixin_details[m]["packages"]:
                if q and q not in p.lower():
                    continue
                if is_active:
                    if p in self.draft.excluded:
                        items.append((p, "[✖]", f"{p}  (excluded)", 4))
                    else:
                        items.append((p, "[✓]", p, 2))
                else:
                    if p in self.draft.added:
                        items.append((p, "[✓]", f"{p}  (picked)", 2))
                    else:
                        items.append((p, "[ ]", p, 6))
            return items

        if self.tab == 0:
            # Sort by initial active state so toggling Space flips [✓]/[ ] in place without jumping!
            ordered = sorted(
                self.available_mixins.items(),
                key=lambda kv: (kv[0] not in self.draft.orig_mixins, kv[1].tier, kv[0]),
            )
            for name, info in ordered:
                if q and q not in name.lower() and q not in info.summary.lower():
                    continue
                pkgs = self.mixin_details[name]["packages"]
                if name in self.draft.mixins:
                    excl_n = sum(1 for p in pkgs if p in self.draft.excluded)
                    note = f"{len(pkgs)} pkgs, -{excl_n} excl" if excl_n else f"{len(pkgs)} pkgs"
                    items.append((name, "[✓]", f"{name:<16} {note}", 2))
                else:
                    pick_n = sum(1 for p in pkgs if p in self.draft.added)
                    if pick_n:
                        items.append((name, "[◐]", f"{name:<16} {pick_n}/{len(pkgs)} picked", 3))
                    else:
                        items.append((name, "[ ]", f"{name:<16} {len(pkgs)} pkgs", 6))
            return items

        if self.tab == 1:
            # Pin initial host overrides in place so Space/d toggling is always reversible before saving!
            all_added = sorted(self.draft.orig_added | self.draft.added)
            for a in all_added:
                if q and q not in a.lower():
                    continue
                if a in self.draft.added:
                    extra = ""
                    if a in self.draft.picked_from:
                        extra = f"  (picked: {self.draft.picked_from[a]})"
                    elif a in self.draft.overlay_pkg_kw:
                        extra = f"  (::{self.draft.overlay_pkg_kw[a]})"
                    elif a not in self.draft.orig_added:
                        extra = "  (new)"
                    items.append((f"+:{a}", "[✓]", f"{a}{extra}", 2))
                else:
                    items.append((f"+:{a}", "[✖]", f"{a}  (will remove — Space to keep)", 4))
            all_excl = sorted(self.draft.orig_excluded | self.draft.excluded)
            for a in all_excl:
                if q and q not in a.lower():
                    continue
                if a in self.draft.excluded:
                    items.append((f"-:{a}", "[-]", f"{a}  (excluded from mixin)", 4))
                else:
                    items.append((f"-:{a}", "[✓]", f"{a}  (will restore — Space to exclude)", 2))
            return items

        if self.tab == 2:
            for atom in sorted(set(self.draft.orig_use) | set(self.draft.use_rules)):
                flags = self.draft.use_rules.get(atom)
                flags_str = " ".join(flags) if flags is not None else " ".join(self.draft.orig_use[atom])
                if q and q not in atom.lower() and q not in flags_str.lower():
                    continue
                if flags is None:
                    items.append((atom, "[✖]", f"{atom:<30} (will delete — Space to restore)", 4))
                else:
                    items.append((atom, "[✓]", f"{atom:<30} {flags_str}", 5))
            return items

        if self.tab == 3:
            eff = self.draft.effective_services()
            all_units = sorted(set(eff) | set(self.installed_units), key=lambda u: (u not in self.orig_eff_services, u))
            for u in all_units:
                if q and q not in u.lower():
                    continue
                if u in eff:
                    dis, origin = eff[u]
                    tag = f" ({origin})"
                    if dis:
                        items.append((u, "[✖]", f"{u:<34} disabled{tag}", 4))
                    else:
                        items.append((u, "[✓]", f"{u:<34} enabled{tag}", 2))
                else:
                    items.append((u, "[ ]", u, 6))
            return items

        # Tab 4: Overlays (pin initial host/shared overlays at top so Space toggles in place!)
        pinned = sorted(set(self.draft.orig_overlays) | self.draft.common_overlays)
        seen_ov: set[str] = set()
        for ov in pinned:
            seen_ov.add(ov)
            if q and q not in ov.lower():
                continue
            if ov in self.draft.overlays:
                items.append((ov, "[✓]", f"{ov:<20} (host)", 2))
            elif ov in self.draft.common_overlays:
                items.append((ov, "[✦]", f"{ov:<20} (shared)", 5))
            else:
                items.append((ov, "[ ]", f"{ov:<20} (removed)", 4))
        for ov in sorted(self.draft.overlays):
            if ov in seen_ov:
                continue
            seen_ov.add(ov)
            if q and q not in ov.lower():
                continue
            items.append((ov, "[✓]", f"{ov:<20} (host · new)", 2))
        for name, desc, _st, _su in self.registry_overlays:
            if name in seen_ov:
                continue
            if q and q not in name.lower() and q not in desc.lower():
                continue
            if name in self.draft.overlays:
                items.append((name, "[✓]", f"{name:<20} {desc}", 2))
            else:
                items.append((name, "[ ]", f"{name:<20} {desc}", 6))
        return items

    def _preview_lines(self, items: list[tuple[str, str, str, int]]) -> list[tuple[str, int]]:
        lines: list[tuple[str, int]] = []
        sel_id = items[self.cursor][0] if items and 0 <= self.cursor < len(items) else None

        if self.tab == 0 and self.drill_mixin:
            m = self.drill_mixin
            info = self.available_mixins[m]
            is_active = m in self.draft.mixins
            lines.append((f"✿ {m}  ({'active' if is_active else 'inactive'})", 1))
            lines.append((info.summary, 6))
            lines.append(("", 6))
            if sel_id:
                lines.append((f"Selected: {sel_id}", 5))
                if sel_id in self.draft.use_rules:
                    lines.append((f"Host USE: {' '.join(self.draft.use_rules[sel_id])}", 2))
                for rule in self.mixin_details[m]["package.use"]:
                    tok = rule.split()[0]
                    if tok == sel_id or tok.startswith(f"{sel_id}-"):
                        lines.append((f"Mixin USE: {rule}", 3))
                for rule in self.mixin_details[m]["package.accept_keywords"]:
                    tok = re.sub(r"^[<>=~]+", "", rule.split()[0]).split(":", 1)[0]
                    if tok == sel_id or re.match(rf"^{re.escape(sel_id)}-\d", tok):
                        lines.append((f"Mixin keyword: {rule}", 3))
            lines.append(("", 6))
            lines.append(("How to use:", 3))
            if is_active:
                lines.append(("  Space : exclude (-cat/pkg) or restore", 6))
            else:
                lines.append(("  Space : cherry-pick (+ matching USE/kw)", 6))
            lines.append(("  Enter : edit USE flags for this pkg", 6))
            lines.append(("  t     : toggle entire mixin on/off", 6))
            lines.append(("  ←/Esc : back to Mixins list", 6))
            return lines

        if self.tab == 0 and sel_id and sel_id in self.available_mixins:
            info = self.available_mixins[sel_id]
            det = self.mixin_details[sel_id]
            is_active = sel_id in self.draft.mixins
            ov = ", ".join(info.overlays) if info.overlays else "::gentoo (pure)"
            lines.append((f"✿ {info.name}  [{info.tier} · {info.source}]", 1))
            lines.append((info.summary, 6))
            lines.append((f"Arches: {', '.join(info.arches)}   Overlays: {ov}", 5))
            lines.append(("", 6))
            lines.append((f"Packages ({len(det['packages'])}):", 1))
            for p in det["packages"][:18]:
                if is_active and p in self.draft.excluded:
                    lines.append((f"  ✖ {p} (excluded)", 4))
                elif not is_active and p in self.draft.added:
                    lines.append((f"  ✦ {p} (picked)", 2))
                else:
                    lines.append((f"  • {p}", 6))
            if len(det["packages"]) > 18:
                lines.append((f"  … (+{len(det['packages']) - 18} more)", 6))
            if det["services"]:
                lines.append(("", 6))
                lines.append((f"Services: {', '.join(det['services'][:4])}", 5))
            if det["etc"]:
                lines.append((f"Managed /etc: {len(det['etc'])} file(s)", 5))
            lines.append(("", 6))
            lines.append(("Tip: Press Enter to pick/exclude single packages!", 3))
            return lines

        if self.tab == 1:
            inh = self.draft.active_inherited_pkgs()
            eff_count = len((set(inh) - self.draft.excluded) | self.draft.added)
            lines.append((f"✿ Host Package Overrides ({self.draft.host})", 1))
            lines.append((f"Effective @profile pkgs: ~{eff_count}", 5))
            lines.append((f"Host added: {len(self.draft.added)}  ·  Excluded: {len(self.draft.excluded)}", 6))
            if sel_id and ":" in sel_id:
                sign, atom = sel_id.split(":", 1)
                lines.append(("", 6))
                lines.append((f"Selected: {atom}", 5))
                if sign == "+":
                    state = "kept (host package)" if atom in self.draft.added else "marked for removal"
                    lines.append((f"Status:   {state}", 2 if atom in self.draft.added else 4))
                    if atom in self.draft.picked_from:
                        lines.append((f"Source:   cherry-picked from '{self.draft.picked_from[atom]}'", 3))
                    elif atom in self.draft.overlay_pkg_kw:
                        lines.append((f"Overlay:  ::{self.draft.overlay_pkg_kw[atom]} (single-pkg keyword)", 3))
                else:
                    state = "excluded (-cat/pkg)" if atom in self.draft.excluded else "will restore to mixin"
                    lines.append((f"Status:   {state}", 4 if atom in self.draft.excluded else 2))
                if atom in self.draft.use_rules:
                    lines.append((f"Host USE: {' '.join(self.draft.use_rules[atom])}", 2))
            lines.append(("", 6))
            lines.append(("Actions:", 3))
            lines.append(("  a     : search Portage (eix) & add any pkg", 6))
            lines.append(("  Enter : edit USE flags for selected pkg", 6))
            lines.append(("  Space : toggle keep / remove (reversible)", 6))
            return lines

        if self.tab == 2:
            lines.append((f"✿ Host package.use ({self.draft.host})", 1))
            lines.append(("Declarative per-package USE flags.", 6))
            lines.append(("Automatically validated for lint --strict.", 6))
            lines.append(("", 6))
            if sel_id and sel_id in self.draft.use_rules:
                lines.append((f"Atom:  {sel_id}", 5))
                lines.append((f"Flags: {' '.join(self.draft.use_rules[sel_id])}", 2))
                lines.append(("", 6))
            lines.append(("Actions:", 3))
            lines.append(("  a     : add new package.use rule", 6))
            lines.append(("  Enter : edit flags on selected rule", 6))
            lines.append(("  d     : delete selected rule", 6))
            return lines

        if self.tab == 3:
            lines.append((f"✿ Systemd Services ({self.draft.host})", 1))
            lines.append(("Toggle system units enabled or -disabled.", 6))
            lines.append(("", 6))
            if sel_id:
                eff = self.draft.effective_services()
                if sel_id in eff:
                    dis, orig = eff[sel_id]
                    lines.append((f"Unit:   {sel_id}", 5))
                    lines.append((f"State:  {'disabled (-)' if dis else 'enabled'} (from {orig})", 4 if dis else 2))
                else:
                    lines.append((f"Unit:   {sel_id}", 5))
                    lines.append(("State:  unmanaged", 6))
                lines.append(("", 6))
            lines.append(("Actions:", 3))
            lines.append(("  Space : toggle enable / disable", 6))
            lines.append(("  x     : force-disable (-unit)", 6))
            lines.append(("  d     : clear host override", 6))
            return lines

        # Tab 4: Overlays
        lines.append((f"✿ Third-Party Overlays ({self.draft.host})", 1))
        if sel_id:
            lines.append((f"Overlay: {sel_id}", 5))
            if sel_id in self.draft.overlays:
                lines.append((f"URI: {self.draft.overlays[sel_id][1]}", 2))
                lines.append(("Status: declared in host repos.conf", 2))
            elif sel_id in self.draft.common_overlays:
                lines.append(("Status: shared (hosts/common or eselect)", 5))
            elif sel_id in self.registry_map:
                _, desc, stype, suri = self.registry_map[sel_id]
                lines.append((f"Sync: {stype} · {suri}", 6))
                if desc:
                    lines.append((desc, 6))
        lines.append(("", 6))
        lines.append(("Actions:", 3))
        lines.append(("  Space : declare / remove official overlay", 6))
        lines.append(("  a     : add custom overlay by Git URL", 6))
        return lines

    def _footer_hint(self) -> str:
        if self.filtering:
            return " Type to filter · Enter: done · Esc: clear filter"
        if self.tab == 0 and self.drill_mixin:
            return " ↑↓ Move · Space Pick/Exclude · Enter Edit USE · t Toggle mixin · ←/Esc Back · s Save · q Quit"
        if self.tab == 0:
            return " ↑↓ Move · Space Toggle · Enter Open pkgs · ←→/Tab Tabs · / Filter · s Save · q Quit"
        if self.tab == 1:
            return " ↑↓ Move · a Add/Search pkg · Enter Edit USE · Space Keep/Remove · ←→/Tab Tabs · s Save · q Quit"
        if self.tab == 2:
            return " ↑↓ Move · a Add rule · Enter Edit flags · Space/d Delete/Undo · ←→/Tab Tabs · s Save · q Quit"
        if self.tab == 3:
            return " ↑↓ Move · Space Toggle · x Force-disable · d Clear override · ←→/Tab Tabs · s Save · q Quit"
        return " ↑↓ Move · Space Toggle overlay · a Custom Git URL · ←→/Tab Tabs · / Filter · s Save · q Quit"

    def _draw(self, stdscr, items: list[tuple[str, str, str, int]]) -> None:
        stdscr.erase()
        rows, cols = stdscr.getmaxyx()
        if rows < 10 or cols < 44:
            self._safe_add(stdscr, 0, 0, "Terminal too small — resize to at least 44x10 (press q to quit)", curses.color_pair(3))
            stdscr.refresh()
            return

        # Clamp cursor & scroll
        if items:
            self.cursor = max(0, min(self.cursor, len(items) - 1))
        else:
            self.cursor = 0
            self.scroll = 0

        # Row 0: Title bar + pending counter
        pending = len(self.draft.diff_lines())
        title = f" ✿ {self.ctx.brand} Mix Studio · {self.draft.host} ({self.draft.host_arch})"
        badge = f" ● {pending} unsaved " if pending else " ✦ saved "
        self._safe_add(stdscr, 0, 0, title, curses.color_pair(1) | curses.A_BOLD)
        bx = max(len(title) + 1, cols - len(badge) - 1)
        self._safe_add(stdscr, 0, bx, badge, (curses.color_pair(3) if pending else curses.color_pair(2)) | curses.A_BOLD)

        # Row 1: Tab bar
        tx = 1
        for i, label in enumerate(TABS):
            tag = f"[{i + 1} {label}]" if i == self.tab else f" {i + 1} {label} "
            attr = (curses.color_pair(7) | curses.A_BOLD) if i == self.tab else curses.color_pair(6)
            self._safe_add(stdscr, 1, tx, tag, attr)
            tx += len(tag) + 2

        # Row 2: Divider
        self._safe_add(stdscr, 2, 0, "─" * cols, curses.color_pair(1))

        # Row 3: Breadcrumb / filter bar
        if self.tab == 0 and self.drill_mixin:
            hdr = f" Mixins › {self.drill_mixin} ({len(items)} pkgs)"
        else:
            hdr = f" {TABS[self.tab]} ({len(items)})"
        if self.filtering or self.filter_text:
            hdr += f"   / {self.filter_text}{'▏' if self.filtering else ''}"
        self._safe_add(stdscr, 3, 0, hdr, curses.color_pair(5) | curses.A_BOLD)

        # Body geometry (rows 4 .. rows-3)
        body_top = 4
        body_h = max(1, rows - 6)
        show_preview = cols >= 78
        left_w = int(cols * 0.52) if show_preview else cols
        right_x = left_w + 1
        right_w = max(0, cols - right_x - 1)

        if self.cursor < self.scroll:
            self.scroll = self.cursor
        elif self.cursor >= self.scroll + body_h:
            self.scroll = self.cursor - body_h + 1

        # Left pane: list
        if not items:
            empty_hint = "  (No matches — press Esc to clear filter)" if self.filter_text else (
                "  (No host overrides yet — press 'a' to search & add packages!)" if self.tab == 1 else
                "  (No USE rules yet — press 'a' to add one!)" if self.tab == 2 else
                "  (Empty)"
            )
            self._safe_add(stdscr, body_top + 1, 1, empty_hint, curses.color_pair(3))
        else:
            for row_i in range(body_h):
                idx = self.scroll + row_i
                if idx >= len(items):
                    break
                _, mark, text, cpair = items[idx]
                is_sel = idx == self.cursor
                line = f"{'▸' if is_sel else ' '} {mark} {text}"
                attr = (curses.color_pair(7) | curses.A_BOLD) if is_sel else curses.color_pair(cpair)
                self._safe_add(stdscr, body_top + row_i, 0, _pad(line, left_w - (1 if show_preview else 0)), attr)

        # Vertical separator & right preview pane
        if show_preview:
            for row_i in range(body_h):
                self._safe_add(stdscr, body_top + row_i, left_w, "│", curses.color_pair(1))
            plines = self._preview_lines(items)
            for row_i, (pline, cpair) in enumerate(plines[:body_h]):
                attr = curses.color_pair(cpair) | (curses.A_BOLD if row_i == 0 else 0)
                self._safe_add(stdscr, body_top + row_i, right_x + 1, _clip(pline, right_w), attr)

        # Row rows-2: Status message bar
        self._safe_add(stdscr, rows - 2, 0, _pad(f" ✧ {self.status_msg}", cols), curses.color_pair(3))

        # Row rows-1: Key hint footer
        self._safe_add(stdscr, rows - 1, 0, _pad(self._footer_hint(), cols), curses.color_pair(1) | curses.A_REVERSE)
        stdscr.refresh()

    def _prompt_text(self, stdscr, title: str, prompt: str, initial: str = "") -> str | None:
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
                self._safe_add(win, 1, 2, title, curses.color_pair(1) | curses.A_BOLD)
                self._safe_add(win, 2, 2, prompt, curses.color_pair(6))
                val = "".join(buf)
                shown = val[-(bw - 6) :] if len(val) > bw - 6 else val
                self._safe_add(win, 3, 2, f"> {shown}", curses.color_pair(5) | curses.A_BOLD)
                self._safe_add(win, 4, 2, "Enter: confirm · Esc: cancel", curses.color_pair(3))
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

    def _search_and_add_package_modal(self, stdscr) -> None:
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

        while True:
            if len(query) >= 2 and query != last_q:
                results = mix_ui.search_packages(self.ctx, query.split("::", 1)[0], limit=60)
                sel = 0
                last_q = query
                msg = f"{len(results)} match(es) — ↑↓ select · Enter add · Tab add ::overlay · Esc close"
            elif len(query) < 2:
                results = []
                last_q = query

            win = curses.newwin(bh, bw, by, bx)
            win.keypad(True)
            win.box()
            self._safe_add(win, 1, 2, "✿ Search & Add Portage Package (live eix)", curses.color_pair(1) | curses.A_BOLD)
            self._safe_add(win, 2, 2, f"Search: {query}▏", curses.color_pair(5) | curses.A_BOLD)
            self._safe_add(win, 3, 1, "─" * (bw - 2), curses.color_pair(1))

            list_h = max(1, bh - 6)
            start = max(0, sel - list_h + 1)
            inh = self.draft.active_inherited_pkgs()
            for i in range(list_h):
                idx = start + i
                if idx >= len(results):
                    break
                atom, desc = results[idx]
                is_cur = idx == sel
                mark = "[✓]" if (atom in self.draft.added or (atom in inh and atom not in self.draft.excluded)) else "[ ]"
                line = f"{'▸' if is_cur else ' '} {mark} {atom:<28} {desc}"
                attr = (curses.color_pair(7) | curses.A_BOLD) if is_cur else (curses.color_pair(2) if mark == "[✓]" else curses.color_pair(6))
                self._safe_add(win, 4 + i, 2, _pad(line, bw - 4), attr)

            self._safe_add(win, bh - 2, 2, _clip(msg, bw - 4), curses.color_pair(3))
            win.refresh()

            ch = win.get_wch()
            if ch == "\x1b":
                return
            if ch == curses.KEY_UP:
                sel = max(0, sel - 1)
            elif ch == curses.KEY_DOWN:
                sel = min(max(0, len(results) - 1), sel + 1)
            elif ch in ("\n", "\r", curses.KEY_ENTER):
                if "::" in query and "/" in query:
                    ok, info = self.draft.add_host_package(query)
                    self.status_msg = info
                    msg = f"{'✦' if ok else '✖'} {info}  (add more or Esc to close)"
                elif results and 0 <= sel < len(results):
                    atom = results[sel][0]
                    ok, info = self.draft.add_host_package(atom)
                    self.status_msg = info
                    msg = f"{'✦' if ok else '✖'} {info}  (add more or Esc to close)"
                elif "/" in query:
                    ok, info = self.draft.add_host_package(query)
                    self.status_msg = info
                    msg = f"{'✦' if ok else '✖'} {info}"
            elif ch == "\t":  # Tab: add selected package with ::overlay
                if results and 0 <= sel < len(results):
                    atom = results[sel][0]
                    ov = self._prompt_text(stdscr, f"Overlay for {atom}", "Overlay name (e.g. guru, locez):")
                    if ov:
                        ok, info = self.draft.add_host_package(f"{atom}::{ov}")
                        self.status_msg = info
                        msg = f"{'✦' if ok else '✖'} {info}"
            elif ch in ("\x7f", "\b", curses.KEY_BACKSPACE):
                query = query[:-1]
            elif isinstance(ch, str) and ch.isprintable():
                query += ch

    def _review_save_modal(self, stdscr) -> str:
        """Show exact pending diff and let user pick Save / Save & Apply / Cancel."""
        ops = self.draft.diff_lines()
        if not ops:
            self.status_msg = "Nothing to save — no pending changes."
            return "cancel"

        rows, cols = stdscr.getmaxyx()
        bw = min(cols - 4, 82)
        bh = min(rows - 4, max(10, len(ops) + 7))
        by = max(1, (rows - bh) // 2)
        bx = max(1, (cols - bw) // 2)
        win = curses.newwin(bh, bw, by, bx)
        win.keypad(True)
        win.box()

        self._safe_add(win, 1, 2, f"✿ Review {len(ops)} Pending Change(s) for {self.draft.host}", curses.color_pair(1) | curses.A_BOLD)
        self._safe_add(win, 2, 1, "─" * (bw - 2), curses.color_pair(1))
        list_h = max(1, bh - 6)
        for i, (tag, desc) in enumerate(ops[:list_h]):
            cp = 2 if tag == "+" else (4 if tag == "-" else 3)
            self._safe_add(win, 3 + i, 2, f" {tag} {desc}", curses.color_pair(cp))
        if len(ops) > list_h:
            self._safe_add(win, 3 + list_h - 1, 2, f" … (+{len(ops) - list_h + 1} more)", curses.color_pair(3))
        self._safe_add(win, bh - 3, 1, "─" * (bw - 2), curses.color_pair(1))
        self._safe_add(win, bh - 2, 2, " [Enter/s] Save to repo   [a] Save & Apply now   [Esc] Back ", curses.color_pair(5) | curses.A_BOLD)
        win.refresh()

        while True:
            ch = win.get_wch()
            if ch in ("\n", "\r", curses.KEY_ENTER, "s", "S"):
                return "save"
            if ch in ("a", "A"):
                return "save_apply"
            if ch in ("\x1b", "c", "C", "q", "Q"):
                return "cancel"

    def _confirm_quit_modal(self, stdscr) -> str:
        ops = self.draft.diff_lines()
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
        self._safe_add(win, 1, 2, f"You have {len(ops)} unsaved change(s)!", curses.color_pair(3) | curses.A_BOLD)
        self._safe_add(win, 3, 2, " [s] Review & Save   [d] Discard & Quit   [Esc] Cancel", curses.color_pair(5))
        win.refresh()
        while True:
            ch = win.get_wch()
            if ch in ("s", "S"):
                return "save"
            if ch in ("d", "D", "y", "Y"):
                return "discard"
            if ch in ("\x1b", "c", "C", "n", "N"):
                return "cancel"

    def _edit_use_flow(self, stdscr, atom: str) -> None:
        cur = " ".join(self.draft.use_rules.get(atom, []))
        val = self._prompt_text(stdscr, f"USE flags for {atom}", "Space-separated flags (e.g. 'vaapi -dvd'):", initial=cur)
        if val is None:
            return
        if not val:
            self.status_msg = self.draft.remove_use_rule(atom)
            return
        _, msg = self.draft.set_use_flags(atom, val)
        self.status_msg = msg

    def run(self, stdscr) -> str:
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        stdscr.keypad(True)
        self._init_colors()
        if self.open_find_on_start:
            self.open_find_on_start = False
            self._draw(stdscr, self._current_items())
            self._search_and_add_package_modal(stdscr)

        while True:
            items = self._current_items()
            self._draw(stdscr, items)
            ch = stdscr.get_wch()

            if ch == curses.KEY_RESIZE:
                continue

            # Inline filter typing mode
            if self.filtering:
                if ch in ("\n", "\r", curses.KEY_ENTER):
                    self.filtering = False
                elif ch == "\x1b":
                    self.filtering = False
                    self.filter_text = ""
                    self.cursor = 0
                elif ch in ("\x7f", "\b", curses.KEY_BACKSPACE):
                    self.filter_text = self.filter_text[:-1]
                    self.cursor = 0
                elif isinstance(ch, str) and ch.isprintable():
                    self.filter_text += ch
                    self.cursor = 0
                continue

            # Navigation
            if ch in (curses.KEY_UP, "k"):
                self.cursor = max(0, self.cursor - 1)
                continue
            if ch in (curses.KEY_DOWN, "j"):
                self.cursor = min(max(0, len(items) - 1), self.cursor + 1)
                continue
            if ch == curses.KEY_PPAGE:
                self.cursor = max(0, self.cursor - 10)
                continue
            if ch == curses.KEY_NPAGE:
                self.cursor = min(max(0, len(items) - 1), self.cursor + 10)
                continue
            if ch in (curses.KEY_HOME, "g"):
                self.cursor = 0
                continue
            if ch in (curses.KEY_END, "G"):
                self.cursor = max(0, len(items) - 1)
                continue

            # Filter trigger
            if ch == "/":
                self.filtering = True
                continue

            # Tab switching (1-5, Tab/Shift-Tab, and ←/→ at top level)
            if ch in ("1", "2", "3", "4", "5"):
                self.tab = int(ch) - 1
                self.drill_mixin = None
                self.filter_text = ""
                self.cursor = 0
                self.scroll = 0
                continue
            if ch == "\t" or (ch in (curses.KEY_RIGHT, "l") and not self.drill_mixin):
                self.tab = (self.tab + 1) % len(TABS)
                self.drill_mixin = None
                self.filter_text = ""
                self.cursor = 0
                self.scroll = 0
                continue
            if ch == curses.KEY_BTAB or (ch in (curses.KEY_LEFT, "h") and not self.drill_mixin):
                self.tab = (self.tab - 1) % len(TABS)
                self.drill_mixin = None
                self.filter_text = ""
                self.cursor = 0
                self.scroll = 0
                continue

            # Esc / Back (from drill-down or clear filter)
            if ch in ("\x1b", curses.KEY_LEFT, "h", curses.KEY_BACKSPACE, "\x7f"):
                if self.filter_text:
                    self.filter_text = ""
                    self.cursor = 0
                elif self.tab == 0 and self.drill_mixin:
                    self.drill_mixin = None
                    self.cursor = self.saved_mixin_cursor
                    self.scroll = self.saved_mixin_scroll
                    self.status_msg = "Back to Mixins"
                elif ch == "\x1b":
                    ans = self._confirm_quit_modal(stdscr)
                    if ans == "discard":
                        return "quit"
                    if ans == "save":
                        res = self._review_save_modal(stdscr)
                        if res in ("save", "save_apply"):
                            return res
                continue

            # Save & Quit
            if ch in ("s", "S"):
                res = self._review_save_modal(stdscr)
                if res in ("save", "save_apply"):
                    return res
                continue
            if ch in ("q", "Q"):
                ans = self._confirm_quit_modal(stdscr)
                if ans == "discard":
                    return "quit"
                if ans == "save":
                    res = self._review_save_modal(stdscr)
                    if res in ("save", "save_apply"):
                        return res
                continue

            sel_id = items[self.cursor][0] if items and 0 <= self.cursor < len(items) else None

            # Universal contract across all tabs:
            #   Space = toggle checkbox in place (reversible!)
            #   Enter = open / edit (NEVER silently deletes!)
            #   a     = add new
            #   d     = delete / clear override
            if self.tab == 0 and self.drill_mixin:
                if ch == " " and sel_id:
                    self.status_msg = self.draft.toggle_mixin_package(self.drill_mixin, sel_id)
                elif ch in ("\n", "\r", curses.KEY_ENTER, "u", "U") and sel_id:
                    self._edit_use_flow(stdscr, sel_id)
                elif ch in ("t", "T"):
                    self.status_msg = self.draft.toggle_mixin(self.drill_mixin)
                continue

            if self.tab == 0:
                if ch == " " and sel_id:
                    self.status_msg = self.draft.toggle_mixin(sel_id)
                elif ch in ("\n", "\r", curses.KEY_ENTER) and sel_id:
                    if not self.mixin_details[sel_id]["packages"]:
                        self.status_msg = f"'{sel_id}' has no packages (USE/services/etc only) — press Space to toggle"
                    else:
                        self.saved_mixin_cursor = self.cursor
                        self.saved_mixin_scroll = self.scroll
                        self.drill_mixin = sel_id
                        self.filter_text = ""
                        self.cursor = 0
                        self.scroll = 0
                        self.status_msg = f"Customizing '{sel_id}' — Space to pick/exclude, Enter to edit USE"
                continue

            if self.tab == 1:
                if ch in ("a", "A"):
                    self._search_and_add_package_modal(stdscr)
                elif ch in ("\n", "\r", curses.KEY_ENTER, "u", "U") and sel_id:
                    self._edit_use_flow(stdscr, sel_id.split(":", 1)[1])
                elif ch in (" ", "d", "D") and sel_id:
                    sign, atom = sel_id.split(":", 1)
                    if sign == "+":
                        if atom in self.draft.added:
                            self.status_msg = self.draft.remove_or_restore_host_override(atom, is_excluded=False)
                        else:
                            self.draft.added.add(atom)
                            self.status_msg = f"Kept host package '{atom}' (draft)"
                    else:
                        if atom in self.draft.excluded:
                            self.status_msg = self.draft.remove_or_restore_host_override(atom, is_excluded=True)
                        else:
                            self.draft.excluded.add(atom)
                            self.status_msg = f"Re-excluded '-{atom}' (draft)"
                continue

            if self.tab == 2:
                if ch in ("a", "A"):
                    atom = self._prompt_text(stdscr, "Add package.use rule", "Package atom (e.g. media-video/mpv):")
                    if atom:
                        self._edit_use_flow(stdscr, atom)
                elif ch in ("\n", "\r", curses.KEY_ENTER) and sel_id:
                    self._edit_use_flow(stdscr, sel_id)
                elif ch in (" ", "d", "D") and sel_id:
                    if sel_id in self.draft.use_rules:
                        self.status_msg = self.draft.remove_use_rule(sel_id)
                    elif sel_id in self.draft.orig_use:
                        self.draft.use_rules[sel_id] = list(self.draft.orig_use[sel_id])
                        self.status_msg = f"Restored USE rule for '{sel_id}' (draft)"
                continue

            if self.tab == 3:
                if ch == " " and sel_id:
                    self.status_msg = self.draft.toggle_service(sel_id)
                elif ch in ("x", "X") and sel_id:
                    self.status_msg = self.draft.disable_service(sel_id)
                elif ch in ("d", "D") and sel_id:
                    self.status_msg = self.draft.clear_service_override(sel_id)
                continue

            if self.tab == 4:
                if ch in ("a", "A"):
                    name = self._prompt_text(stdscr, "Add Custom Overlay", "Overlay name (e.g. my-overlay):")
                    if name:
                        uri = self._prompt_text(stdscr, f"Git URI for '{name}'", "Git URL (or leave blank to look up Gentoo XML):")
                        if uri is not None:
                            if uri:
                                _, self.status_msg = self.draft.add_overlay(name, "git", uri)
                            else:
                                found = mix.lookup_gentoo_overlay(name)
                                if found:
                                    _, self.status_msg = self.draft.add_overlay(name, found[0], found[1])
                                else:
                                    self.status_msg = f"Overlay '{name}' not found in Gentoo registry — provide Git URL"
                elif ch == " " and sel_id:
                    self.status_msg = self.draft.toggle_overlay(sel_id, self.registry_map)
                elif ch in ("d", "D") and sel_id:
                    self.status_msg = self.draft.remove_overlay(sel_id)
                continue


def launch_mix_tui(
    ctx: Context,
    spec: HostSpec,
    *,
    section: str | None = None,
    with_overlays: bool = False,
    apply: bool = False,
    yes: bool = False,
) -> None:
    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass
    os.environ.setdefault("ESCDELAY", "25")

    app = MixStudioApp(ctx, spec, start_section=section)
    action = curses.wrapper(app.run)

    if action == "quit":
        ui.info("Exited Mix Studio — no files were modified.")
        return

    ui.banner(f"✿ {ctx.brand} · Mix Studio Saved ✦ host: {spec.host}")
    res = app.draft.commit(ctx, spec, with_overlays=with_overlays)

    should_apply = apply or (action == "save_apply")
    if should_apply:
        spec = system.resolve_host(ctx, spec.host)
        if res["changed_portage"]:
            portage.apply_portage(ctx, spec, dry_run=False)
            if res["new_overlays"]:
                mix._sync_overlays(list(res["new_overlays"]))  # type: ignore[arg-type]
            if res["did_add_or_use"]:
                packages.run_weave(ctx, spec, scope="profile", sync=False, yes=yes, dry_run=False)
            if res["did_remove"]:
                packages.run_prune(ctx, spec, dry_run=False)
        if res["changed_services"]:
            layers.ServicesLayer().reconcile(ctx, spec, dry_run=False, explicit=True)
    else:
        print()
        cmds: list[str] = []
        if res["changed_portage"]:
            cmds.append(f"{ctx.prog} bloom portage")
            if res["did_add_or_use"]:
                cmds.append(f"{ctx.prog} weave")
            if res["did_remove"]:
                cmds.append(f"{ctx.prog} prune")
        if res["changed_services"]:
            cmds.append(f"{ctx.prog} bloom services")
        if cmds:
            ui.info(f"Next: run '{' && '.join(cmds)}'")
