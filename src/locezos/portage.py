"""Portage profile repository sync, /etc/portage planning/apply, and @profile/@world checks."""

from __future__ import annotations

import filecmp
import os
import shutil
from pathlib import Path

from . import config, system, ui
from .context import Context, HostSpec

PROFILE_REPO_EXCLUDES = ("etc/", "services", "user-services", "mixins.toml", "README.md")


def _exclude_args(patterns: tuple[str, ...]) -> list[str]:
    args: list[str] = []
    for pat in patterns:
        args.extend(["--exclude", pat])
    return args


def rsync_preview(args: list[str]) -> list[str]:
    cp = system.run(["rsync", "-rci", "--dry-run", *args], check=False, capture=True)
    if cp.returncode != 0:
        return [f"(rsync exit {cp.returncode}: {cp.stderr.strip()})"]
    return [line for line in cp.stdout.splitlines() if line.strip()]


def managed_repos(ctx: Context) -> list[tuple[str, Path, Path]]:
    repos = [(ctx.repo_dst.name, ctx.framework_root, ctx.repo_dst)]
    if ctx.is_split_garden:
        repos.append((ctx.garden_repo_name, ctx.garden_root, ctx.garden_repo_dst))
    return repos


def repos_conf_srcs(spec: HostSpec) -> list[str]:
    """Return rsync source dirs in highest-to-lowest priority (host > garden common > mixins > framework common)."""
    ordered_bases: list[Path] = [spec.host_dir]
    if len(spec.common_dirs) > 1:
        ordered_bases.extend(reversed(spec.common_dirs[1:]))
    ordered_bases.extend(reversed(spec.active_mixins))
    if spec.common_dirs:
        ordered_bases.append(spec.common_dirs[0])

    srcs: list[str] = []
    for base in ordered_bases:
        rc = base / "repos.conf"
        if rc.is_dir():
            srcs.append(f"{rc}/")
    return srcs


def plan_portage(ctx: Context, spec: HostSpec) -> list[str]:
    """Pure drift inspection returning a list of pending Portage change lines."""
    changes: list[str] = []
    repo_excl = _exclude_args(PROFILE_REPO_EXCLUDES)

    for label, repo_src, repo_dst in managed_repos(ctx):
        if not repo_dst.is_dir():
            changes.append(f"[NEW]    {repo_dst}/ (profile repository)")
        else:
            for line in rsync_preview([
                "--delete", *repo_excl,
                str(repo_src / "metadata"), str(repo_src / "profiles"), f"{repo_dst}/",
            ]):
                changes.append(f"{label}: {line}")

    prof_repo_dst = ctx.garden_repo_dst
    want_profile = f"../../{prof_repo_dst.relative_to('/')}/profiles/hosts/{spec.host}"
    profile_link = ctx.portage_dst / "make.profile"
    cur_profile = os.readlink(profile_link) if profile_link.is_symlink() else "none"
    if cur_profile != want_profile:
        changes.append(f"profile: {cur_profile} -> {want_profile}")

    for line in rsync_preview(["--delete", *repos_conf_srcs(spec), f"{ctx.portage_dst / 'repos.conf'}/"]):
        changes.append(f"repos:   {line}")

    for fn in config.PORTAGE_FILES:
        src = spec.host_dir / fn
        if src.is_file():
            for line in rsync_preview([str(src), str(ctx.portage_dst / fn)]):
                changes.append(f"portage: {line}")

    dir_excl = _exclude_args(config.PORTAGE_EXCLUDES)
    for d in config.PORTAGE_DIRS:
        src_dir = spec.host_dir / d
        if src_dir.is_dir():
            dst_dir = ctx.portage_dst / d
            if not dst_dir.is_dir():
                changes.append(f"[NEW]    {dst_dir}/")
            else:
                for line in rsync_preview(["--delete", *dir_excl, f"{src_dir}/", f"{dst_dir}/"]):
                    changes.append(f"{d}: {line}")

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
    for _, repo_src, repo_dst in managed_repos(ctx):
        system.run(["mkdir", "-p", str(repo_dst)], sudo=True)
        system.run([
            "rsync", "-rpci", "--delete", *repo_excl, "--chown=root:root", "--chmod=D755,F644",
            str(repo_src / "metadata"), str(repo_src / "profiles"), f"{repo_dst}/",
        ], sudo=True)

    system.run(["mkdir", "-p", str(ctx.portage_dst / "repos.conf")], sudo=True)
    system.run([
        "rsync", "-rpci", "--delete", "--chown=root:root", "--chmod=D755,F644",
        *repos_conf_srcs(spec), f"{ctx.portage_dst / 'repos.conf'}/",
    ], sudo=True)

    prof_repo_dst = ctx.garden_repo_dst
    want_profile = f"../../{prof_repo_dst.relative_to('/')}/profiles/hosts/{spec.host}"
    system.run(["ln", "-sfn", want_profile, str(ctx.portage_dst / "make.profile")], sudo=True)

    for fn in config.PORTAGE_FILES:
        src = spec.host_dir / fn
        if src.is_file():
            system.run([
                "rsync", "-rpci", "--chown=root:root", "--chmod=F644",
                str(src), str(ctx.portage_dst / fn),
            ], sudo=True)

    dir_excl = _exclude_args(config.PORTAGE_EXCLUDES)
    for d in config.PORTAGE_DIRS:
        src_dir = spec.host_dir / d
        if src_dir.is_dir():
            dst_dir = ctx.portage_dst / d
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


def load_profile_and_world(ctx: Context) -> tuple[set[str] | None, set[str], list[str]]:
    world = set(system.read_entries(ctx.world_file)) if ctx.world_file.is_file() else set()
    try:
        import portage
        from portage._sets import load_default_config

        settings = portage.config()
        trees = portage.create_trees()
        atoms = load_default_config(settings, trees["/"]).getSetAtoms("profile")
        vardb = trees["/"]["vartree"].dbapi
        prof = {str(a) for a in atoms}
        missing = sorted(str(a) for a in atoms if not vardb.match(a))
        return prof, world, missing
    except Exception:
        return None, world, []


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
