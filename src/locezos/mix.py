"""Interactive/declarative host composition (`locezos mix`): mixins, packages, exclusions & overlays."""

from __future__ import annotations

import argparse
import configparser
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import urllib.request
import xml.etree.ElementTree as ET

from . import layers, mixins as mixin_lib, packages, portage, system, ui
from .context import Context, HostSpec

GENTOO_OVERLAYS_XML_URL = "https://api.gentoo.org/overlays/repositories.xml"
OVERLAY_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
USE_FLAG_RE = re.compile(r"^-?[A-Za-z0-9][A-Za-z0-9_@+.-]*$")


def detect_host_arch(ctx: Context, spec: HostSpec) -> str:
    """Detect target host architecture from profiles.desc, parent base profile, or local machine."""
    desc = ctx.garden_root / "profiles" / "profiles.desc"
    if desc.is_file():
        want = f"hosts/{spec.host}"
        for line in system.read_entries(desc):
            parts = line.split()
            if len(parts) >= 2 and parts[1] == want and parts[0] in mixin_lib.VALID_ARCHES:
                return parts[0]
    for line in system.read_entries(spec.prof_dir / "parent"):
        if "/arm64/" in line:
            return "arm64"
        if "/amd64/" in line:
            return "amd64"
    return system.detect_arch("auto")[0]


def declared_overlays(spec: HostSpec) -> dict[str, tuple[str, Path]]:
    """Return {repo_name: (sync_uri, conf_file)} across host and common repos.conf dirs."""
    found: dict[str, tuple[str, Path]] = {}
    for rc_dir in portage.repos_conf_dirs(spec):
        for conf in sorted(rc_dir.glob("*.conf")):
            cp = configparser.ConfigParser(interpolation=None)
            try:
                cp.read(conf, encoding="utf-8")
            except configparser.Error:
                continue
            for sec in cp.sections():
                if sec not in found:
                    found[sec] = (cp.get(sec, "sync-uri", fallback="(local)"), conf)
    return found


def inherited_mixin_packages(spec: HostSpec) -> dict[str, str]:
    """Return {atom: mixin_name} for all packages inherited from active mixins."""
    pkgs: dict[str, str] = {}
    for mdir in spec.active_mixins:
        for line in system.read_entries(mdir / "packages"):
            if line.startswith("-"):
                pkgs.pop(line[1:], None)
            else:
                pkgs[line] = mdir.name
    return pkgs


def _read_packages_file(path: Path) -> tuple[list[str], list[str]]:
    """Split packages file into leading comment header lines and sorted atom entries."""
    if not path.is_file():
        return [], []
    header: list[str] = []
    atoms: list[str] = []
    in_header = True
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        s = raw.strip()
        if in_header and (not s or s.startswith("#")):
            header.append(raw)
        else:
            in_header = False
            if s and not s.startswith("#"):
                atoms.append(s)
    return header, atoms


def _write_packages_file(path: Path, header: list[str], atoms: list[str], host: str) -> None:
    if not header:
        header = [f"# Host-only packages for {host} (prefix with '-' to exclude an inherited mixin package)"]
    unique_sorted = sorted(set(atoms))
    lines = [*header, *unique_sorted]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")


def _append_unique_lines(path: Path, new_lines: list[str], *, section_comment: str | None = None) -> int:
    existing_text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    existing_set = {line.strip() for line in existing_text.splitlines() if line.strip() and not line.strip().startswith("#")}
    to_add = [line for line in new_lines if line.strip() not in existing_set]
    if not to_add:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    parts: list[str] = []
    if existing_text:
        parts.append(existing_text.rstrip("\n"))
        if section_comment:
            parts.append("")
    if section_comment:
        parts.append(section_comment)
    parts.extend(to_add)
    path.write_text("\n".join(parts) + "\n", encoding="utf-8")
    return len(to_add)


def _overlay_cache_path() -> Path:
    cache_home = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    return cache_home / "eselect-repo" / "repositories.xml"


