"""Package management & maintenance subcommands: bloom, weave, prune, gather, crossdev."""

from __future__ import annotations

import argparse
import shlex
import shutil
import subprocess

from . import grimoire, layers, pacman, portage, system, ui
from .context import Context

def _portage_prep(ctx: Context, spec, *, dry_run: bool) -> None:
    if portage.apply_portage(ctx, spec, dry_run=dry_run) and dry_run:
        ui.info("Note: Portage config has unsynced changes; preview reflects currently synced /etc/portage")
def _warn_autounmask(ctx: Context, spec) -> None:
    if dr := portage.autounmask_drift(ctx, spec):
        ui.warn(f"Autounmask updated: {', '.join(dr)} — run '{ctx.prog} gather portage'")
def run_weave(ctx: Context, spec, *, scope: str = "profile", sync: bool = False, yes: bool = False, dry_run: bool = False) -> None:
    if spec.provider == "pacman":
        pacman.PacmanProvider().weave(ctx, spec, scope=scope, sync=sync, dry_run=dry_run, yes=yes)
        return
    ui.banner(f"✿ {ctx.brand} · Weave ✦ host: {spec.host} [{'preview:' + scope if dry_run else scope}]")
    _portage_prep(ctx, spec, dry_run=dry_run)
    if sync:
        portage.sync_repos(dry_run=dry_run)
    fl = ["-pv", "--ask=n"] if dry_run else (["-v", "--ask=n"] if yes else ["-av"])
    cmd = ["emerge", *fl, "--changed-use", "--noreplace", "@profile"] if scope == "profile" else ["emerge", f"{fl[0]}uDN", *fl[1:], "--with-bdeps=y", "@world"]
    ui.heading(" ".join(cmd))
    if (cp := system.run(cmd, sudo=not dry_run, check=False)).returncode != 0:
        if not dry_run:
            if cfgs := [p.as_posix() for p in system.scan_cfg_protect(ctx.portage_dst)]:
                ui.warn(f"Portage wrote config-protect update(s): {', '.join(cfgs[:6])}")
                ui.info(f"Run 'sudo dispatch-conf', then re-run '{ctx.prog} weave' and '{ctx.prog} gather portage'")
            else:
                _warn_autounmask(ctx, spec)
        raise subprocess.CalledProcessError(cp.returncode, cmd)
    if dry_run:
        print("\n" + ui.paint("gold", f"✧ Preview ready — run '{ctx.prog} weave{'' if scope == 'profile' else ' world'}' to weave! ✧"))
        return
    _warn_autounmask(ctx, spec)
    if pr := portage.preserved_rebuild_atoms():
        ui.warn(f"@preserved-rebuild ({len(pr)}): {', '.join(pr[:6])}{' ...' if len(pr) > 6 else ''} — run 'sudo emerge -av @preserved-rebuild'")
    print("\n" + ui.paint("sakura", f"✦ Weaving complete! {spec.host}'s packages are woven cleanly. ✦"))

def run_prune(ctx: Context, spec, *, dry_run: bool = False) -> None:
    if spec.provider == "pacman":
        pacman.PacmanProvider().prune(ctx, spec, dry_run=dry_run)
        return
    ui.banner(f"✿ {ctx.brand} · Prune ✦ host: {spec.host} [{'preview' if dry_run else 'apply'}]")
    _portage_prep(ctx, spec, dry_run=dry_run)
    ui.heading("Pruning redundant /var/lib/portage/world entries")
    prof, world, _ = portage.load_profile_and_world(ctx)
    if prof is None:
        ui.info("Skipped world overlap check (Portage API unavailable)")
    else:
        _, overlap, adhoc = portage.world_breakdown(prof, world)
        if not overlap:
            ui.ok("No world entries overlap with @profile")
        elif dry_run:
            ui.warn(f"[DESELECT] {len(overlap)} world entry(ies) in @profile: {', '.join(overlap[:8])}{' ...' if len(overlap) > 8 else ''}")
        else:
            system.run(["emerge", "--deselect=y", *overlap], sudo=True)
            ui.ok(f"Deselected {len(overlap)} redundant world entry(ies)")
        if adhoc:
            ui.info(f"Kept {len(adhoc)} ad-hoc sandbox package(s) in world: {', '.join(adhoc)} (tip: '{ctx.prog} mix adopt')")
    cmd = ["emerge", *(["-p", "--ask=n"] if dry_run else ["-a"]), "--verbose=n", "--depclean"]
    ui.heading(" ".join(cmd))
    system.run(cmd, sudo=not dry_run)
    print("\n" + (ui.paint("gold", f"✧ Preview ready — run '{ctx.prog} prune' to trim! ✧") if dry_run else ui.paint("sakura", f"✦ Pruning complete! {spec.host} is neat and tidy. ✦")))

