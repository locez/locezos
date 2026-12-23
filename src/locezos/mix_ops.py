"""Pure domain operations for host composition: profiles, packages, USE flags, services, overlays & search."""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
import re
import shutil

from . import config, grimoire, mixins as mixin_lib, portage, system, ui
from .context import Context, HostSpec

GENTOO_OVERLAYS_XML_URL = "https://api.gentoo.org/overlays/repositories.xml"
_TSV_TRANS = str.maketrans("\t\n\r", "   ")

def _read_lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8", errors="replace").splitlines() if path.is_file() else []
def _write_lines(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(("\n".join(lines).rstrip("\n") + "\n") if lines else "", encoding="utf-8")
def _filter_file(path: Path, drop_fn) -> bool:
    old = _read_lines(path)
    if len(new := [ln for ln in old if not drop_fn(ln)]) == len(old):
        return False
    _write_lines(path, new)
    return True
def _require_mixin(ctx: Context, name: str) -> mixin_lib.MixinInfo:
    if (info := mixin_lib.discover_mixins(ctx).get(name)) is None:
        ui.die(f"unknown mixin '{name}' (run '{ctx.prog} mix list' to list available)")
    return info
def merge_use_flags(existing: list[str], incoming: list[str], *, replace: bool = False) -> list[str]:
    by_base = {fl.lstrip("-"): fl for fl in [*([] if replace else existing), *incoming]}
    return [by_base[k] for k in sorted(by_base)]

def _clean_unified_data(data: dict) -> dict:
    if isinstance(pt := data.get("portage"), dict):
        for k in ("packages", "exclude", "mask", "overlays", "use", "keywords", "make_conf", "make_defaults", "crossdev", "eselect"):
            if k in pt and not pt[k]:
                del pt[k]
        if not pt:
            del data["portage"]
    if isinstance(pm := data.get("pacman"), dict):
        for k in ("packages", "exclude", "aur", "makepkg_conf"):
            if k in pm and not pm[k]:
                del pm[k]
        if not pm:
            del data["pacman"]
    if isinstance(sv := data.get("services"), dict):
        for k in ("enable", "disable", "user_enable", "user_disable"):
            if k in sv and not sv[k]:
                del sv[k]
        if not sv:
            del data["services"]
    if isinstance(net := data.get("network"), dict) and not net:
        del data["network"]
    return data
def _save_unified_toml(spec: HostSpec, data: dict) -> Path:
    _clean_unified_data(data)
    cfg = spec.host_dir / "host.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    tmp = cfg.with_suffix(f".toml.tmp.{os.getpid()}")
    tmp.write_text(grimoire.dump_host_toml(data), encoding="utf-8")
    os.replace(tmp, cfg)
    return cfg

def detect_host_arch(ctx: Context, spec: HostSpec) -> str:
    if grimoire.is_unified_host(spec.host_dir):
        if isinstance(arch := (grimoire.load_host_toml(spec.host_dir).get("host") or {}).get("arch"), str) and arch in config.VALID_ARCHES:
            return arch
    want = f"hosts/{spec.host}"
    return next((p[0] for ln in config.read_entries(ctx.garden_root / "profiles" / "profiles.desc") if len(p := ln.split()) >= 2 and p[1] == want and p[0] in config.VALID_ARCHES), None) or next((a for ln in config.read_entries(spec.prof_dir / "parent") for a in config.VALID_ARCHES if f"/{a}/" in ln), None) or system.detect_arch("auto")[0]
def read_host_mixins(spec: HostSpec) -> list[str]:
    return system.active_mixin_names(spec)
def read_host_packages(spec: HostSpec) -> tuple[set[str], set[str]]:
    if grimoire.is_unified_host(spec.host_dir):
        data = grimoire.load_host_toml(spec.host_dir)
        if spec.provider == "pacman":
            pm = data.get("pacman") or {}
            added = {str(p) for p in (*(pm.get("packages") or ()), *(pm.get("aur") or ())) if isinstance(p, str) and p}
            excl = {str(e) for e in (pm.get("exclude") or ()) if isinstance(e, str) and e}
            return added, excl
        pt = data.get("portage") or {}
        added = {str(p).partition("::")[0] for p in (pt.get("packages") or ()) if isinstance(p, str) and p}
        excl = {str(e) for e in (pt.get("exclude") or ()) if isinstance(e, str) and e}
        return added, excl
    _, atoms = read_packages_file(spec.prof_dir / "packages")
    return ({a for a in atoms if not a.startswith("-")}, {a[1:] for a in atoms if a.startswith("-")})
def read_host_use_flags(spec: HostSpec) -> dict[str, list[str]]:
    if grimoire.is_unified_host(spec.host_dir):
        pt = grimoire.load_host_toml(spec.host_dir).get("portage") or {}
        raw_use = pt.get("use") if isinstance(pt.get("use"), dict) else {}
        return {str(a): merge_use_flags([], [str(f) for f in fls]) for a, fls in sorted(raw_use.items()) if isinstance(fls, list) and fls}
    return system.read_use_rules(spec.prof_dir / "package.use")
def read_host_services(spec: HostSpec, *, user: bool = False) -> dict[str, bool]:
    if grimoire.is_unified_host(spec.host_dir):
        return dict(grimoire.extract_service_entries(grimoire.load_host_toml(spec.host_dir), user=user))
    return system.read_service_map(spec.host_dir / ("user-services" if user else "services"))
def declared_overlays(spec: HostSpec) -> dict[str, tuple[str, str, Path]]:
    found: dict[str, tuple[str, str, Path]] = {}
    if grimoire.is_unified_host(spec.host_dir):
        ht = spec.host_dir / "host.toml"
        pt = grimoire.load_host_toml(spec.host_dir).get("portage") or {}
        for name, uri in sorted((pt.get("overlays") or {}).items()):
            u = str(uri)
            st = u if u in ("local", "auto") else ("rsync" if u.startswith("rsync://") else "git")
            found[str(name)] = (st, u, ht)
    for rc_dir in portage.repos_conf_dirs(spec):
        for conf in sorted(rc_dir.glob("*.conf")):
            sec, kv = None, {}
            for s in config.read_entries(conf):
                if s.startswith("[") and s.endswith("]"):
                    kv.setdefault(sec := s[1:-1].strip(), {})
                elif sec and "=" in s and not s.startswith(";"):
                    kv[sec][s.split("=", 1)[0].strip().lower()] = s.split("=", 1)[1].strip()
            for name, m in kv.items():
                if "sync-uri" in m:
                    found.setdefault(name, (m.get("sync-type", "git"), m["sync-uri"], conf))
                elif name != "DEFAULT":
                    found.setdefault(name, ("local", "local", conf))
    return found
def _stack_pkgs(dirs: list[Path] | tuple[Path, ...], *, filename: str = "packages") -> dict[str, str]:
    pkgs: dict[str, str] = {}
    for d in dirs:
        for ln in config.read_entries(d / filename):
            pkgs.pop(ln[1:], None) if ln.startswith("-") else pkgs.__setitem__(ln, d.name)
    return pkgs
def inherited_mixin_packages(spec: HostSpec) -> dict[str, str]:
    return _stack_pkgs(spec.active_mixins, filename="pacman.packages" if spec.provider == "pacman" else "packages")
def collect_mixin_chain_dirs(ctx: Context, mdir: Path) -> list[Path]:
    return [*(c := system.resolve_mixin_chain(ctx, mdir)), *(() if mdir in c or mdir.resolve() in c else (mdir,))]
def mixin_packages(ctx: Context, info: mixin_lib.MixinInfo) -> list[str]:
    return sorted(_stack_pkgs(collect_mixin_chain_dirs(ctx, info.path)))
def search_packages(ctx: Context, query: str, *, limit: int = 80) -> list[tuple[str, str]]:
    return portage.eix_search(query, limit=limit)

def read_packages_file(path: Path) -> tuple[list[str], list[str]]:
    raw = _read_lines(path)
    first = next((i for i, ln in enumerate(raw) if ln.strip() and not ln.strip().startswith("#")), len(raw))
    return [ln for i, ln in enumerate(raw) if ln.strip().startswith("#") or (not ln.strip() and i < first)], [ln.strip() for ln in raw if ln.strip() and not ln.strip().startswith("#")]
def write_packages_file(path: Path, header: list[str], atoms: list[str], host: str) -> None:
    _write_lines(path, [*(header or [f"# Host-only packages for {host} (prefix with '-' to exclude an inherited mixin package)"]), *sorted(set(atoms))])
def host_package_state(spec: HostSpec) -> tuple[set[str], set[str]]:
    return read_host_packages(spec)
def _append_unique_lines(path: Path, new_lines: list[str], *, section_comment: str | None = None) -> int:
    raw = _read_lines(path)
    existing = {ln.strip() for ln in raw if ln.strip() and not ln.strip().startswith("#")}
    if not (to_add := [ln for ln in new_lines if ln.strip() not in existing]):
        return 0
    _write_lines(path, [*raw, *([""] if raw and section_comment else []), *([section_comment] if section_comment else []), *to_add])
    return len(to_add)

def collect_mixin_details(ctx: Context, info: mixin_lib.MixinInfo) -> dict[str, list[str]]:
    dirs, use_r, kw_r, etc_f, sys_s, usr_s = collect_mixin_chain_dirs(ctx, info.path), [], [], [], {}, {}
    for d in dirs:
        use_r.extend(config.read_entries(d / "package.use"))
        kw_r.extend(config.read_entries(d / "package.accept_keywords"))
        sys_s.update(system.read_service_map(d / "services"))
        usr_s.update(system.read_service_map(d / "user-services"))
        if (ed := d / "etc").is_dir():
            etc_f.extend("/etc/" + system.etc_rel_path(ed, f).as_posix() for f in sorted(ed.rglob("*")) if f.is_file())
    svcs = [f"{'-' if dis else ''}{u}" for u, dis in sys_s.items()] + [f"{'-' if dis else ''}{u} (user)" for u, dis in usr_s.items()]
    return {"packages": sorted(_stack_pkgs(dirs)), "package.use": use_r, "package.accept_keywords": kw_r, "services": svcs, "etc": sorted(set(etc_f))}
def package_to_mixins_map(ctx: Context) -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    for name, info in mixin_lib.discover_mixins(ctx).items():
        for atom in mixin_packages(ctx, info):
            mapping.setdefault(atom, []).append(name)
    return mapping

def write_host_network_config(ctx: Context, spec: HostSpec, *, ssh_port: int, open_tcp_ports: list[str], open_udp_ports: list[str], forward_policy: str, explicit_forward_policy: bool = False) -> None:
    ports = lambda xs: [int(p) if p.isascii() and p.isdigit() else p for p in xs]
    net = {k: v for k, v in (("ssh_port", ssh_port if ssh_port != 22 else None), ("open_tcp_ports", ports(open_tcp_ports) or None), ("open_udp_ports", ports(open_udp_ports) or None), ("forward_policy", forward_policy if (forward_policy != "drop" or explicit_forward_policy) else None)) if v is not None}
    if grimoire.is_unified_host(spec.host_dir):
        data = grimoire.load_host_toml(spec.host_dir)
        data["network"] = net if net else {}
        cfg = _save_unified_toml(spec, data)
        return ui.ok(f"Updated host network config -> {ctx.rel_display(cfg)}")
    cfg, other = spec.host_dir / "host.toml", {k: v for k, v in system.load_host_config(spec).items() if k != "network"}
    if not net and not other:
        if cfg.is_file():
            cfg.unlink()
            ui.ok(f"Reset network defaults and removed {ctx.rel_display(cfg)}")
        return
    merged = {**{k: v for k, v in other.items() if not isinstance(v, dict)}, **({"network": net} if net else {}), **{k: v for k, v in other.items() if isinstance(v, dict)}}
    hdr = "# Declarative host parameters (cross-module wiring for hardening/nftables/fail2ban/sshd)\n"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(hdr + grimoire.dump_host_toml(merged), encoding="utf-8")
    ui.ok(f"Updated host network config -> {ctx.rel_display(cfg)}")

def _ov_paths(cache_path: Path | None) -> tuple[Path, Path]:
    chome = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    return (cache_path or (chome / "eselect-repo" / "repositories.xml")), (chome / "locezos" / "overlays.tsv")
def parse_overlay_entries(xml_text: str) -> list[tuple[str, str, str, str]]:
    import xml.etree.ElementTree as ET
    rows = []
    for repo in ET.fromstring(xml_text).findall("repo"):
        if name := (repo.findtext("name") or "").strip():
            srcs = [(s.attrib.get("type", "").strip(), (s.text or "").strip()) for s in repo.findall("source")]
            if ch := next(((t, u) for pf in ("git", "mercurial", "rsync", "svn") for t, u in srcs if t == pf and u), None) or next(((t, u) for t, u in srcs if t and u), None):
                rows.append((name, " ".join((repo.findtext("description") or "").split()), ch[0], ch[1]))
    return sorted(rows)
def parse_overlay_xml(xml_text: str, name: str) -> tuple[str, str] | None:
    return next(((st, su) for rn, _, st, su in parse_overlay_entries(xml_text) if rn == name), None)
def load_overlay_registry(*, cache_path: Path | None = None) -> list[tuple[str, str, str, str]]:
    cache, tsv = _ov_paths(cache_path)
    with contextlib.suppress(Exception):
        st = cache.stat()
        hdr = f"# {cache.resolve()}:{st.st_mtime_ns}:{st.st_size}"
        if cache_path is None and tsv.is_file():
            with contextlib.suppress(OSError), tsv.open("r", encoding="utf-8", errors="replace") as fh:
                if fh.readline().rstrip("\n") == hdr:
                    return [tuple(p) for ln in fh if len(p := ln.rstrip("\n").split("\t", 3)) == 4]  # type: ignore[misc]
        rows = parse_overlay_entries(cache.read_text(encoding="utf-8", errors="replace"))
        if cache_path is None:
            with contextlib.suppress(OSError):
                tsv.parent.mkdir(parents=True, exist_ok=True)
                (tmp := tsv.with_suffix(f".tmp.{os.getpid()}")).write_text(hdr + "\n" + "".join("\t".join(x.translate(_TSV_TRANS) for x in r) + "\n" for r in rows), encoding="utf-8")
                os.replace(tmp, tsv)
        return rows
    return []
def lookup_gentoo_overlay(name: str, *, cache_path: Path | None = None) -> tuple[str, str] | None:
    if hit := next(((st, su) for rn, _, st, su in load_overlay_registry(cache_path=cache_path) if rn == name), None):
        return hit
    with contextlib.suppress(Exception):
        import urllib.request
        ui.info(f"Fetching Gentoo overlay registry ({GENTOO_OVERLAYS_XML_URL})...")
        with urllib.request.urlopen(GENTOO_OVERLAYS_XML_URL, timeout=15) as resp:
            xml_text = resp.read().decode("utf-8", errors="replace")
        _write_lines(_ov_paths(cache_path)[0], xml_text.splitlines())
        return parse_overlay_xml(xml_text, name)
    return None
def _write_overlay_conf(spec: HostSpec, name: str, sync_type: str, sync_uri: str) -> Path:
    conf = spec.host_dir / "repos.conf" / f"{name}.conf"
    lines = [f"[{name}]", f"location = /var/db/repos/{name}"] if (sync_type == "local" or sync_uri == "local") else system.render_template("host/overlay-repo.conf.tmpl", name=name, sync_type=sync_type, sync_uri=sync_uri).splitlines()
    _write_lines(conf, lines)
    return conf
def ensure_overlays(ctx: Context, spec: HostSpec, overlay_names: tuple[str, ...], *, auto_add: bool, source_label: str) -> list[str]:
    known, added, is_uni = declared_overlays(spec) if overlay_names else {}, [], grimoire.is_unified_host(spec.host_dir)
    for ov in (o for o in overlay_names if o not in known):
        if not auto_add:
            ui.warn(f"{source_label} requires overlay '{ov}' — pass --with-overlays or run '{ctx.prog} --host {spec.host} mix overlay add {ov}'")
        elif found := lookup_gentoo_overlay(ov):
            if is_uni:
                data = grimoire.load_host_toml(spec.host_dir)
                ovs = data.setdefault("portage", {}).setdefault("overlays", {})
                ovs[ov] = found[1]
                data["portage"]["overlays"] = dict(sorted(ovs.items()))
                dst = _save_unified_toml(spec, data)
            else:
                dst = _write_overlay_conf(spec, ov, found[0], found[1])
            ui.ok(f"Auto-declared overlay '{ov}' ({found[1]}) -> {ctx.rel_display(dst)}")
            added.append(ov)
        else:
            ui.warn(f"Could not auto-resolve overlay '{ov}' — run '{ctx.prog} --host {spec.host} mix overlay add {ov} <git-uri>'")
    return added

def add_mixin(ctx: Context, spec: HostSpec, host_arch: str, name: str, *, with_overlays: bool = False) -> list[str]:
    info = _require_mixin(ctx, name)
    if host_arch not in info.arches:
        ui.die(f"mixin '{name}' does not support host '{spec.host}' arch '{host_arch}' (supported: {', '.join(info.arches)})")
    if spec.provider not in info.providers:
        ui.die(f"mixin '{name}' does not support host '{spec.host}' provider '{spec.provider}' (supported: {', '.join(info.providers)})")
    if grimoire.is_unified_host(spec.host_dir):
        data = grimoire.load_host_toml(spec.host_dir)
        cur = [str(m) for m in (data["host"].get("mixins") or ())]
        if name in cur:
            ui.ok(f"Mixin '{name}' is already active on {spec.host}")
        else:
            data["host"]["mixins"] = [*cur, name]
            ui.ok(f"Added mixin '{name}' -> {ctx.rel_display(_save_unified_toml(spec, data))}")
    else:
        p = spec.prof_dir / "parent"
        if name in set(system.active_mixin_names(spec)):
            ui.ok(f"Mixin '{name}' is already active on {spec.host}")
        else:
            _write_lines(p, [*"\n".join(_read_lines(p)).rstrip().splitlines(), info.parent_ref])
            ui.ok(f"Added mixin '{name}' ({info.parent_ref}) -> {ctx.rel_display(p)}")
    return [] if spec.provider != "portage" else ensure_overlays(ctx, spec, info.overlays, auto_add=with_overlays, source_label=f"Mixin '{name}'")
def rm_mixin(ctx: Context, spec: HostSpec, name: str) -> None:
    if grimoire.is_unified_host(spec.host_dir):
        data = grimoire.load_host_toml(spec.host_dir)
        cur = [str(m) for m in (data["host"].get("mixins") or ())]
        if name not in cur:
            return ui.warn(f"Mixin '{name}' is not active on {spec.host}")
        data["host"]["mixins"] = [m for m in cur if m != name]
        return ui.ok(f"Removed mixin '{name}' from {ctx.rel_display(_save_unified_toml(spec, data))}")
    p = spec.prof_dir / "parent"
    ok = _filter_file(p, lambda ln: "mixins/" in ln and not ln.strip().startswith("#") and ln.strip().split("mixins/", 1)[1] == name)
    ui.ok(f"Removed mixin '{name}' from {ctx.rel_display(p)}") if ok else ui.warn(f"Mixin '{name}' is not active on {spec.host}")

def prune_overlay_keywords(ctx: Context, spec: HostSpec, match_fn, label: str) -> None:
    if grimoire.is_unified_host(spec.host_dir):
        data = grimoire.load_host_toml(spec.host_dir)
        if not isinstance(pt := data.get("portage"), dict) or not isinstance(kws := pt.get("keywords"), dict) or not kws:
            return
        kept = {k: v for k, v in kws.items() if not match_fn(f"{k} {' '.join(v) if isinstance(v, list) else v}")}
        if len(kept) != len(kws):
            pt["keywords"] = kept
            ui.ok(f"Cleaned {label} keyword entries from {ctx.rel_display(_save_unified_toml(spec, data))}")
        return
    ov_kw = spec.host_dir / "package.accept_keywords" / "00-overlays"
    if not (old := _read_lines(ov_kw)) or len(kept := [ln for ln in old if not match_fn(ln)]) == len(old):
        return
    cleaned = [ln for i, ln in enumerate(kept) if not (ln.strip().startswith(("# Single-package keyword for ", "# Allow packages from ")) and (not (nxt := next((x.strip() for x in kept[i + 1 :] if x.strip()), "")) or nxt.startswith("#")))]
    cleaned = [ln for i, ln in enumerate(cleaned) if ln.strip() or (i > 0 and cleaned[i - 1].strip())]
    (ov_kw.unlink(), ui.ok(f"Cleaned {label} entries and removed empty {ctx.rel_display(ov_kw)}")) if not any(ln.strip() and not ln.strip().startswith("#") for ln in cleaned) else (_write_lines(ov_kw, cleaned), ui.ok(f"Cleaned {label} keyword entries from {ctx.rel_display(ov_kw)}"))
def unlock_overlay_keyword(ctx: Context, spec: HostSpec, host_arch: str, atom: str, overlay: str) -> None:
    if not config.REPO_NAME_RE.match(overlay):
        ui.die(f"invalid overlay name '{overlay}'")
    if grimoire.is_unified_host(spec.host_dir):
        data = grimoire.load_host_toml(spec.host_dir)
        kws = data.setdefault("portage", {}).setdefault("keywords", {})
        key = f"{atom}::{overlay}"
        if f"*/*::{overlay}" not in kws and key not in kws:
            kws[key] = f"~{host_arch}"
            data["portage"]["keywords"] = dict(sorted(kws.items()))
            ui.ok(f"Unlocked keyword '{atom}::{overlay} ~{host_arch}' -> {ctx.rel_display(_save_unified_toml(spec, data))}")
    else:
        ov_kw = spec.host_dir / "package.accept_keywords" / "00-overlays"
        if not any(ln.startswith(f"*/*::{overlay}") for ln in config.read_entries(ov_kw)) and _append_unique_lines(ov_kw, [f"{atom}::{overlay} ~{host_arch}"], section_comment=f"# Single-package keyword for {overlay} overlay"):
            ui.ok(f"Unlocked keyword '{atom}::{overlay} ~{host_arch}' -> {ctx.rel_display(ov_kw)}")
    if overlay not in declared_overlays(spec):
        ui.warn(f"Overlay '{overlay}' is not declared in repos.conf yet — run '{ctx.prog} --host {spec.host} mix overlay add {overlay} [git-uri]'")
    ui.info("Tip: if extra ~arch dependencies are needed, 'weave' will write them to zz-autounmask -> run 'gather portage'")

def add_package(ctx: Context, spec: HostSpec, host_arch: str, raw_target: str) -> None:
    if spec.provider == "pacman":
        pkg = raw_target.strip()
        if not config.PACMAN_PKG_RE.match(pkg):
            ui.die(f"invalid pacman package name '{raw_target}'")
        inh = inherited_mixin_packages(spec)
        data = grimoire.load_host_toml(spec.host_dir)
        pm = data.setdefault("pacman", {})
        pkgs, excl = list(pm.get("packages") or ()), list(pm.get("exclude") or ())
        restored, new_excl = pkg in excl, [e for e in excl if e != pkg]
        if (restored and pkg in inh) or (pkg not in pkgs and pkg not in inh):
            pm["exclude"] = sorted(set(new_excl))
            if not (restored and pkg in inh):
                pm["packages"] = sorted(set([*pkgs, pkg]))
            cfg = _save_unified_toml(spec, data)
            ui.ok(f"Restored inherited package '{pkg}' -> {ctx.rel_display(cfg)}" if (restored and pkg in inh) else f"Added package '{pkg}' -> {ctx.rel_display(cfg)}")
        else:
            if restored:
                pm["exclude"] = sorted(set(new_excl))
                _save_unified_toml(spec, data)
            ui.ok(f"Package '{pkg}' is already {'in ' + ctx.rel_display(spec.host_dir / 'host.toml') if pkg in pkgs else 'inherited from mixin ' + repr(inh[pkg])}")
        return
    atom, _, overlay = raw_target.strip().partition("::")
    if atom.startswith("-") or not config.ATOM_RE.match(atom):
        ui.die(f"invalid package atom '{raw_target}' (expected 'cat/pkg' or 'cat/pkg::overlay')")
    if overlay and overlay != "gentoo" and not config.REPO_NAME_RE.match(overlay):
        ui.die(f"invalid overlay name '{overlay}'")
    inh = inherited_mixin_packages(spec)
    if grimoire.is_unified_host(spec.host_dir):
        data = grimoire.load_host_toml(spec.host_dir)
        pt = data.setdefault("portage", {})
        pkgs, excl = list(pt.get("packages") or ()), list(pt.get("exclude") or ())
        bare_pkgs, restored = {p.partition("::")[0] for p in pkgs}, atom in excl
        new_excl = [e for e in excl if e != atom]
        if (restored and atom in inh) or (atom not in bare_pkgs and atom not in inh):
            pt["exclude"] = sorted(set(new_excl))
            if not (restored and atom in inh):
                pt["packages"] = sorted(set([*pkgs, atom]))
            cfg = _save_unified_toml(spec, data)
            ui.ok(f"Restored inherited package '{atom}' (removed exclusion '-{atom}' from {ctx.rel_display(cfg)})" if (restored and atom in inh) else f"Added package '{atom}' -> {ctx.rel_display(cfg)}")
        else:
            if restored:
                pt["exclude"] = sorted(set(new_excl))
                _save_unified_toml(spec, data)
            ui.ok(f"Package '{atom}' is already {'in ' + ctx.rel_display(spec.host_dir / 'host.toml') if atom in bare_pkgs else 'inherited from mixin ' + repr(inh[atom])}")
    else:
        p, (hdr, atoms) = spec.prof_dir / "packages", read_packages_file(spec.prof_dir / "packages")
        restored, atoms = (f"-{atom}" in atoms), [a for a in atoms if a != f"-{atom}"]
        if (restored and atom in inh) or (atom not in atoms and atom not in inh):
            write_packages_file(p, hdr, atoms if (restored and atom in inh) else [*atoms, atom], spec.host)
            ui.ok(f"Restored inherited package '{atom}' (removed exclusion '-{atom}' from {ctx.rel_display(p)})" if (restored and atom in inh) else f"Added package '{atom}' -> {ctx.rel_display(p)}")
        else:
            ui.ok(f"Package '{atom}' is already {'in ' + ctx.rel_display(p) if atom in atoms else 'inherited from mixin ' + repr(inh[atom])}")
    if overlay and overlay != "gentoo":
        unlock_overlay_keyword(ctx, spec, host_arch, atom, overlay)
def rm_package(ctx: Context, spec: HostSpec, raw_target: str) -> None:
    if spec.provider == "pacman":
        pkg = raw_target.strip().lstrip("-")
        if not config.PACMAN_PKG_RE.match(pkg):
            ui.die(f"invalid pacman package name '{raw_target}'")
        inh = inherited_mixin_packages(spec)
        data = grimoire.load_host_toml(spec.host_dir)
        pm = data.setdefault("pacman", {})
        pkgs, aur, excl, cfg_p = list(pm.get("packages") or ()), list(pm.get("aur") or ()), list(pm.get("exclude") or ()), spec.host_dir / "host.toml"
        new_pkgs, new_aur = [p for p in pkgs if p != pkg], [p for p in aur if p != pkg]
        changed = (len(new_pkgs) != len(pkgs)) or (len(new_aur) != len(aur))
        if changed:
            pm["packages"], pm["aur"] = sorted(set(new_pkgs)), sorted(set(new_aur))
            ui.ok(f"Removed host package '{pkg}' from {ctx.rel_display(cfg_p)}")
        if pkg in inh and pkg not in excl:
            pm["exclude"], changed = sorted(set([*excl, pkg])), True
            ui.ok(f"Excluded inherited package '-{pkg}' (from mixin '{inh[pkg]}') -> {ctx.rel_display(cfg_p)}")
        elif pkg in inh or not changed:
            ui.ok(f"Inherited package '{pkg}' (from mixin '{inh[pkg]}') is already excluded") if pkg in inh else ui.warn(f"Package '{pkg}' is not in host packages or any active mixin on {spec.host}")
        if changed:
            _save_unified_toml(spec, data)
        return
    if not config.ATOM_RE.match(atom := raw_target.split("::", 1)[0].strip().lstrip("-")):
        ui.die(f"invalid package atom '{raw_target}' (expected 'cat/pkg')")
    inh = inherited_mixin_packages(spec)
    if grimoire.is_unified_host(spec.host_dir):
        data = grimoire.load_host_toml(spec.host_dir)
        pt = data.setdefault("portage", {})
        pkgs, excl, cfg_p = list(pt.get("packages") or ()), list(pt.get("exclude") or ()), spec.host_dir / "host.toml"
        new_pkgs = [p for p in pkgs if p.partition("::")[0] != atom]
        changed = len(new_pkgs) != len(pkgs)
        if changed:
            pt["packages"] = sorted(set(new_pkgs))
            ui.ok(f"Removed host package '{atom}' from {ctx.rel_display(cfg_p)}")
        if atom in inh and atom not in excl:
            pt["exclude"], changed = sorted(set([*excl, atom])), True
            ui.ok(f"Excluded inherited package '-{atom}' (from mixin '{inh[atom]}') -> {ctx.rel_display(cfg_p)}")
        elif atom in inh or not changed:
            ui.ok(f"Inherited package '{atom}' (from mixin '{inh[atom]}') is already excluded") if atom in inh else ui.warn(f"Package '{atom}' is not in host packages or any active mixin on {spec.host}")
        if changed:
            _save_unified_toml(spec, data)
    else:
        p, (hdr, atoms) = spec.prof_dir / "packages", read_packages_file(spec.prof_dir / "packages")
        changed, atoms = (atom in atoms), [a for a in atoms if a != atom]
        if changed:
            ui.ok(f"Removed host package '{atom}' from {ctx.rel_display(p)}")
        if atom in inh and f"-{atom}" not in atoms:
            atoms, changed = [*atoms, f"-{atom}"], True
            ui.ok(f"Excluded inherited package '-{atom}' (from mixin '{inh[atom]}') -> {ctx.rel_display(p)}")
        elif atom in inh or not changed:
            ui.ok(f"Inherited package '{atom}' (from mixin '{inh[atom]}') is already excluded") if atom in inh else ui.warn(f"Package '{atom}' is not in host packages or any active mixin on {spec.host}")
        if changed:
            write_packages_file(p, hdr, atoms, spec.host)
    prune_overlay_keywords(ctx, spec, lambda l: not l.strip().startswith("#") and l.strip().startswith(f"{atom}::"), f"'{atom}::*'")
def apply_package_edits(ctx: Context, spec: HostSpec, edits: list[tuple[str, str]]) -> None:
    if not edits:
        return
    if grimoire.is_unified_host(spec.host_dir):
        data = grimoire.load_host_toml(spec.host_dir)
        pt = data.setdefault("portage", {})
        pkgs, excl = list(pt.get("packages") or ()), list(pt.get("exclude") or ())
        for kind, atom in edits:
            if kind == "pkg_drop":
                pkgs = [p for p in pkgs if p.partition("::")[0] != atom]
            elif kind == "excl_add":
                if atom not in excl:
                    excl.append(atom)
            elif kind == "excl_drop":
                excl = [e for e in excl if e != atom]
        pt["packages"], pt["exclude"] = sorted(set(pkgs)), sorted(set(excl))
        _save_unified_toml(spec, data)
        for kind, atom in edits:
            if kind != "excl_drop":
                prune_overlay_keywords(ctx, spec, lambda l, _a=atom: not l.strip().startswith("#") and l.strip().startswith(f"{_a}::"), f"'{atom}::*'")
        return
    hdr, atoms = read_packages_file(p := spec.prof_dir / "packages")
    for kind, atom in edits:
        atoms = [x for x in atoms if x != (f"-{atom}" if kind == "excl_drop" else atom)] if kind != "excl_add" else ([*atoms, f"-{atom}"] if f"-{atom}" not in atoms else atoms)
        if kind != "excl_drop":
            prune_overlay_keywords(ctx, spec, lambda l, _a=atom: not l.strip().startswith("#") and l.strip().startswith(f"{_a}::"), f"'{atom}::*'")
    write_packages_file(p, hdr, atoms, spec.host)

def adopt_packages(ctx: Context, spec: HostSpec, chosen: list[str]) -> None:
    if grimoire.is_unified_host(spec.host_dir):
        data = grimoire.load_host_toml(spec.host_dir)
        pt = data.setdefault("portage", {})
        pkgs, excl = list(pt.get("packages") or ()), list(pt.get("exclude") or ())
        bare = {p.partition("::")[0] for p in pkgs}
        chosen_bare = {a.partition("::")[0] for a in chosen}
        added_cnt = sum(1 for a in chosen if a.partition("::")[0] not in bare)
        pt["packages"] = sorted(set([*pkgs, *(a for a in chosen if a.partition("::")[0] not in bare)]))
        pt["exclude"] = sorted(e for e in excl if e not in chosen_bare)
        cfg = _save_unified_toml(spec, data)
        return ui.ok(f"Adopted {added_cnt} package(s) into {ctx.rel_display(cfg)}: {', '.join(chosen)}")
    hdr, atoms = read_packages_file(p := spec.prof_dir / "packages")
    write_packages_file(p, hdr, [a for a in atoms if a not in {f"-{x}" for x in chosen}] + chosen, spec.host)
    ui.ok(f"Adopted {sum(1 for a in chosen if a not in atoms)} package(s) into {ctx.rel_display(p)}: {', '.join(chosen)}")

def pick_from_mixin(ctx: Context, spec: HostSpec, mixin_name: str, queries: list[str], *, with_overlays: bool = False) -> list[str]:
    info = _require_mixin(ctx, mixin_name)
    dirs, m_atoms, picked = collect_mixin_chain_dirs(ctx, info.path), mixin_packages(ctx, info), []
    if not m_atoms:
        ui.die(f"mixin '{mixin_name}' declares no packages")
    for q in queries:
        if len(hits := [q] if q in m_atoms else [a for a in m_atoms if a.split("/", 1)[-1] == q]) != 1:
            ui.die(f"{'ambiguous' if hits else 'not found'} package '{q}' in mixin '{mixin_name}' ({', '.join(hits or m_atoms)})")
        picked.append(hits[0])
    if grimoire.is_unified_host(spec.host_dir):
        data = grimoire.load_host_toml(spec.host_dir)
        pt = data.setdefault("portage", {})
        pkgs = list(pt.get("packages") or ())
        bare = {p.partition("::")[0] for p in pkgs}
        pt["packages"] = sorted(set([*pkgs, *(a for a in picked if a not in bare)]))
        pt["exclude"] = sorted(e for e in (pt.get("exclude") or ()) if e not in set(picked))
        ui.ok(f"Picked {len(picked)} package(s) from '{mixin_name}': {', '.join(picked)}")
        use_n = kw_n = 0
        for fn in ("package.use", "package.accept_keywords"):
            if matched := [ln for d in dirs for ln in config.read_entries(d / fn) if any((bt := re.sub(r"^[<>=~]+", "", ln.split()[0]).split(":", 1)[0]) == a or re.match(rf"^{re.escape(a)}-\d", bt) for a in picked)]:
                for ln in matched:
                    if len(parts := ln.split()) < 2:
                        continue
                    if fn == "package.use":
                        u_atom = parts[0].split(":", 1)[0]
                        if u_flags := [fl for fl in parts[1:] if ":" not in fl and config.USE_FLAG_RE.match(fl)]:
                            use_tbl = pt.setdefault("use", {})
                            merged = merge_use_flags(list(use_tbl.get(u_atom, ())), u_flags)
                            if use_tbl.get(u_atom) != merged:
                                use_tbl[u_atom] = merged
                                use_n += 1
                    else:
                        kw_tbl = pt.setdefault("keywords", {})
                        val = parts[1] if len(parts) == 2 else parts[1:]
                        if kw_tbl.get(parts[0]) != val:
                            kw_tbl[parts[0]] = val
                            kw_n += 1
        if isinstance(pt.get("use"), dict):
            pt["use"] = dict(sorted(pt["use"].items()))
        if isinstance(pt.get("keywords"), dict):
            pt["keywords"] = dict(sorted(pt["keywords"].items()))
        cfg = _save_unified_toml(spec, data)
        if use_n:
            ui.ok(f"Copied {use_n} package.use rule(s) -> {ctx.rel_display(cfg)}")
        if kw_n:
            ui.ok(f"Copied {kw_n} package.accept_keywords rule(s) -> {ctx.rel_display(cfg)}")
        return ensure_overlays(ctx, spec, info.overlays, auto_add=with_overlays, source_label=f"Mixin '{mixin_name}'")
    hdr, atoms = read_packages_file(p := spec.prof_dir / "packages")
    write_packages_file(p, hdr, [a for a in atoms if a not in {f"-{x}" for x in picked}] + picked, spec.host)
    ui.ok(f"Picked {len(picked)} package(s) from '{mixin_name}': {', '.join(picked)}")
    for fn in ("package.use", "package.accept_keywords"):
        if matched := [ln for d in dirs for ln in config.read_entries(d / fn) if any((bt := re.sub(r"^[<>=~]+", "", ln.split()[0]).split(":", 1)[0]) == a or re.match(rf"^{re.escape(a)}-\d", bt) for a in picked)]:
            dst = (spec.prof_dir / fn / f"90-picked-{mixin_name}") if (spec.prof_dir / fn).is_dir() else (spec.prof_dir / fn)
            if n := _append_unique_lines(dst, matched, section_comment=f"# Picked from mixin '{mixin_name}'"):
                ui.ok(f"Copied {n} {fn} rule(s) -> {ctx.rel_display(dst)}")
    return ensure_overlays(ctx, spec, info.overlays, auto_add=with_overlays, source_label=f"Mixin '{mixin_name}'")

def add_overlay(ctx: Context, spec: HostSpec, name: str, *, uri: str | None = None, sync_type: str = "git", all_keywords: bool = False) -> None:
    if name in ctx.reserved_repos or not config.REPO_NAME_RE.match(name):
        ui.die(f"invalid overlay name '{name}'")
    if uri == "local" or sync_type == "local":
        sync_type, uri = "local", "local"
    elif not uri:
        if not (found := lookup_gentoo_overlay(name)):
            ui.die(f"overlay '{name}' not found in Gentoo registry — pass its Git URL explicitly: {ctx.prog} mix overlay add {name} <git-uri>")
        sync_type, uri = found
        ui.ok(f"Resolved overlay '{name}' from Gentoo registry ({sync_type}: {uri})")
    if grimoire.is_unified_host(spec.host_dir):
        data = grimoire.load_host_toml(spec.host_dir)
        pt = data.setdefault("portage", {})
        ovs = pt.setdefault("overlays", {})
        ovs[name] = uri
        pt["overlays"] = dict(sorted(ovs.items()))
        added_kw, arch = False, ""
        if all_keywords:
            arch = detect_host_arch(ctx, spec)
            kws = pt.setdefault("keywords", {})
            key = f"*/*::{name}"
            added_kw = key not in kws
            kws[key] = f"~{arch}"
            pt["keywords"] = dict(sorted(kws.items()))
        cfg = _save_unified_toml(spec, data)
        ui.ok(f"Declared overlay '{name}' -> {ctx.rel_display(cfg)}")
        if all_keywords and added_kw:
            ui.ok(f"Unlocked all keywords '*/*::{name} ~{arch}' -> {ctx.rel_display(cfg)}")
        return
    ui.ok(f"Declared overlay '{name}' -> {ctx.rel_display(_write_overlay_conf(spec, name, sync_type, uri))}")
    if all_keywords and _append_unique_lines(ov_kw := spec.host_dir / "package.accept_keywords" / "00-overlays", [f"*/*::{name} ~{(arch := detect_host_arch(ctx, spec))}"], section_comment=f"# Allow packages from {name} overlay"):
        ui.ok(f"Unlocked all keywords '*/*::{name} ~{arch}' -> {ctx.rel_display(ov_kw)}")
def rm_overlay(ctx: Context, spec: HostSpec, name: str) -> None:
    if name in ctx.reserved_repos or not config.REPO_NAME_RE.match(name):
        ui.die(f"invalid or built-in overlay name '{name}'")
    pat = re.compile(rf"::{re.escape(name)}(?:\s|$)")
    if grimoire.is_unified_host(spec.host_dir):
        data, cfg_p = grimoire.load_host_toml(spec.host_dir), spec.host_dir / "host.toml"
        if isinstance(pt := data.get("portage"), dict) and isinstance(ovs := pt.get("overlays"), dict) and name in ovs:
            del ovs[name]
            _save_unified_toml(spec, data)
            ui.ok(f"Removed overlay '{name}' from {ctx.rel_display(cfg_p)}")
        else:
            ui.warn(f"No host overlay '{name}' found in {ctx.rel_display(cfg_p)}")
    else:
        conf = spec.host_dir / "repos.conf" / f"{name}.conf"
        (conf.unlink(), ui.ok(f"Removed {ctx.rel_display(conf)}")) if conf.is_file() else ui.warn(f"No host overlay config found at {ctx.rel_display(conf)}")
    prune_overlay_keywords(ctx, spec, lambda l: bool(pat.search(l)) and not l.strip().startswith("#"), f"'::{name}'")

def set_use_flags(ctx: Context, spec: HostSpec, atom: str, flags: list[str], *, remove: bool = False, replace: bool = False) -> None:
    if (atom := atom.strip()).startswith(("*/*", "-")) or not config.ATOM_RE.match(atom):
        ui.die(f"invalid package atom '{atom}' (Portage profile package.use expects 'cat/pkg', no '*/*' wildcards)")
    is_uni = grimoire.is_unified_host(spec.host_dir)
    if is_uni and ":" in atom:
        ui.die(f"invalid package atom '{atom}' (unified [portage.use] forbids ':' syntax)")
    if not remove:
        if not flags:
            ui.die("specify at least one USE flag (e.g. 'vaapi -dvd'), or pass --rm to delete")
        if (bad := next((fl for fl in flags if ":" in fl or not config.USE_FLAG_RE.match(fl)), None)) is not None:
            ui.die(f"invalid USE flag '{bad}' (profile package.use forbids USE_EXPAND ':' syntax; set in make.defaults)")
    if is_uni:
        data, cfg_p = grimoire.load_host_toml(spec.host_dir), spec.host_dir / "host.toml"
        if remove:
            if isinstance(pt := data.get("portage"), dict) and isinstance(use_tbl := pt.get("use"), dict) and atom in use_tbl:
                del use_tbl[atom]
                _save_unified_toml(spec, data)
                return ui.ok(f"Removed package.use entry for '{atom}' from {ctx.rel_display(cfg_p)}")
            return ui.warn(f"No package.use entry found for '{atom}' in {ctx.rel_display(cfg_p)}")
        pt = data.setdefault("portage", {})
        use_tbl = pt.setdefault("use", {})
        merged = merge_use_flags(list(use_tbl.get(atom, ())), flags, replace=replace)
        use_tbl[atom] = merged
        pt["use"] = dict(sorted(use_tbl.items()))
        ui.ok(f"Set USE flags: {atom} {' '.join(merged)} -> {ctx.rel_display(_save_unified_toml(spec, data))}")
        return
    use_root, is_m = spec.prof_dir / "package.use", lambda ln: bool((s := ln.strip()) and not s.startswith("#") and s.split()[0] == atom)
    is_dir, dst = use_root.is_dir(), (use_root / "90-host-mix") if use_root.is_dir() else use_root
    all_files = sorted(p for p in use_root.rglob("*") if p.is_file()) if is_dir else ([dst] if dst.is_file() else [])
    if remove:
        return ui.ok(f"Removed package.use entry for '{atom}' from {ctx.rel_display(use_root)}") if any(_filter_file(f, is_m) for f in all_files) else ui.warn(f"No package.use entry found for '{atom}' in {ctx.rel_display(dst)}")
    new_line = f"{atom} {' '.join(merge_use_flags(system.read_use_rules(use_root).get(atom, []), flags, replace=replace))}"
    for f in all_files:
        if is_dir and f != dst:
            _filter_file(f, is_m)
    out, ins = [], False
    for raw in _read_lines(dst):
        out, ins = ([*out, new_line], True) if (is_m(raw) and not ins) else (out if is_m(raw) else [*out, raw], ins)
    _write_lines(dst, out if ins else [*(out or [f"# Host-specific USE flags for {spec.host}"]), new_line])
    ui.ok(f"Set USE flags: {new_line} -> {ctx.rel_display(dst)}")
def set_service(ctx: Context, spec: HostSpec, svc_action: str, units: list[str], *, user: bool = False) -> None:
    fname = "user-services" if user else "services"
    if grimoire.is_unified_host(spec.host_dir):
        en_k, dis_k = ("user_enable", "user_disable") if user else ("enable", "disable")
        data, cfg_p = grimoire.load_host_toml(spec.host_dir), spec.host_dir / "host.toml"
        sv = data.setdefault("services", {})
        en_list = [system.normalize_service_unit(str(u))[0] for u in (sv.get(en_k) or ())]
        dis_list = [system.normalize_service_unit(str(u))[0] for u in (sv.get(dis_k) or ())]
        for raw_u in units:
            unit, _ = system.normalize_service_unit(raw_u.strip().lstrip("-"))
            en_list, dis_list = [u for u in en_list if u != unit], [u for u in dis_list if u != unit]
            if svc_action == "enable":
                en_list.append(unit)
            elif svc_action == "disable":
                dis_list.append(unit)
            ui.ok(f"{'Removed ' + unit + ' override from' if svc_action == 'rm' else f'Declared {fname}: {svc_action} ' + ('-' if svc_action == 'disable' else '') + unit + ' ->'} {ctx.rel_display(cfg_p)}")
        sv[en_k], sv[dis_k] = sorted(set(en_list)), sorted(set(dis_list))
        _save_unified_toml(spec, data)
        return
    path = spec.host_dir / fname
    lines = _read_lines(path) or [f"# Host-specific {'user ' if user else ''}systemd services for {spec.host} (prefix with '-' to disable)"]
    for raw_u in units:
        unit, _ = system.normalize_service_unit(raw_u.strip().lstrip("-"))
        lines = [ln for ln in lines if not ((s := ln.strip()) and not s.startswith("#") and system.normalize_service_unit(s)[0] == unit)]
        if svc_action in ("enable", "disable"):
            lines.append(f"-{unit}" if svc_action == "disable" else unit)
        ui.ok(f"{'Removed ' + unit + ' override from' if svc_action == 'rm' else f'Declared {fname}: {svc_action} ' + ('-' if svc_action == 'disable' else '') + unit + ' ->'} {ctx.rel_display(path)}")
    _write_lines(path, lines)
def sync_overlays(overlay_names: list[str]) -> None:
    for ov in dict.fromkeys(overlay_names):
        ui.heading(f"Syncing newly declared overlay '{ov}'")
        system.run(["emaint", "sync", "-r", ov] if shutil.which("emaint") else ["emerge", "--sync", ov], sudo=True)