def parse_overlay_xml(xml_text: str, name: str) -> tuple[str, str] | None:
    """Return (sync_type, sync_uri) for an overlay from Gentoo repositories.xml."""
    root = ET.fromstring(xml_text)
    for repo in root.findall("repo"):
        rname = (repo.findtext("name") or "").strip()
        if rname != name:
            continue
        sources = [(s.attrib.get("type", "").strip(), (s.text or "").strip()) for s in repo.findall("source")]
        for pref in ("git", "mercurial", "rsync", "svn"):
            for stype, uri in sources:
                if stype == pref and uri:
                    return stype, uri
        for stype, uri in sources:
            if stype and uri:
                return stype, uri
    return None


def lookup_gentoo_overlay(name: str, *, cache_path: Path | None = None) -> tuple[str, str] | None:
    cache = cache_path or _overlay_cache_path()
    if cache.is_file():
        try:
            found = parse_overlay_xml(cache.read_text(encoding="utf-8", errors="replace"), name)
            if found:
                return found
        except ET.ParseError:
            pass
    try:
        ui.info(f"Fetching Gentoo overlay registry ({GENTOO_OVERLAYS_XML_URL})...")
        with urllib.request.urlopen(GENTOO_OVERLAYS_XML_URL, timeout=15) as resp:
            xml_text = resp.read().decode("utf-8", errors="replace")
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(xml_text, encoding="utf-8")
        return parse_overlay_xml(xml_text, name)
    except Exception:
        return None


def _cmd_show(ctx: Context, spec: HostSpec) -> None:
    host_arch = detect_host_arch(ctx, spec)
    ui.banner(f"✿ {ctx.brand} · Mix ✦ host: {spec.host} ({host_arch})")

    ui.heading("Active mixins")
    parent_lines = system.read_entries(spec.prof_dir / "parent")
    mixin_refs = [line for line in parent_lines if "mixins/" in line]
    if not mixin_refs:
        ui.info("No mixins active (base Gentoo profile only)")
    else:
        for ref in mixin_refs:
            mname = ref.split("mixins/", 1)[1]
            is_garden = ctx.is_split_garden and (
                ref.startswith("../../") or ref.startswith(f"{ctx.garden_repo_name}:")
            )
            tag = ui.paint("star", f"{'(garden)':<10}") if is_garden else ui.paint("mist", f"{'(upstream)':<10}")
            print(f"  {ui.paint('sakura', f'{mname:<16}')} {tag}  {ui.paint('mist', ref)}")

    _, atoms = _read_packages_file(spec.prof_dir / "packages")
    added = [a for a in atoms if not a.startswith("-")]
    excluded = [a for a in atoms if a.startswith("-")]
    ui.heading(f"Host package overrides ({len(added)} added · {len(excluded)} excluded)")
    if not atoms:
        ui.info("No host-only additions or exclusions")
    else:
        for a in added:
            print(f"  {ui.paint('mint', '+')} {a}")
        for a in excluded:
            print(f"  {ui.paint('coral', '-')} {a[1:]}")

    overlays = declared_overlays(spec)
    reserved = {"DEFAULT", "gentoo", ctx.repo_dst.name, ctx.garden_repo_name}
    extra_ov = {k: v for k, v in overlays.items() if k not in reserved}
    ui.heading(f"Extra overlays ({len(extra_ov)})")
    if not extra_ov:
        ui.info("No extra overlays declared")
    else:
        for name, (uri, conf) in sorted(extra_ov.items()):
            print(f"  {ui.paint('gold', f'{name:<16}')} {uri}  {ui.paint('mist', f'({ctx.rel_display(conf)})')}")


