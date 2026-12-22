"""Pure domain operations for host composition: profiles, packages, USE flags, services, overlays & search.

Both `mix.py` (CLI) and `draft.py` / `mix_tui.py` (TUI) depend strictly one-way on this module,
with zero `argparse` objects and zero cross-module private calls.
"""

from __future__ import annotations

import configparser
import os
from pathlib import Path
import re
import shutil
import subprocess
import urllib.request
import xml.etree.ElementTree as ET

from . import config, mixins as mixin_lib, portage, system, ui
from .context import Context, HostSpec

GENTOO_OVERLAYS_XML_URL = "https://api.gentoo.org/overlays/repositories.xml"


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


def declared_overlays(spec: HostSpec) -> dict[str, tuple[str, str, Path]]:
    """Return {repo_name: (sync_type, sync_uri, conf_file)} across host and common repos.conf dirs."""
    found: dict[str, tuple[str, str, Path]] = {}
    for rc_dir in portage.repos_conf_dirs(spec):
        for conf in sorted(rc_dir.glob("*.conf")):
            cp = configparser.ConfigParser(interpolation=None)
            try:
                cp.read(conf, encoding="utf-8")
            except configparser.Error:
                continue
            for sec in cp.sections():
                if sec not in found:
                    stype = cp.get(sec, "sync-type", fallback="git")
                    suri = cp.get(sec, "sync-uri", fallback="(local)")
                    found[sec] = (stype, suri, conf)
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


def read_packages_file(path: Path) -> tuple[list[str], list[str]]:
    """Split packages file into leading comment header lines and atom entries."""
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


def write_packages_file(path: Path, header: list[str], atoms: list[str], host: str) -> None:
    if not header:
        header = [f"# Host-only packages for {host} (prefix with '-' to exclude an inherited mixin package)"]
    lines = [*header, *sorted(set(atoms))]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")


def host_package_state(spec: HostSpec) -> tuple[set[str], set[str]]:
    _, atoms = read_packages_file(spec.prof_dir / "packages")
    return (
        {a for a in atoms if not a.startswith("-")},
        {a[1:] for a in atoms if a.startswith("-")},
    )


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


def collect_mixin_chain_dirs(ctx: Context, mdir: Path) -> list[Path]:
    """Return [ancestor..., mdir] so inspecting/picking a garden override inherits upstream rules."""
    chain = list(system.resolve_mixin_chain(ctx, mdir))
    if mdir not in chain:
        chain.append(mdir)
    return chain


def collect_mixin_details(ctx: Context, info: mixin_lib.MixinInfo) -> dict[str, list[str]]:
    """Aggregate effective packages, USE flags, keywords, services, and target /etc paths across a mixin chain."""
    dirs = collect_mixin_chain_dirs(ctx, info.path)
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
                    etc_files.append("/etc/" + system.etc_rel_path(etc_dir, f).as_posix())

    return {
        "packages": sorted(pkgs),
        "package.use": use_rules,
        "package.accept_keywords": kw_rules,
        "services": list(dict.fromkeys(svcs)),
        "etc": sorted(set(etc_files)),
    }


def package_to_mixins_map(ctx: Context) -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    for name, info in mixin_lib.discover_mixins(ctx).items():
        for atom in collect_mixin_details(ctx, info)["packages"]:
            mapping.setdefault(atom, []).append(name)
    return mapping


def list_installed_units(*, user: bool = False) -> list[str]:
    bases = (
        (Path("/usr/lib/systemd/user"), Path("/etc/systemd/user"))
        if user
        else (Path("/usr/lib/systemd/system"), Path("/etc/systemd/system"))
    )
    units: set[str] = set()
    for base in bases:
        if not base.is_dir():
            continue
        for pat in ("*.service", "*.socket", "*.timer"):
            for p in base.glob(pat):
                if "@" not in p.name:
                    units.add(p.name)
    return sorted(units)


