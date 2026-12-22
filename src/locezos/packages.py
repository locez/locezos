"""Package management & maintenance subcommands: weave, prune, gather, seal, crossdev, check."""

from __future__ import annotations

import argparse
import datetime
import shutil
import subprocess

from . import layers, portage, system, ui
from .context import Context


def preserved_rebuild_atoms() -> list[str]:
    """Return @preserved-rebuild package atoms via Portage API (fast, no emerge fork)."""
    try:
        import portage as portage_api
        from portage._sets import load_default_config

        settings = portage_api.config()
        trees = portage_api.create_trees()
        atoms = load_default_config(settings, trees["/"]).getSetAtoms("preserved-rebuild")
        return sorted(str(a) for a in atoms)
    except Exception:
        return []


def pending_portage_cfg_files(portage_dst) -> list[str]:
    """Find Portage ._cfg0000_* config-protect files under /etc/portage."""
    if not portage_dst.is_dir():
        return []
    return sorted(
        str(p.relative_to(portage_dst))
        for p in portage_dst.rglob("._cfg[0-9][0-9][0-9][0-9]_*")
        if p.is_file()
    )


def run_weave(
    ctx: Context,
    spec,
    *,
    scope: str = "profile",
    sync: bool = False,
    yes: bool = False,
    dry_run: bool = False,
) -> None:
    mode = f"preview:{scope}" if dry_run else scope
    ui.banner(f"✿ {ctx.brand} · Weave ✦ host: {spec.host} [{mode}]")

    portage_changed = portage.apply_portage(ctx, spec, dry_run=dry_run)
    if dry_run and portage_changed:
        ui.info("Note: Portage config has unsynced changes; preview reflects currently synced /etc/portage")

    if sync:
        sync_cmd = ["eix-sync"] if shutil.which("eix-sync") else ["emerge", "--sync"]
        ui.heading(f"Syncing Portage repositories ({' '.join(sync_cmd)})")
        if dry_run:
            ui.warn(f"[SYNC] Would run 'sudo {' '.join(sync_cmd)}'")
        else:
            system.run(sync_cmd, sudo=True)

    if scope == "profile":
        emerge_flags = ["-pv", "--ask=n"] if dry_run else (["-v", "--ask=n"] if yes else ["-av"])
        emerge_cmd = ["emerge", *emerge_flags, "--changed-use", "--noreplace", "@profile"]
    else:
        emerge_flags = ["-pvuDN", "--ask=n"] if dry_run else (["-vuDN", "--ask=n"] if yes else ["-avuDN"])
        emerge_cmd = ["emerge", *emerge_flags, "--with-bdeps=y", "@world"]

    ui.heading(" ".join(emerge_cmd))
    cp = system.run(emerge_cmd, sudo=not dry_run, check=False)
    if cp.returncode != 0:
        if not dry_run:
            cfg_updates = pending_portage_cfg_files(ctx.portage_dst)
            drifted = portage.autounmask_drift(ctx, spec)
            if cfg_updates:
                print()
                ui.warn(f"Portage wrote config-protect update(s): {', '.join(cfg_updates[:6])}")
                ui.info(f"Run 'sudo dispatch-conf', then re-run '{ctx.prog} weave' and '{ctx.prog} gather portage'")
            elif drifted:
                print()
                ui.warn(f"Autounmask updated: {', '.join(drifted)}")
                ui.info(f"Run '{ctx.prog} gather portage' to fold rules into repo, then re-run '{ctx.prog} weave'")
        raise subprocess.CalledProcessError(cp.returncode, emerge_cmd)

    if not dry_run:
        drifted = portage.autounmask_drift(ctx, spec)
        if drifted:
            print()
            ui.warn(f"Autounmask updated: {', '.join(drifted)}")
            ui.info(f"Run '{ctx.prog} gather portage' to fold permanent rules into mixins/hosts")
        preserved = preserved_rebuild_atoms()
        if preserved:
            print()
            ui.warn(f"@preserved-rebuild has {len(preserved)} package(s) needing rebuild: {', '.join(preserved[:6])}{' ...' if len(preserved) > 6 else ''}")
            ui.info("Run 'sudo emerge -av @preserved-rebuild' to fix old shared library links")
        print()
        print(ui.paint("sakura", f"✦ Weaving complete! {spec.host}'s packages are woven cleanly. ✦"))
    else:
        print()
        suffix = "" if scope == "profile" else " world"
        print(ui.paint("gold", f"✧ Preview ready — run '{ctx.prog} weave{suffix}' to weave! ✧"))


