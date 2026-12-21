"""Mixin registry (profiles/mixins.toml), discovery, listing, and profile linting."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import re
import sys
import tomllib

from . import config, ui

VALID_TIERS = ("core", "desktop", "extra", "garden")
VALID_ARCHES = ("amd64", "arm64")
ATOM_RE = re.compile(
    r"^-?(?:[<>=~]+)?[A-Za-z0-9_+-]+/[A-Za-z0-9_+.-]+(?::[A-Za-z0-9_.+-]+)?(?:::[A-Za-z0-9_-]+)?$"
)
USE_EXPAND_COLON_RE = re.compile(r"(?:^|\s)[A-Z][A-Z0-9_]+:")
MAKE_VAR_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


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
    manifest = root / "profiles" / "mixins.toml"
    if not manifest.is_file():
        return {}
    return tomllib.loads(manifest.read_text(encoding="utf-8"))


def discover_mixins() -> dict[str, MixinInfo]:
    """Return {mixin_name: MixinInfo} merging upstream mixins with optional garden mixins."""
    split = config.is_split_garden()
    upstream_prefix = f"{config.REPO_DST.name}:mixins/" if split else "../../mixins/"
    upstream_manifest = load_manifest(config.REPO_ROOT)
    upstream_root = config.REPO_ROOT / "profiles" / "mixins"
    result: dict[str, MixinInfo] = {}

    if upstream_root.is_dir():
        for p in sorted(upstream_root.iterdir()):
            if not p.is_dir():
                continue
            meta = upstream_manifest.get(p.name, {})
            result[p.name] = MixinInfo(
                name=p.name,
                path=p,
                source=config.REPO_DST.name,
                parent_ref=f"{upstream_prefix}{p.name}",
                tier=str(meta.get("tier", "core")),
                arches=tuple(meta.get("arches", VALID_ARCHES)),
                overlays=tuple(meta.get("overlays", ())),
                binpkg_friendly=bool(meta.get("binpkg_friendly", True)),
                services=tuple(meta.get("services", ())),
                summary=str(meta.get("summary", "")),
            )

    if split:
        garden_manifest = load_manifest(config.GARDEN_ROOT)
        garden_root = config.GARDEN_ROOT / "profiles" / "mixins"
        garden_src = config.garden_repo_name()
        if garden_root.is_dir():
            for p in sorted(garden_root.iterdir()):
                if not p.is_dir():
                    continue
                meta = garden_manifest.get(p.name, {})
                base = result.get(p.name)
                result[p.name] = MixinInfo(
                    name=p.name,
                    path=p,
                    source=garden_src,
                    parent_ref=f"../../mixins/{p.name}",
                    tier=str(meta.get("tier", base.tier if base else "garden")),
                    arches=tuple(meta.get("arches", base.arches if base else VALID_ARCHES)),
                    overlays=tuple(meta.get("overlays", base.overlays if base else ())),
                    binpkg_friendly=bool(meta.get("binpkg_friendly", base.binpkg_friendly if base else True)),
                    services=tuple(meta.get("services", base.services if base else ())),
                    summary=str(meta.get("summary", base.summary if base else "Custom garden mixin")),
                    overrides_upstream=base is not None,
                )
    return result


def cmd_mixins(args: argparse.Namespace) -> None:
    all_mixins = discover_mixins()
    filtered = [
        info for info in all_mixins.values()
        if (not args.arch or args.arch in info.arches)
        and (not args.tier or info.tier == args.tier)
        and (not args.pure or not info.overlays)
    ]

    scope_bits = [b for b in (args.tier, args.arch, "pure" if args.pure else None) if b]
    suffix = f" [{' · '.join(scope_bits)}]" if scope_bits else ""
    ui.banner(f"✿ {config.BRAND} · Mixins ✦ {len(filtered)} available{suffix}")

    if not filtered:
        ui.info("No mixins match the requested filter.")
        return

    tier_labels = {
        "core": "Core mixins (OS, CLI & server essentials)",
        "desktop": "Desktop & media mixins",
        "extra": "Extra / overlay mixins",
        "garden": f"Custom garden mixins ({config.garden_repo_name()})",
    }
    for tier in VALID_TIERS:
        group = [m for m in filtered if m.tier == tier]
        if not group:
            continue
        ui.heading(tier_labels[tier])
        for m in group:
            arch_str = ",".join(m.arches)
            ov_plain = ",".join(m.overlays) if m.overlays else "::gentoo"
            ov_col = ui.paint("gold", f"{ov_plain:<19}") if m.overlays else ui.paint("mint", f"{ov_plain:<19}")
            badge = ui.paint("star", f" ({m.source})") if m.overrides_upstream else ""
            print(f"  {ui.paint('sakura', f'{m.name:<15}')} {ui.paint('mist', f'[{arch_str:<11}]')}  {ov_col}  {m.summary}{badge}")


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


def _lint_profile_dir(root: Path, prof_dir: Path) -> list[tuple[str, str, str]]:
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
        upstream_prefix = f"{config.REPO_DST.name}:mixins/"
        for idx, raw in enumerate(parent.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("../../mixins/"):
                target = root / "profiles" / "mixins" / line.removeprefix("../../mixins/")
                if not target.is_dir():
                    issues.append(("ERROR", f"{rel_dir}/parent:{idx}", f"referenced local mixin does not exist: {line}"))
            elif line.startswith(upstream_prefix):
                target = config.REPO_ROOT / "profiles" / "mixins" / line.removeprefix(upstream_prefix)
                if not target.is_dir():
                    issues.append(("ERROR", f"{rel_dir}/parent:{idx}", f"referenced upstream mixin does not exist: {line}"))

    return issues


def lint_repo(root: Path, *, is_upstream: bool) -> list[tuple[str, str, str]]:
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
        if "tier" in meta and meta["tier"] not in VALID_TIERS:
            issues.append(("ERROR", f"profiles/mixins.toml[{name}]", f"invalid tier {meta['tier']!r} (expected one of {', '.join(VALID_TIERS)})"))
        if "arches" in meta:
            arches = meta["arches"]
            if not isinstance(arches, list) or not arches or any(a not in VALID_ARCHES for a in arches):
                issues.append(("ERROR", f"profiles/mixins.toml[{name}]", f"invalid arches {arches!r} (expected subset of {', '.join(VALID_ARCHES)})"))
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

    for sub in ("mixins", "hosts"):
        base = root / "profiles" / sub
        if not base.is_dir():
            continue
        for prof_dir in sorted(base.iterdir()):
            if prof_dir.is_dir():
                issues.extend(_lint_profile_dir(root, prof_dir))

    return issues


def cmd_lint(args: argparse.Namespace) -> None:
    ui.banner(f"✿ {config.BRAND} · Lint ✦ checking mixins & profiles")
    targets: list[tuple[str, Path, bool]] = [(f"upstream ({config.REPO_DST.name})", config.REPO_ROOT, True)]
    if config.is_split_garden():
        targets.append((f"garden ({config.garden_repo_name()})", config.GARDEN_ROOT, False))

    total_errors = 0
    total_warns = 0
    for label, root, is_upstream in targets:
        ui.heading(f"Linting {label}: {root}")
        issues = lint_repo(root, is_upstream=is_upstream)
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