def _ensure_overlays(ctx: Context, spec: HostSpec, overlay_names: tuple[str, ...], *, auto_add: bool, source_label: str) -> list[str]:
    if not overlay_names:
        return []
    known_ov = declared_overlays(spec)
    missing_ov = [ov for ov in overlay_names if ov not in known_ov]
    added: list[str] = []
    for ov in missing_ov:
        if auto_add:
            found = lookup_gentoo_overlay(ov)
            if not found:
                ui.warn(f"Could not auto-resolve overlay '{ov}' — run '{ctx.prog} --host {spec.host} mix overlay add {ov} <git-uri>'")
                continue
            sync_type, sync_uri = found
            conf_path = spec.host_dir / "repos.conf" / f"{ov}.conf"
            conf_path.parent.mkdir(parents=True, exist_ok=True)
            conf_path.write_text(
                system.render_template("host/overlay-repo.conf.tmpl", name=ov, sync_type=sync_type, sync_uri=sync_uri),
                encoding="utf-8",
            )
            ui.ok(f"Auto-declared overlay '{ov}' ({sync_uri}) -> {ctx.rel_display(conf_path)}")
            added.append(ov)
        else:
            ui.warn(f"{source_label} requires overlay '{ov}' — pass --with-overlays or run '{ctx.prog} --host {spec.host} mix overlay add {ov}'")
    return added


def _add_mixin(ctx: Context, spec: HostSpec, host_arch: str, name: str, *, with_overlays: bool = False) -> list[str]:
    available = mixin_lib.discover_mixins(ctx)
    info = available.get(name)
    if info is None:
        ui.die(f"unknown mixin '{name}' (run '{ctx.prog} mixins' to list available)")
    if host_arch not in info.arches:
        ui.die(f"mixin '{name}' does not support host '{spec.host}' arch '{host_arch}' (supported: {', '.join(info.arches)})")

    parent_path = spec.prof_dir / "parent"
    lines = parent_path.read_text(encoding="utf-8", errors="replace").splitlines() if parent_path.is_file() else []
    active_names = {l.strip().split("mixins/", 1)[1] for l in lines if "mixins/" in l and not l.strip().startswith("#")}
    if name in active_names:
        ui.ok(f"Mixin '{name}' is already active on {spec.host}")
    else:
        while lines and not lines[-1].strip():
            lines.pop()
        lines.append(info.parent_ref)
        parent_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        ui.ok(f"Added mixin '{name}' ({info.parent_ref}) -> {ctx.rel_display(parent_path)}")

    return _ensure_overlays(ctx, spec, info.overlays, auto_add=with_overlays, source_label=f"Mixin '{name}'")


def _add_package(ctx: Context, spec: HostSpec, host_arch: str, raw_target: str) -> None:
    overlay: str | None = None
    atom = raw_target.strip()
    if "::" in atom:
        atom, overlay = atom.split("::", 1)
    if atom.startswith("-") or not mixin_lib.ATOM_RE.match(atom):
        ui.die(f"invalid package atom '{raw_target}' (expected 'cat/pkg' or 'cat/pkg::overlay')")

    pkgs_path = spec.prof_dir / "packages"
    header, atoms = _read_packages_file(pkgs_path)
    inherited = inherited_mixin_packages(spec)

    restored = False
    if f"-{atom}" in atoms:
        atoms = [a for a in atoms if a != f"-{atom}"]
        restored = True

    if restored and atom in inherited:
        _write_packages_file(pkgs_path, header, atoms, spec.host)
        ui.ok(f"Restored inherited package '{atom}' (removed exclusion '-{atom}' from {ctx.rel_display(pkgs_path)})")
    elif atom in atoms:
        ui.ok(f"Package '{atom}' is already in {ctx.rel_display(pkgs_path)}")
    elif atom in inherited:
        ui.ok(f"Package '{atom}' is already inherited from mixin '{inherited[atom]}'")
    else:
        atoms.append(atom)
        _write_packages_file(pkgs_path, header, atoms, spec.host)
        ui.ok(f"Added package '{atom}' -> {ctx.rel_display(pkgs_path)}")

    if overlay and overlay != "gentoo":
        if not OVERLAY_NAME_RE.match(overlay):
            ui.die(f"invalid overlay name '{overlay}'")
        ov_kw_path = spec.host_dir / "package.accept_keywords" / "00-overlays"
        existing = ov_kw_path.read_text(encoding="utf-8", errors="replace") if ov_kw_path.is_file() else ""
        wildcard_present = any(
            line.strip().startswith(f"*/*::{overlay}")
            for line in existing.splitlines()
            if not line.strip().startswith("#")
        )
        if not wildcard_present:
            added_n = _append_unique_lines(
                ov_kw_path,
                [f"{atom}::{overlay} ~{host_arch}"],
                section_comment=f"# Single-package keyword for {overlay} overlay",
            )
            if added_n:
                ui.ok(f"Unlocked keyword '{atom}::{overlay} ~{host_arch}' -> {ctx.rel_display(ov_kw_path)}")
        known_ov = declared_overlays(spec)
        if overlay not in known_ov:
            ui.warn(f"Overlay '{overlay}' is not declared in repos.conf yet — run '{ctx.prog} --host {spec.host} mix overlay add {overlay} [git-uri]'")
        ui.info("Tip: if extra ~arch dependencies are needed, 'weave' will write them to zz-autounmask -> run 'gather portage'")


