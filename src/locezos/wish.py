"""Poetic interactive curses TUI setup wizard (`locezos wish`) for declarative host creation."""

from __future__ import annotations

import contextlib
import curses
from dataclasses import dataclass, field
import locale
import os
from pathlib import Path
import re
import shutil
import socket
import sys
import tomllib
from types import SimpleNamespace
import unicodedata

from . import config, grimoire, hardware, init_host, mix_ops, mixins as mixin_lib, system, ui
from .context import Context

STEPS = ("Host & Hardware", "Garden & Preset", "System & Identity", "Preview & Cast")
STEP_MOTIFS = ("Resonance", "Petals", "Identity", "Starlight")
MIRRORS, SHELLS, SUDO_MODES = tuple(config.BINHOST_MIRRORS), ("/usr/bin/fish", "/bin/bash", "/bin/zsh"), ("wheel", "nopasswd", "none")
USER_NAME_RE, TIMEZONE_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}\Z"), re.compile(r"^[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*\Z")
LOCALE_RE, KEYMAP_RE, SHELL_RE = re.compile(r"^[A-Za-z0-9_.@-]+\Z"), re.compile(r"^[A-Za-z0-9_.-]+\Z"), re.compile(r"^/[A-Za-z0-9_./+-]+\Z")
SSH_PUBKEY_RE = re.compile(r"^(?:ssh-(?:ed25519|rsa)|ecdsa-sha2-nistp(?:256|384|521)|sk-ssh-ed25519@openssh\.com) [A-Za-z0-9+/=]+(?:[ \t]+[^\r\n\x00]*)?\Z")
GITHUB_KEY_RE = re.compile(r"^github:[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?\Z")
_CTRL_TRANS, _TIER_ORDER = str.maketrans("\n\r\t", "   "), {"core": 0, "desktop": 1, "extra": 2, "garden": 3}
_ENTER, _BS = ("\n", "\r", curses.KEY_ENTER), ("\x7f", "\b", curses.KEY_BACKSPACE)
_CYCLES = {"mirror": (MIRRORS, "Mirror"), "user_shell": (SHELLS, "User shell"), "sudo_mode": (SUDO_MODES, "Sudo mode")}

def _fit(text: str, max_cols: int) -> tuple[str, int]:
    if max_cols <= 0:
        return "", 0
    out, w, eaw = [], 0, unicodedata.east_asian_width
    for ch in text.translate(_CTRL_TRANS):
        if w + (cw := 2 if eaw(ch) in ("W", "F") else 1) > max_cols:
            while max_cols >= 2 and out and w + 1 > max_cols:
                w -= 2 if eaw(out.pop()) in ("W", "F") else 1
            return ("".join(out) + "…", w + 1) if max_cols >= 2 else ("".join(out), w)
        out.append(ch)
        w += cw
    return "".join(out), w
def clip(text: str, max_cols: int) -> str:
    return _fit(text, max_cols)[0]
def pad(text: str, cols: int) -> str:
    s, w = _fit(text, cols)
    return s + (" " * (cols - w)) if cols > w else s
def validate_ssh_key(val: str) -> bool:
    return not any(c in val for c in "\n\r\x00") and bool(SSH_PUBKEY_RE.match(val) or GITHUB_KEY_RE.match(val))
def detect_timezone(tz_file: Path = Path("/etc/timezone"), localtime: Path = Path("/etc/localtime")) -> str:
    cands: list[str] = []
    with contextlib.suppress(OSError):
        if tz_file.is_file():
            cands.append(tz_file.read_text(encoding="utf-8", errors="replace").strip())
    with contextlib.suppress(OSError, RuntimeError):
        if localtime.is_symlink() and "zoneinfo/" in (tgt := str(localtime.resolve())):
            cands.append(tgt.split("zoneinfo/", 1)[1].strip("/"))
    return next((c for c in cands if c and ".." not in c and TIMEZONE_RE.match(c)), "UTC")
def detect_ssh_pubkey(*, home: Path | None = None, check_agent: bool = True) -> str:
    if check_agent and shutil.which("ssh-add") and (cp := system.run(["ssh-add", "-L"], check=False, capture=True)).returncode == 0:
        if hit := next((s for ln in cp.stdout.splitlines() if SSH_PUBKEY_RE.match(s := ln.strip())), ""):
            return hit
    ssh_dir = (home or Path.home()) / ".ssh"
    return next((e for fn in ("id_ed25519.pub", "id_ecdsa.pub", "id_rsa.pub") for e in config.read_entries(ssh_dir / fn) if SSH_PUBKEY_RE.match(e)), "")

def _check_field(key: str, raw: object, *, strict: bool = False) -> tuple[bool, object, str]:
    if key == "ssh_port":
        ok = not isinstance(raw, bool) and (not strict or isinstance(raw, int)) and config.validate_port_spec(v := str(raw).strip()) and "-" not in v
        return (True, int(v), f"SSH port set to {v}") if ok else (False, raw, f"Invalid SSH port '{raw}' (expected 1-65535)")
    if not isinstance(raw, str):
        return False, raw, f"Invalid {key} '{raw}'"
    val = raw if strict else raw.strip()
    preds = {
        "host_name": bool(val) and val != "common" and bool(config.HOST_NAME_RE.match(val)),
        "timezone": bool(val) and ".." not in val and bool(TIMEZONE_RE.match(val)),
        "locale": bool(val) and bool(LOCALE_RE.match(val)), "keymap": bool(val) and bool(KEYMAP_RE.match(val)),
        "username": not val or (val != "root" and bool(USER_NAME_RE.match(val))),
        "user_shell": bool(val) and bool(SHELL_RE.match(val)) and not val.endswith("/") and ".." not in val.split("/"), "sudo_mode": val in SUDO_MODES, "ssh_pubkey": not val or validate_ssh_key(val),
    }
    return (False, raw, f"Unknown field '{key}'") if key not in preds else ((True, val, f"{key.replace('_', ' ').title()} updated") if preds[key] else (False, raw, f"Invalid {key.replace('_', ' ')} '{val}'"))

@dataclass
class WishDraft:
    """Pure, TTY-independent wizard state model for `locezos wish`."""
    host_name: str
    arch: str
    portable: bool
    mirror: str
    preset: str
    mixins: list[str] = field(default_factory=list)
    timezone: str = "UTC"
    locale: str = "en_US.UTF-8"
    keymap: str = "us"
    username: str = ""
    user_shell: str = "/usr/bin/fish"
    sudo_mode: str = "wheel"
    ssh_pubkey: str = ""
    ssh_port: int = 22
    with_overlays: bool = False
    classic: bool = False
    trim: bool = True
    btrfs_snapshots: str = "auto"
    hw: hardware.HardwareProfile | None = None
    native_arch: str = "amd64"
    presets: dict[str, tuple[str, ...]] = field(default_factory=dict)
    preset_summaries: dict[str, str] = field(default_factory=dict)
    available_mixins: dict[str, mixin_lib.MixinInfo] = field(default_factory=dict)

    @classmethod
    def create(cls, ctx: Context, *, host_name: str | None = None, preset: str | None = None, arch: str = "auto", portable: bool = False, mirror: str = "official", probe: bool = True, detect_env: bool = True, classic: bool = False) -> WishDraft:
        presets, summaries = config.load_presets(ctx.framework_root, ctx.garden_root)
        available, (res_arch, is_native) = mixin_lib.discover_mixins(ctx), system.detect_arch(arch)
        native_arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(os.uname().machine, res_arch)
        use_portable = portable or not is_native
        hw = hardware.probe_hardware(res_arch) if (probe and not use_portable) else None
        raw_hn = host_name if host_name is not None else socket.gethostname()
        hn = raw_hn if (host_name is not None or (raw_hn != "common" and config.HOST_NAME_RE.match(raw_hn))) else "gentoo-host"
        chosen = preset if preset is not None else ("server" if "server" in presets else next(iter(presets), "minimal"))
        return cls(hn, res_arch, use_portable, mirror, chosen, list(presets.get(chosen, ())), detect_timezone() if detect_env else "UTC", ssh_pubkey=detect_ssh_pubkey() if detect_env else "", classic=classic, hw=hw, native_arch=native_arch, presets=presets, preset_summaries=summaries, available_mixins=available)
    def compatible_mixins(self) -> list[mixin_lib.MixinInfo]:
        return sorted((m for m in self.available_mixins.values() if self.arch in m.arches), key=lambda m: (_TIER_ORDER.get(m.tier, 9), m.name))
    def selected_mixins(self) -> list[str]:
        return [m for m in dict.fromkeys(self.mixins) if m in self.available_mixins and self.arch in self.available_mixins[m].arches]
    def has_custom_mixins(self) -> bool:
        return set(self.selected_mixins()) != set(self.presets.get(self.preset, ()))
    def cycle(self, attr: str) -> str:
        choices, label = _CYCLES[attr]
        nxt = choices[(choices.index(cur) + 1) % len(choices)] if (cur := getattr(self, attr)) in choices else choices[0]
        setattr(self, attr, nxt)
        return f"{label} set to {nxt}"
    def set_field(self, key: str, raw: object) -> tuple[bool, str]:
        ok, norm, msg = _check_field(key, raw)
        if ok:
            setattr(self, key, norm)
        return ok, msg
    def set_arch(self, arch: str) -> tuple[bool, str]:
        if arch not in config.VALID_ARCHES:
            return False, f"Unsupported arch '{arch}'"
        self.arch = arch
        if arch != self.native_arch:
            self.portable, self.hw = True, None
            return True, f"Arch set to {arch} (cross-arch -> portable)"
        self.hw = self.hw or (hardware.probe_hardware(arch) if not self.portable else None)
        return True, f"Arch set to {arch}"
    def toggle_portable(self) -> tuple[bool, str]:
        if self.arch != self.native_arch and self.portable:
            return False, f"Cross-arch target ({self.arch}) requires portable mode"
        self.portable = not self.portable
        self.hw = self.hw or (hardware.probe_hardware(self.arch) if not self.portable else None)
        return True, "Portable mode enabled" if self.portable else "Hardware resonance enabled"
    def set_preset(self, name: str) -> tuple[bool, str]:
        if name not in self.presets:
            return False, f"Unknown preset '{name}'"
        self.preset, self.mixins = name, list(self.presets[name])
        return True, f"Selected preset '{name}' ({len(self.selected_mixins())} mixins)"
    def toggle_mixin(self, name: str) -> tuple[bool, str]:
        if (info := self.available_mixins.get(name)) is None or self.arch not in info.arches:
            return False, f"Mixin '{name}' unavailable for {self.arch}"
        if name in self.mixins:
            self.mixins.remove(name)
            return True, f"Removed petal '{name}'"
        self.mixins.append(name)
        return True, f"Added petal '{name}'"
    def validate(self) -> list[str]:
        bad_arch = [m for m in dict.fromkeys(self.mixins) if m not in self.available_mixins or self.arch not in self.available_mixins[m].arches]
        errs = [m for bad, m in ((self.arch not in config.VALID_ARCHES, f"invalid arch '{self.arch}'"), (self.mirror not in MIRRORS, f"invalid mirror '{self.mirror}'"), (self.preset not in self.presets, f"unknown preset '{self.preset}'"), (bool(bad_arch), f"mixin(s) unavailable for {self.arch}: {', '.join(bad_arch)}"), (not self.selected_mixins(), "select at least one mixin")) if bad]
        return errs + [res[2] for k in ("host_name", "timezone", "locale", "keymap", "username", "user_shell", "sudo_mode", "ssh_pubkey", "ssh_port") if not (res := _check_field(k, getattr(self, k), strict=True))[0]]

def _effective_state(ctx: Context | None, draft: WishDraft) -> tuple[list[str], hardware.HardwareProfile | None, hardware.HardwareTuning]:
    selected, hw_act = draft.selected_mixins(), draft.hw if (draft.hw and not draft.portable) else None
    tuning = hardware.evaluate_hardware_rules(ctx, hw_act, selected_mixins=selected, preset_mode=not draft.has_custom_mixins()) if (ctx is not None and hw_act) else hardware.HardwareTuning((), (), (), (), ())
    eff = list(dict.fromkeys([*selected, *(m for m in tuning.mixins if m in draft.available_mixins)]))
    return eff, hw_act, tuning

def _wish_realm_sections(draft: WishDraft, eff_mixins: list[str]) -> tuple[dict[str, object], dict[str, dict[str, object]] | None, dict[str, object], dict[str, object]]:
    sys_sec: dict[str, object] = {"hostname": draft.host_name, "timezone": draft.timezone, "locale": draft.locale, "keymap": draft.keymap, **({"kernel": "uki"} if "boot-uki" in eff_mixins else {})}
    users_sec: dict[str, dict[str, object]] | None = None
    if draft.username:
        ucfg: dict[str, object] = {**({"groups": ["wheel"]} if draft.sudo_mode != "none" else {}), "shell": draft.user_shell, "sudo": draft.sudo_mode, **({"ssh_keys": [draft.ssh_pubkey]} if draft.ssh_pubkey else {})}
        users_sec = {draft.username: ucfg}
    return sys_sec, users_sec, {"ssh_port": draft.ssh_port}, {"trim": draft.trim, "btrfs_snapshots": draft.btrfs_snapshots}

def render_host_toml(draft: WishDraft, ctx: Context | None = None, *, overlay_uris: dict[str, str] | None = None) -> str:
    """Render single-file unified `host.toml` (default) or classic realm-only `host.toml` (`draft.classic=True`)."""
    eff, hw_act, tuning = _effective_state(ctx, draft)
    sys_sec, users_sec, net_sec, storage_sec = _wish_realm_sections(draft, eff)
    hdr = "# Declarative host manifest (generated by `locezos wish`)\n"
    if draft.classic:
        classic_data: dict[str, object] = {"system": sys_sec, **({"users": users_sec} if users_sec else {}), "network": net_sec}
        text = hdr + grimoire.dump_host_toml(classic_data)
        tomllib.loads(text)
        return text
    ov_map: dict[str, str] | None = None
    if draft.with_overlays:
        req_ovs = sorted({ov for m in eff if m in draft.available_mixins for ov in draft.available_mixins[m].overlays})
        missing = [ov for ov in req_ovs if ov not in init_host.common_overlay_names(ctx)]
        if overlay_uris is not None:
            ov_map = {ov: overlay_uris[ov] for ov in missing if ov in overlay_uris} or None
        elif missing:
            reg = {r[0]: r[3] for r in mix_ops.load_overlay_registry()}
            ov_map = {ov: reg.get(ov, "auto") for ov in missing}
    data = init_host.build_unified_manifest(
        ctx, host_name=draft.host_name, arch=draft.arch, mixins=eff, available=draft.available_mixins,
        hw=hw_act, hw_tuning=tuning, binhost=draft.mirror, use_v3=bool(hw_act and hw_act.x86_64_v3) if draft.arch == "amd64" else False,
        ssh_port=draft.ssh_port, overlays=ov_map, system_cfg=sys_sec, users_cfg=users_sec, network_cfg=net_sec, storage_cfg=storage_sec,
    )
    text = hdr + grimoire.dump_host_toml(data)
    tomllib.loads(text)
    return text

def build_preview(ctx: Context, draft: WishDraft) -> dict[str, object]:
    """Compute Starlight Preview metadata (effective mixins, hardware tuning, files & host.toml)."""
    eff, hw_act, tuning = _effective_state(ctx, draft)
    jobs, ejobs = hardware.recommend_portage_jobs(hw_act.cpu_threads, hw_act.ram_gib) if hw_act else (2, 2)
    h, errs = draft.host_name or "<host>", draft.validate()
    files = (
        [f"profiles/hosts/{h}/{f}" for f in ("parent", "make.defaults", "packages")]
        + [f"hosts/{h}/{f}" for f in ("make.conf", "host.toml", "services", "etc/motd")]
        + ([f"hosts/{h}/binrepos.conf/gentoobinhost.conf"] if "binpkg" in eff else [])
    ) if draft.classic else [f"hosts/{h}/host.toml"]
    return {"effective_mixins": eff, "hw_tuning": tuning, "jobs": jobs, "emerge_jobs": ejobs, "overlays": sorted({ov for m in eff for ov in draft.available_mixins[m].overlays}), "target_files": files, "exists": bool(draft.host_name and ((ctx.garden_root / "hosts" / draft.host_name).exists() or (ctx.garden_root / "profiles/hosts" / draft.host_name).exists())), "errors": errs, "host_toml": "" if errs else render_host_toml(draft, ctx=ctx)}

def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".toml.tmp.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)

def apply_wish(ctx: Context, draft: WishDraft, *, force: bool = False) -> Path:
    """Materialize a WishDraft as a single-file unified `hosts/<host>/host.toml` (default) or classic layout (`draft.classic=True`)."""
    if errs := draft.validate():
        raise ValueError("invalid wish configuration: " + "; ".join(errs))
    host_dir, prof_dir = ctx.garden_root / "hosts" / draft.host_name, ctx.garden_root / "profiles/hosts" / draft.host_name
    host_toml = host_dir / "host.toml"
    if draft.classic:
        toml_text, selected = render_host_toml(draft, ctx=ctx), draft.selected_mixins()
        use_portable = draft.portable or not system.detect_arch(draft.arch)[1]
        init_args = SimpleNamespace(host=draft.host_name, init_host=draft.host_name, preset=draft.preset, mixins=",".join(selected) if draft.has_custom_mixins() else None, from_host=None, no_binpkg="binpkg" not in selected, binhost=draft.mirror, ssh_port=draft.ssh_port, arch=draft.arch, v3=False, no_v3=False, probe=not use_portable, portable=use_portable, with_overlays=draft.with_overlays, unified=False, force=force)
        init_host.cmd_init(ctx, init_args)  # type: ignore[arg-type]
        _write_atomic(host_toml, toml_text)
        ui.ok(f"Wrote declarative host config -> {ctx.rel_display(host_toml)}")
        return host_toml
    if (host_dir.exists() or prof_dir.exists()) and not force:
        ui.die(f"host '{draft.host_name}' already exists (pass --force to overwrite)")
    eff, _, tuning = _effective_state(ctx, draft)
    resolved_ovs: dict[str, str] = {}
    if draft.with_overlays:
        common_ovs = init_host.common_overlay_names(ctx)
        for ov in sorted({o for m in eff if m in draft.available_mixins for o in draft.available_mixins[m].overlays}):
            if ov not in common_ovs:
                if found := mix_ops.lookup_gentoo_overlay(ov):
                    resolved_ovs[ov] = found[1]
                else:
                    ui.warn(f"Could not auto-resolve overlay '{ov}' — run '{ctx.prog} --host {draft.host_name} mix overlay add {ov} <git-uri>'")
    _write_atomic(host_toml, render_host_toml(draft, ctx=ctx, overlay_uris=resolved_ovs))
    for ov, uri in sorted(resolved_ovs.items()):
        ui.ok(f"Auto-declared overlay '{ov}' ({uri}) -> {ctx.rel_display(host_toml)}")
    ui.ok(f"Wrote unified single-file host manifest -> {ctx.rel_display(host_toml)}")
    ui.ok(f"Selected mixins: {', '.join(eff)}")
    for note in tuning.notes:
        ui.ok(f"Auto-tuned: {note}")
    return host_toml

class WishWizardApp:
    """Headless-testable 4-step poetic curses setup wizard (`locezos wish`)."""

    def __init__(self, stdscr, ctx: Context, draft: WishDraft) -> None:
        self.stdscr, self.ctx, self.draft, self.editing_key = stdscr, ctx, draft, None
        self.step = self.cursor = self.scroll = 0
        self.edit_buf, self._color_ready = "", False
        self.status_msg = "↑↓ Move · Space/Enter Toggle or Edit · ←→/Tab Step · q Cancel"
    def init_colors(self) -> None:
        for fn in (lambda: curses.curs_set(0), lambda: self.stdscr.keypad(True)):
            with contextlib.suppress(curses.error):
                fn()
        with contextlib.suppress(curses.error):
            curses.start_color()
            bg = curses.COLOR_BLACK
            with contextlib.suppress(curses.error):
                curses.use_default_colors()
                bg = -1
            for i, fg in enumerate((curses.COLOR_MAGENTA, curses.COLOR_GREEN, curses.COLOR_YELLOW, curses.COLOR_RED, curses.COLOR_CYAN, curses.COLOR_WHITE), 1):
                curses.init_pair(i, fg, bg)
            curses.init_pair(7, curses.COLOR_BLACK, curses.COLOR_MAGENTA)
            self._color_ready = True
    def _add(self, y: int, x: int, text: str, pair: int = 6, extra: int = 0, *, yx: tuple[int, int]) -> None:
        if 0 <= y < yx[0] and 0 <= x < yx[1] and (avail := yx[1] - x - (1 if y == yx[0] - 1 else 0)) > 0:
            with contextlib.suppress(curses.error):
                self.stdscr.addstr(y, x, clip(text, avail), (curses.color_pair(pair) | extra) if self._color_ready else extra)
    def _step_rows(self) -> list[tuple[str, str, str, int]]:
        d = self.draft
        if self.step == 0:
            return [("host_name", "Host Name", d.host_name, 5), ("arch", "Architecture", f"{d.arch} ({'native' if d.arch == d.native_arch else 'cross-arch'})", 5), ("portable", "Hardware Mode", "portable (offline generic)" if d.portable else "probed (local resonance)", 3 if d.portable else 2), ("mirror", "Binhost Mirror", d.mirror, 2)]
        if self.step == 1:
            sel = set(d.selected_mixins())
            return [(f"preset:{p}", f"{'●' if p == d.preset else '○'} Preset · {p}", d.preset_summaries.get(p) or ", ".join(d.presets[p]), 1 if p == d.preset else 6) for p in sorted(d.presets)] + [(f"mixin:{m.name}", f"{'[✓]' if m.name in sel else '[ ]'} {m.name} ({m.tier})", f"{m.summary}{' [+' + ','.join(m.overlays) + ']' if m.overlays else ''}", 2 if m.name in sel else 6) for m in d.compatible_mixins()]
        if self.step == 2:
            kd = (d.ssh_pubkey[:40] + "…") if len(d.ssh_pubkey) > 41 else (d.ssh_pubkey or "(none — Enter to add)")
            return [("timezone", "Timezone", d.timezone, 5), ("locale", "Locale", d.locale, 5), ("keymap", "Keymap", d.keymap, 5), ("username", "Primary User", d.username or "(optional — none)", 2 if d.username else 6), ("user_shell", "User Shell", d.user_shell, 5), ("sudo_mode", "Sudo Mode", d.sudo_mode, 2 if d.sudo_mode != "none" else 6), ("ssh_pubkey", "SSH Public Key", kd, 2 if d.ssh_pubkey else 6), ("ssh_port", "SSH Port", str(d.ssh_port), 3 if d.ssh_port != 22 else 5), ("with_overlays", "Auto Overlays", "enabled (--with-overlays)" if d.with_overlays else "disabled", 2 if d.with_overlays else 6)]
        return []
    def _preview_lines(self) -> list[tuple[str, int]]:
        d, prev = self.draft, build_preview(self.ctx, self.draft)
        hw, eff, ovs, tuning = (d.hw if (d.hw and not d.portable) else None), prev["effective_mixins"], prev["overlays"], prev["hw_tuning"]
        out: list[tuple[str, int]] = [
            (f"✦ Host: {d.host_name} ({d.arch} · {d.mirror} · {'portable' if d.portable else 'probed'})", 1),
            (f"✦ Preset: {d.preset} · Mixins ({len(eff)}): {', '.join(eff)}", 2),  # type: ignore[arg-type]
            (f'✦ Build: MAKEOPTS="-j{prev["jobs"]} -l{prev["jobs"]}" · --jobs {prev["emerge_jobs"]}' + (f" · {hw.cpu_threads}T / {hw.ram_gib:.1f} GiB RAM" if hw else " · portable"), 5),
            *([(f"✦ Overlays: {', '.join(ovs)} ({'auto-declare' if d.with_overlays else 'manual'})", 3)] if ovs else []),  # type: ignore[arg-type]
            *([(f"✦ Auto-tuning: {'; '.join(tuning.notes)}", 5)] if tuning.notes else []),  # type: ignore[attr-defined]
            *([(f"⚠ Host '{d.host_name}' already exists (requires --force)", 3)] if prev["exists"] else []),
            ("", 6), ("Target files:", 1), *(("  • " + f, 6) for f in prev["target_files"]),  # type: ignore[attr-defined]
        ]
        return [*out, ("", 6), ("Validation issues (fix before casting):", 4), *(("  ✖ " + e, 4) for e in prev["errors"])] if prev["errors"] else [*out, ("", 6), (f"Preview of hosts/{d.host_name}/host.toml:", 1), *(("  " + ln, 5) for ln in str(prev["host_toml"]).splitlines())]  # type: ignore[attr-defined]
    def _activate(self, key: str, ch: object) -> None:
        d = self.draft
        if key in ("arch", "portable"):
            _, self.status_msg = d.set_arch("arm64" if d.arch == "amd64" else "amd64") if key == "arch" else d.toggle_portable()
        elif key in ("mirror", "sudo_mode") or (key == "user_shell" and ch == " "):
            self.status_msg = d.cycle(key)
        elif key.startswith(("preset:", "mixin:")):
            kind, name = key.split(":", 1)
            _, self.status_msg = d.set_preset(name) if kind == "preset" else d.toggle_mixin(name)
        elif key == "with_overlays":
            d.with_overlays = not d.with_overlays
            self.status_msg = f"Auto-declare overlays {'enabled' if d.with_overlays else 'disabled'}"
        else:
            self.editing_key, self.edit_buf, self.status_msg = key, str(getattr(d, key, "")), "Type value · Ctrl-U clear · Enter confirm · Esc cancel"
    def step_key(self, ch: object) -> str | None:
        """Process one keypress; returns 'cast', 'cancel', or None to keep running."""
        if self.editing_key is not None:
            if ch in _ENTER:
                ok, msg = self.draft.set_field(self.editing_key, self.edit_buf)
                self.status_msg = msg if ok else f"✖ {msg}"
                if ok:
                    self.editing_key, self.edit_buf = None, ""
            elif ch == "\x1b":
                self.editing_key, self.edit_buf, self.status_msg = None, "", "Edit cancelled"
            elif ch == "\x15" or ch in _BS:
                self.edit_buf = "" if ch == "\x15" else self.edit_buf[:-1]
            elif isinstance(ch, str) and ch.isprintable():
                self.edit_buf += ch
            return None
        if ch in (curses.KEY_RESIZE, "q", "Q", "\x1b"):
            return None if ch == curses.KEY_RESIZE else "cancel"
        if ch in ("\t", curses.KEY_RIGHT, "l", curses.KEY_BTAB, curses.KEY_LEFT, "h", "1", "2", "3", "4"):
            self.step = int(ch) - 1 if ch in ("1", "2", "3", "4") else max(0, min(3, self.step + (1 if ch in ("\t", curses.KEY_RIGHT, "l") else -1)))
            self.cursor, self.scroll, self.status_msg = 0, 0, f"Step {self.step + 1}/4 · {STEPS[self.step]}"
            return None
        if self.step == 3:
            if ch in ("c", "C", *_ENTER):
                if errs := self.draft.validate():
                    self.status_msg = f"✖ Fix before casting: {errs[0]}"
                    return None
                return "cast"
            hi = max(0, len(self._preview_lines()) - 4)
            self.scroll = max(0, self.scroll - 1) if ch in (curses.KEY_UP, "k") else (min(hi, self.scroll + 1) if ch in (curses.KEY_DOWN, "j") else self.scroll)
            return None
        if rows := self._step_rows():
            self.cursor = max(0, min(self.cursor, len(rows) - 1))
            if ch in (curses.KEY_UP, "k", curses.KEY_DOWN, "j"):
                self.cursor = max(0, self.cursor - 1) if ch in (curses.KEY_UP, "k") else min(len(rows) - 1, self.cursor + 1)
            elif ch in (" ", *_ENTER):
                self._activate(rows[self.cursor][0], ch)
        return None
    def draw(self) -> None:
        """Render the current wizard step cleanly onto stdscr."""
        self.stdscr.erase()
        rows_h, cols = (yx := self.stdscr.getmaxyx())
        if rows_h < 10 or cols < 40:
            self._add(0, 0, "Terminal too small — resize to >= 40x10 (q to quit)", 3, yx=yx)
            return self.stdscr.refresh()
        self._add(0, 0, f" ✿ {self.ctx.brand} Wish · Step {self.step + 1}/4 · {STEP_MOTIFS[self.step]} ✿ ", 1, curses.A_BOLD, yx=yx)
        tx = 1
        for i, lbl in enumerate(STEPS):
            tag = f"[{i + 1} {lbl}]" if i == self.step else f" {i + 1} {lbl} "
            self._add(1, tx, tag, 7 if i == self.step else 6, curses.A_BOLD if i == self.step else 0, yx=yx)
            tx += len(tag) + 1
        self._add(2, 0, "─" * cols, 1, yx=yx)
        body_top = 3
        if self.step == 0:
            hw = self.draft.hw if (self.draft.hw and not self.draft.portable) else None
            mj, ej = hardware.recommend_portage_jobs(hw.cpu_threads, hw.ram_gib) if hw else (2, 2)
            self._add(3, 0, f" ✦ Resonance: {hw.cpu_vendor} {hw.cpu_threads}T · {hw.ram_gib:.1f} GiB RAM · GPU: {', '.join(hw.gpu_vendors) or 'headless'} · MAKEOPTS=-j{mj} (--jobs {ej})" if hw else " ✧ Portable mode: offline generic defaults (MAKEOPTS=-j2 · --jobs 2)", 2 if hw else 3, yx=yx)
            body_top = 5
        body_h = max(1, rows_h - 2 - body_top)
        if self.step == 3:
            plines = self._preview_lines()
            self.scroll = max(0, min(self.scroll, max(0, len(plines) - body_h)))
            for i, (ln, cp) in enumerate(plines[self.scroll : self.scroll + body_h]):
                self._add(body_top + i, 1, ln, cp, curses.A_BOLD if i == 0 and self.scroll == 0 else 0, yx=yx)
        else:
            items = self._step_rows()
            self.cursor = max(0, min(self.cursor, max(0, len(items) - 1)))
            self.scroll = self.cursor if self.cursor < self.scroll else (self.cursor - body_h + 1 if self.cursor >= self.scroll + body_h else self.scroll)
            for i in range(min(body_h, len(items) - self.scroll)):
                key, lbl, val, cp = items[self.scroll + i]
                is_sel = (self.scroll + i) == self.cursor
                self._add(body_top + i, 0, pad(f" {'▸' if is_sel else ' '} {lbl:<24} {f'{self.edit_buf}▏' if self.editing_key == key else val}", cols), 7 if is_sel else cp, curses.A_BOLD if is_sel else 0, yx=yx)
        self._add(rows_h - 2, 0, pad(f" ✧ {self.status_msg}", cols), 3, yx=yx)
        foot = " Type text · Ctrl-U Clear · Enter Confirm · Esc Cancel" if self.editing_key is not None else (" ↑↓ Scroll · ←→/Tab Back · c/Enter Cast Wish · q Cancel" if self.step == 3 else " ↑↓/jk Move · Space/Enter Toggle/Edit · ←→/Tab Step · 1-4 Jump · q Cancel")
        self._add(rows_h - 1, 0, pad(foot, cols - 1), 1, curses.A_REVERSE, yx=yx)
        self.stdscr.refresh()
    def run(self) -> str:
        self.init_colors()
        while True:
            self.draw()
            if (result := self.step_key(self.stdscr.get_wch())) is not None:
                return result

def run_wish_tui(ctx: Context, draft: WishDraft) -> str:
    with contextlib.suppress(locale.Error):
        locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")
    return curses.wrapper(lambda stdscr: WishWizardApp(stdscr, ctx, draft).run())

def cmd_wish(ctx: Context, args: object) -> None:
    """CLI handler for `locezos wish` (interactive TUI wizard or `--non-interactive`)."""
    portable = bool(getattr(args, "portable", False))
    draft = WishDraft.create(ctx, host_name=getattr(args, "wish_host", None) or getattr(args, "host", None), preset=getattr(args, "preset", None), arch=getattr(args, "arch", None) or "auto", portable=portable, mirror=getattr(args, "binhost", None) or getattr(args, "mirror", None) or "official", probe=not portable, classic=bool(getattr(args, "classic", False)))
    draft.with_overlays = bool(getattr(args, "with_overlays", False))
    for arg_name, key in (("timezone", "timezone"), ("locale", "locale"), ("keymap", "keymap"), ("username", "username"), ("shell", "user_shell"), ("sudo", "sudo_mode"), ("ssh_key", "ssh_pubkey"), ("ssh_port", "ssh_port")):
        if (val := getattr(args, arg_name, None)) is not None:
            ok, msg = draft.set_field(key, val)
            if not ok:
                ui.die(msg)
    if bool(getattr(args, "non_interactive", False)):
        if errs := draft.validate():
            ui.die("; ".join(errs))
    elif not (sys.stdin.isatty() and sys.stdout.isatty()):
        ui.banner(f"✿ {ctx.brand} · Wish ✦ interactive terminal required")
        ui.warn("stdin/stdout is not an interactive TTY — cannot start full-screen curses wizard.")
        ui.info("Run in a TTY terminal, or cast directly in non-interactive mode:")
        print(ui.paint("sakura", f"  {ctx.prog} wish --non-interactive --host {draft.host_name} --preset {draft.preset}{' --portable' if draft.portable else ''}"))
        return
    elif run_wish_tui(ctx, draft) == "cancel":
        return ui.info("Wish cancelled — no files were modified.")
    ui.banner(f"✿ {ctx.brand} · Wish Cast ✦ host: {draft.host_name} [{draft.preset}]")
    apply_wish(ctx, draft, force=bool(getattr(args, "force", False)))

def cmd_seed_host(ctx: Context, args: object) -> None:
    """CLI handler for `locezos seed host [name]` (interactive wish TUI or non-interactive scaffolding)."""
    explicit_host = getattr(args, "wish_host", None) or getattr(args, "init_host", None)
    target_host = explicit_host or getattr(args, "host", None)
    preset, from_host, mixins_arg = getattr(args, "preset", None), getattr(args, "from_host", None), getattr(args, "mixins", None)
    no_binpkg, v3, no_v3 = bool(getattr(args, "no_binpkg", False)), bool(getattr(args, "v3", False)), bool(getattr(args, "no_v3", False))
    probe, portable, classic = bool(getattr(args, "probe", False)), bool(getattr(args, "portable", False)), bool(getattr(args, "classic", False))
    non_interactive = bool(getattr(args, "non_interactive", False))
    has_init_only = bool(from_host or mixins_arg or no_binpkg or v3 or no_v3)
    has_wish_id = any(getattr(args, k, None) is not None for k in ("timezone", "locale", "keymap", "username", "shell", "sudo", "ssh_key"))
    if has_init_only and has_wish_id:
        ui.die("cannot combine --timezone/--locale/--keymap/--username/--shell/--sudo/--ssh-key with --from/--mixins/--no-binpkg/--v3")
    if has_wish_id or (sys.stdin.isatty() and sys.stdout.isatty() and not non_interactive and preset is None and not has_init_only and not probe):
        wish_ns = SimpleNamespace(
            wish_host=explicit_host, host=target_host, preset=preset, arch=getattr(args, "arch", "auto"),
            portable=portable, binhost=getattr(args, "binhost", "official"), mirror=getattr(args, "binhost", "official"),
            with_overlays=bool(getattr(args, "with_overlays", False)),
            timezone=getattr(args, "timezone", None), locale=getattr(args, "locale", None), keymap=getattr(args, "keymap", None),
            username=getattr(args, "username", None), shell=getattr(args, "shell", None), sudo=getattr(args, "sudo", None),
            ssh_key=getattr(args, "ssh_key", None), ssh_port=getattr(args, "ssh_port", None),
            classic=classic, non_interactive=has_wish_id or non_interactive, force=bool(getattr(args, "force", False)),
        )
        return cmd_wish(ctx, wish_ns)
    ssh_port = getattr(args, "ssh_port", None)
    init_ns = SimpleNamespace(
        host=target_host, init_host=target_host, preset=preset or "server", mixins=mixins_arg, from_host=from_host,
        no_binpkg=no_binpkg, binhost=getattr(args, "binhost", "official"), ssh_port=22 if ssh_port is None else ssh_port,
        arch=getattr(args, "arch", "auto"), v3=v3, no_v3=no_v3, probe=probe, portable=portable,
        with_overlays=bool(getattr(args, "with_overlays", False)), unified=not classic, force=bool(getattr(args, "force", False)),
    )
    init_host.cmd_init(ctx, init_ns)  # type: ignore[arg-type]