def validate_port_spec(token: str) -> bool:
    """Validate a single port ('443') or range ('61001-61999') for nftables/host.toml."""
    if "-" in token:
        parts = token.split("-", 1)
        if not (parts[0].isdigit() and parts[1].isdigit()):
            return False
        lo, hi = int(parts[0]), int(parts[1])
        return 1 <= lo <= hi <= 65535
    return token.isdigit() and 1 <= int(token) <= 65535


def _format_toml_value(val: object) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, str):
        escaped = val.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    if isinstance(val, list):
        return "[" + ", ".join(_format_toml_value(v) for v in val) + "]"
    return f'"{val}"'


def write_host_network_config(
    ctx: Context,
    spec: HostSpec,
    *,
    ssh_port: int,
    open_tcp_ports: list[str],
    open_udp_ports: list[str],
    forward_policy: str,
) -> None:
    """Persist declarative `[network]` settings into `hosts/<host>/host.toml` (removes file if all defaults)."""
    cfg_path = spec.host_dir / "host.toml"
    existing = system.load_host_config(spec)
    other_sections = {k: v for k, v in existing.items() if k != "network"}

    net: dict[str, object] = {}
    if ssh_port != 22:
        net["ssh_port"] = ssh_port
    if open_tcp_ports:
        net["open_tcp_ports"] = [int(p) if p.isdigit() else p for p in open_tcp_ports]
    if open_udp_ports:
        net["open_udp_ports"] = [int(p) if p.isdigit() else p for p in open_udp_ports]
    if forward_policy != "drop":
        net["forward_policy"] = forward_policy

    if not net and not other_sections:
        if cfg_path.is_file():
            cfg_path.unlink()
            ui.ok(f"Reset network defaults and removed {ctx.rel_display(cfg_path)}")
        return

    lines = ["# Declarative host parameters (cross-module wiring for hardening/nftables/fail2ban/sshd)"]
    if net:
        lines.append("[network]")
        for k, v in net.items():
            lines.append(f"{k} = {_format_toml_value(v)}")
    for sec, tbl in other_sections.items():
        if isinstance(tbl, dict):
            lines.append("")
            lines.append(f"[{sec}]")
            for k, v in tbl.items():
                lines.append(f"{k} = {_format_toml_value(v)}")
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    ui.ok(f"Updated host network config -> {ctx.rel_display(cfg_path)}")


# ---------------------------------------------------------------------------
# Gentoo overlay XML registry (single parser shared by CLI & TUI)
# ---------------------------------------------------------------------------

def overlay_cache_path() -> Path:
    cache_home = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    return cache_home / "eselect-repo" / "repositories.xml"


def parse_overlay_entries(xml_text: str) -> list[tuple[str, str, str, str]]:
    """Return sorted [(name, description, sync_type, sync_uri)] from Gentoo repositories.xml."""
    root = ET.fromstring(xml_text)
    rows: list[tuple[str, str, str, str]] = []
    for repo in root.findall("repo"):
        name = (repo.findtext("name") or "").strip()
        if not name:
            continue
        desc = (repo.findtext("description") or "").strip().replace("\n", " ")
        sources = [(s.attrib.get("type", "").strip(), (s.text or "").strip()) for s in repo.findall("source")]
        chosen = next(
            ((t, u) for pref in ("git", "mercurial", "rsync", "svn") for t, u in sources if t == pref and u),
            None,
        ) or next(((t, u) for t, u in sources if t and u), None)
        if chosen:
            rows.append((name, desc, chosen[0], chosen[1]))
    return sorted(rows)


def parse_overlay_xml(xml_text: str, name: str) -> tuple[str, str] | None:
    """Return (sync_type, sync_uri) for a single named overlay from repositories.xml."""
    for rname, _desc, stype, suri in parse_overlay_entries(xml_text):
        if rname == name:
            return stype, suri
    return None


def load_overlay_registry(*, cache_path: Path | None = None) -> list[tuple[str, str, str, str]]:
    cache = cache_path or overlay_cache_path()
    if not cache.is_file():
        return []
    try:
        return parse_overlay_entries(cache.read_text(encoding="utf-8", errors="replace"))
    except ET.ParseError:
        return []