def cmd_bloom(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    target = getattr(args, "target", "all") or "all"
    dry_run, show_diff = bool(getattr(args, "dry_run", False)), bool(getattr(args, "diff", False))
    want_weave, yes = bool(getattr(args, "weave", False)), bool(getattr(args, "yes", False))
    layers.bloom_layers(ctx, spec, target, dry_run=dry_run, show_diff=show_diff)
    if want_weave:
        if dry_run:
            ui.info(f"[WEAVE] Would run '{ctx.prog} weave'")
        else:
            run_weave(ctx, spec, scope="profile", sync=False, yes=yes, dry_run=False)
    elif spec.provider == "pacman" and target in ("all", "pacman"):
        if missing := pacman.load_declared_and_installed(spec)[2]:
            print(ui.paint("gold", f"✧ {len(missing)} declared pacman package(s) not yet installed — run '{ctx.prog} weave' to install! ✧"))
    elif spec.provider == "portage" and target in ("all", "portage") and (missing := portage.load_profile_and_world(ctx)[2]):
        print(ui.paint("gold", f"✧ {len(missing)} @profile package(s) not yet installed — run '{ctx.prog} weave' to build! ✧"))

def run_sync(ctx: Context, spec, *, repos: tuple[str, ...] = (), dry_run: bool = False) -> None:
    ui.banner(f"✿ {ctx.brand} · Sync ({spec.provider}) ✦ host: {spec.host}{' [preview]' if dry_run else ''}")
    layers.pkg_provider(spec).sync(ctx, spec, repos=repos, dry_run=dry_run)
    print("\n" + (ui.paint("gold", f"✧ Preview ready — run '{ctx.prog} weave sync' to sync! ✧") if dry_run else ui.paint("sakura", f"✦ Sync complete! {spec.host}'s package sources are up to date. ✦")))

def cmd_weave(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    repos = tuple(getattr(args, "repos", None) or ())
    if repos and args.scope != "sync":
        ui.die("repository/overlay names are only valid with 'weave sync [repo...]'")
    if getattr(args, "bloom", False):
        layers.bloom_layers(ctx, spec, "all", dry_run=args.dry_run, show_diff=False)
    if args.scope == "sync":
        run_sync(ctx, spec, repos=repos, dry_run=args.dry_run)
        return
    if args.scope == "crossdev":
        if spec.provider != "portage":
            ui.die("crossdev is only supported on portage hosts")
        cmd_crossdev(ctx, args)
        return
    run_weave(ctx, spec, scope=args.scope, sync=args.sync, yes=args.yes, dry_run=args.dry_run)

cmd_prune = lambda ctx, args: run_prune(ctx, system.resolve_host(ctx, args.host), dry_run=args.dry_run)

def cmd_gather(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    if args.running and args.scope == "portage":
        ui.die("--running only applies when gathering kernel config")
    if args.scope in ("all", "portage"):
        if spec.provider != "portage":
            if args.scope == "portage":
                ui.info(f"Skipped Portage autounmask gather on {spec.provider} host")
        else:
            ui.heading(f"Gathering autounmask fragments -> {ctx.rel_display(spec.host_dir)}")
            for rel in ("package.use/zz-autounmask", "package.accept_keywords/zz-autounmask"):
                if (src := ctx.portage_dst / rel).is_file():
                    (dst := spec.host_dir / rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src, dst)
    rcfg = layers.kernel_config_path(spec)
    if args.scope == "kernel" or args.running or (args.scope == "all" and rcfg.is_file()):
        rel, (ltxt, lsrc) = ctx.rel_display(rcfg), layers.read_live_kernel_config(ctx, prefer_running=args.running)
        ui.heading(f"Gathering kernel .config -> {rel}")
        if ltxt is None:
            miss = str(ctx.proc_config_gz) if args.running else f"{ctx.kernel_dotconfig} or {ctx.proc_config_gz}"
            ui.die(f"cannot read live kernel config ({miss} not found)") if args.scope == "kernel" else ui.info(f"Skipped kernel config ({miss} not found)")
        elif rcfg.is_file() and rcfg.read_text(errors="replace") == ltxt:
            ui.ok(f"{rel} is already up to date with {lsrc}")
        else:
            rcfg.parent.mkdir(parents=True, exist_ok=True)
            rcfg.write_text(ltxt, encoding="utf-8")
            ui.ok(f"Gathered {rel} <- {lsrc}")
    if (ctx.garden_root / ".git").exists():
        system.run(["git", "-C", str(ctx.garden_root), "status", "-s"])

def cmd_crossdev(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    entries: list[str] = []
    use_legacy = True
    if grimoire.is_unified_host(spec.host_dir):
        data = grimoire.load_host_toml(spec.host_dir)
        pt = data.get("portage") if isinstance(data.get("portage"), dict) else {}
        if "crossdev" in pt:
            use_legacy = False
            raw_cd = pt["crossdev"]
            if not isinstance(raw_cd, list):
                ui.die(f"invalid [portage].crossdev in {ctx.rel_display(spec.host_dir / 'host.toml')} (expected list of strings)")
            for item in raw_cd:
                if not grimoire.is_safe_crossdev_arg(item):
                    ui.die(f"invalid or unsafe crossdev target in {ctx.rel_display(spec.host_dir / 'host.toml')}: {item!r}")
                entries.append(item.strip())
    if use_legacy:
        for item in system.read_entries(spec.host_dir / "crossdev.targets"):
            if not grimoire.is_safe_crossdev_arg(item):
                ui.die(f"invalid or unsafe crossdev target in {ctx.rel_display(spec.host_dir / 'crossdev.targets')}: {item!r}")
            entries.append(item.strip())
    if not entries:
        ui.info(f"No crossdev targets declared for host={args.host}")
        return
    for line in entries:
        argv = shlex.split(line)
        ui.heading(f"{'' if args.dry_run else 'sudo '}crossdev {line}")
        system.run(["crossdev", *(["--show-target-cfg"] if args.dry_run else []), *argv], sudo=not args.dry_run)
