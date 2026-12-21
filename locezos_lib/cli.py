"""Core CLI subcommands (card, diff, status, bloom) and argument parser."""

from __future__ import annotations

import argparse
import os
import platform
import socket
import subprocess
import sys
from pathlib import Path

from . import completions, config, deploy, init_host, layers, mixins, packages, portage, system, ui


def cmd_card(args: argparse.Namespace) -> None:
    common, host_dir, prof_dir = system.host_paths(args.host)

    mixins = [
        line.split("mixins/", 1)[1]
        for line in system.read_entries(prof_dir / "parent")
        if "mixins/" in line
    ]
    prof, world, missing = portage.load_profile_and_world()
    svc_rows = layers.inspect_services(host_dir)
    es_rows = layers.inspect_eselect(host_dir)
    k_state, _, _, _ = layers.inspect_kernel(host_dir)
    p_drift = len(portage.portage_drift(args.host, common, host_dir))
    e_drift = len(layers.etc_drift(common, host_dir))
    s_drift = sum(1 for r in svc_rows if not r[4])
    es_drift = sum(1 for r in es_rows if not r[3])
    k_seed = 1 if k_state == "SEED" else 0
    total_drift = p_drift + e_drift + s_drift + es_drift + k_seed

    cur_prof = os.readlink(config.PORTAGE_DST / "make.profile") if (config.PORTAGE_DST / "make.profile").is_symlink() else "unset"
    prof_label = cur_prof.split("profiles/", 1)[-1] if "profiles/" in cur_prof else cur_prof
    prof_repo = (
        cur_prof.split("/repos/", 1)[1].split("/profiles/", 1)[0]
        if "/repos/" in cur_prof and "/profiles/" in cur_prof
        else config.garden_repo_dst().name
    )

    art = [
        "      ✧    ✿    ✧  ",
        "    ╭───✦───✦───╮  ",
        "    │  ✿ ✦ ✿ ✦  │  ",
        "    ╰─────┬─────╯  ",
        "        ✧ │ ✧      ",
        "          │        ",
        "          ✦        ",
    ]

    if prof is not None:
        prof_part = f"@profile {len(prof)}" + (f" ({ui.paint('gold', f'{len(missing)} to weave')})" if missing else "")
        pkg_val = f"{prof_part} · world {len(world)}"
    else:
        pkg_val = f"world {len(world)}"
    svc_ok = sum(1 for r in svc_rows if r[4] and not r[5])
    svc_failed = sum(1 for r in svc_rows if r[5])
    svc_val = f"{svc_ok}/{len(svc_rows)} ready" if svc_rows else "none"
    if svc_failed:
        svc_val += f" ({ui.paint('coral', f'{svc_failed} failed')})"
    es_val = ", ".join(f"{m}={c}" for m, c, _, _ in es_rows) if es_rows else "none"
    kernel_val = f"{platform.machine()} · {platform.release()}"
    if k_state == "OK":
        kernel_val += f" ({ui.paint('mint', 'config ✓')})"
    elif k_state == "SEED":
        kernel_val += f" ({ui.paint('gold', 'seed ready')})"
    elif k_state == "DIFF":
        kernel_val += f" ({ui.paint('gold', 'config diff')})"

    if total_drift > 0:
        bloom_val = ui.paint("gold", f"✿ {total_drift} change(s) pending (run '{config.PROG} bloom')")
    elif svc_failed:
        bloom_val = ui.paint("coral", f"✖ {svc_failed} service(s) failed (run '{config.PROG} status')")
    elif missing:
        bloom_val = ui.paint("gold", f"✿ {len(missing)} package(s) to weave (run '{config.PROG} weave')")
    elif k_state == "DIFF":
        bloom_val = ui.paint("gold", "✿ kernel .config drifted (gather kernel / bloom kernel)")
    else:
        bloom_val = ui.paint("mint", "✦ In full bloom")

    mixin_lines: list[str] = []
    cur_line = ""
    for m in mixins:
        cand = f"{cur_line} · {m}" if cur_line else m
        if len(cand) <= 46 or not cur_line:
            cur_line = cand
        else:
            mixin_lines.append(cur_line)
            cur_line = m
    if cur_line:
        mixin_lines.append(cur_line)
    if not mixin_lines:
        mixin_lines = ["(none)"]
    powered = ui.paint("mist", " (powered by LocezOS)") if config.PROG != "locezos" else ""
    lines = [
        ui.paint("sakura", f"✿ {config.BRAND}") + ui.paint("mist", " · ") + ui.paint("star", args.host) + powered,
        ui.paint("petal", "─" * 48),
        f"{ui.paint('sakura', 'Kernel  ')} {kernel_val}",
        f"{ui.paint('sakura', 'Profile ')} {prof_repo}:{prof_label}",
        f"{ui.paint('sakura', 'Packages')} {pkg_val}",
        f"{ui.paint('sakura', 'Services')} {svc_val}",
        f"{ui.paint('sakura', 'eselect ')} {es_val}",
        f"{ui.paint('sakura', 'Mixins  ')} {ui.paint('star', mixin_lines[0])}",
        *[f"         {ui.paint('star', ml)}" for ml in mixin_lines[1:]],
        f"{ui.paint('sakura', 'Status  ')} {bloom_val}",
    ]

    print()
    height = max(len(art), len(lines))
    for i in range(height):
        left = ui.paint("petal", art[i]) if i < len(art) else " " * len(art[0])
        right = lines[i] if i < len(lines) else ""
        print(f"{left}  {right}")
    print()


