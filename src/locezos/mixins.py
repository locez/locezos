"""Mixin registry (profiles/mixins.toml), discovery, listing, and strict profile linting."""

from __future__ import annotations

import argparse
from dataclasses import make_dataclass
import math
from pathlib import Path
import re
import tomllib

from . import config, grimoire, realm, system, ui, veil
from .context import Context

VALID_TIERS, VALID_ARCHES, VALID_PROVIDERS, ATOM_RE = config.VALID_TIERS, config.VALID_ARCHES, config.VALID_PROVIDERS, config.ATOM_RE
USE_EXPAND_COLON_RE = re.compile(r"(?:^|\s)[A-Z][A-Z0-9_]+:")
MAKE_VAR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
HARDWARE_SIMPLE_PREDS = frozenset("bare_metal vm container has_battery has_bluetooth has_wifi is_efi preset_mode".split())
HARDWARE_PREFIX_PREDS = ("arch:", "cpu:", "gpu:", "any_gpu:", "mixin:", "ram_le:", "ram_ge:")
PRIVACY_PATTERNS = (
    ("private key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("age private key", re.compile(r"AGE-SECRET-KEY-[A-Z0-9]+")),
    ("secret token", re.compile(r"(?:gh[pousr]_[A-Za-z0-9]{20,}|github" r"_pat_[A-Za-z0-9_]{20,}|sk-[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})")),
    ("RFC1918 LAN IP", re.compile(r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b")),
    ("UUID", re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")),
)
_KEYS = {k: frozenset(v.split()) for k, v in (("mixin", "tier arches providers overlays binpkg_friendly services open_tcp open_udp forward_policy summary"), ("hw", "when mixins packages package_use services note"), ("net", "ssh_port open_tcp_ports open_udp_ports forward_policy"), ("garden", "ssh port alias local"), ("preset", "mixins summary"))}
MixinInfo = make_dataclass("MixinInfo", [("name", str), ("path", Path), ("source", str), ("parent_ref", str), ("tier", str), ("arches", tuple[str, ...]), ("overlays", tuple[str, ...]), ("binpkg_friendly", bool), ("services", tuple[str, ...]), ("summary", str), ("overrides_upstream", bool, False), ("providers", tuple[str, ...], VALID_PROVIDERS)], frozen=True)

def load_manifest(root: Path) -> dict[str, dict]:
    return system.load_toml(root / "profiles/mixins.toml")
def _dirs(p: Path) -> list[Path]:
    return sorted(d for d in p.iterdir() if d.is_dir()) if p.is_dir() else []
def _enum_lines(path: Path):
    return ((i, s) for i, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1) if (s := raw.strip()))
def _str_list(val: object) -> bool:
    return isinstance(val, list) and all(isinstance(x, str) for x in val)
def _port_int(val: object) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and 1 <= val <= 65535

def _scan_mixins(root: Path, *, source: str, parent_prefix: str, default_tier: str, upstream: dict[str, MixinInfo] | None = None) -> dict[str, MixinInfo]:
    manifest, out = load_manifest(root), {}
    for p in _dirs(root / "profiles/mixins"):
        meta = manifest.get(p.name) if isinstance(manifest.get(p.name), dict) else {}
        base = upstream.get(p.name) if upstream else None
        tl = lambda k, d: tuple(str(x) for x in meta[k]) if isinstance(meta.get(k), list) else d
        svcs = tl("services", ()) if "services" in meta else (tuple(system.read_entries(p / "services")) or (base.services if base else ()))
        out[p.name] = MixinInfo(p.name, p, source, f"{parent_prefix}{p.name}", str(meta.get("tier", base.tier if base else default_tier)), tl("arches", base.arches if base else VALID_ARCHES), tl("overlays", base.overlays if base else ()), bool(meta.get("binpkg_friendly", base.binpkg_friendly if base else True)), svcs, str(meta.get("summary", base.summary if base else "Custom garden mixin")), base is not None, tl("providers", base.providers if base else VALID_PROVIDERS))
    return out

def discover_mixins_split(ctx: Context) -> tuple[dict[str, MixinInfo], dict[str, MixinInfo]]:
    up = _scan_mixins(ctx.framework_root, source=ctx.repo_dst.name, parent_prefix=(f"{ctx.repo_dst.name}:mixins/" if ctx.is_split_garden else "../../mixins/"), default_tier="core")
    return (up, _scan_mixins(ctx.garden_root, source=ctx.garden_repo_name, parent_prefix="../../mixins/", default_tier="garden", upstream=up)) if ctx.is_split_garden else (up, {})

def discover_mixins(ctx: Context) -> dict[str, MixinInfo]:
    up, garden = discover_mixins_split(ctx)
    return {**up, **garden}

def cmd_mixins(ctx: Context, args: argparse.Namespace) -> None:
    up, garden = discover_mixins_split(ctx)
    match = lambda m, t=None: (not args.arch or args.arch in m.arches) and (not args.tier or (t or m.tier) == args.tier) and (not args.pure or not m.overlays)
    up_rows, g_rows = [m for m in up.values() if match(m)], [m for m in garden.values() if match(m, "garden")]
    scope = " · ".join(b for b in (args.tier, args.arch, "pure" if args.pure else None) if b)
    ui.banner(f"✿ {ctx.brand} · Mixins ✦ {len(up_rows)} upstream{f' · {len(g_rows)} garden' if g_rows else ''}{f' [{scope}]' if scope else ''}")
    if not up_rows and not g_rows:
        return ui.info("No mixins match the requested filter.")
    if not args.tier:
        presets, summaries = config.load_presets(ctx.framework_root, ctx.garden_root)
        ui.heading("Presets (out-of-the-box via 'seed host --preset <name>')")
        for pname, pmixins in presets.items():
            print(f"  {ui.paint('sakura', f'{pname:<15}')} {ui.paint('star', ' · '.join(pmixins))}" + (f"\n  {'':<15} {ui.paint('mist', s)}" if (s := summaries.get(pname)) else ""))
        print()
    print(ui.paint("mist", f"  {'MIXIN':<15} {'ARCH':<12} {'EXTRA OVERLAY':<20} SUMMARY"))
    for lbl, group, is_g in (*((l, [m for m in up_rows if m.tier == t], False) for t, l in (("core", "Core (pure ::gentoo)"), ("desktop", "Desktop (pure ::gentoo)"), ("extra", "Extra (requires additional overlay)"))), (f"Garden overrides & custom ({ctx.garden_repo_name})", g_rows, True)):
        if group:
            ui.heading(lbl)
            for m in group:
                ov = ui.paint("gold", f"{'+' + ','.join(m.overlays):<20}") if m.overlays else ui.paint("mint", f"{'— (gentoo)':<20}")
                print(f"  {ui.paint('sakura', f'{m.name:<15}')} {ui.paint('mist', f'{",".join(m.arches):<12}')} {ov} {f'↳ extends {m.name}: {m.summary}' if (is_g and m.overrides_upstream) else m.summary}")

def _read_toml(path: Path, rel: str, issues: list[tuple[str, str, str]]) -> dict | None:
    if not path.is_file():
        return None
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        issues.append(("ERROR", rel, f"invalid TOML syntax: {exc}"))
        return None
def _check_net(tbl: dict, loc: str, tcp_k: str, udp_k: str, issues: list[tuple[str, str, str]], *, check_ssh: bool = False) -> None:
    if check_ssh and "ssh_port" in tbl and not _port_int(tbl["ssh_port"]):
        issues.append(("ERROR", loc, f"invalid ssh_port {tbl['ssh_port']!r} (expected integer 1-65535)"))
    issues.extend(("ERROR", loc, f"invalid {k} {tbl[k]!r} (expected list of ports/ranges)") for k in (tcp_k, udp_k) if k in tbl and (not isinstance(tbl[k], list) or any(isinstance(p, bool) or not config.validate_port_spec(str(p)) for p in tbl[k])))
    if "forward_policy" in tbl and tbl["forward_policy"] not in ("drop", "accept"):
        issues.append(("ERROR", loc, f"invalid forward_policy {tbl['forward_policy']!r} (expected 'drop' or 'accept')"))
def _iter_tables(tbl: dict, allowed: frozenset[str], loc_fmt: str, issues: list[tuple[str, str, str]], kind: str):
    for name, val in tbl.items():
        loc = loc_fmt.format(name)
        if not isinstance(val, dict):
            issues.append(("ERROR", loc, f"{kind} must be a TOML table"))
            continue
        issues.extend(("ERROR", loc, f"unknown key {k!r} (allowed: {', '.join(sorted(allowed))})") for k in sorted(set(val) - allowed))
        yield name, val, loc
def _privacy_files(hdir: Path, hd: dict | None = None) -> list[Path]:
    out: list[Path] = []
    seen: set[Path] = set()
    def _add(p: Path) -> None:
        try:
            rp = p.resolve()
        except OSError:
            return
        if rp not in seen:
            seen.add(rp)
            out.append(p)
    if (ht := hdir / "host.toml").is_file():
        _add(ht)
    if (etc_d := hdir / "etc").is_dir():
        for p in sorted(etc_d.rglob("*")):
            if p.is_file():
                _add(p)
    if isinstance(hd, dict):
        hres = hdir.resolve()
        for sec_name in ("etc", "files"):
            if not isinstance(sec := hd.get(sec_name), dict):
                continue
            for ent in sec.values():
                if isinstance(ent, dict) and isinstance(src := ent.get("source"), str) and src and not src.startswith("/") and ".." not in Path(src).parts and "\x00" not in src:
                    raw_p, cur = hdir / src, hdir
                    try:
                        if any((cur := cur / part).is_symlink() for part in Path(src).parts):
                            continue
                        cand = raw_p.resolve()
                        if cand.is_relative_to(hres) and cand.is_file():
                            _add(raw_p)
                    except OSError:
                        continue
    if (sec_d := hdir / "secrets").is_dir() and not sec_d.is_symlink():
        for p in sorted(sec_d.rglob("*")):
            if not p.is_file() or p.is_symlink():
                continue
            try:
                if p.suffix == ".age" and veil.is_valid_age_ciphertext(p.read_bytes()):
                    continue
            except OSError:
                continue
            _add(p)
    return out
def _valid_hw_atom(pred: str) -> bool:
    p = pred.strip().removeprefix("not:").strip()
    if p in HARDWARE_SIMPLE_PREDS:
        return True
    if p.startswith(("ram_le:", "ram_ge:")):
        try:
            return math.isfinite(float(p.split(":", 1)[1]))
        except ValueError:
            return False
    return any(p.startswith(pfx) and len(p) > len(pfx) for pfx in HARDWARE_PREFIX_PREDS)

def _lint_profile_dir(ctx: Context, root: Path, prof_dir: Path, issues: list[tuple[str, str, str]]) -> None:
    rel_dir, add = str(prof_dir.relative_to(root)), issues.append
    if (pkgs := prof_dir / "packages").is_dir():
        add(("ERROR", f"{rel_dir}/packages", "Portage profile 'packages' must be a single file, not a directory"))
    elif pkgs.is_file():
        atoms, seen = [], set()
        for idx, ln in ((i, s) for i, s in _enum_lines(pkgs) if not s.startswith("#")):
            if not ATOM_RE.match(ln):
                add(("ERROR", f"{rel_dir}/packages:{idx}", f"invalid package atom: {ln!r}"))
            else:
                if ln in seen:
                    add(("ERROR", f"{rel_dir}/packages:{idx}", f"duplicate package atom: {ln}"))
                seen.add(ln)
                atoms.append(ln)
        if atoms != sorted(atoms):
            add(("WARN", f"{rel_dir}/packages", "package list is not alphabetically sorted"))
    if (ppkgs := prof_dir / "pacman.packages").is_dir():
        add(("ERROR", f"{rel_dir}/pacman.packages", "mixin 'pacman.packages' must be a single file, not a directory"))
    elif ppkgs.is_file():
        patoms, pseen = [], set()
        for idx, ln in ((i, s) for i, s in _enum_lines(ppkgs) if not s.startswith("#")):
            raw_p = ln[1:] if ln.startswith("-") else ln
            if not config.PACMAN_PKG_RE.match(raw_p):
                add(("ERROR", f"{rel_dir}/pacman.packages:{idx}", f"invalid pacman package name: {ln!r}"))
            else:
                if ln in pseen:
                    add(("ERROR", f"{rel_dir}/pacman.packages:{idx}", f"duplicate pacman package: {ln}"))
                pseen.add(ln)
                patoms.append(ln)
        if patoms != sorted(patoms):
            add(("WARN", f"{rel_dir}/pacman.packages", "pacman package list is not alphabetically sorted"))
    for fname in ("package.use", "package.accept_keywords", "package.mask"):
        fp0 = prof_dir / fname
        for fp in ([fp0] if fp0.is_file() else (sorted(p for p in fp0.rglob("*") if p.is_file()) if fp0.is_dir() else ())):
            rel, lines = str(fp.relative_to(root)), list(_enum_lines(fp))
            has_c, entries = any(s.startswith("#") for _, s in lines), [(i, s) for i, s in lines if not s.startswith("#")]
            issues.extend(("ERROR", f"{rel}:{i}", "Portage profiles forbid '*/*' wildcards (move to hosts/<host>/)" if ln.startswith("*/*") else f"Portage profiles forbid wildcard atoms ({ln.split()[0]!r}; move to hosts/<host>/)") for i, ln in entries if "*" in ln.split()[0])
            if fname == "package.use":
                issues.extend(("ERROR", f"{rel}:{i}", "Portage profile package.use forbids 'USE_EXPAND:' colon syntax (set in make.defaults)") for i, ln in entries if USE_EXPAND_COLON_RE.search(ln))
            if fname == "package.accept_keywords" and entries and not has_c:
                add(("WARN", rel, "add a '#' comment explaining why these keywords are required"))
    if (md := prof_dir / "make.defaults").is_file():
        in_q: str | None = None
        for idx, ln in _enum_lines(md):
            if in_q:
                in_q = None if ln.count(in_q) % 2 == 1 else in_q
            elif not ln.startswith("#") and not MAKE_VAR_RE.match(ln):
                add(("ERROR", f"{rel_dir}/make.defaults:{idx}", f"invalid make.defaults assignment: {ln!r}"))
            elif not ln.startswith("#"):
                in_q = next((q for q in ('"', "'") if (rhs := ln.split("=", 1)[1]).startswith(q) and rhs.count(q) % 2 == 1), None)
        if in_q:
            add(("ERROR", f"{rel_dir}/make.defaults", f"unclosed {in_q} quote in make.defaults"))
    if (parent := prof_dir / "parent").is_file():
        checks = (("../../mixins/", root / "profiles/mixins", "local"), (f"{ctx.repo_dst.name}:mixins/", ctx.framework_root / "profiles/mixins", "upstream"))
        issues.extend(("ERROR", f"{rel_dir}/parent:{idx}", f"referenced {k} mixin does not exist: {ln}") for idx, ln in _enum_lines(parent) if not ln.startswith("#") for pfx, base, k in checks if ln.startswith(pfx) and not (base / ln.removeprefix(pfx)).is_dir())

def lint_repo(ctx: Context, root: Path, *, is_upstream: bool) -> list[tuple[str, str, str]]:
    issues, mp = [], root / "profiles/mixins.toml"
    manifest = _read_toml(mp, "profiles/mixins.toml", issues)
    if mp.is_file() and manifest is None:
        return issues
    if not mp.is_file() and is_upstream:
        issues.append(("ERROR", "profiles/mixins.toml", "missing upstream mixin manifest"))
    actual = [p.name for p in _dirs(root / "profiles/mixins")]
    for name, meta, loc in _iter_tables(manifest or {}, _KEYS["mixin"], "profiles/mixins.toml[{}]", issues, "mixin entry"):
        issues.extend(("ERROR", loc, msg) for cond, msg in (
            (name not in actual, f"declared mixin has no directory under profiles/mixins/{name}"),
            ("tier" in meta and meta["tier"] not in VALID_TIERS, f"invalid tier {meta.get('tier')!r} (expected one of {', '.join(VALID_TIERS)})"),
            ("arches" in meta and (not _str_list(meta["arches"]) or not meta["arches"] or any(a not in VALID_ARCHES for a in meta["arches"])), f"invalid arches {meta.get('arches')!r} (expected subset of {', '.join(VALID_ARCHES)})"),
            ("providers" in meta and (not _str_list(meta["providers"]) or not meta["providers"] or any(p not in VALID_PROVIDERS for p in meta["providers"])), f"invalid providers {meta.get('providers')!r} (expected subset of {', '.join(VALID_PROVIDERS)})"),
            (is_upstream and not str(meta.get("summary", "")).strip(), "missing non-empty 'summary'"),
        ) if cond)
        issues.extend(("ERROR", loc, f"invalid {k} {meta[k]!r} (expected list of strings)") for k in ("overlays", "services") if k in meta and not _str_list(meta[k]))
        _check_net(meta, loc, "open_tcp", "open_udp", issues)
    if is_upstream:
        issues.extend(("ERROR", f"profiles/mixins/{n}", "mixin directory is missing from profiles/mixins.toml") for n in actual if n not in (manifest or {}))
    up_info = _scan_mixins(root if is_upstream else ctx.framework_root, source=ctx.repo_dst.name, parent_prefix="../../mixins/", default_tier="core")
    all_mixin_info = up_info if is_upstream else {**up_info, **_scan_mixins(root, source=ctx.garden_repo_name, parent_prefix="../../mixins/", default_tier="garden", upstream=up_info)}
    known_mixins = set(all_mixin_info)
    for _, pcfg, loc in _iter_tables(_read_toml(root / "profiles/presets.toml", "profiles/presets.toml", issues) or {}, _KEYS["preset"], "profiles/presets.toml[{}]", issues, "preset entry"):
        if not (_str_list(pcfg.get("mixins")) and pcfg["mixins"]):
            issues.append(("ERROR", loc, "preset must declare a non-empty 'mixins' list of strings"))
        else:
            issues.extend(("ERROR", loc, f"preset references unknown mixin '{m}'") for m in pcfg["mixins"] if m not in known_mixins)
        if "summary" in pcfg and not isinstance(pcfg["summary"], str):
            issues.append(("ERROR", loc, f"invalid summary {pcfg['summary']!r} (expected string)"))
    for _, rule, loc in _iter_tables(_read_toml(root / "profiles/hardware.toml", "profiles/hardware.toml", issues) or {}, _KEYS["hw"], "profiles/hardware.toml[{}]", issues, "hardware rule"):
        if not isinstance(rule.get("when"), list):
            issues.append(("ERROR", loc, "hardware rule must be a table with a 'when' list"))
            continue
        issues.extend(("ERROR", loc, f"invalid {k} {rule[k]!r} (expected list of strings)") for k in ("mixins", "packages", "package_use", "services") if k in rule and not _str_list(rule[k]))
        for cl in rule["when"]:
            issues.extend([("ERROR", loc, f"invalid 'when' clause {cl!r}")] if (not isinstance(cl, str) or not cl.strip()) else (("ERROR", loc, f"unknown hardware predicate {o.strip()!r}") for o in cl.split("|") if not _valid_hw_atom(o)))
    if (gd := _read_toml(root / "garden.toml", "garden.toml", issues)) is not None and (hosts := gd.get("hosts")) is not None:
        if not isinstance(hosts, dict):
            issues.append(("ERROR", "garden.toml[hosts]", "'hosts' must be a TOML table"))
        else:
            issues.extend(("ERROR", loc, f"invalid port {cfg['port']!r} (expected integer 1-65535)") for _, cfg, loc in _iter_tables(hosts, _KEYS["garden"], "garden.toml[hosts.{}]", issues, "host entry") if "port" in cfg and not _port_int(cfg["port"]))
    for hdir in _dirs(root / "hosts"):
        hd: dict | None = None
        if hdir.name != "common" and (hd := _read_toml(hdir / "host.toml", f"hosts/{hdir.name}/host.toml", issues)) is not None:
            if (net := hd.get("network")) is not None:
                for _, ntbl, loc in _iter_tables({"network": net}, _KEYS["net"], f"hosts/{hdir.name}/host.toml[{{}}]", issues, "'network'"):
                    _check_net(ntbl, loc, "open_tcp_ports", "open_udp_ports", issues, check_ssh=True)
            issues.extend((sev, f"hosts/{hdir.name}/host.toml", msg) for sev, msg in realm.lint_host_realm(hd))
            if grimoire.is_unified_data(hd) or "host" in hd:
                issues.extend((sev, f"hosts/{hdir.name}/host.toml", msg) for sev, msg in grimoire.lint_unified_manifest(hd, all_mixins=known_mixins, reserved_repos=ctx.reserved_repos, host_dir=hdir))
            if grimoire.is_unified_data(hd):
                htbl = hd["host"]
                hprov = grimoire.detect_host_provider(hd)
                if isinstance(htbl.get("mixins"), list):
                    harch = htbl.get("arch")
                    for m in htbl["mixins"]:
                        if isinstance(m, str) and (mi := all_mixin_info.get(m)) is not None:
                            if harch in VALID_ARCHES and harch not in mi.arches:
                                issues.append(("ERROR", f"hosts/{hdir.name}/host.toml", f"[host] mixin '{m}' does not support arch '{harch}' (supported: {', '.join(mi.arches)})"))
                            if hprov not in mi.providers:
                                issues.append(("ERROR", f"hosts/{hdir.name}/host.toml", f"[host] mixin '{m}' does not support provider '{hprov}' (supported: {', '.join(mi.providers)})"))
        for sev, raw_msg in veil.lint_secrets_dir(hdir):
            subloc, msg = raw_msg.split(": ", 1) if ": " in raw_msg else ("secrets", raw_msg)
            issues.append((sev, f"hosts/{hdir.name}/{subloc}", msg))
        for fp in _privacy_files(hdir, hd):
            txt = fp.read_text(encoding="utf-8", errors="replace")
            issues.extend(("WARN", str(fp.relative_to(root)), f"possible {lbl} in tracked file (public-repo privacy check)") for lbl, rx in PRIVACY_PATTERNS if rx.search(txt))
    for d in (*_dirs(root / "profiles/mixins"), *_dirs(root / "profiles/hosts")):
        _lint_profile_dir(ctx, root, d, issues)
    return issues

def cmd_lint(ctx: Context, args: argparse.Namespace) -> None:
    ui.banner(f"✿ {ctx.brand} · Lint ✦ checking mixins & profiles")
    errs = warns = 0
    for name, root, is_up in ctx.repo_roots:
        ui.heading(f"Linting {'upstream' if is_up else 'garden'} ({name}): {root}")
        if not (issues := lint_repo(ctx, root, is_upstream=is_up)):
            ui.ok("All profiles, mixins & manifests are spotless")
        for sev, loc, msg in issues:
            errs, warns = errs + (sev == "ERROR"), warns + (sev != "ERROR")
            print(f"  {ui.paint('coral', '✖ err ')}  {loc}: {msg}") if sev == "ERROR" else ui.warn(f"{loc}: {msg}")
    if errs or (args.strict and warns):
        ui.die(f"lint failed ({errs} error(s), {warns} warning(s))")
    print("\n" + ui.paint("gold" if warns else "mint", f"✧ Lint passed with {warns} warning(s) (pass --strict to fail on warnings) ✧" if warns else "✧ All mixins & profiles passed lint cleanly! ✧"))