def _rm_mixin(ctx: Context, spec: HostSpec, name: str) -> None:
    parent_path = spec.prof_dir / "parent"
    if not parent_path.is_file():
        ui.warn(f"Mixin '{name}' is not active on {spec.host}")
        return
    old_lines = parent_path.read_text(encoding="utf-8", errors="replace").splitlines()
    new_lines = [
        line for line in old_lines
        if not ("mixins/" in line and not line.strip().startswith("#") and line.strip().split("mixins/", 1)[1] == name)
    ]
    if len(new_lines) == len(old_lines):
        ui.warn(f"Mixin '{name}' is not active on {spec.host}")
        return
    parent_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    ui.ok(f"Removed mixin '{name}' from {ctx.rel_display(parent_path)}")


def _prune_overlay_keywords(ctx: Context, spec: HostSpec, match_fn, label: str) -> None:
    ov_kw_path = spec.host_dir / "package.accept_keywords" / "00-overlays"
    if not ov_kw_path.is_file():
        return
    old_lines = ov_kw_path.read_text(encoding="utf-8", errors="replace").splitlines()
    new_lines = [l for l in old_lines if not match_fn(l)]
    if len(new_lines) == len(old_lines):
        return
    has_active = any(l.strip() and not l.strip().startswith("#") for l in new_lines)
    if not has_active:
        ov_kw_path.unlink()
        ui.ok(f"Cleaned {label} entries and removed empty {ctx.rel_display(ov_kw_path)}")
    else:
        ov_kw_path.write_text("\n".join(new_lines).rstrip("\n") + "\n", encoding="utf-8")
        ui.ok(f"Cleaned {label} keyword entries from {ctx.rel_display(ov_kw_path)}")


def _rm_package(ctx: Context, spec: HostSpec, raw_target: str) -> None:
    atom = raw_target.split("::", 1)[0].strip().lstrip("-")
    if not mixin_lib.ATOM_RE.match(atom):
        ui.die(f"invalid package atom '{raw_target}' (expected 'cat/pkg')")

    pkgs_path = spec.prof_dir / "packages"
    header, atoms = _read_packages_file(pkgs_path)
    inherited = inherited_mixin_packages(spec)

    changed = False
    if atom in atoms:
        atoms = [a for a in atoms if a != atom]
        changed = True
        ui.ok(f"Removed host package '{atom}' from {ctx.rel_display(pkgs_path)}")

    if atom in inherited:
        excl = f"-{atom}"
        if excl in atoms:
            ui.ok(f"Inherited package '{atom}' (from mixin '{inherited[atom]}') is already excluded")
        else:
            atoms.append(excl)
            changed = True
            ui.ok(f"Excluded inherited package '{excl}' (from mixin '{inherited[atom]}') -> {ctx.rel_display(pkgs_path)}")
    elif not changed:
        ui.warn(f"Package '{atom}' is not in host packages or any active mixin on {spec.host}")

    if changed:
        _write_packages_file(pkgs_path, header, atoms, spec.host)

    _prune_overlay_keywords(
        ctx,
        spec,
        lambda l: not l.strip().startswith("#") and l.strip().startswith(f"{atom}::"),
        f"'{atom}::*'",
    )


def _collect_mixin_chain_dirs(ctx: Context, mdir: Path) -> list[Path]:
    """Return [ancestor..., mdir] so picking from a garden override also inherits upstream USE/keywords."""
    chain = list(system.resolve_mixin_chain(ctx, mdir))
    if mdir not in chain:
        chain.append(mdir)
    return chain