def cmd_weave(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    run_weave(ctx, spec, scope=args.scope, sync=args.sync, yes=args.yes, dry_run=args.dry_run)


def run_prune(ctx: Context, spec, *, dry_run: bool = False) -> None:
    mode = "preview" if dry_run else "apply"
    ui.banner(f"✿ {ctx.brand} · Prune ✦ host: {spec.host} [{mode}]")

    portage_changed = portage.apply_portage(ctx, spec, dry_run=dry_run)
    if dry_run and portage_changed:
        ui.info("Note: Portage config has unsynced changes; preview reflects currently synced /etc/portage")

    ui.heading("Pruning redundant /var/lib/portage/world entries")
    prof, world, _ = portage.load_profile_and_world(ctx)
    if prof is None:
        ui.info("Skipped world overlap check (Portage API unavailable)")
    else:
        overlap = sorted(world & prof)
        adhoc = sorted(p for p in world - prof if not p.startswith("cross-"))
        if overlap:
            if dry_run:
                ui.warn(f"[DESELECT] {len(overlap)} world entry(ies) already in @profile: {', '.join(overlap[:8])}{' ...' if len(overlap) > 8 else ''}")
            else:
                ui.info(f"Deselecting {len(overlap)} world entry(ies) already covered by @profile")
                system.run(["emerge", "--deselect=y", *overlap], sudo=True)
                ui.ok(f"Deselected {len(overlap)} redundant world entry(ies)")
        else:
            ui.ok("No world entries overlap with @profile")
        if adhoc:
            ui.info(f"Kept {len(adhoc)} ad-hoc sandbox package(s) in world: {', '.join(adhoc)} (tip: '{ctx.prog} mix adopt')")

    depclean_cmd = ["emerge", "-p", "--ask=n", "--verbose=n", "--depclean"] if dry_run else ["emerge", "-a", "--verbose=n", "--depclean"]
    ui.heading(" ".join(depclean_cmd))
    system.run(depclean_cmd, sudo=not dry_run)

    print()
    if dry_run:
        print(ui.paint("gold", f"✧ Preview ready — run '{ctx.prog} prune' to trim! ✧"))
    else:
        print(ui.paint("sakura", f"✦ Pruning complete! {spec.host} is neat and tidy. ✦"))


def cmd_prune(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    run_prune(ctx, spec, dry_run=args.dry_run)


def cmd_seal(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    archive = f"/root/{ctx.prog}-seal-{spec.host}-{ts}.tar.gz"
    ui.heading(f"Sealing /etc/portage & world -> {archive}")
    system.run(["tar", "-czf", archive, "-C", "/", "etc/portage", "var/lib/portage/world"], sudo=True)
    ui.ok(f"Sealed archive saved to {archive}")


def cmd_gather(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    if args.running and args.scope == "portage":
        ui.die("--running only applies when gathering kernel config")

    if args.scope in ("all", "portage"):
        ui.heading(f"Gathering autounmask fragments -> {ctx.rel_display(spec.host_dir)}")
        for rel in ("package.use/zz-autounmask", "package.accept_keywords/zz-autounmask"):
            src = ctx.portage_dst / rel
            dst = spec.host_dir / rel
            if src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)

    repo_cfg = layers.kernel_config_path(spec)
    if args.scope == "kernel" or args.running or (args.scope == "all" and repo_cfg.is_file()):
        rel_repo = ctx.rel_display(repo_cfg)
        ui.heading(f"Gathering kernel .config -> {rel_repo}")
        live_text, live_src = layers.read_live_kernel_config(ctx, prefer_running=args.running)
        if live_text is None:
            missing = str(ctx.proc_config_gz) if args.running else f"{ctx.kernel_dotconfig} or {ctx.proc_config_gz}"
            if args.scope == "kernel":
                ui.die(f"cannot read live kernel config ({missing} not found)")
            ui.info(f"Skipped kernel config ({missing} not found)")
        elif repo_cfg.is_file() and repo_cfg.read_text(errors="replace") == live_text:
            ui.ok(f"{rel_repo} is already up to date with {live_src}")
        else:
            repo_cfg.parent.mkdir(parents=True, exist_ok=True)
            repo_cfg.write_text(live_text, encoding="utf-8")
            ui.ok(f"Gathered {rel_repo} <- {live_src}")

    if (ctx.garden_root / ".git").exists():
        system.run(["git", "-C", str(ctx.garden_root), "status", "-s"])


def cmd_crossdev(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    entries = system.read_entries(spec.host_dir / "crossdev.targets")
    if not entries:
        ui.info(f"No crossdev targets declared for host={spec.host}")
        return
    for line in entries:
        argv = line.split()
        if args.dry_run:
            ui.heading(f"crossdev {line}")
            system.run(["crossdev", "--show-target-cfg", *argv])
        else:
            ui.heading(f"sudo crossdev {line}")
            system.run(["crossdev", *argv], sudo=True)


def cmd_check(_ctx: Context, _args: argparse.Namespace) -> None:
    ui.heading("emerge -pvuDN --with-bdeps=y @world")
    system.run(["emerge", "-pvuDN", "--ask=n", "--with-bdeps=y", "@world"])
    ui.heading("eix-test-obsolete")
    system.run(["eix-test-obsolete"])
