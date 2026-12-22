"""Core CLI subcommands (card, diff, status, bloom), parser, and plugin dispatch."""

from __future__ import annotations

import argparse
import os
import platform
import socket
import subprocess
import sys
from pathlib import Path

from . import completions, config, deploy, init_host, layers, mix, mixins, packages, plugins, portage, system, ui
from .context import Context


def cmd_card(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)

    mixin_names = [
        line.split("mixins/", 1)[1]
        for line in system.read_entries(spec.prof_dir / "parent")
        if "mixins/" in line
    ]
    prof, world, missing = portage.load_profile_and_world(ctx)
    svc_rows = layers.inspect_services(spec)
    es_rows = layers.inspect_eselect(spec)
    ks = layers.inspect_kernel(ctx, spec)
    p_drift = len(portage.plan_portage(ctx, spec))
    e_drift = len(layers.plan_etc(spec))
    s_drift = sum(1 for r in svc_rows if not r.is_ok)
    es_drift = sum(1 for r in es_rows if not r.is_ok)
    k_seed = 1 if ks.state == "SEED" else 0
    total_drift = p_drift + e_drift + s_drift + es_drift + k_seed

    profile_link = ctx.portage_dst / "make.profile"
    cur_prof = os.readlink(profile_link) if profile_link.is_symlink() else "unset"
    prof_label = cur_prof.split("profiles/", 1)[-1] if "profiles/" in cur_prof else cur_prof
    prof_repo = (
        cur_prof.split("/repos/", 1)[1].split("/profiles/", 1)[0]
        if "/repos/" in cur_prof and "/profiles/" in cur_prof
        else ctx.garden_repo_dst.name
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
    svc_ok = sum(1 for r in svc_rows if r.is_ok and not r.is_failed)
    svc_failed = sum(1 for r in svc_rows if r.is_failed)
    svc_val = f"{svc_ok}/{len(svc_rows)} ready" if svc_rows else "none"
    if svc_failed:
        svc_val += f" ({ui.paint('coral', f'{svc_failed} failed')})"
    es_val = ", ".join(f"{r.module}={r.current}" for r in es_rows) if es_rows else "none"
    kernel_val = f"{platform.machine()} · {platform.release()}"
    if ks.state == "OK":
        kernel_val += f" ({ui.paint('mint', 'config ✓')})"
    elif ks.state == "SEED":
        kernel_val += f" ({ui.paint('gold', 'seed ready')})"
    elif ks.state == "DIFF":
        kernel_val += f" ({ui.paint('gold', 'config diff')})"

    if total_drift > 0:
        bloom_val = ui.paint("gold", f"✿ {total_drift} change(s) pending (run '{ctx.prog} bloom')")
    elif svc_failed:
        bloom_val = ui.paint("coral", f"✖ {svc_failed} service(s) failed (run '{ctx.prog} status')")
    elif missing:
        bloom_val = ui.paint("gold", f"✿ {len(missing)} package(s) to weave (run '{ctx.prog} weave')")
    elif ks.state == "DIFF":
        bloom_val = ui.paint("gold", "✿ kernel .config drifted (gather kernel / bloom kernel)")
    else:
        bloom_val = ui.paint("mint", "✦ In full bloom")

    mixin_lines: list[str] = []
    cur_line = ""
    for m in mixin_names:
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

    powered = ui.paint("mist", " (powered by LocezOS)") if ctx.prog != "locezos" else ""
    lines = [
        ui.paint("sakura", f"✿ {ctx.brand}") + ui.paint("mist", " · ") + ui.paint("star", spec.host) + powered,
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


def cmd_diff(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    if args.scope in ("all", "portage"):
        for fn in config.PORTAGE_FILES:
            src = spec.host_dir / fn
            if src.is_file():
                ui.show_unified_diff(ctx, src, ctx.portage_dst / fn)
        for d in config.PORTAGE_DIRS:
            src_dir = spec.host_dir / d
            if src_dir.is_dir():
                for src in sorted(src_dir.rglob("*")):
                    if src.is_file():
                        ui.show_unified_diff(ctx, src, ctx.portage_dst / d / src.relative_to(src_dir))
    if args.scope in ("all", "etc"):
        for rel, src in system.collect_etc_map(spec).items():
            ui.show_unified_diff(ctx, src, Path("/etc") / rel)
    if args.scope in ("all", "kernel"):
        repo_cfg = layers.kernel_config_path(spec)
        ks = layers.inspect_kernel(ctx, spec)
        if ks.state == "NONE":
            if args.scope == "kernel":
                ui.info(f"No kernel config tracked for host={spec.host}")
        elif ks.state == "SEED":
            ui.info(f"{ctx.kernel_dotconfig} is missing; run '{ctx.prog} bloom kernel' to seed from {ctx.rel_display(repo_cfg)}")
        elif ks.state == "NO_LIVE":
            if args.scope == "kernel":
                ui.info(f"Neither {ctx.kernel_dotconfig} nor {ctx.proc_config_gz} found")
        elif ks.state == "DIFF" and ks.live_src and ks.live_text is not None and ks.repo_text is not None:
            ui.print_unified_diff(
                ks.live_text.splitlines(keepends=True),
                ks.repo_text.splitlines(keepends=True),
                ks.live_src,
                ctx.rel_display(repo_cfg),
            )


def cmd_status(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    ui.banner(f"✿ {ctx.brand} · Status ✦ host: {spec.host}")
    for layer in layers.LAYERS:
        layer.reconcile(ctx, spec, dry_run=True, explicit=False)
    portage.check_world_drift(ctx)


def cmd_bloom(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    mode = f"preview:{args.target}" if args.dry_run else args.target
    ui.banner(f"✿ {ctx.brand} · Bloom ✦ host: {spec.host} [{mode}]")
    selected = layers.LAYERS if args.target == "all" else (layers.LAYER_MAP[args.target],)
    changed = False
    for layer in selected:
        changed |= layer.reconcile(ctx, spec, dry_run=args.dry_run, explicit=(args.target == layer.name))

    print()
    if args.dry_run:
        if changed:
            print(ui.paint("gold", f"✧ Preview ready — run '{ctx.prog} bloom' to transform! ✧"))
        else:
            print(ui.paint("mint", "✧ Already in full bloom! Nothing to change. ✧"))
    elif changed:
        print(ui.paint("sakura", f"🌸 ✦ Transformation complete! {spec.host} has bloomed beautifully. ✦"))
    else:
        print(ui.paint("mint", f"✧ {spec.host} is already in full bloom! ✧"))

    if args.target in ("all", "portage"):
        _, _, missing = portage.load_profile_and_world(ctx)
        if missing:
            print(ui.paint("gold", f"✧ {len(missing)} @profile package(s) not yet installed — run '{ctx.prog} weave' to build! ✧"))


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
    p_bloom.add_argument("target", nargs="?", choices=("all", *(layer.name for layer in layers.LAYERS)), default="all")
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

    p_mix = sub.add_parser("mix", help="✿ Compose host mixins, individual packages, exclusions & overlays")
    p_mix.set_defaults(func=mix.cmd_mix, mix_action="show")
    mix_sub = p_mix.add_subparsers(dest="mix_action")
    mix_sub.add_parser("show", help="Show host's active mixins, package overrides & overlays")
    p_mix_add = mix_sub.add_parser("add", help="Add mixin(s), package(s) (cat/pkg), or overlay package(s) (cat/pkg::overlay)")
    p_mix_add.add_argument("targets", nargs="+", help="Mixin names or package atoms (cat/pkg or cat/pkg::overlay)")
    p_mix_rm = mix_sub.add_parser("rm", help="Remove mixin(s)/host package(s) or exclude inherited mixin package(s)")
    p_mix_rm.add_argument("targets", nargs="+", help="Mixin names or package atoms (cat/pkg)")
    p_mix_pick = mix_sub.add_parser("pick", help="Cherry-pick individual package(s) (+ USE/keywords) from a mixin")
    p_mix_pick.add_argument("mixin", help="Source mixin name")
    p_mix_pick.add_argument("packages", nargs="+", help="Package atom(s) or short name(s) inside that mixin")
    p_mix_ov = mix_sub.add_parser("overlay", help="Manage custom third-party Portage overlays for this host")
    ov_sub = p_mix_ov.add_subparsers(dest="overlay_action", required=True)
    p_ov_add = ov_sub.add_parser("add", help="Declare an overlay in hosts/<host>/repos.conf/ (auto-looks up Gentoo registry if URI omitted)")
    p_ov_add.add_argument("name", help="Overlay repository name (e.g. guru, steam-overlay, my-overlay)")
    p_ov_add.add_argument("uri", nargs="?", help="Git/sync URI (omit to look up official Gentoo repositories.xml)")
    p_ov_add.add_argument("--sync-type", default="git", help="Portage sync-type when URI is provided (default: git)")
    p_ov_add.add_argument("--all-keywords", action="store_true", help="Unlock */*::<name> ~arch in 00-overlays (default: per-package only)")
    p_ov_rm = ov_sub.add_parser("rm", help="Remove a host-declared overlay & its 00-overlays keyword entries")
    p_ov_rm.add_argument("name", help="Overlay repository name to remove")

    p_mixins = sub.add_parser("mixins", help="✿ List available mixins (upstream + custom garden) with arches & overlays")
    p_mixins.add_argument("--arch", choices=mixins.VALID_ARCHES, help="Filter by supported architecture")
    p_mixins.add_argument("--tier", choices=mixins.VALID_TIERS, help="Filter by tier (core/desktop/extra/garden)")
    p_mixins.add_argument("--pure", action="store_true", help="Only show pure ::gentoo mixins (no external overlays)")
    p_mixins.set_defaults(func=mixins.cmd_mixins)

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


def _try_dispatch_plugin(parser: argparse.ArgumentParser, argv: list[str]) -> int | None:
    """If the first positional token is not a built-in command, dispatch to a matching plugin."""
    sub_action = next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)
    builtins = set(sub_action.choices.keys()) if sub_action else set()

    host = socket.gethostname()
    garden_arg: str | None = None
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok in ("-H", "--host") and i + 1 < len(argv):
            host = argv[i + 1]
            i += 2
        elif tok.startswith("--host="):
            host = tok.split("=", 1)[1]
            i += 1
        elif tok in ("-G", "--garden") and i + 1 < len(argv):
            garden_arg = argv[i + 1]
            i += 2
        elif tok.startswith("--garden="):
            garden_arg = tok.split("=", 1)[1]
            i += 1
        elif tok.startswith("-"):
            return None
        else:
            if tok in builtins:
                return None
            ctx = Context.from_cli(garden_arg)
            if garden_arg and not ctx.garden_root.is_dir():
                ui.die(f"garden directory not found: {ctx.garden_root}")
            plugin = plugins.find_plugin(ctx, tok)
            if plugin is None:
                return None
            return plugins.run_plugin(ctx, host, plugin, argv[i + 1 :])
    return None


def main(argv: list[str] | None = None) -> None:
    raw_argv = sys.argv[1:] if argv is None else argv
    parser = build_parser()
    plugin_rc = _try_dispatch_plugin(parser, raw_argv)
    if plugin_rc is not None:
        sys.exit(plugin_rc)

    args = parser.parse_args(raw_argv)
    ctx = Context.from_cli(args.garden)
    if args.garden and not ctx.garden_root.is_dir():
        ui.die(f"garden directory not found: {ctx.garden_root}")
    try:
        args.func(ctx, args)
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.returncode)