def cmd_diff(args: argparse.Namespace) -> None:
    common, host_dir, _ = system.host_paths(args.host)
    if args.scope in ("all", "portage"):
        for fn in config.PORTAGE_FILES:
            src = host_dir / fn
            if src.is_file():
                ui.show_unified_diff(src, config.PORTAGE_DST / fn)
        for d in config.PORTAGE_DIRS:
            src_dir = host_dir / d
            if src_dir.is_dir():
                for src in sorted(src_dir.rglob("*")):
                    if src.is_file():
                        ui.show_unified_diff(src, config.PORTAGE_DST / d / src.relative_to(src_dir))
    if args.scope in ("all", "etc"):
        for rel, src in system.collect_etc_map(common, host_dir).items():
            ui.show_unified_diff(src, Path("/etc") / rel)
    if args.scope in ("all", "kernel"):
        repo_cfg = layers.kernel_config_path(host_dir)
        state, live_src, live_text, repo_text = layers.inspect_kernel(host_dir)
        if state == "NONE":
            if args.scope == "kernel":
                ui.info(f"No kernel config tracked for host={args.host}")
        elif state == "SEED":
            ui.info(f"{config.KERNEL_DOTCONFIG} is missing; run '{config.PROG} bloom kernel' to seed from {config.rel_display(repo_cfg)}")
        elif state == "NO_LIVE":
            if args.scope == "kernel":
                ui.info(f"Neither {config.KERNEL_DOTCONFIG} nor {config.PROC_CONFIG_GZ} found")
        elif state == "DIFF" and live_src and live_text is not None and repo_text is not None:
            ui.print_unified_diff(
                live_text.splitlines(keepends=True),
                repo_text.splitlines(keepends=True),
                live_src,
                config.rel_display(repo_cfg),
            )


def cmd_status(args: argparse.Namespace) -> None:
    common, host_dir, _ = system.host_paths(args.host)
    ui.banner(f"✿ {config.BRAND} · Status ✦ host: {args.host}")
    portage.apply_portage(args.host, common, host_dir, dry_run=True)
    layers.apply_etc(args.host, common, host_dir, dry_run=True)
    layers.check_or_apply_services(args.host, host_dir, apply=False, dry_run=True)
    layers.check_or_apply_eselect(args.host, host_dir, apply=False, dry_run=True)
    layers.apply_kernel(args.host, host_dir, dry_run=True, explicit=False)
    portage.check_world_drift()


def cmd_bloom(args: argparse.Namespace) -> None:
    common, host_dir, _ = system.host_paths(args.host)
    mode = f"preview:{args.target}" if args.dry_run else args.target
    ui.banner(f"✿ {config.BRAND} · Bloom ✦ host: {args.host} [{mode}]")
    targets = ["portage", "etc", "services", "eselect", "kernel"] if args.target == "all" else [args.target]
    changed = False
    for tgt in targets:
        if tgt == "portage":
            changed |= portage.apply_portage(args.host, common, host_dir, dry_run=args.dry_run)
        elif tgt == "etc":
            changed |= layers.apply_etc(args.host, common, host_dir, dry_run=args.dry_run)
        elif tgt == "services":
            changed |= layers.check_or_apply_services(args.host, host_dir, apply=True, dry_run=args.dry_run)
        elif tgt == "eselect":
            changed |= layers.check_or_apply_eselect(args.host, host_dir, apply=True, dry_run=args.dry_run)
        elif tgt == "kernel":
            changed |= layers.apply_kernel(args.host, host_dir, dry_run=args.dry_run, explicit=(args.target == "kernel"))

    print()
    if args.dry_run:
        if changed:
            print(ui.paint("gold", f"✧ Preview ready — run '{config.PROG} bloom' to transform! ✧"))
        else:
            print(ui.paint("mint", "✧ Already in full bloom! Nothing to change. ✧"))
    elif changed:
        print(ui.paint("sakura", f"🌸 ✦ Transformation complete! {args.host} has bloomed beautifully. ✦"))
    else:
        print(ui.paint("mint", f"✧ {args.host} is already in full bloom! ✧"))

    if args.target in ("all", "portage"):
        _, _, missing = portage.load_profile_and_world()
        if missing:
            print(ui.paint("gold", f"✧ {len(missing)} @profile package(s) not yet installed — run '{config.PROG} weave' to build! ✧"))


