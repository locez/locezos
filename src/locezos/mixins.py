"""Mixin registry (profiles/mixins.toml), discovery, listing, and profile linting."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import re
import tomllib

from . import config, system, ui
from .context import Context

VALID_TIERS = config.VALID_TIERS
VALID_ARCHES = config.VALID_ARCHES
ATOM_RE = config.ATOM_RE
USE_EXPAND_COLON_RE = re.compile(r"(?:^|\s)[A-Z][A-Z0-9_]+:")
MAKE_VAR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

MIXIN_META_KEYS = frozenset({
    "tier", "arches", "overlays", "binpkg_friendly", "services",
    "open_tcp", "open_udp", "forward_policy", "summary",
})
HARDWARE_RULE_KEYS = frozenset({"when", "mixins", "packages", "package_use", "services", "note"})
HARDWARE_SIMPLE_PREDS = frozenset({"bare_metal", "vm", "container", "has_battery", "has_bluetooth", "has_wifi", "is_efi", "preset_mode"})
HARDWARE_PREFIX_PREDS = ("arch:", "cpu:", "gpu:", "any_gpu:", "mixin:", "ram_le:", "ram_ge:")
HOST_NET_KEYS = frozenset({"ssh_port", "open_tcp_ports", "open_udp_ports", "forward_policy"})
GARDEN_HOST_KEYS = frozenset({"ssh", "port", "alias", "local"})


@dataclass(frozen=True)
class MixinInfo:
    name: str
    path: Path
    source: str
    parent_ref: str
    tier: str
    arches: tuple[str, ...]
    overlays: tuple[str, ...]
    binpkg_friendly: bool
    services: tuple[str, ...]
    summary: str
    overrides_upstream: bool = False


def load_manifest(root: Path) -> dict[str, dict]:
    return system.load_toml(root / "profiles" / "mixins.toml")


def _scan_mixins(
    root: Path,
    *,
    source: str,
    parent_prefix: str,
    default_tier: str,
    upstream: dict[str, MixinInfo] | None = None,
) -> dict[str, MixinInfo]:
    manifest = load_manifest(root)
    mixins_root = root / "profiles" / "mixins"
    result: dict[str, MixinInfo] = {}
    if not mixins_root.is_dir():
        return result
    for p in sorted(mixins_root.iterdir()):
        if not p.is_dir():
            continue
        meta = manifest.get(p.name, {})
        base = upstream.get(p.name) if upstream else None
        disk_services = tuple(system.read_entries(p / "services"))
        services = tuple(meta["services"]) if "services" in meta else (
            disk_services or (base.services if base else ())
        )
        result[p.name] = MixinInfo(
            name=p.name,
            path=p,
            source=source,
            parent_ref=f"{parent_prefix}{p.name}",
            tier=str(meta.get("tier", base.tier if base else default_tier)),
            arches=tuple(meta.get("arches", base.arches if base else VALID_ARCHES)),
            overlays=tuple(meta.get("overlays", base.overlays if base else ())),
            binpkg_friendly=bool(meta.get("binpkg_friendly", base.binpkg_friendly if base else True)),
            services=services,
            summary=str(meta.get("summary", base.summary if base else "Custom garden mixin")),
            overrides_upstream=base is not None,
        )
    return result


def discover_mixins_split(ctx: Context) -> tuple[dict[str, MixinInfo], dict[str, MixinInfo]]:
    """Return (upstream_mixins, garden_mixins) scanned once from disk."""
    upstream_prefix = f"{ctx.repo_dst.name}:mixins/" if ctx.is_split_garden else "../../mixins/"
    up = _scan_mixins(
        ctx.framework_root,
        source=ctx.repo_dst.name,
        parent_prefix=upstream_prefix,
        default_tier="core",
    )
    if not ctx.is_split_garden:
        return up, {}
    garden = _scan_mixins(
        ctx.garden_root,
        source=ctx.garden_repo_name,
        parent_prefix="../../mixins/",
        default_tier="garden",
        upstream=up,
    )
    return up, garden


def discover_mixins(ctx: Context) -> dict[str, MixinInfo]:
    """Return {mixin_name: MixinInfo} merging upstream mixins with optional garden mixins."""
    up, garden = discover_mixins_split(ctx)
    return {**up, **garden}


def cmd_mixins(ctx: Context, args: argparse.Namespace) -> None:
    up, garden = discover_mixins_split(ctx)

    def _matches(m: MixinInfo, *, force_tier: str | None = None) -> bool:
        tier = force_tier or m.tier
        return (
            (not args.arch or args.arch in m.arches)
            and (not args.tier or tier == args.tier)
            and (not args.pure or not m.overlays)
        )

    up_rows = [m for m in up.values() if _matches(m)]
    garden_rows = [m for m in garden.values() if _matches(m, force_tier="garden")]

    scope_bits = [b for b in (args.tier, args.arch, "pure" if args.pure else None) if b]
    suffix = f" [{' · '.join(scope_bits)}]" if scope_bits else ""
    count_label = f"{len(up_rows)} upstream" + (f" · {len(garden_rows)} garden" if garden_rows else "")
    ui.banner(f"✿ {ctx.brand} · Mixins ✦ {count_label}{suffix}")

    if not up_rows and not garden_rows:
        ui.info("No mixins match the requested filter.")
        return

    if not args.tier:
        ui.heading("Presets (out-of-the-box via 'init --preset <name>')")
        for pname, pmixins in config.INIT_PRESETS.items():
            summary = config.PRESET_SUMMARIES.get(pname, "")
            print(f"  {ui.paint('sakura', f'{pname:<15}')} {ui.paint('star', ' · '.join(pmixins))}")
            if summary:
                print(f"  {'':<15} {ui.paint('mist', summary)}")
        print()

    print(ui.paint("mist", f"  {'MIXIN':<15} {'ARCH':<12} {'EXTRA OVERLAY':<20} SUMMARY"))

    def _print_row(m: MixinInfo, *, is_garden: bool = False) -> None:
        arch_str = ",".join(m.arches)
        if m.overlays:
            ov_col = ui.paint("gold", f"{'+' + ','.join(m.overlays):<20}")
        else:
            ov_col = ui.paint("mint", f"{'— (gentoo)':<20}")
        summary = f"↳ extends {m.name}: {m.summary}" if (is_garden and m.overrides_upstream) else m.summary
        print(f"  {ui.paint('sakura', f'{m.name:<15}')} {ui.paint('mist', f'{arch_str:<12}')} {ov_col} {summary}")

    tier_labels = {
        "core": "Core (pure ::gentoo)",
        "desktop": "Desktop (pure ::gentoo)",
        "extra": "Extra (requires additional overlay)",
    }
    for tier, heading_text in tier_labels.items():
        group = [m for m in up_rows if m.tier == tier]
        if not group:
            continue
        ui.heading(heading_text)
        for m in group:
            _print_row(m)

    if garden_rows:
        ui.heading(f"Garden overrides & custom ({ctx.garden_repo_name})")
        for m in garden_rows:
            _print_row(m, is_garden=True)


def _lint_make_defaults(path: Path, rel: str) -> list[tuple[str, str, str]]:
    issues: list[tuple[str, str, str]] = []
    in_quote: str | None = None
    for idx, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        line = raw.strip()
        if not line or (not in_quote and line.startswith("#")):
            continue
        if in_quote:
            if line.count(in_quote) % 2 == 1:
                in_quote = None
            continue
        if not MAKE_VAR_RE.match(line):
            issues.append(("ERROR", f"{rel}:{idx}", f"invalid make.defaults assignment: {line!r}"))
            continue
        rhs = line.split("=", 1)[1]
        for q in ('"', "'"):
            if rhs.startswith(q) and rhs.count(q) % 2 == 1:
                in_quote = q
                break
    return issues


def _lint_profile_dir(ctx: Context, root: Path, prof_dir: Path) -> list[tuple[str, str, str]]:
    issues: list[tuple[str, str, str]] = []
    rel_dir = str(prof_dir.relative_to(root))

    pkgs_path = prof_dir / "packages"
    if pkgs_path.is_dir():
        issues.append(("ERROR", f"{rel_dir}/packages", "Portage profile 'packages' must be a single file, not a directory"))
    elif pkgs_path.is_file():
        atoms: list[str] = []
        seen: set[str] = set()
        for idx, raw in enumerate(pkgs_path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if not ATOM_RE.match(line):
                issues.append(("ERROR", f"{rel_dir}/packages:{idx}", f"invalid package atom: {line!r}"))
                continue
            if line in seen:
                issues.append(("ERROR", f"{rel_dir}/packages:{idx}", f"duplicate package atom: {line}"))
            seen.add(line)
            atoms.append(line)
        if atoms != sorted(atoms):
            issues.append(("WARN", f"{rel_dir}/packages", "package list is not alphabetically sorted"))

    for fname in ("package.use", "package.accept_keywords", "package.mask"):
        fpath = prof_dir / fname
        if not fpath.is_file():
            continue
        rel = f"{rel_dir}/{fname}"
        has_comment = False
        has_entry = False
        for idx, raw in enumerate(fpath.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            line = raw.strip()
            if not line:
                continue
            if line.startswith("#"):
                has_comment = True
                continue
            has_entry = True
            if line.startswith("*/*"):
                issues.append(("ERROR", f"{rel}:{idx}", "Portage profiles forbid '*/*' wildcards (move to hosts/<host>/)"))
            if fname == "package.use" and USE_EXPAND_COLON_RE.search(line):
                issues.append(("ERROR", f"{rel}:{idx}", "Portage profile package.use forbids 'USE_EXPAND:' colon syntax (set in make.defaults)"))
        if fname == "package.accept_keywords" and has_entry and not has_comment:
            issues.append(("WARN", rel, "add a '#' comment explaining why these keywords are required"))

    md = prof_dir / "make.defaults"
    if md.is_file():
        issues.extend(_lint_make_defaults(md, f"{rel_dir}/make.defaults"))

    parent = prof_dir / "parent"
    if parent.is_file():
        upstream_prefix = f"{ctx.repo_dst.name}:mixins/"
        for idx, raw in enumerate(parent.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("../../mixins/"):
                target = root / "profiles" / "mixins" / line.removeprefix("../../mixins/")
                if not target.is_dir():
                    issues.append(("ERROR", f"{rel_dir}/parent:{idx}", f"referenced local mixin does not exist: {line}"))
            elif line.startswith(upstream_prefix):
                target = ctx.framework_root / "profiles" / "mixins" / line.removeprefix(upstream_prefix)
                if not target.is_dir():
                    issues.append(("ERROR", f"{rel_dir}/parent:{idx}", f"referenced upstream mixin does not exist: {line}"))

    return issues


def _valid_hw_atom(pred: str) -> bool:
    p = pred.strip()
    if p.startswith("not:"):
        p = p[4:].strip()
    if p in HARDWARE_SIMPLE_PREDS:
        return True
    if p.startswith(("ram_le:", "ram_ge:")):
        try:
            float(p.split(":", 1)[1])
            return True
        except ValueError:
            return False
    return any(p.startswith(pfx) and len(p) > len(pfx) for pfx in HARDWARE_PREFIX_PREDS)


def _lint_host_toml(path: Path, rel: str) -> list[tuple[str, str, str]]:
    issues: list[tuple[str, str, str]] = []
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        return [("ERROR", rel, f"invalid TOML syntax: {exc}")]

    net = data.get("network")
    if net is None:
        return issues
    if not isinstance(net, dict):
        return [("ERROR", f"{rel}[network]", "'network' must be a TOML table")]

    for k in sorted(set(net) - HOST_NET_KEYS):
        issues.append(("ERROR", f"{rel}[network]", f"unknown key {k!r} (allowed: {', '.join(sorted(HOST_NET_KEYS))})"))
    if "ssh_port" in net:
        sp = net["ssh_port"]
        if not isinstance(sp, int) or isinstance(sp, bool) or not (1 <= sp <= 65535):
            issues.append(("ERROR", f"{rel}[network]", f"invalid ssh_port {sp!r} (expected integer 1-65535)"))
    for key in ("open_tcp_ports", "open_udp_ports"):
        if key in net:
            val = net[key]
            if not isinstance(val, list) or any(not config.validate_port_spec(str(p)) for p in val):
                issues.append(("ERROR", f"{rel}[network]", f"invalid {key} {val!r} (expected list of ports/ranges)"))
    if "forward_policy" in net and net["forward_policy"] not in ("drop", "accept"):
        issues.append(("ERROR", f"{rel}[network]", f"invalid forward_policy {net['forward_policy']!r} (expected 'drop' or 'accept')"))
    return issues


def _lint_garden_toml(path: Path) -> list[tuple[str, str, str]]:
    issues: list[tuple[str, str, str]] = []
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        return [("ERROR", "garden.toml", f"invalid TOML syntax: {exc}")]
    hosts = data.get("hosts")
    if hosts is None:
        return issues
    if not isinstance(hosts, dict):
        return [("ERROR", "garden.toml[hosts]", "'hosts' must be a TOML table")]
    for hname, cfg in hosts.items():
        if not isinstance(cfg, dict):
            issues.append(("ERROR", f"garden.toml[hosts.{hname}]", "host entry must be a TOML table"))
            continue
        for k in sorted(set(cfg) - GARDEN_HOST_KEYS):
            issues.append(("ERROR", f"garden.toml[hosts.{hname}]", f"unknown key {k!r} (allowed: {', '.join(sorted(GARDEN_HOST_KEYS))})"))
        if "port" in cfg:
            pt = cfg["port"]
            if not isinstance(pt, int) or isinstance(pt, bool) or not (1 <= pt <= 65535):
                issues.append(("ERROR", f"garden.toml[hosts.{hname}]", f"invalid port {pt!r} (expected integer 1-65535)"))
    return issues


def lint_repo(ctx: Context, root: Path, *, is_upstream: bool) -> list[tuple[str, str, str]]:
    issues: list[tuple[str, str, str]] = []
    manifest_path = root / "profiles" / "mixins.toml"
    manifest: dict[str, dict] = {}
    if manifest_path.is_file():
        try:
            manifest = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            issues.append(("ERROR", "profiles/mixins.toml", f"invalid TOML syntax: {exc}"))
            return issues
    elif is_upstream:
        issues.append(("ERROR", "profiles/mixins.toml", "missing upstream mixin manifest"))

    mixins_dir = root / "profiles" / "mixins"
    actual_mixins = sorted(p.name for p in mixins_dir.iterdir() if p.is_dir()) if mixins_dir.is_dir() else []

    for name, meta in manifest.items():
        if not isinstance(meta, dict):
            issues.append(("ERROR", f"profiles/mixins.toml[{name}]", "mixin entry must be a TOML table"))
            continue
        if name not in actual_mixins:
            issues.append(("ERROR", f"profiles/mixins.toml[{name}]", f"declared mixin has no directory under profiles/mixins/{name}"))
        for k in sorted(set(meta) - MIXIN_META_KEYS):
            issues.append(("ERROR", f"profiles/mixins.toml[{name}]", f"unknown key {k!r} (allowed: {', '.join(sorted(MIXIN_META_KEYS))})"))
        if "tier" in meta and meta["tier"] not in VALID_TIERS:
            issues.append(("ERROR", f"profiles/mixins.toml[{name}]", f"invalid tier {meta['tier']!r} (expected one of {', '.join(VALID_TIERS)})"))
        if "arches" in meta:
            arches = meta["arches"]
            if not isinstance(arches, list) or not arches or any(a not in VALID_ARCHES for a in arches):
                issues.append(("ERROR", f"profiles/mixins.toml[{name}]", f"invalid arches {arches!r} (expected subset of {', '.join(VALID_ARCHES)})"))
        for pkey in ("open_tcp", "open_udp"):
            if pkey in meta:
                pv = meta[pkey]
                if not isinstance(pv, list) or any(not config.validate_port_spec(str(p)) for p in pv):
                    issues.append(("ERROR", f"profiles/mixins.toml[{name}]", f"invalid {pkey} {pv!r}"))
        if "forward_policy" in meta and meta["forward_policy"] not in ("drop", "accept"):
            issues.append(("ERROR", f"profiles/mixins.toml[{name}]", f"invalid forward_policy {meta['forward_policy']!r} (expected 'drop' or 'accept')"))
        if is_upstream and not str(meta.get("summary", "")).strip():
            issues.append(("ERROR", f"profiles/mixins.toml[{name}]", "missing non-empty 'summary'"))

    if is_upstream:
        for name in actual_mixins:
            if name not in manifest:
                issues.append(("ERROR", f"profiles/mixins/{name}", "mixin directory is missing from profiles/mixins.toml"))
        for preset, preset_mixins in config.INIT_PRESETS.items():
            for m in preset_mixins:
                if m not in actual_mixins:
                    issues.append(("ERROR", f"INIT_PRESETS[{preset}]", f"preset references unknown mixin '{m}'"))

    hw_path = root / "profiles" / "hardware.toml"
    if hw_path.is_file():
        try:
            hw_data = tomllib.loads(hw_path.read_text(encoding="utf-8"))
            for rname, rule in hw_data.items():
                if not isinstance(rule, dict) or not isinstance(rule.get("when"), list):
                    issues.append(("ERROR", f"profiles/hardware.toml[{rname}]", "hardware rule must be a table with a 'when' list"))
                    continue
                for k in sorted(set(rule) - HARDWARE_RULE_KEYS):
                    issues.append(("ERROR", f"profiles/hardware.toml[{rname}]", f"unknown key {k!r} (allowed: {', '.join(sorted(HARDWARE_RULE_KEYS))})"))
                for clause in rule["when"]:
                    if not isinstance(clause, str) or not clause.strip():
                        issues.append(("ERROR", f"profiles/hardware.toml[{rname}]", f"invalid 'when' clause {clause!r}"))
                        continue
                    for opt in clause.split("|"):
                        if not _valid_hw_atom(opt):
                            issues.append(("ERROR", f"profiles/hardware.toml[{rname}]", f"unknown hardware predicate {opt.strip()!r}"))
        except tomllib.TOMLDecodeError as exc:
            issues.append(("ERROR", "profiles/hardware.toml", f"invalid TOML syntax: {exc}"))

    garden_toml = root / "garden.toml"
    if garden_toml.is_file():
        issues.extend(_lint_garden_toml(garden_toml))

    hosts_dir = root / "hosts"
    if hosts_dir.is_dir():
        for hdir in sorted(hosts_dir.iterdir()):
            ht = hdir / "host.toml"
            if hdir.is_dir() and hdir.name != "common" and ht.is_file():
                issues.extend(_lint_host_toml(ht, f"hosts/{hdir.name}/host.toml"))

    for sub in ("mixins", "hosts"):
        base = root / "profiles" / sub
        if not base.is_dir():
            continue
        for prof_dir in sorted(base.iterdir()):
            if prof_dir.is_dir():
                issues.extend(_lint_profile_dir(ctx, root, prof_dir))

    return issues


def cmd_lint(ctx: Context, args: argparse.Namespace) -> None:
    ui.banner(f"✿ {ctx.brand} · Lint ✦ checking mixins & profiles")
    targets: list[tuple[str, Path, bool]] = [(f"upstream ({ctx.repo_dst.name})", ctx.framework_root, True)]
    if ctx.is_split_garden:
        targets.append((f"garden ({ctx.garden_repo_name})", ctx.garden_root, False))

    total_errors = 0
    total_warns = 0
    for label, root, is_upstream in targets:
        ui.heading(f"Linting {label}: {root}")
        issues = lint_repo(ctx, root, is_upstream=is_upstream)
        if not issues:
            ui.ok("All profiles, mixins & manifests are spotless")
            continue
        for sev, loc, msg in issues:
            if sev == "ERROR":
                total_errors += 1
                print(f"  {ui.paint('coral', '✖ err ')}  {loc}: {msg}")
            else:
                total_warns += 1
                ui.warn(f"{loc}: {msg}")

    print()
    if total_errors or (args.strict and total_warns):
        ui.die(f"lint failed ({total_errors} error(s), {total_warns} warning(s))")
    if total_warns:
        print(ui.paint("gold", f"✧ Lint passed with {total_warns} warning(s) (pass --strict to fail on warnings) ✧"))
    else:
        print(ui.paint("mint", "✧ All mixins & profiles passed lint cleanly! ✧"))