def _cmd_pick(
    ctx: Context, spec: HostSpec, mixin_name: str, queries: list[str], *, with_overlays: bool = False,
) -> list[str]:
    available = mixin_lib.discover_mixins(ctx)
    info = available.get(mixin_name)
    if info is None:
        ui.die(f"unknown mixin '{mixin_name}' (run '{ctx.prog} mixins' to list available)")

    dirs = _collect_mixin_chain_dirs(ctx, info.path)
    mixin_atoms: list[str] = []
    for d in dirs:
        for line in system.read_entries(d / "packages"):
            if line.startswith("-"):
                mixin_atoms = [a for a in mixin_atoms if a != line[1:]]
            elif line not in mixin_atoms:
                mixin_atoms.append(line)

    if not mixin_atoms:
        ui.die(f"mixin '{mixin_name}' declares no packages")

    picked_atoms: list[str] = []
    for q in queries:
        if q in mixin_atoms:
            picked_atoms.append(q)
            continue
        suffix_hits = [a for a in mixin_atoms if a.split("/", 1)[-1] == q]
        if len(suffix_hits) == 1:
            picked_atoms.append(suffix_hits[0])
        elif len(suffix_hits) > 1:
            ui.die(f"ambiguous package name '{q}' in mixin '{mixin_name}': {', '.join(suffix_hits)}")
        else:
            ui.die(f"package '{q}' not found in mixin '{mixin_name}' (available: {', '.join(mixin_atoms)})")

    pkgs_path = spec.prof_dir / "packages"
    header, atoms = _read_packages_file(pkgs_path)
    for atom in picked_atoms:
        atoms = [a for a in atoms if a != f"-{atom}"]
        if atom not in atoms:
            atoms.append(atom)
    _write_packages_file(pkgs_path, header, atoms, spec.host)
    ui.ok(f"Picked {len(picked_atoms)} package(s) from '{mixin_name}': {', '.join(picked_atoms)}")

    # Copy matching package.use and package.accept_keywords rules from the mixin chain
    for fname in ("package.use", "package.accept_keywords"):
        matched_rules: list[str] = []
        for d in dirs:
            for line in system.read_entries(d / fname):
                tok = line.split()[0]
                base_tok = re.sub(r"^[<>=~]+", "", tok).split(":", 1)[0]
                if any(base_tok == atom or re.match(rf"^{re.escape(atom)}-\d", base_tok) for atom in picked_atoms):
                    matched_rules.append(line)
        if matched_rules:
            dst = spec.prof_dir / fname
            if dst.is_dir():
                dst = dst / f"90-picked-{mixin_name}"
            n = _append_unique_lines(dst, matched_rules, section_comment=f"# Picked from mixin '{mixin_name}'")
            if n:
                ui.ok(f"Copied {n} {fname} rule(s) -> {ctx.rel_display(dst)}")

    return _ensure_overlays(ctx, spec, info.overlays, auto_add=with_overlays, source_label=f"Mixin '{mixin_name}'")


def _cmd_overlay_add(ctx: Context, spec: HostSpec, args: argparse.Namespace) -> None:
    name = args.name
    reserved = {"DEFAULT", "gentoo", ctx.repo_dst.name, ctx.garden_repo_name}
    if name in reserved or not OVERLAY_NAME_RE.match(name):
        ui.die(f"invalid overlay name '{name}'")

    sync_type = args.sync_type
    sync_uri = args.uri
    if not sync_uri:
        found = lookup_gentoo_overlay(name)
        if not found:
            ui.die(f"overlay '{name}' not found in Gentoo registry — pass its Git URL explicitly: {ctx.prog} mix overlay add {name} <git-uri>")
        sync_type, sync_uri = found
        ui.ok(f"Resolved overlay '{name}' from Gentoo registry ({sync_type}: {sync_uri})")

    conf_path = spec.host_dir / "repos.conf" / f"{name}.conf"
    conf_path.parent.mkdir(parents=True, exist_ok=True)
    conf_path.write_text(
        system.render_template("host/overlay-repo.conf.tmpl", name=name, sync_type=sync_type, sync_uri=sync_uri),
        encoding="utf-8",
    )
    ui.ok(f"Declared overlay '{name}' -> {ctx.rel_display(conf_path)}")

    if args.all_keywords:
        host_arch = detect_host_arch(ctx, spec)
        ov_kw_path = spec.host_dir / "package.accept_keywords" / "00-overlays"
        n = _append_unique_lines(
            ov_kw_path,
            [f"*/*::{name} ~{host_arch}"],
            section_comment=f"# Allow packages from {name} overlay",
        )
        if n:
            ui.ok(f"Unlocked all keywords '*/*::{name} ~{host_arch}' -> {ctx.rel_display(ov_kw_path)}")