def build_parser() -> argparse.ArgumentParser:
    desc = (
        "✿ LocezOS — Declarative multi-host Gentoo system manager ✦"
        if config.PROG == "locezos"
        else f"✿ {config.BRAND} — Declarative Gentoo system manager (powered by LocezOS) ✦"
    )
    p = argparse.ArgumentParser(prog=config.PROG, description=desc)
    p.add_argument(
        "-H", "--host",
        default=socket.gethostname(),
        help="Target host name under hosts/ (default: current hostname)",
    )
    p.add_argument(
        "-G", "--garden",
        help="Host garden repository path (default: $LOCEZOS_GARDEN, cwd, ~/.config/locezos/garden, or repo root)",
    )
    sub = p.add_subparsers(dest="command", required=True)

    p_bloom = sub.add_parser("bloom", help="✦ Transform & reconcile declared layers (default: all)")
    p_bloom.add_argument("target", nargs="?", choices=("all", "portage", "etc", "services", "eselect", "kernel"), default="all")
    p_bloom.add_argument("-n", "--dry-run", action="store_true", help="Preview changes without modifying the system")
    p_bloom.set_defaults(func=cmd_bloom)

    p_weave = sub.add_parser("weave", help="✦ Sync Portage & weave packages (default: fast @profile; or world)")
    p_weave.add_argument("scope", nargs="?", choices=("profile", "world"), default="profile")
    p_weave.add_argument("-s", "--sync", action="store_true", help="Run eix-sync (fallback: emerge --sync) before weaving")
    p_weave.add_argument("-y", "--yes", action="store_true", help="Pass --ask=n to emerge (non-interactive)")
    p_weave.add_argument("-n", "--dry-run", action="store_true", help="Preview emerge plan (-p) without modifying the system")
    p_weave.set_defaults(func=packages.cmd_weave)

    p_prune = sub.add_parser("prune", help="✦ Deselect redundant world entries & run emerge --depclean")
    p_prune.add_argument("-n", "--dry-run", action="store_true", help="Preview world deselections & depclean without modifying the system")
    p_prune.set_defaults(func=packages.cmd_prune)

    sub.add_parser("card", help="✿ Display LocezOS host card & active mixins").set_defaults(func=cmd_card)
    sub.add_parser("status", help="✧ Inspect drift across Portage, /etc, services, eselect, kernel & @world").set_defaults(func=cmd_status)

    p_diff = sub.add_parser("diff", help="Show unified diff against /etc/portage, /etc, and/or kernel .config")
    p_diff.add_argument("scope", nargs="?", choices=("all", "portage", "etc", "kernel"), default="all")
    p_diff.set_defaults(func=cmd_diff)

    p_gather = sub.add_parser("gather", help="✦ Gather zz-autounmask fragments and/or kernel .config into repo")
    p_gather.add_argument("scope", nargs="?", choices=("all", "portage", "kernel"), default="all")
    p_gather.add_argument("--running", action="store_true", help="Read live kernel config from /proc/config.gz instead of /usr/src/linux/.config")
    p_gather.set_defaults(func=packages.cmd_gather)
    sub.add_parser("seal", help="✦ Seal /etc/portage and world into a backup archive under /root/").set_defaults(func=packages.cmd_seal)

    p_cd = sub.add_parser("crossdev", help="Provision or preview declared crossdev toolchains")
    p_cd.add_argument("-n", "--dry-run", action="store_true", help="Run crossdev --show-target-cfg without sudo")
    p_cd.set_defaults(func=packages.cmd_crossdev)

    p_seed = sub.add_parser("seed", help="✦ Seed a standalone personal garden repository (with custom mixins support)")
    p_seed.add_argument("path", nargs="?", help=f"Directory for the new garden repo (default: ~/{config.PROG}-blooms)")
    p_seed.add_argument("--name", help="Portage repo name for this garden (default: directory name)")
    p_seed.add_argument("--no-link", action="store_true", help="Do not bind as the default garden in ~/.config/locezos/garden")
    p_seed.add_argument("--force", action="store_true", help="Overwrite scaffold files if a garden already exists at path")
    p_seed.set_defaults(func=init_host.cmd_seed)

    p_init = sub.add_parser("init", help="✦ Scaffold a new LocezOS host profile & config (server/desktop/minimal)")
    p_init.add_argument("name", nargs="?", help="Host name to create (default: current hostname)")
    p_init.add_argument("--preset", choices=tuple(config.INIT_PRESETS), default="server", help="Out-of-the-box preset (default: server)")
    p_init.add_argument("--mixins", help="Comma-separated mixin list (overrides --preset)")
    p_init.add_argument("--no-binpkg", action="store_true", help="Compile from source instead of enabling Gentoo binpkg")
    p_init.add_argument("--binhost", choices=tuple(config.BINHOST_MIRRORS), default="official", help="Binpkg mirror region (default: official)")
    p_init.add_argument("--arch", choices=("auto", "amd64", "arm64"), default="auto", help="Target architecture (default: auto)")
    p_init.add_argument("--ssh-port", type=int, default=22, help="SSH port for sshd/fail2ban/nftables hardening (default: 22)")
    v3_grp = p_init.add_mutually_exclusive_group()
    v3_grp.add_argument("--v3", action="store_true", help="Use x86-64-v3 binpkgs & CFLAGS on amd64")
    v3_grp.add_argument("--no-v3", action="store_true", help="Use baseline x86-64 binpkgs & CFLAGS on amd64")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing host files if present")
    p_init.set_defaults(func=init_host.cmd_init)

    p_dep = sub.add_parser("deploy", help="✦ Deploy LocezOS to a remote VPS/host over SSH (optional Gentoo reinstall)")
    p_dep.add_argument("target", help="SSH destination (e.g. root@oblivionis.locez.me)")
    p_dep.add_argument("--host-name", dest="name_host", help="Host config name under hosts/ (default: remote hostname)")
    p_dep.add_argument("--name", dest="alias", help="CLI command alias to install on target (default: current command name)")
    p_dep.add_argument("--preset", choices=tuple(config.INIT_PRESETS), default="server", help="Out-of-the-box preset when initializing (default: server)")
    p_dep.add_argument("--mixins", help="Comma-separated mixin list when initializing")
    p_dep.add_argument("--no-binpkg", action="store_true", help="Compile from source instead of Gentoo binpkg")
    p_dep.add_argument("--binhost", choices=tuple(config.BINHOST_MIRRORS), default="official", help="Binpkg & reinstall mirror region (default: official)")
    p_dep.add_argument("--ssh-port", type=int, default=22, help="SSH port (default: 22)")
    p_dep.add_argument("--ssh-key", help="SSH public key or .pub file for reinstall (default: ssh-agent / ~/.ssh/id_*.pub)")
    p_dep.add_argument("--reinstall", action="store_true", help="Force full disk wipe & Gentoo reinstall via bin456789/reinstall")
    p_dep.add_argument("--repo-url", help="Git HTTPS URL for LocezOS framework on remote (default: origin HTTPS URL)")
    p_dep.add_argument("--garden-url", help="Git HTTPS URL for garden host config repo on remote (default: active garden origin)")
    p_dep.add_argument("--skip-weave", action="store_true", help="Stop after blooming configs without running weave")
    p_dep.add_argument("-y", "--yes", action="store_true", help="Non-interactive (skip reinstall & emerge prompts)")
    p_dep.add_argument("-n", "--dry-run", action="store_true", help="Probe remote and print deployment plan without making changes")
    p_dep.set_defaults(func=deploy.cmd_deploy)

    p_mix = sub.add_parser("mixins", help="✿ List available mixins (upstream + custom garden) with arches & overlays")
    p_mix.add_argument("--arch", choices=mixins.VALID_ARCHES, help="Filter by supported architecture")
    p_mix.add_argument("--tier", choices=mixins.VALID_TIERS, help="Filter by tier (core/desktop/extra/garden)")
    p_mix.add_argument("--pure", action="store_true", help="Only show pure ::gentoo mixins (no external overlays)")
    p_mix.set_defaults(func=mixins.cmd_mixins)

    p_lint = sub.add_parser("lint", help="✦ Validate Portage profile syntax, mixins.toml & hygiene rules")
    p_lint.add_argument("--strict", action="store_true", help="Treat warnings as errors")
    p_lint.set_defaults(func=mixins.cmd_lint)

    p_comp = sub.add_parser("completions", help="✦ Generate shell completions automatically from CLI schema")
    p_comp.add_argument("shell", nargs="?", choices=("fish",), default="fish", help="Target shell (default: fish)")
    p_comp.add_argument("--name", help="Command name to bind completions to (default: current command name)")
    p_comp.add_argument("--write", action="store_true", help="Write generated file into hosts/common/etc/fish/completions/")
    p_comp.set_defaults(func=completions.cmd_completions)

    sub.add_parser("check", help="Run emerge pretend @world and eix-test-obsolete").set_defaults(func=packages.cmd_check)
    return p


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    garden_path = config.resolve_garden_root(args.garden)
    if args.garden and not garden_path.is_dir():
        ui.die(f"garden directory not found: {garden_path}")
    config.set_garden_root(garden_path)
    try:
        args.func(args)
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.returncode)