def lookup_gentoo_overlay(name: str, *, cache_path: Path | None = None) -> tuple[str, str] | None:
    cache = cache_path or overlay_cache_path()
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


def search_packages(ctx: Context, query: str, *, limit: int = 80) -> list[tuple[str, str]]:
    """Search Portage packages quickly via eix -A (fallback: direct /var/db/repos scan)."""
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


# ---------------------------------------------------------------------------
# Declarative mutators (shared by CLI & HostDraft.commit)
# ---------------------------------------------------------------------------

def ensure_overlays(
    ctx: Context,
    spec: HostSpec,
    overlay_names: tuple[str, ...],
    *,
    auto_add: bool,
    source_label: str,
) -> list[str]:
    if not overlay_names:
        return []
    known_ov = declared_overlays(spec)
    added: list[str] = []
    for ov in overlay_names:
        if ov in known_ov:
            continue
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


def add_mixin(ctx: Context, spec: HostSpec, host_arch: str, name: str, *, with_overlays: bool = False) -> list[str]:
    available = mixin_lib.discover_mixins(ctx)
    info = available.get(name)
    if info is None:
        ui.die(f"unknown mixin '{name}' (run '{ctx.prog} mixins' to list available)")
    if host_arch not in info.arches:
        ui.die(f"mixin '{name}' does not support host '{spec.host}' arch '{host_arch}' (supported: {', '.join(info.arches)})")

    parent_path = spec.prof_dir / "parent"
    lines = parent_path.read_text(encoding="utf-8", errors="replace").splitlines() if parent_path.is_file() else []
    active_names = set(system.active_mixin_names(spec))
    if name in active_names:
        ui.ok(f"Mixin '{name}' is already active on {spec.host}")
    else:
        while lines and not lines[-1].strip():
            lines.pop()
        lines.append(info.parent_ref)
        parent_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        ui.ok(f"Added mixin '{name}' ({info.parent_ref}) -> {ctx.rel_display(parent_path)}")

    return ensure_overlays(ctx, spec, info.overlays, auto_add=with_overlays, source_label=f"Mixin '{name}'")


def rm_mixin(ctx: Context, spec: HostSpec, name: str) -> None:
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


def add_package(ctx: Context, spec: HostSpec, host_arch: str, raw_target: str) -> None:
    overlay: str | None = None
    atom = raw_target.strip()
    if "::" in atom:
        atom, overlay = atom.split("::", 1)
    if atom.startswith("-") or not config.ATOM_RE.match(atom):
        ui.die(f"invalid package atom '{raw_target}' (expected 'cat/pkg' or 'cat/pkg::overlay')")

    pkgs_path = spec.prof_dir / "packages"
    header, atoms = read_packages_file(pkgs_path)
    inherited = inherited_mixin_packages(spec)

    restored = False
    if f"-{atom}" in atoms:
        atoms = [a for a in atoms if a != f"-{atom}"]
        restored = True

    if restored and atom in inherited:
        write_packages_file(pkgs_path, header, atoms, spec.host)
        ui.ok(f"Restored inherited package '{atom}' (removed exclusion '-{atom}' from {ctx.rel_display(pkgs_path)})")
    elif atom in atoms:
        ui.ok(f"Package '{atom}' is already in {ctx.rel_display(pkgs_path)}")
    elif atom in inherited:
        ui.ok(f"Package '{atom}' is already inherited from mixin '{inherited[atom]}'")
    else:
        atoms.append(atom)
        write_packages_file(pkgs_path, header, atoms, spec.host)
        ui.ok(f"Added package '{atom}' -> {ctx.rel_display(pkgs_path)}")

    if overlay and overlay != "gentoo":
        if not config.REPO_NAME_RE.match(overlay):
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
        if overlay not in declared_overlays(spec):
            ui.warn(f"Overlay '{overlay}' is not declared in repos.conf yet — run '{ctx.prog} --host {spec.host} mix overlay add {overlay} [git-uri]'")
        ui.info("Tip: if extra ~arch dependencies are needed, 'weave' will write them to zz-autounmask -> run 'gather portage'")