def _cmd_overlay_rm(ctx: Context, spec: HostSpec, name: str) -> None:
    reserved = {"DEFAULT", "gentoo", ctx.repo_dst.name, ctx.garden_repo_name}
    if name in reserved:
        ui.die(f"cannot remove built-in repository '{name}'")

    conf_path = spec.host_dir / "repos.conf" / f"{name}.conf"
    if conf_path.is_file():
        conf_path.unlink()
        ui.ok(f"Removed {ctx.rel_display(conf_path)}")
    else:
        ui.warn(f"No host overlay config found at {ctx.rel_display(conf_path)}")

    ov_pat = re.compile(rf"::{re.escape(name)}(?:\s|$)")
    _prune_overlay_keywords(
        ctx,
        spec,
        lambda l: bool(ov_pat.search(l)) and not l.strip().startswith("#"),
        f"'::{name}'",
    )


def _cmd_use(ctx: Context, spec: HostSpec, atom: str, flags: list[str], *, remove: bool = False) -> None:
    atom = atom.strip()
    if atom.startswith("*/*") or atom.startswith("-") or not mixin_lib.ATOM_RE.match(atom):
        ui.die(f"invalid package atom '{atom}' (Portage profile package.use expects 'cat/pkg', no '*/*' wildcards)")

    dst = spec.prof_dir / "package.use"
    if dst.is_dir():
        dst = dst / "90-host-mix"
    lines = dst.read_text(encoding="utf-8", errors="replace").splitlines() if dst.is_file() else []

    if remove:
        new_lines = [l for l in lines if not (l.strip() and not l.strip().startswith("#") and l.strip().split()[0] == atom)]
        if len(new_lines) == len(lines):
            ui.warn(f"No package.use entry found for '{atom}' in {ctx.rel_display(dst)}")
            return
        dst.write_text(("\n".join(new_lines).rstrip("\n") + "\n") if new_lines else "", encoding="utf-8")
        ui.ok(f"Removed package.use entry for '{atom}' from {ctx.rel_display(dst)}")
        return

    if not flags:
        ui.die("specify at least one USE flag (e.g. 'vaapi -dvd'), or pass --rm to delete")
    for fl in flags:
        if ":" in fl or not USE_FLAG_RE.match(fl):
            ui.die(f"invalid USE flag '{fl}' (profile package.use forbids USE_EXPAND ':' syntax; set in make.defaults)")

    def _merge_flags(existing: list[str], incoming: list[str]) -> list[str]:
        by_base: dict[str, str] = {}
        for f in [*existing, *incoming]:
            by_base[f.lstrip("-")] = f
        return [by_base[k] for k in sorted(by_base)]

    updated = False
    out_lines: list[str] = []
    for raw in lines:
        s = raw.strip()
        if s and not s.startswith("#") and s.split()[0] == atom:
            merged = _merge_flags(s.split()[1:], flags)
            out_lines.append(f"{atom} {' '.join(merged)}")
            updated = True
        else:
            out_lines.append(raw)
    if not updated:
        if not out_lines:
            out_lines.append(f"# Host-specific USE flags for {spec.host}")
        merged = _merge_flags([], flags)
        out_lines.append(f"{atom} {' '.join(merged)}")

    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text("\n".join(out_lines).rstrip("\n") + "\n", encoding="utf-8")
    final_line = next(l for l in reversed(out_lines) if l.startswith(f"{atom} "))
    ui.ok(f"Set USE flags: {final_line} -> {ctx.rel_display(dst)}")


