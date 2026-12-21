"""Package management & maintenance subcommands: weave, prune, gather, seal, crossdev, check."""

from __future__ import annotations

import argparse
import datetime
import shutil

from . import layers, portage, system, ui
from .context import Context


def cmd_weave(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    mode = f"preview:{args.scope}" if args.dry_run else args.scope
    ui.banner(f"✿ {ctx.brand} · Weave ✦ host: {spec.host} [{mode}]")

    portage_changed = portage.apply_portage(ctx, spec, dry_run=args.dry_run)
    if args.dry_run and portage_changed:
        ui.info("Note: Portage config has unsynced changes; preview reflects currently synced /etc/portage")

    if args.sync:
        sync_cmd = ["eix-sync"] if shutil.which("eix-sync") else ["emerge", "--sync"]
        ui.heading(f"Syncing Portage repositories ({' '.join(sync_cmd)})")
        if args.dry_run:
            ui.warn(f"[SYNC] Would run 'sudo {' '.join(sync_cmd)}'")
        else:
            system.run(sync_cmd, sudo=True)

    if args.scope == "profile":
        emerge_flags = ["-pv", "--ask=n"] if args.dry_run else (["-v", "--ask=n"] if args.yes else ["-av"])
        emerge_cmd = ["emerge", *emerge_flags, "--changed-use", "--noreplace", "@profile"]
    else:
        emerge_flags = ["-pvuDN", "--ask=n"] if args.dry_run else (["-vuDN", "--ask=n"] if args.yes else ["-avuDN"])
        emerge_cmd = ["emerge", *emerge_flags, "--with-bdeps=y", "@world"]

    ui.heading(" ".join(emerge_cmd))
    system.run(emerge_cmd, sudo=not args.dry_run)

    if not args.dry_run:
        drifted = portage.autounmask_drift(ctx, spec)
        if drifted:
            print()
            ui.warn(f"Autounmask updated: {', '.join(drifted)}")
            ui.info(f"Run '{ctx.prog} gather portage' to fold permanent rules into mixins/hosts")
        print()
        print(ui.paint("sakura", f"✦ Weaving complete! {spec.host}'s packages are woven cleanly. ✦"))
    else:
        print()
        suffix = "" if args.scope == "profile" else " world"
        print(ui.paint("gold", f"✧ Preview ready — run '{ctx.prog} weave{suffix}' to weave! ✧"))


def cmd_prune(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    mode = "preview" if args.dry_run else "apply"
    ui.banner(f"✿ {ctx.brand} · Prune ✦ host: {spec.host} [{mode}]")

    portage_changed = portage.apply_portage(ctx, spec, dry_run=args.dry_run)
    if args.dry_run and portage_changed:
        ui.info("Note: Portage config has unsynced changes; preview reflects currently synced /etc/portage")

    ui.heading("Pruning redundant /var/lib/portage/world entries")
    prof, world, _ = portage.load_profile_and_world(ctx)
    if prof is None:
        ui.info("Skipped world overlap check (Portage API unavailable)")
    else:
        overlap = sorted(world & prof)
        adhoc = sorted(p for p in world - prof if not p.startswith("cross-"))
        if overlap:
            if args.dry_run:
                ui.warn(f"[DESELECT] {len(overlap)} world entry(ies) already in @profile: {', '.join(overlap[:8])}{' ...' if len(overlap) > 8 else ''}")
            else:
                ui.info(f"Deselecting {len(overlap)} world entry(ies) already covered by @profile")
                system.run(["emerge", "--deselect=y", *overlap], sudo=True)
                ui.ok(f"Deselected {len(overlap)} redundant world entry(ies)")
        else:
            ui.ok("No world entries overlap with @profile")
        if adhoc:
            ui.info(f"Kept {len(adhoc)} ad-hoc sandbox package(s) in world: {', '.join(adhoc)}")

    depclean_cmd = ["emerge", "-p", "--ask=n", "--verbose=n", "--depclean"] if args.dry_run else ["emerge", "-a", "--verbose=n", "--depclean"]
    ui.heading(" ".join(depclean_cmd))
    system.run(depclean_cmd, sudo=not args.dry_run)

    print()
    if args.dry_run:
        print(ui.paint("gold", f"✧ Preview ready — run '{ctx.prog} prune' to trim! ✧"))
    else:
        print(ui.paint("sakura", f"✦ Pruning complete! {spec.host} is neat and tidy. ✦"))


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
