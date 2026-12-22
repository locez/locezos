"""Interactive fzf host customizer workbench, mixin inspector, and fast package search."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

from . import layers, mix, mixins as mixin_lib, packages, portage, system, ui
from .context import Context, HostSpec


@dataclass
class WorkshopSession:
    """Tracks mutations performed across an interactive `locezos mix ui` session."""

    with_overlays: bool = False
    changed_portage: bool = False
    changed_services: bool = False
    did_add_or_use: bool = False
    did_remove: bool = False
    new_overlays: list[str] = field(default_factory=list)
    events: list[str] = field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        return bool(self.events)


def _run_fzf(
    lines: list[str],
    *,
    prompt: str,
    header: str,
    expect: tuple[str, ...] = ("enter",),
    multi: bool = False,
    preview: str | None = None,
    extra_args: list[str] | None = None,
) -> tuple[str, list[str]]:
    """Run fzf and return (pressed_key, selected_lines). Returns ('', []) on Esc/cancel."""
    cmd = [
        "fzf",
        "--ansi",
        "--prompt", prompt,
        "--header", header,
        "--expect", ",".join(expect),
    ]
    if multi:
        cmd.append("--multi")
    if preview:
        cmd.extend(["--preview", preview, "--preview-window", "right:52%:wrap"])
    if extra_args:
        cmd.extend(extra_args)

    proc = subprocess.run(
        cmd,
        input=("\n".join(lines) + "\n") if lines else "",
        text=True,
        stdout=subprocess.PIPE,
        env={**os.environ, "SHELL": "/bin/sh"},
    )
    if proc.returncode not in (0, 1) or not proc.stdout:
        return "", []
    out_lines = proc.stdout.splitlines()
    if not out_lines:
        return "", []
    key = out_lines[0].strip()
    selected = [l for l in out_lines[1:] if l.strip()]
    return key, selected


def _host_package_state(spec: HostSpec) -> tuple[set[str], set[str]]:
    """Return (host_added_atoms, host_excluded_atoms) for spec."""
    _, atoms = mix._read_packages_file(spec.prof_dir / "packages")
    added = {a for a in atoms if not a.startswith("-")}
    excluded = {a[1:] for a in atoms if a.startswith("-")}
    return added, excluded


def _active_mixin_names(spec: HostSpec) -> set[str]:
    return {
        line.split("mixins/", 1)[1]
        for line in system.read_entries(spec.prof_dir / "parent")
        if "mixins/" in line
    }


def collect_mixin_details(ctx: Context, info: mixin_lib.MixinInfo) -> dict[str, list[str]]:
    """Aggregate effective packages, USE flags, keywords, services, and /etc files across a mixin chain."""
    dirs = mix._collect_mixin_chain_dirs(ctx, info.path)
    pkgs: list[str] = []
    use_rules: list[str] = []
    kw_rules: list[str] = []
    svcs: list[str] = []
    etc_files: list[str] = []

    for d in dirs:
        for line in system.read_entries(d / "packages"):
            if line.startswith("-"):
                pkgs = [p for p in pkgs if p != line[1:]]
            elif line not in pkgs:
                pkgs.append(line)
        use_rules.extend(system.read_entries(d / "package.use"))
        kw_rules.extend(system.read_entries(d / "package.accept_keywords"))
        for sf, tag in (("services", ""), ("user-services", " (user)")):
            for s in system.read_entries(d / sf):
                svcs.append(f"{s}{tag}")
        etc_dir = d / "etc"
        if etc_dir.is_dir():
            for f in sorted(etc_dir.rglob("*")):
                if f.is_file():
                    etc_files.append("/etc/" + f.relative_to(etc_dir).as_posix())

    return {
        "packages": sorted(pkgs),
        "package.use": use_rules,
        "package.accept_keywords": kw_rules,
        "services": list(dict.fromkeys(svcs)),
        "etc": sorted(set(etc_files)),
    }


def cmd_mix_inspect(ctx: Context, spec: HostSpec, mixin_name: str) -> None:
    available = mixin_lib.discover_mixins(ctx)
    info = available.get(mixin_name)
    if info is None:
        ui.die(f"unknown mixin '{mixin_name}'")

    details = collect_mixin_details(ctx, info)
    active = _active_mixin_names(spec)
    host_added, host_excluded = _host_package_state(spec)
    is_active = mixin_name in active
    ov_str = ", ".join(info.overlays) if info.overlays else "::gentoo (pure)"
    state_tag = ui.paint("mint", "✦ active") if is_active else ui.paint("mist", "· inactive")

    print(f"{ui.paint('sakura', f'✿ Mixin: {info.name}')}  {state_tag}  {ui.paint('mist', f'[{info.tier} · {info.source}]')}")
    print(f"  {info.summary}")
    print(f"  {ui.paint('star', 'Arches:')} {', '.join(info.arches)}   {ui.paint('star', 'Overlays:')} {ov_str}")

    if details["packages"]:
        ui.heading(f"Packages ({len(details['packages'])})")
        for p in details["packages"]:
            if is_active and p in host_excluded:
                print(f"  {ui.paint('coral', '✖')} {p} {ui.paint('coral', '(excluded)')}")
            elif not is_active and p in host_added:
                print(f"  {ui.paint('mint', '✦')} {p} {ui.paint('mint', '(picked)')}")
            else:
                print(f"  • {p}")
    if details["services"]:
        ui.heading(f"Services ({len(details['services'])})")
        for s in details["services"]:
            print(f"  • {s}")
    if details["etc"]:
        ui.heading(f"Managed /etc ({len(details['etc'])})")
        for e in details["etc"]:
            print(f"  • {e}")
    if details["package.use"]:
        ui.heading(f"package.use ({len(details['package.use'])} rules)")
        for r in details["package.use"][:12]:
            print(f"  {ui.paint('mist', r)}")
        if len(details["package.use"]) > 12:
            more = len(details["package.use"]) - 12
            print(f"  {ui.paint('mist', f'... (+{more} more)')}")
    if details["package.accept_keywords"]:
        ui.heading(f"package.accept_keywords ({len(details['package.accept_keywords'])} rules)")
        for r in details["package.accept_keywords"][:12]:
            print(f"  {ui.paint('mist', r)}")


# ---------------------------------------------------------------------------
# Interactive Workbench Views (`locezos mix ui`)
# ---------------------------------------------------------------------------

def _prompt_edit_use_for_atom(ctx: Context, spec: HostSpec, atom: str, session: WorkshopSession) -> None:
    dst = spec.prof_dir / "package.use"
    if dst.is_dir():
        dst = dst / "90-host-mix"
    cur = ""
    if dst.is_file():
        for raw in dst.read_text(encoding="utf-8", errors="replace").splitlines():
            s = raw.strip()
            if s and not s.startswith("#") and s.split()[0] == atom:
                cur = " ".join(s.split()[1:])
                break
    print()
    print(f"{ui.paint('sakura', '✿ USE flags for')} {ui.paint('star', atom)}" + (f"  (current: {cur})" if cur else ""))
    raw_in = input("  Enter flags (e.g. 'vaapi -dvd'), 'rm' to clear, or blank to cancel: ").strip()
    if not raw_in:
        return
    try:
        if raw_in.lower() == "rm":
            mix._cmd_use(ctx, spec, atom, [], remove=True)
            session.events.append(f"use rm {atom}")
        else:
            mix._cmd_use(ctx, spec, atom, raw_in.split(), remove=False)
            session.events.append(f"use {atom} {raw_in}")
            session.did_add_or_use = True
        session.changed_portage = True
    except SystemExit:
        pass


def _view_mixin_packages(ctx: Context, spec: HostSpec, mixin_name: str, session: WorkshopSession) -> HostSpec:
    """Drill into a mixin to cherry-pick individual packages or exclude/restore inherited ones."""
    available = mixin_lib.discover_mixins(ctx)
    info = available.get(mixin_name)
    if info is None:
        ui.warn(f"Unknown mixin '{mixin_name}'")
        return spec

    host_arch = mix.detect_host_arch(ctx, spec)
    while True:
        spec = system.resolve_host(ctx, spec.host)
        active = _active_mixin_names(spec)
        is_active = mixin_name in active
        host_added, host_excluded = _host_package_state(spec)
        details = collect_mixin_details(ctx, info)
        pkgs = details["packages"]
        if not pkgs:
            ui.info(f"Mixin '{mixin_name}' declares no packages (it configures USE/services/etc only).")
            return spec

        rows: list[str] = []
        for p in pkgs:
            if is_active:
                if p in host_excluded:
                    rows.append(f"✖  {p:<38}  [excluded — Enter to restore]")
                else:
                    rows.append(f"✦  {p:<38}  [inherited — Enter to exclude]")
            else:
                if p in host_added:
                    rows.append(f"✦  {p:<38}  [picked — Enter to unpick]")
                else:
                    rows.append(f"·  {p:<38}  [Enter/Tab to cherry-pick + USE/kw]")

        state_word = "active" if is_active else "inactive"
        toggle_hint = "remove whole mixin" if is_active else "enable whole mixin"
        key, sel = _run_fzf(
            rows,
            prompt=f"✿ {mixin_name} ({state_word}) > ",
            header=f"Tab+Enter: {'exclude/restore' if is_active else 'pick/unpick'} · ^Y: edit USE · ^T: {toggle_hint} · Esc: back",
            expect=("enter", "ctrl-t", "ctrl-y"),
            multi=True,
        )
        if not key:
            return spec

        if key == "ctrl-t":
            if is_active:
                mix._rm_mixin(ctx, spec, mixin_name)
                session.did_remove = True
                session.events.append(f"- mixin {mixin_name}")
            else:
                new_ovs = mix._add_mixin(ctx, spec, host_arch, mixin_name, with_overlays=session.with_overlays)
                session.new_overlays.extend(new_ovs)
                session.did_add_or_use = True
                session.events.append(f"+ mixin {mixin_name}")
            session.changed_portage = True
            spec = system.resolve_host(ctx, spec.host)
            continue

        atoms = [line.split()[1] for line in sel if len(line.split()) >= 2]
        if not atoms:
            continue

        if key == "ctrl-y":
            _prompt_edit_use_for_atom(ctx, spec, atoms[0], session)
            continue

        for atom in atoms:
            if is_active:
                if atom in host_excluded:
                    mix._add_package(ctx, spec, host_arch, atom)
                    session.did_add_or_use = True
                    session.events.append(f"+ restore {atom}")
                else:
                    mix._rm_package(ctx, spec, atom)
                    session.did_remove = True
                    session.events.append(f"- exclude {atom}")
            else:
                if atom in host_added:
                    mix._rm_package(ctx, spec, atom)
                    session.did_remove = True
                    session.events.append(f"- unpick {atom}")
                else:
                    new_ovs = mix._cmd_pick(ctx, spec, mixin_name, [atom], with_overlays=session.with_overlays)
                    session.new_overlays.extend(new_ovs)
                    session.did_add_or_use = True
                    session.events.append(f"+ pick {mixin_name}:{atom}")
            session.changed_portage = True


def _view_find_package(ctx: Context, spec: HostSpec, session: WorkshopSession) -> HostSpec:
    """Live incremental Portage package search via eix (or fallback prompt) to add any package."""
    host_arch = mix.detect_host_arch(ctx, spec)
    has_eix = bool(shutil.which("eix") and Path("/var/cache/eix/portage.eix").is_file())

    if has_eix:
        reload_cmd = (
            'q={q}; '
            'if [ "${#q}" -ge 2 ]; then '
            'EIX_LIMIT=120 eix --pure-packages --format "<category>/<name>\t<description>\n" -A -- "$q" 2>/dev/null; '
            'fi'
        )
        key, sel = _run_fzf(
            [],
            prompt=f"✿ Find pkg ({spec.host}) > ",
            header="Type ≥2 chars to search Portage live · Tab+Enter: add pkg · ^O: add with ::overlay · Esc: back",
            expect=("enter", "ctrl-o"),
            multi=True,
            extra_args=["--disabled", "--bind", f"change:reload:{reload_cmd}"],
        )
    else:
        q = input("Search package query (blank to cancel): ").strip()
        if not q:
            return spec
        res = search_packages(ctx, q)
        if not res:
            ui.warn(f"No packages matched '{q}'")
            return spec
        lines = [f"{a}\t{d}" for a, d in res]
        key, sel = _run_fzf(
            lines,
            prompt=f"✿ Find pkg ({spec.host}) > ",
            header="Tab+Enter: add pkg · ^O: add with ::overlay · Esc: back",
            expect=("enter", "ctrl-o"),
            multi=True,
        )

    if not key or not sel:
        return spec

    overlay_suffix = ""
    if key == "ctrl-o":
        ov = input("Overlay name (e.g. guru, locez; blank for ::gentoo): ").strip()
        if ov:
            overlay_suffix = f"::{ov}"

    for line in sel:
        atom = line.split("\t", 1)[0].split()[0]
        target = f"{atom}{overlay_suffix}"
        try:
            mix._add_package(ctx, spec, host_arch, target)
            session.changed_portage = True
            session.did_add_or_use = True
            session.events.append(f"+ pkg {target}")
        except SystemExit:
            pass
    return spec


def _view_host_packages(ctx: Context, spec: HostSpec, session: WorkshopSession) -> HostSpec:
    """Inspect and toggle host-only +added and -excluded package overrides."""
    host_arch = mix.detect_host_arch(ctx, spec)
    while True:
        host_added, host_excluded = _host_package_state(spec)
        rows = [
            *[f"+  {a:<38}  [host added — Enter to remove]" for a in sorted(host_added)],
            *[f"-  {a:<38}  [mixin excluded — Enter to restore]" for a in sorted(host_excluded)],
        ]
        if not rows:
            rows = ["·  (no host package overrides yet — press ^F to find & add a package)"]
        key, sel = _run_fzf(
            rows,
            prompt=f"✿ Host packages ({spec.host}) > ",
            header="Tab+Enter: remove/restore override · ^F: find & add pkg · ^Y: edit USE · Esc: back",
            expect=("enter", "ctrl-f", "ctrl-y"),
            multi=True,
        )
        if not key:
            return spec
        if key == "ctrl-f":
            spec = _view_find_package(ctx, spec, session)
            continue
        valid = [line.split() for line in sel if len(line.split()) >= 2 and "/" in line.split()[1]]
        if not valid:
            continue
        if key == "ctrl-y":
            _prompt_edit_use_for_atom(ctx, spec, valid[0][1], session)
            continue
        for parts in valid:
            sign, atom = parts[0], parts[1]
            if sign == "+":
                mix._rm_package(ctx, spec, atom)
                session.did_remove = True
                session.events.append(f"- pkg {atom}")
            elif sign == "-":
                mix._add_package(ctx, spec, host_arch, atom)
                session.did_add_or_use = True
                session.events.append(f"+ restore {atom}")
            session.changed_portage = True


def _view_use_flags(ctx: Context, spec: HostSpec, session: WorkshopSession) -> HostSpec:
    """View, add, edit, and delete per-package USE flags in profiles/hosts/<host>/package.use."""
    while True:
        dst = spec.prof_dir / "package.use"
        if dst.is_dir():
            dst = dst / "90-host-mix"
        entries = system.read_entries(dst) if dst.is_file() else []
        rows = ["+  [Add new package.use rule]", *[f"✦  {line}" for line in entries]]
        key, sel = _run_fzf(
            rows,
            prompt=f"✿ USE flags ({spec.host}) > ",
            header="Enter: add/edit USE flags · ^X: remove rule · Esc: back",
            expect=("enter", "ctrl-x"),
            multi=False,
        )
        if not key or not sel:
            return spec
        line = sel[0]
        if line.startswith("+"):
            atom = input("Package atom (cat/pkg, blank to cancel): ").strip()
            if atom:
                _prompt_edit_use_for_atom(ctx, spec, atom, session)
            continue
        atom = line.split()[1]
        if key == "ctrl-x":
            mix._cmd_use(ctx, spec, atom, [], remove=True)
            session.changed_portage = True
            session.events.append(f"use rm {atom}")
        else:
            _prompt_edit_use_for_atom(ctx, spec, atom, session)


def _list_installed_system_units() -> list[str]:
    units: set[str] = set()
    for base in (Path("/usr/lib/systemd/system"), Path("/etc/systemd/system")):
        if not base.is_dir():
            continue
        for pat in ("*.service", "*.socket", "*.timer"):
            for p in base.glob(pat):
                if "@" not in p.name:
                    units.add(p.name)
    return sorted(units)


def _view_services(ctx: Context, spec: HostSpec, session: WorkshopSession) -> HostSpec:
    """View and toggle declared systemd services for the target host."""
    installed = _list_installed_system_units()
    while True:
        spec = system.resolve_host(ctx, spec.host)
        declared = dict(system.collect_service_entries(spec, "services"))
        rows: list[str] = []
        for unit, want_disable in declared.items():
            if want_disable:
                rows.append(f"✖  {unit:<40}  [disabled — Enter: enable · ^X: clear]")
            else:
                rows.append(f"✦  {unit:<40}  [enabled  — Enter: disable · ^X: clear]")
        for unit in installed:
            if unit not in declared:
                rows.append(f"·  {unit:<40}  [available — Enter: enable]")
        key, sel = _run_fzf(
            rows,
            prompt=f"✿ Services ({spec.host}) > ",
            header="Tab+Enter: toggle enable/disable · ^X: clear host override · Esc: back",
            expect=("enter", "ctrl-x"),
            multi=True,
        )
        if not key or not sel:
            return spec
        for line in sel:
            parts = line.split()
            if len(parts) < 2:
                continue
            mark, unit = parts[0], parts[1]
            if key == "ctrl-x":
                mix._cmd_service(ctx, spec, "rm", [unit], user=False)
                session.events.append(f"svc clear {unit}")
            elif mark == "✦":
                mix._cmd_service(ctx, spec, "disable", [unit], user=False)
                session.events.append(f"svc disable {unit}")
            else:
                mix._cmd_service(ctx, spec, "enable", [unit], user=False)
                session.events.append(f"svc enable {unit}")
            session.changed_services = True


def _registry_overlay_rows() -> list[tuple[str, str]]:
    cache = mix._overlay_cache_path()
    if not cache.is_file():
        return []
    try:
        root = ET.fromstring(cache.read_text(encoding="utf-8", errors="replace"))
    except ET.ParseError:
        return []
    rows: list[tuple[str, str]] = []
    for repo in root.findall("repo"):
        name = (repo.findtext("name") or "").strip()
        desc = (repo.findtext("description") or "").strip().replace("\n", " ")
        if name:
            rows.append((name, desc[:60]))
    return sorted(rows)


def _view_overlays(ctx: Context, spec: HostSpec, session: WorkshopSession) -> HostSpec:
    """Browse, declare, and remove third-party Portage overlays."""
    reg_rows = _registry_overlay_rows()
    reserved = {"DEFAULT", "gentoo", ctx.repo_dst.name, ctx.garden_repo_name}
    while True:
        declared = {k: v for k, v in mix.declared_overlays(spec).items() if k not in reserved}
        rows = ["+  [Add custom overlay by Git URI]"]
        for name, (uri, _conf) in sorted(declared.items()):
            rows.append(f"✦  {name:<20}  [declared — Enter to remove]  {uri}")
        for name, desc in reg_rows:
            if name not in declared:
                rows.append(f"·  {name:<20}  [official — Enter to add]     {desc}")
        key, sel = _run_fzf(
            rows,
            prompt=f"✿ Overlays ({spec.host}) > ",
            header="Enter: declare or remove overlay · Esc: back",
            expect=("enter",),
            multi=False,
        )
        if not key or not sel:
            return spec
        line = sel[0]
        if line.startswith("+"):
            name = input("Overlay name (blank to cancel): ").strip()
            if not name:
                continue
            uri = input("Git/sync URI (blank to look up Gentoo registry): ").strip() or None
            try:
                mix._cmd_overlay_add(ctx, spec, argparse.Namespace(name=name, uri=uri, sync_type="git", all_keywords=False))
                session.changed_portage = True
                session.new_overlays.append(name)
                session.events.append(f"+ overlay {name}")
            except SystemExit:
                pass
            continue
        parts = line.split()
        mark, name = parts[0], parts[1]
        try:
            if mark == "✦":
                mix._cmd_overlay_rm(ctx, spec, name)
                session.changed_portage = True
                session.events.append(f"- overlay {name}")
            else:
                mix._cmd_overlay_add(ctx, spec, argparse.Namespace(name=name, uri=None, sync_type="git", all_keywords=False))
                session.changed_portage = True
                session.new_overlays.append(name)
                session.events.append(f"+ overlay {name}")
        except SystemExit:
            pass


def _build_mixin_hub_rows(ctx: Context, spec: HostSpec, host_arch: str) -> list[str]:
    available = mixin_lib.discover_mixins(ctx)
    active = _active_mixin_names(spec)
    host_added, host_excluded = _host_package_state(spec)
    rows: list[str] = []
    for name, info in sorted(available.items(), key=lambda kv: (kv[0] not in active, kv[1].tier, kv[0])):
        if host_arch not in info.arches:
            continue
        pkgs = collect_mixin_details(ctx, info)["packages"]
        if name in active:
            excl_n = sum(1 for p in pkgs if p in host_excluded)
            mark = "✦"
            badge = f"-{excl_n} excl" if excl_n else f"{len(pkgs)} pkgs"
        else:
            picked_n = sum(1 for p in pkgs if p in host_added)
            mark = "◐" if picked_n else "·"
            badge = f"{picked_n}/{len(pkgs)} picked" if picked_n else f"{len(pkgs)} pkgs"
        ov = f"+{','.join(info.overlays)}" if info.overlays else "gentoo"
        rows.append(f"{mark}  {name:<16}  {badge:<11}  [{info.tier:<7}]  {ov:<16}  {info.summary}")
    return rows


def cmd_mix_ui(
    ctx: Context,
    spec: HostSpec,
    *,
    section: str | None = None,
    with_overlays: bool = False,
    apply: bool = False,
    yes: bool = False,
) -> None:
    if not shutil.which("fzf"):
        ui.die(f"'fzf' is required for interactive mix ui (run '{ctx.prog} mix add app-shells/fzf --apply')")

    host_arch = mix.detect_host_arch(ctx, spec)
    session = WorkshopSession(with_overlays=with_overlays)
    available = mixin_lib.discover_mixins(ctx)

    # Optional direct entry into a specific view or mixin
    if section:
        if section in ("find", "search"):
            spec = _view_find_package(ctx, spec, session)
        elif section in ("packages", "pkgs"):
            spec = _view_host_packages(ctx, spec, session)
        elif section == "use":
            spec = _view_use_flags(ctx, spec, session)
        elif section in ("services", "service"):
            spec = _view_services(ctx, spec, session)
        elif section in ("overlays", "overlay"):
            spec = _view_overlays(ctx, spec, session)
        elif section in available:
            spec = _view_mixin_packages(ctx, spec, section, session)
        else:
            ui.die(f"unknown mix ui view or mixin '{section}' (use: find|packages|use|services|overlays|<mixin>)")
    else:
        cli_bin = str(ctx.framework_root / "bin" / "locezos")
        preview_cmd = (
            f"{shlex.quote(cli_bin)} --garden {shlex.quote(str(ctx.garden_root))} "
            f"--host {shlex.quote(spec.host)} mix inspect {{2}}"
        )
        while True:
            spec = system.resolve_host(ctx, spec.host)
            rows = _build_mixin_hub_rows(ctx, spec, host_arch)
            if not rows:
                ui.info(f"No mixins available for arch '{host_arch}'")
                break
            key, sel = _run_fzf(
                rows,
                prompt=f"✿ {ctx.brand} Studio ({spec.host}) > ",
                header="Enter: customize pkgs · ^T: toggle mixin · ^F: find pkg · ^X: host pkgs · ^Y: USE · ^R: services · ^O: overlays · Esc: done",
                expect=("enter", "ctrl-t", "ctrl-f", "ctrl-x", "ctrl-y", "ctrl-r", "ctrl-o"),
                multi=True,
                preview=preview_cmd,
            )
            if not key:
                break
            if key == "ctrl-f":
                spec = _view_find_package(ctx, spec, session)
                continue
            if key == "ctrl-x":
                spec = _view_host_packages(ctx, spec, session)
                continue
            if key == "ctrl-y":
                spec = _view_use_flags(ctx, spec, session)
                continue
            if key == "ctrl-r":
                spec = _view_services(ctx, spec, session)
                continue
            if key == "ctrl-o":
                spec = _view_overlays(ctx, spec, session)
                continue

            selected = [line.split()[1] for line in sel if len(line.split()) >= 2]
            if not selected:
                continue
            if key == "enter" and len(selected) == 1:
                spec = _view_mixin_packages(ctx, spec, selected[0], session)
                continue

            # ctrl-t (or Tab multi-select + Enter): toggle whole mixin(s)
            active = _active_mixin_names(spec)
            for m in selected:
                if m in active:
                    mix._rm_mixin(ctx, spec, m)
                    session.did_remove = True
                    session.events.append(f"- mixin {m}")
                else:
                    new_ovs = mix._add_mixin(ctx, spec, host_arch, m, with_overlays=session.with_overlays)
                    session.new_overlays.extend(new_ovs)
                    session.did_add_or_use = True
                    session.events.append(f"+ mixin {m}")
                session.changed_portage = True
                spec = system.resolve_host(ctx, spec.host)

    if not session.has_changes:
        ui.info("No changes made.")
        return

    ui.banner(f"✿ {ctx.brand} · Mix Studio Summary ✦ host: {spec.host}")
    for ev in session.events:
        print(f"  ✦ {ev}")

    should_apply = apply
    if not should_apply and sys.stdin.isatty():
        ans = input("\nApply changes now (bloom / weave / prune)? [y/N]: ").strip().lower()
        should_apply = ans in ("y", "yes")

    if should_apply:
        spec = system.resolve_host(ctx, spec.host)
        if session.changed_portage:
            portage.apply_portage(ctx, spec, dry_run=False)
            if session.new_overlays:
                mix._sync_overlays(session.new_overlays)
            if session.did_add_or_use:
                packages.run_weave(ctx, spec, scope="profile", sync=False, yes=yes, dry_run=False)
            if session.did_remove:
                packages.run_prune(ctx, spec, dry_run=False)
        if session.changed_services:
            layers.ServicesLayer().reconcile(ctx, spec, dry_run=False, explicit=True)
    else:
        print()
        cmds: list[str] = []
        if session.changed_portage:
            cmds.append(f"{ctx.prog} bloom portage")
            if session.did_add_or_use:
                cmds.append(f"{ctx.prog} weave")
            if session.did_remove:
                cmds.append(f"{ctx.prog} prune")
        if session.changed_services:
            cmds.append(f"{ctx.prog} bloom services")
        ui.info(f"Next: run '{' && '.join(cmds)}'")


def _package_to_mixins_map(ctx: Context) -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    for name, info in mixin_lib.discover_mixins(ctx).items():
        for atom in collect_mixin_details(ctx, info)["packages"]:
            mapping.setdefault(atom, []).append(name)
    return mapping


def search_packages(ctx: Context, query: str, *, limit: int = 80) -> list[tuple[str, str]]:
    """Search Portage packages quickly via eix (fallback: direct /var/db/repos scan)."""
    if shutil.which("eix") and Path("/var/cache/eix/portage.eix").is_file():
        env = {**os.environ, "EIX_LIMIT": str(limit)}
        cp = subprocess.run(
            ["eix", "--pure-packages", "--format", "<category>/<name>\t<description>\n", "-A", "--", query],
            capture_output=True,
            text=True,
            env=env,
        )
        if cp.returncode == 0:
            results: list[tuple[str, str]] = []
            for line in cp.stdout.splitlines():
                if "\t" in line:
                    atom, desc = line.split("\t", 1)
                    results.append((atom.strip(), desc.strip()))
            return results

    q_low = query.lower()
    found: dict[str, str] = {}
    repos_root = Path("/var/db/repos")
    if repos_root.is_dir():
        for repo in sorted(repos_root.iterdir()):
            if not repo.is_dir():
                continue
            for cat in sorted(repo.iterdir()):
                if not cat.is_dir() or cat.name in ("eclass", "licenses", "metadata", "profiles", "scripts") or cat.name.startswith("."):
                    continue
                for pkg in sorted(cat.iterdir()):
                    if pkg.is_dir():
                        atom = f"{cat.name}/{pkg.name}"
                        if q_low in atom.lower() and atom not in found:
                            found[atom] = f"({repo.name})"
                            if len(found) >= limit:
                                return sorted(found.items())
    return sorted(found.items())


def cmd_mix_search(
    ctx: Context,
    spec: HostSpec,
    query: str,
    *,
    pick: bool = False,
    apply: bool = False,
    yes: bool = False,
) -> None:
    results = search_packages(ctx, query)
    if not results:
        ui.warn(f"No packages matched '{query}'")
        return

    pkg_mixins = _package_to_mixins_map(ctx)
    if pick:
        if not shutil.which("fzf"):
            ui.die("--pick requires 'fzf'")
        lines = []
        for atom, desc in results:
            m_tag = f" [mixin: {','.join(pkg_mixins[atom])}]" if atom in pkg_mixins else ""
            lines.append(f"{atom:<36}  {desc}{m_tag}")
        key, sel = _run_fzf(
            lines,
            prompt=f"Add to {spec.host} > ",
            header="Tab: select packages · Enter: add to host",
            expect=("enter",),
            multi=True,
        )
        if not key or not sel:
            ui.info("Cancelled — no packages added.")
            return
        host_arch = mix.detect_host_arch(ctx, spec)
        for line in sel:
            mix._add_package(ctx, spec, host_arch, line.split()[0])
        if apply:
            print()
            mix.apply_after_mix(ctx, spec, "add", new_overlays=[], yes=yes)
        else:
            print()
            ui.info(f"Next: run '{ctx.prog} bloom portage && {ctx.prog} weave' (or pass --apply)")
        return

    ui.banner(f"✿ {ctx.brand} · Search ✦ '{query}' ({len(results)} match(es))")
    for atom, desc in results:
        tag = f" {ui.paint('star', '[mixin: ' + ','.join(pkg_mixins[atom]) + ']')}" if atom in pkg_mixins else ""
        print(f"  {ui.paint('sakura', f'{atom:<34}')} {desc}{tag}")