def _normalize_unit(name: str) -> str:
    u = name.strip().lstrip("-")
    if not u or any(ch.isspace() for ch in u):
        ui.die(f"invalid systemd unit name '{name}'")
    return u if "." in u else f"{u}.service"


def _cmd_service(ctx: Context, spec: HostSpec, svc_action: str, units: list[str], *, user: bool = False) -> None:
    fname = "user-services" if user else "services"
    path = spec.host_dir / fname
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines() if path.is_file() else []
    if not lines:
        lines = [f"# Host-specific {'user ' if user else ''}systemd services for {spec.host} (prefix with '-' to disable)"]

    for raw_u in units:
        unit = _normalize_unit(raw_u)
        lines = [
            l for l in lines
            if not (l.strip() and not l.strip().startswith("#") and l.strip().lstrip("-") == unit)
        ]
        if svc_action == "enable":
            lines.append(unit)
            ui.ok(f"Declared {fname}: enable {unit} -> {ctx.rel_display(path)}")
        elif svc_action == "disable":
            lines.append(f"-{unit}")
            ui.ok(f"Declared {fname}: disable -{unit} -> {ctx.rel_display(path)}")
        elif svc_action == "rm":
            ui.ok(f"Removed {unit} override from {ctx.rel_display(path)}")

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")