def rm_package(ctx: Context, spec: HostSpec, raw_target: str) -> None:
    atom = raw_target.split("::", 1)[0].strip().lstrip("-")
    if not config.ATOM_RE.match(atom):
        ui.die(f"invalid package atom '{raw_target}' (expected 'cat/pkg')")

    pkgs_path = spec.prof_dir / "packages"
    header, atoms = read_packages_file(pkgs_path)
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
        write_packages_file(pkgs_path, header, atoms, spec.host)

    _prune_overlay_keywords(
        ctx,
        spec,
        lambda l: not l.strip().startswith("#") and l.strip().startswith(f"{atom}::"),
        f"'{atom}::*'",
    )


def pick_from_mixin(
    ctx: Context,
    spec: HostSpec,
    mixin_name: str,
    queries: list[str],
    *,
    with_overlays: bool = False,
) -> list[str]:
    available = mixin_lib.discover_mixins(ctx)
    info = available.get(mixin_name)
    if info is None:
        ui.die(f"unknown mixin '{mixin_name}' (run '{ctx.prog} mixins' to list available)")

    dirs = collect_mixin_chain_dirs(ctx, info.path)
    mixin_atoms = collect_mixin_details(ctx, info)["packages"]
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
    header, atoms = read_packages_file(pkgs_path)
    for atom in picked_atoms:
        atoms = [a for a in atoms if a != f"-{atom}"]
        if atom not in atoms:
            atoms.append(atom)
    write_packages_file(pkgs_path, header, atoms, spec.host)
    ui.ok(f"Picked {len(picked_atoms)} package(s) from '{mixin_name}': {', '.join(picked_atoms)}")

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

    return ensure_overlays(ctx, spec, info.overlays, auto_add=with_overlays, source_label=f"Mixin '{mixin_name}'")


def add_overlay(
    ctx: Context,
    spec: HostSpec,
    name: str,
    *,
    uri: str | None = None,
    sync_type: str = "git",
    all_keywords: bool = False,
) -> None:
    if name in ctx.reserved_repos or not config.REPO_NAME_RE.match(name):
        ui.die(f"invalid overlay name '{name}'")

    sync_uri = uri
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

    if all_keywords:
        host_arch = detect_host_arch(ctx, spec)
        ov_kw_path = spec.host_dir / "package.accept_keywords" / "00-overlays"
        n = _append_unique_lines(
            ov_kw_path,
            [f"*/*::{name} ~{host_arch}"],
            section_comment=f"# Allow packages from {name} overlay",
        )
        if n:
            ui.ok(f"Unlocked all keywords '*/*::{name} ~{host_arch}' -> {ctx.rel_display(ov_kw_path)}")


def rm_overlay(ctx: Context, spec: HostSpec, name: str) -> None:
    if name in ctx.reserved_repos:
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


def set_use_flags(
    ctx: Context,
    spec: HostSpec,
    atom: str,
    flags: list[str],
    *,
    remove: bool = False,
    replace: bool = False,
) -> None:
    atom = atom.strip()
    if atom.startswith("*/*") or atom.startswith("-") or not config.ATOM_RE.match(atom):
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
        if ":" in fl or not config.USE_FLAG_RE.match(fl):
            ui.die(f"invalid USE flag '{fl}' (profile package.use forbids USE_EXPAND ':' syntax; set in make.defaults)")

    def _merge_flags(existing: list[str], incoming: list[str]) -> list[str]:
        by_base: dict[str, str] = {}
        for f in [*([] if replace else existing), *incoming]:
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


def set_service(ctx: Context, spec: HostSpec, svc_action: str, units: list[str], *, user: bool = False) -> None:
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


def sync_overlays(overlay_names: list[str]) -> None:
    for ov in dict.fromkeys(overlay_names):
        ui.heading(f"Syncing newly declared overlay '{ov}'")
        if shutil.which("emaint"):
            system.run(["emaint", "sync", "-r", ov], sudo=True)
        else:
            system.run(["emerge", "--sync", ov], sudo=True)
