"""Portage profile repository sync, zero-fork planning, apply, and @profile/@world checks."""

from __future__ import annotations

import filecmp
import fnmatch
import os
import shutil
from pathlib import Path

from . import config, system, ui
from .context import Context, HostSpec

PROFILE_REPO_EXCLUDES = ("etc/", "services", "user-services", "mixins.toml", "hardware.toml", "README.md")


def _exclude_args(patterns: tuple[str, ...]) -> list[str]:
    args: list[str] = []
    for pat in patterns:
        args.extend(["--exclude", pat])
    return args


def _is_excluded(rel: Path, excludes: tuple[str, ...]) -> bool:
    for pat in excludes:
        if pat.endswith("/"):
            if pat[:-1] in rel.parts:
                return True
        elif fnmatch.fnmatch(rel.name, pat) or fnmatch.fnmatch(rel.as_posix(), pat):
            return True
    return False


def _plan_file_sync(label: str, src: Path, dst: Path) -> list[str]:
    if not dst.is_file():
        return [f"{label}: [NEW]    {src.name}"]
    try:
        if not filecmp.cmp(src, dst, shallow=False):
            return [f"{label}: [UPDATE] {src.name}"]
    except OSError:
        return [f"{label}: [CHECK]  {src.name}"]
    return []


def _plan_dir_sync(
    label: str,
    srcs: list[Path],
    dst: Path,
    *,
    excludes: tuple[str, ...] = (),
    prefix_name: bool = False,
) -> list[str]:
    """Pure-Python equivalent of `rsync -rci --delete --dry-run` (zero subprocess forks)."""
    if not dst.is_dir():
        return [f"[NEW]    {dst}/"]

    wanted: dict[Path, Path] = {}
    for src_root in srcs:
        if not src_root.is_dir():
            continue
        for f in sorted(src_root.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(src_root)
            if prefix_name:
                rel = Path(src_root.name) / rel
            if _is_excluded(rel, excludes):
                continue
            wanted.setdefault(rel, f)

    existing: dict[Path, Path] = {}
    for f in sorted(dst.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(dst)
        if _is_excluded(rel, excludes):
            continue
        existing[rel] = f

    changes: list[str] = []
    for rel in sorted(existing.keys() - wanted.keys()):
        changes.append(f"{label}: [DELETE] {rel.as_posix()}")
    for rel in sorted(wanted.keys()):
        src_f = wanted[rel]
        dst_f = existing.get(rel)
        if dst_f is None:
            changes.append(f"{label}: [NEW]    {rel.as_posix()}")
        else:
            try:
                if not filecmp.cmp(src_f, dst_f, shallow=False):
                    changes.append(f"{label}: [UPDATE] {rel.as_posix()}")
            except OSError:
                changes.append(f"{label}: [CHECK]  {rel.as_posix()}")
    return changes


def managed_repos(ctx: Context) -> list[tuple[str, Path, Path]]:
    repos = [(ctx.repo_dst.name, ctx.framework_root, ctx.repo_dst)]
    if ctx.is_split_garden:
        repos.append((ctx.garden_repo_name, ctx.garden_root, ctx.garden_repo_dst))
    return repos


def repos_conf_dirs(spec: HostSpec) -> list[Path]:
    """Return repos.conf source dirs in highest-to-lowest priority (host > garden common > mixins > framework common)."""
    ordered_bases: list[Path] = [spec.host_dir]
    if len(spec.common_dirs) > 1:
        ordered_bases.extend(reversed(spec.common_dirs[1:]))
    ordered_bases.extend(reversed(spec.active_mixins))
    if spec.common_dirs:
        ordered_bases.append(spec.common_dirs[0])
    return [base / "repos.conf" for base in ordered_bases if (base / "repos.conf").is_dir()]


def repos_conf_srcs(spec: HostSpec) -> list[str]:
    return [f"{d}/" for d in repos_conf_dirs(spec)]


def plan_portage(ctx: Context, spec: HostSpec) -> list[str]:
    """Pure, zero-fork drift inspection returning pending Portage change lines."""
    changes: list[str] = []

    for label, repo_src, repo_dst in managed_repos(ctx):
        if not repo_dst.is_dir():
            changes.append(f"[NEW]    {repo_dst}/ (profile repository)")
        else:
            changes.extend(_plan_dir_sync(
                label,
                [repo_src / "metadata", repo_src / "profiles"],
                repo_dst,
                excludes=PROFILE_REPO_EXCLUDES,
                prefix_name=True,
            ))

    prof_repo_dst = ctx.garden_repo_dst
    want_profile = f"../../{prof_repo_dst.relative_to('/')}/profiles/hosts/{spec.host}"
    profile_link = ctx.portage_dst / "make.profile"
    cur_profile = os.readlink(profile_link) if profile_link.is_symlink() else "none"
    if cur_profile != want_profile:
        changes.append(f"profile: {cur_profile} -> {want_profile}")

    changes.extend(_plan_dir_sync("repos", repos_conf_dirs(spec), ctx.portage_dst / "repos.conf"))

    for fn in config.PORTAGE_FILES:
        src = spec.host_dir / fn
        if src.is_file():
            changes.extend(_plan_file_sync("portage", src, ctx.portage_dst / fn))

    for d in config.PORTAGE_DIRS:
        src_dir = spec.host_dir / d
        if src_dir.is_dir():
            changes.extend(_plan_dir_sync(d, [src_dir], ctx.portage_dst / d, excludes=config.PORTAGE_EXCLUDES))

    if (spec.host_dir / "binrepos.conf").is_dir() and not (ctx.portage_dst / "gnupg").is_dir():
        changes.append(f"[INIT]   {ctx.portage_dst / 'gnupg'} (run 'getuto' for signed binpkgs)")

    return changes


def apply_portage(ctx: Context, spec: HostSpec, *, dry_run: bool) -> bool:
    ui.heading(f"Portage ({'preview, ' if dry_run else ''}host={spec.host})")
    changes = plan_portage(ctx, spec)
    if not changes:
        ui.ok("Portage profile & /etc/portage are already in bloom")
        return False
    if dry_run:
        for ch in changes:
            ui.warn(ch)
        return True

    repo_excl = _exclude_args(PROFILE_REPO_EXCLUDES)
    for label, repo_src, repo_dst in managed_repos(ctx):
        need_repo = (
            not repo_dst.is_dir()
            or bool(_plan_dir_sync(
                label,
                [repo_src / "metadata", repo_src / "profiles"],
                repo_dst,
                excludes=PROFILE_REPO_EXCLUDES,
                prefix_name=True,
            ))
        )
        if need_repo:
            system.run(["mkdir", "-p", str(repo_dst)], sudo=True)
            system.run([
                "rsync", "-rpci", "--delete", *repo_excl, "--chown=root:root", "--chmod=D755,F644",
                str(repo_src / "metadata"), str(repo_src / "profiles"), f"{repo_dst}/",
            ], sudo=True)

    repos_dst = ctx.portage_dst / "repos.conf"
    if _plan_dir_sync("repos", repos_conf_dirs(spec), repos_dst):
        system.run(["mkdir", "-p", str(repos_dst)], sudo=True)
        system.run([
            "rsync", "-rpci", "--delete", "--chown=root:root", "--chmod=D755,F644",
            *repos_conf_srcs(spec), f"{repos_dst}/",
        ], sudo=True)

    prof_repo_dst = ctx.garden_repo_dst
    want_profile = f"../../{prof_repo_dst.relative_to('/')}/profiles/hosts/{spec.host}"
    profile_link = ctx.portage_dst / "make.profile"
    cur_profile = os.readlink(profile_link) if profile_link.is_symlink() else "none"
    if cur_profile != want_profile:
        system.run(["ln", "-sfn", want_profile, str(profile_link)], sudo=True)

    for fn in config.PORTAGE_FILES:
        src = spec.host_dir / fn
        dst = ctx.portage_dst / fn
        if src.is_file() and _plan_file_sync("portage", src, dst):
            system.run([
                "rsync", "-rpci", "--chown=root:root", "--chmod=F644",
                str(src), str(dst),
            ], sudo=True)

    dir_excl = _exclude_args(config.PORTAGE_EXCLUDES)
    for d in config.PORTAGE_DIRS:
        src_dir = spec.host_dir / d
        dst_dir = ctx.portage_dst / d
        if src_dir.is_dir() and _plan_dir_sync(d, [src_dir], dst_dir, excludes=config.PORTAGE_EXCLUDES):
            system.run(["mkdir", "-p", str(dst_dir)], sudo=True)
            system.run([
                "rsync", "-rpci", "--delete", *dir_excl,
                "--chown=root:root", "--chmod=D755,F644",
                f"{src_dir}/", f"{dst_dir}/",
            ], sudo=True)

    if (spec.host_dir / "binrepos.conf").is_dir() and not (ctx.portage_dst / "gnupg").is_dir():
        if shutil.which("getuto"):
            ui.info("Initializing /etc/portage/gnupg via getuto for signed binpkgs")
            system.run(["getuto"], sudo=True)
        else:
            ui.warn("getuto not found; install app-portage/getuto and run 'sudo getuto' for signed binpkgs")

    ui.ok(f"Synced Portage config for host={spec.host}")
    return True


def _portage_set_query(set_name: str):
    """Load Portage Python API once and return (set_atoms, vardb) or None if unavailable."""
    try:
        import portage as portage_api
        from portage._sets import load_default_config

        settings = portage_api.config()
        trees = portage_api.create_trees()
        atoms = load_default_config(settings, trees["/"]).getSetAtoms(set_name)
        return atoms, trees["/"]["vartree"].dbapi
    except Exception:
        return None


def preserved_rebuild_atoms() -> list[str]:
    """Return @preserved-rebuild package atoms via Portage API (fast, no emerge fork)."""
    res = _portage_set_query("preserved-rebuild")
    return sorted(str(a) for a in res[0]) if res is not None else []


def load_profile_and_world(ctx: Context) -> tuple[set[str] | None, set[str], list[str]]:
    world = set(system.read_entries(ctx.world_file)) if ctx.world_file.is_file() else set()
    res = _portage_set_query("profile")
    if res is None:
        return None, world, []
    atoms, vardb = res
    prof = {str(a) for a in atoms}
    missing = sorted(str(a) for a in atoms if not vardb.match(a))
    return prof, world, missing


def autounmask_drift(ctx: Context, spec: HostSpec) -> list[str]:
    drifted: list[str] = []
    for rel in ("package.use/zz-autounmask", "package.accept_keywords/zz-autounmask"):
        live = ctx.portage_dst / rel
        repo = spec.host_dir / rel
        if live.is_file() and (not repo.is_file() or not filecmp.cmp(live, repo, shallow=False)):
            drifted.append(rel)
    return drifted


def check_world_drift(ctx: Context) -> None:
    ui.heading("@profile vs /var/lib/portage/world")
    if not ctx.world_file.is_file():
        ui.info(f"{ctx.world_file} not found")
        return
    prof, world, missing = load_profile_and_world(ctx)
    if prof is None:
        ui.info("Skipped @profile check (Portage API unavailable)")
        return

    cross = sorted(p for p in world if p.startswith("cross-"))
    overlap = sorted(world & prof)
    adhoc = sorted(p for p in world - prof if not p.startswith("cross-"))
    ui.ok(f"@profile declares {len(prof)} packages; world has {len(world)} entries ({len(cross)} crossdev)")
    if missing:
        ui.warn(f"{len(missing)} @profile package(s) not yet installed: {', '.join(missing[:8])}{' ...' if len(missing) > 8 else ''} (run '{ctx.prog} weave')")
    if overlap:
        ui.warn(f"{len(overlap)} world entries already covered by @profile: {', '.join(overlap[:8])}{' ...' if len(overlap) > 8 else ''} (run '{ctx.prog} prune')")
    if adhoc:
        ui.info(f"{len(adhoc)} ad-hoc world package(s) not in mixins: {', '.join(adhoc)}")