def _cmd_adopt(ctx: Context, spec: HostSpec, requested: list[str], *, adopt_all: bool = False, apply: bool = False) -> None:
    prof, world, _ = portage.load_profile_and_world(ctx)
    if prof is None:
        ui.die("Portage API unavailable — cannot inspect @world vs @profile")
    adhoc = sorted(p for p in world - prof if not p.startswith("cross-"))

    chosen: list[str]
    if requested:
        chosen = []
        for atom in requested:
            if not mixin_lib.ATOM_RE.match(atom) or atom.startswith("-"):
                ui.die(f"invalid package atom '{atom}'")
            chosen.append(atom)
    elif not adhoc:
        ui.ok("No ad-hoc packages in /var/lib/portage/world — everything is already declarative!")
        return
    elif adopt_all:
        chosen = adhoc
    elif sys.stdin.isatty() and sys.stdout.isatty() and shutil.which("fzf"):
        proc = subprocess.run(
            ["fzf", "--multi", "--prompt", f"Adopt into {spec.host} > ", "--header", "Tab: select ad-hoc @world packages to adopt · Enter: confirm"],
            input="\n".join(adhoc) + "\n",
            text=True,
            capture_output=True,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            ui.info("No packages selected.")
            return
        chosen = [l.strip() for l in proc.stdout.splitlines() if l.strip()]
    else:
        ui.heading(f"Ad-hoc @world packages not yet in @profile ({len(adhoc)})")
        for a in adhoc:
            print(f"  {ui.paint('gold', '+')} {a}")
        print()
        ui.info(f"Run '{ctx.prog} mix adopt <cat/pkg> ...' or '{ctx.prog} mix adopt --all' (add --apply to bloom & deselect)")
        return

    pkgs_path = spec.prof_dir / "packages"
    header, atoms = _read_packages_file(pkgs_path)
    added = 0
    for atom in chosen:
        atoms = [a for a in atoms if a != f"-{atom}"]
        if atom not in atoms:
            atoms.append(atom)
            added += 1
    _write_packages_file(pkgs_path, header, atoms, spec.host)
    ui.ok(f"Adopted {added} package(s) into {ctx.rel_display(pkgs_path)}: {', '.join(chosen)}")

    if apply:
        portage.apply_portage(ctx, spec, dry_run=False)
        to_deselect = [a for a in chosen if a in world]
        if to_deselect:
            ui.info(f"Deselecting {len(to_deselect)} adopted package(s) from /var/lib/portage/world")
            system.run(["emerge", "--deselect=y", *to_deselect], sudo=True)
            ui.ok("Deselected adopted packages from @world (now owned by @profile)")


def _sync_overlays(overlay_names: list[str]) -> None:
    for ov in dict.fromkeys(overlay_names):
        ui.heading(f"Syncing newly declared overlay '{ov}'")
        if shutil.which("emaint"):
            system.run(["emaint", "sync", "-r", ov], sudo=True)
        else:
            system.run(["emerge", "--sync", ov], sudo=True)


def apply_after_mix(ctx: Context, spec: HostSpec, action: str, *, new_overlays: list[str], yes: bool = False) -> None:
    """Apply Portage/service changes immediately when --apply is passed to 'mix'."""
    spec = system.resolve_host(ctx, spec.host)
    if action == "service":
        layers.ServicesLayer().reconcile(ctx, spec, dry_run=False, explicit=True)
        return
    if action == "overlay":
        portage.apply_portage(ctx, spec, dry_run=False)
        if new_overlays:
            _sync_overlays(new_overlays)
        return
    if action == "rm":
        packages.run_prune(ctx, spec, dry_run=False)
        return
    portage.apply_portage(ctx, spec, dry_run=False)
    if new_overlays:
        _sync_overlays(new_overlays)
    packages.run_weave(ctx, spec, scope="profile", sync=False, yes=yes, dry_run=False)


def cmd_mix(ctx: Context, args: argparse.Namespace) -> None:
    from . import mix_ui

    spec = system.resolve_host(ctx, args.host)
    action = args.mix_action or "show"

    if action == "show":
        _cmd_show(ctx, spec)
        return
    if action == "inspect":
        mix_ui.cmd_mix_inspect(ctx, spec, args.mixin)
        return
    if action == "ui":
        mix_ui.cmd_mix_ui(ctx, spec, section=args.section, with_overlays=args.with_overlays, apply=args.apply, yes=args.yes)
        return
    if action == "search":
        mix_ui.cmd_mix_search(ctx, spec, args.query, pick=args.pick, apply=args.apply, yes=args.yes)
        return

    host_arch = detect_host_arch(ctx, spec)
    ui.banner(f"✿ {ctx.brand} · Mix ✦ host: {spec.host} [{action}]")

    new_overlays: list[str] = []
    if action == "add":
        with_ov = getattr(args, "with_overlays", False)
        for tgt in args.targets:
            if "/" in tgt:
                _add_package(ctx, spec, host_arch, tgt)
            else:
                new_overlays.extend(_add_mixin(ctx, spec, host_arch, tgt, with_overlays=with_ov))
                spec = system.resolve_host(ctx, spec.host)
    elif action == "rm":
        for tgt in args.targets:
            if "/" in tgt:
                _rm_package(ctx, spec, tgt)
            else:
                _rm_mixin(ctx, spec, tgt)
                spec = system.resolve_host(ctx, spec.host)
    elif action == "pick":
        new_overlays.extend(_cmd_pick(ctx, spec, args.mixin, args.packages, with_overlays=getattr(args, "with_overlays", False)))
    elif action == "use":
        _cmd_use(ctx, spec, args.atom, args.flags, remove=args.rm)
    elif action == "service":
        _cmd_service(ctx, spec, args.svc_action, args.units, user=args.user)
    elif action == "adopt":
        _cmd_adopt(ctx, spec, args.packages, adopt_all=args.all, apply=args.apply)
        return
    elif action == "overlay":
        if args.overlay_action == "add":
            _cmd_overlay_add(ctx, spec, args)
            new_overlays.append(args.name)
        elif args.overlay_action == "rm":
            _cmd_overlay_rm(ctx, spec, args.name)

    if getattr(args, "apply", False):
        print()
        apply_after_mix(ctx, spec, action, new_overlays=new_overlays, yes=getattr(args, "yes", False))
    else:
        print()
        if action == "service":
            ui.info(f"Next: run '{ctx.prog} bloom services' (or pass --apply next time)")
        elif action == "rm":
            ui.info(f"Next: run '{ctx.prog} bloom portage && {ctx.prog} prune' (or pass --apply)")
        else:
            ui.info(f"Next: run '{ctx.prog} bloom portage && {ctx.prog} weave' (or pass --apply)")
