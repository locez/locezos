"""Package management & maintenance subcommands: weave, prune, gather, seal, crossdev, check."""

from __future__ import annotations

import argparse
import datetime
import shutil

from . import config, layers, portage, system, ui


def cmd_weave(args: argparse.Namespace) -> None:
    common, host_dir, _ = system.host_paths(args.host)
    mode = f"preview:{args.scope}" if args.dry_run else args.scope
    ui.banner(f"✿ {config.BRAND} · Weave ✦ host: {args.host} [{mode}]")

    portage_changed = portage.apply_portage(args.host, common, host_dir, dry_run=args.dry_run)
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
        drifted = portage.autounmask_drift(host_dir)
        if drifted:
            print()
            ui.warn(f"Autounmask updated: {', '.join(drifted)}")
            ui.info(f"Run '{config.PROG} gather portage' to fold permanent rules into mixins/hosts")
        print()
        print(ui.paint("sakura", f"✦ Weaving complete! {args.host}'s packages are woven cleanly. ✦"))
    else:
        print()
        suffix = "" if args.scope == "profile" else " world"
        print(ui.paint("gold", f"✧ Preview ready — run '{config.PROG} weave{suffix}' to weave! ✧"))


def cmd_prune(args: argparse.Namespace) -> None:
    common, host_dir, _ = system.host_paths(args.host)
    mode = "preview" if args.dry_run else "apply"
    ui.banner(f"✿ {config.BRAND} · Prune ✦ host: {args.host} [{mode}]")

    portage_changed = portage.apply_portage(args.host, common, host_dir, dry_run=args.dry_run)
    if args.dry_run and portage_changed:
        ui.info("Note: Portage config has unsynced changes; preview reflects currently synced /etc/portage")

    ui.heading("Pruning redundant /var/lib/portage/world entries")
    prof, world, _ = portage.load_profile_and_world()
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
        print(ui.paint("gold", f"✧ Preview ready — run '{config.PROG} prune' to trim! ✧"))
    else:
        print(ui.paint("sakura", f"✦ Pruning complete! {args.host} is neat and tidy. ✦"))


def cmd_seal(args: argparse.Namespace) -> None:
    system.host_paths(args.host)
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    archive = f"/root/{config.PROG}-seal-{args.host}-{ts}.tar.gz"
    ui.heading(f"Sealing /etc/portage & world -> {archive}")
    system.run(["tar", "-czf", archive, "-C", "/", "etc/portage", "var/lib/portage/world"], sudo=True)
    ui.ok(f"Sealed archive saved to {archive}")


def cmd_gather(args: argparse.Namespace) -> None:
    _, host_dir, _ = system.host_paths(args.host)
    if args.running and args.scope == "portage":
        ui.die("--running only applies when gathering kernel config")

    if args.scope in ("all", "portage"):
        ui.heading(f"Gathering autounmask fragments -> {config.rel_display(host_dir)}")
        for rel in ("package.use/zz-autounmask", "package.accept_keywords/zz-autounmask"):
            src = config.PORTAGE_DST / rel
            dst = host_dir / rel
            if src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)

    repo_cfg = layers.kernel_config_path(host_dir)
    if args.scope == "kernel" or args.running or (args.scope == "all" and repo_cfg.is_file()):
        rel_repo = config.rel_display(repo_cfg)
        ui.heading(f"Gathering kernel .config -> {rel_repo}")
        live_text, live_src = layers.read_live_kernel_config(prefer_running=args.running)
        if live_text is None:
            missing = str(config.PROC_CONFIG_GZ) if args.running else f"{config.KERNEL_DOTCONFIG} or {config.PROC_CONFIG_GZ}"
            if args.scope == "kernel":
                ui.die(f"cannot read live kernel config ({missing} not found)")
            ui.info(f"Skipped kernel config ({missing} not found)")
        elif repo_cfg.is_file() and repo_cfg.read_text(errors="replace") == live_text:
            ui.ok(f"{rel_repo} is already up to date with {live_src}")
        else:
            repo_cfg.parent.mkdir(parents=True, exist_ok=True)
            repo_cfg.write_text(live_text, encoding="utf-8")
            ui.ok(f"Gathered {rel_repo} <- {live_src}")

    if (config.GARDEN_ROOT / ".git").exists():
        system.run(["git", "-C", str(config.GARDEN_ROOT), "status", "-s"])


def cmd_crossdev(args: argparse.Namespace) -> None:
    _, host_dir, _ = system.host_paths(args.host)
    entries = system.read_entries(host_dir / "crossdev.targets")
    if not entries:
        ui.info(f"No crossdev targets declared for host={args.host}")
        return
    for line in entries:
        argv = line.split()
        if args.dry_run:
            ui.heading(f"crossdev {line}")
            system.run(["crossdev", "--show-target-cfg", *argv])
        else:
            ui.heading(f"sudo crossdev {line}")
            system.run(["crossdev", *argv], sudo=True)


def cmd_check(_args: argparse.Namespace) -> None:
    ui.heading("emerge -pvuDN --with-bdeps=y @world")
    system.run(["emerge", "-pvuDN", "--ask=n", "--with-bdeps=y", "@world"])
    ui.heading("eix-test-obsolete")
    system.run(["eix-test-obsolete"])
