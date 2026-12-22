"""Core CLI subcommands (card, diff, status, bloom), parser, and plugin dispatch."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import os
import platform
import socket
import subprocess
import sys
from pathlib import Path

from . import completions, config, deploy, doctor, fleet, hardware, init_host, layers, mix, mixins, packages, plugins, portage, system, ui
from .context import Context


def collect_card_data(ctx: Context, host: str) -> dict:
    """Gather structured host health & profile metrics for `card`, `--json`, and `garden status`."""
    spec = system.resolve_host(ctx, host)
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
    e_drift = sum(1 for ch in layers.plan_etc(ctx, spec) if ch.action != "KEEP_MODIFIED")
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

    svc_ok = sum(1 for r in svc_rows if r.is_ok and not r.is_failed)
    svc_failed = sum(1 for r in svc_rows if r.is_failed)

    if total_drift > 0:
        status_code = "drift"
    elif svc_failed:
        status_code = "service_failed"
    elif missing:
        status_code = "weave_pending"
    elif ks.state == "DIFF":
        status_code = "kernel_diff"
    else:
        status_code = "in_full_bloom"

    return {
        "host": spec.host,
        "brand": ctx.brand,
        "arch": platform.machine(),
        "kernel": platform.release(),
        "kernel_state": ks.state,
        "profile": f"{prof_repo}:{prof_label}",
        "profile_count": len(prof) if prof is not None else None,
        "world_count": len(world),
        "missing_packages": len(missing),
        "services_ok": svc_ok,
        "services_total": len(svc_rows),
        "services_failed": svc_failed,
        "eselect": {r.module: r.current for r in es_rows},
        "mixins": mixin_names,
        "drift": {
            "portage": p_drift,
            "etc": e_drift,
            "services": s_drift,
            "eselect": es_drift,
            "kernel_seed": k_seed,
        },
        "drift_total": total_drift,
        "status": status_code,
    }


def cmd_card(ctx: Context, args: argparse.Namespace) -> None:
    data = collect_card_data(ctx, args.host)
    if getattr(args, "json", False):
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return

    art = [
        "      ✧    ✿    ✧  ",
        "    ╭───✦───✦───╮  ",
        "    │  ✿ ✦ ✿ ✦  │  ",
        "    ╰─────┬─────╯  ",
        "        ✧ │ ✧      ",
        "          │        ",
        "          ✦        ",
    ]

    if data["profile_count"] is not None:
        m = data["missing_packages"]
        prof_part = f"@profile {data['profile_count']}" + (f" ({ui.paint('gold', f'{m} to weave')})" if m else "")
        pkg_val = f"{prof_part} · world {data['world_count']}"
    else:
        pkg_val = f"world {data['world_count']}"
    svc_val = f"{data['services_ok']}/{data['services_total']} ready" if data["services_total"] else "none"
    if data["services_failed"]:
        svc_failed_label = f"{data['services_failed']} failed"
        svc_val += f" ({ui.paint('coral', svc_failed_label)})"
    es_val = ", ".join(f"{k}={v}" for k, v in data["eselect"].items()) if data["eselect"] else "none"
    kernel_val = f"{data['arch']} · {data['kernel']}"
    if data["kernel_state"] == "OK":
        kernel_val += f" ({ui.paint('mint', 'config ✓')})"
    elif data["kernel_state"] == "SEED":
        kernel_val += f" ({ui.paint('gold', 'seed ready')})"
    elif data["kernel_state"] == "DIFF":
        kernel_val += f" ({ui.paint('gold', 'config diff')})"

    st = data["status"]
    if st == "drift":
        bloom_val = ui.paint("gold", f"✿ {data['drift_total']} change(s) pending (run '{ctx.prog} bloom')")
    elif st == "service_failed":
        bloom_val = ui.paint("coral", f"✖ {data['services_failed']} service(s) failed (run '{ctx.prog} status')")
    elif st == "weave_pending":
        bloom_val = ui.paint("gold", f"✿ {data['missing_packages']} package(s) to weave (run '{ctx.prog} weave')")
    elif st == "kernel_diff":
        bloom_val = ui.paint("gold", "✿ kernel .config drifted (gather kernel / bloom kernel)")
    else:
        bloom_val = ui.paint("mint", "✦ In full bloom")

    mixin_lines: list[str] = []
    cur_line = ""
    for m in data["mixins"]:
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
        ui.paint("sakura", f"✿ {ctx.brand}") + ui.paint("mist", " · ") + ui.paint("star", data["host"]) + powered,
        ui.paint("petal", "─" * 48),
        f"{ui.paint('sakura', 'Kernel  ')} {kernel_val}",
        f"{ui.paint('sakura', 'Profile ')} {data['profile']}",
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
        etc_map = system.collect_etc_map(spec)
        tmpl_vars = system.build_etc_template_vars(ctx, spec) if any(p.suffix == ".tmpl" for p in etc_map.values()) else None
        for rel, src in etc_map.items():
            dst = Path("/etc") / rel
            if src.suffix == ".tmpl":
                want_text = system.read_etc_content(ctx, spec, src, tmpl_vars).decode("utf-8", errors="replace")
                live_text = dst.read_text(encoding="utf-8", errors="replace") if dst.is_file() else ""
                if live_text != want_text:
                    ui.print_unified_diff(
                        live_text.splitlines(keepends=True),
                        want_text.splitlines(keepends=True),
                        str(dst),
                        f"{ctx.rel_display(src)} (rendered)",
                    )
            else:
                ui.show_unified_diff(ctx, src, dst)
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
    if getattr(args, "json", False):
        prof, world, missing = portage.load_profile_and_world(ctx)
        payload = {
            "host": spec.host,
            "portage_changes": portage.plan_portage(ctx, spec),
            "etc_changes": [
                {
                    "action": ch.action,
                    "dst": str(ch.dst),
                    "src": ctx.rel_display(ch.src) if ch.src else None,
                    "mode": f"{ch.mode:o}",
                }
                for ch in layers.plan_etc(ctx, spec)
            ],
            "services": [asdict(r) for r in layers.inspect_services(spec)],
            "eselect": [asdict(r) for r in layers.inspect_eselect(spec)],
            "kernel": {"state": layers.inspect_kernel(ctx, spec).state},
            "packages": {
                "profile_count": len(prof) if prof is not None else None,
                "world_count": len(world),
                "missing": missing,
                "overlap": sorted(world & prof) if prof is not None else [],
                "adhoc": sorted(p for p in (world - prof) if not p.startswith("cross-")) if prof is not None else [],
            },
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return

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

    p_card = sub.add_parser("card", help="✿ Display LocezOS host card & active mixins")
    p_card.add_argument("--json", action="store_true", help="Output structured JSON instead of terminal card")
    p_card.set_defaults(func=cmd_card)

    p_status = sub.add_parser("status", help="✧ Inspect drift across Portage, /etc, services, eselect, kernel & @world")
    p_status.add_argument("--json", action="store_true", help="Output structured JSON drift report")
    p_status.set_defaults(func=cmd_status)

    p_doc = sub.add_parser("doctor", help="✦ Run holistic Gentoo & LocezOS health checks with fix hints")
    p_doc.add_argument("--json", action="store_true", help="Output structured JSON health report")
    p_doc.add_argument("--strict", action="store_true", help="Exit non-zero if any check warns or fails")
    p_doc.set_defaults(func=doctor.cmd_doctor)

    p_prb = sub.add_parser("probe", help="✧ Inspect detected local hardware (CPU, RAM, GPU, laptop/BT/Wi-Fi)")
    p_prb.add_argument("--json", action="store_true", help="Output structured JSON hardware profile")
    p_prb.set_defaults(func=hardware.cmd_probe)

    p_upd = sub.add_parser("update", help="✦ Git-pull LocezOS & garden repos, then bloom configs")
    p_upd.add_argument("--no-bloom", action="store_true", help="Only pull git repositories without running bloom")
    p_upd.add_argument("-n", "--dry-run", action="store_true", help="Preview available git updates and bloom changes")
    p_upd.set_defaults(func=fleet.cmd_update)

    p_gar = sub.add_parser("garden", help="✿ Parallel multi-host fleet orchestration across your garden")
    p_gar.add_argument("garden_action", nargs="?", choices=("status", "bloom", "update"), default="status")
    p_gar.add_argument("--hosts", help="Comma-separated subset of fleet hosts (default: all hosts in garden)")
    p_gar.add_argument("--json", action="store_true", help="Output JSON fleet status (for 'garden status')")
    p_gar.add_argument("-n", "--dry-run", action="store_true", help="Preview changes across fleet hosts")
    p_gar.set_defaults(func=fleet.cmd_garden)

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
    p_init.add_argument("--no-probe", action="store_true", help="Skip local hardware auto-detection (use portable generic defaults)")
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
    p_dep.add_argument("--no-pull-back", action="store_true", help="Do not pull newly initialized remote host config back to local garden")
    p_dep.add_argument("-y", "--yes", action="store_true", help="Non-interactive (skip reinstall & emerge prompts)")
    p_dep.add_argument("-n", "--dry-run", action="store_true", help="Probe remote and print deployment plan without making changes")
    p_dep.set_defaults(func=deploy.cmd_deploy)

    p_mix = sub.add_parser("mix", help="✿ Compose host mixins, packages, USE flags, services & overlays")
    p_mix.set_defaults(func=mix.cmd_mix, mix_action="show")
    mix_sub = p_mix.add_subparsers(dest="mix_action")
    mix_sub.add_parser("show", help="Show host's active mixins, package overrides & overlays")

    p_mix_add = mix_sub.add_parser("add", help="Add mixin(s), package(s) (cat/pkg), or overlay package(s) (cat/pkg::overlay)")
    p_mix_add.add_argument("targets", nargs="+", help="Mixin names or package atoms (cat/pkg or cat/pkg::overlay)")
    p_mix_add.add_argument("--with-overlays", action="store_true", help="Auto-declare missing required overlays from Gentoo registry")
    p_mix_add.add_argument("-a", "--apply", action="store_true", help="Immediately bloom portage, sync new overlays & weave @profile")
    p_mix_add.add_argument("-y", "--yes", action="store_true", help="Non-interactive emerge when combined with --apply")

    p_mix_rm = mix_sub.add_parser("rm", help="Remove mixin(s)/host package(s) or exclude inherited mixin package(s)")
    p_mix_rm.add_argument("targets", nargs="+", help="Mixin names or package atoms (cat/pkg)")
    p_mix_rm.add_argument("-a", "--apply", action="store_true", help="Immediately bloom portage & run prune")

    p_mix_pick = mix_sub.add_parser("pick", help="Cherry-pick individual package(s) (+ USE/keywords) from a mixin")
    p_mix_pick.add_argument("mixin", help="Source mixin name")
    p_mix_pick.add_argument("packages", nargs="+", help="Package atom(s) or short name(s) inside that mixin")
    p_mix_pick.add_argument("--with-overlays", action="store_true", help="Auto-declare missing required overlays from Gentoo registry")
    p_mix_pick.add_argument("-a", "--apply", action="store_true", help="Immediately bloom portage, sync new overlays & weave @profile")
    p_mix_pick.add_argument("-y", "--yes", action="store_true", help="Non-interactive emerge when combined with --apply")

    p_mix_use = mix_sub.add_parser("use", help="Declaratively set or remove per-package USE flags in host profile")
    p_mix_use.add_argument("atom", help="Package atom (cat/pkg)")
    p_mix_use.add_argument("flags", nargs="*", help="USE flags (e.g. vaapi -dvd)")
    p_mix_use.add_argument("--rm", action="store_true", help="Remove existing package.use entry for this atom")
    p_mix_use.add_argument("-a", "--apply", action="store_true", help="Immediately bloom portage & weave @profile")
    p_mix_use.add_argument("-y", "--yes", action="store_true", help="Non-interactive emerge when combined with --apply")

    p_mix_svc = mix_sub.add_parser("service", help="Declaratively enable, disable, or clear systemd service overrides")
    p_mix_svc.add_argument("svc_action", choices=("enable", "disable", "rm"), help="Action on host services file")
    p_mix_svc.add_argument("units", nargs="+", help="Systemd unit name(s) ('.service' appended if omitted)")
    p_mix_svc.add_argument("--user", action="store_true", help="Target hosts/<host>/user-services instead of system services")
    p_mix_svc.add_argument("-a", "--apply", action="store_true", help="Immediately run 'bloom services'")

    p_mix_adopt = mix_sub.add_parser("adopt", help="Adopt ad-hoc /var/lib/portage/world packages into host @profile")
    p_mix_adopt.add_argument("packages", nargs="*", help="Specific package atom(s) to adopt (omit to list or pick via fzf)")
    p_mix_adopt.add_argument("--all", action="store_true", help="Adopt all ad-hoc @world packages")
    p_mix_adopt.add_argument("-a", "--apply", action="store_true", help="Bloom portage & deselect adopted packages from @world")

    p_mix_insp = mix_sub.add_parser("inspect", help="Inspect a mixin's packages, USE flags, services & managed /etc files")
    p_mix_insp.add_argument("mixin", help="Mixin name to inspect")

    p_mix_ui = mix_sub.add_parser("ui", help="Full-screen interactive TUI studio (draft + review/save/discard, zero deps)")
    p_mix_ui.add_argument("section", nargs="?", help="Optional starting view (find|packages|use|services|overlays) or mixin name")
    p_mix_ui.add_argument("--with-overlays", action="store_true", help="Auto-declare missing overlays for added mixins")
    p_mix_ui.add_argument("-a", "--apply", action="store_true", help="Immediately bloom & weave/prune after exiting studio")
    p_mix_ui.add_argument("-y", "--yes", action="store_true", help="Skip confirmation prompts")

    p_mix_srch = mix_sub.add_parser("search", help="Fast Portage package search with LocezOS mixin badges")
    p_mix_srch.add_argument("query", help="Package name or regex pattern")
    p_mix_srch.add_argument("--pick", action="store_true", help="Select packages interactively via fzf and add to host")
    p_mix_srch.add_argument("-a", "--apply", action="store_true", help="Immediately bloom portage & weave @profile after --pick")
    p_mix_srch.add_argument("-y", "--yes", action="store_true", help="Non-interactive emerge when combined with --apply")

    p_mix_ov = mix_sub.add_parser("overlay", help="Manage custom third-party Portage overlays for this host")
    ov_sub = p_mix_ov.add_subparsers(dest="overlay_action", required=True)
    p_ov_add = ov_sub.add_parser("add", help="Declare an overlay in hosts/<host>/repos.conf/ (auto-looks up Gentoo registry if URI omitted)")
    p_ov_add.add_argument("name", help="Overlay repository name (e.g. guru, steam-overlay, my-overlay)")
    p_ov_add.add_argument("uri", nargs="?", help="Git/sync URI (omit to look up official Gentoo repositories.xml)")
    p_ov_add.add_argument("--sync-type", default="git", help="Portage sync-type when URI is provided (default: git)")
    p_ov_add.add_argument("--all-keywords", action="store_true", help="Unlock */*::<name> ~arch in 00-overlays (default: per-package only)")
    p_ov_add.add_argument("-a", "--apply", action="store_true", help="Immediately bloom portage & sync the new overlay")
    p_ov_rm = ov_sub.add_parser("rm", help="Remove a host-declared overlay & its 00-overlays keyword entries")
    p_ov_rm.add_argument("name", help="Overlay repository name to remove")
    p_ov_rm.add_argument("-a", "--apply", action="store_true", help="Immediately bloom portage")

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


MIX_USE_OPTS = frozenset({"--rm", "-a", "--apply", "-y", "--yes"})


def parse_cli_args(parser: argparse.ArgumentParser, argv: list[str]) -> argparse.Namespace:
    """Parse CLI argv, preserving Gentoo disabled USE flags (e.g. '-dvd', '-X') in 'mix use'."""
    norm = list(argv)
    for i in range(len(norm) - 1):
        if norm[i] == "mix" and norm[i + 1] == "use":
            tail = norm[i + 2 :]
            if any(t in ("-h", "--help") for t in tail):
                break
            opts: list[str] = []
            pos: list[str] = []
            after_sep = False
            for tok in tail:
                if not after_sep and tok == "--":
                    after_sep = True
                    continue
                if not after_sep and tok in MIX_USE_OPTS:
                    opts.append(tok)
                else:
                    pos.append(tok)
            norm = [*norm[: i + 2], *opts, "--", *pos]
            break
    return parser.parse_args(norm)


def main(argv: list[str] | None = None) -> None:
    raw_argv = sys.argv[1:] if argv is None else argv
    parser = build_parser()
    plugin_rc = _try_dispatch_plugin(parser, raw_argv)
    if plugin_rc is not None:
        sys.exit(plugin_rc)

    args = parse_cli_args(parser, raw_argv)
    ctx = Context.from_cli(args.garden)
    if args.garden and not ctx.garden_root.is_dir():
        ui.die(f"garden directory not found: {ctx.garden_root}")
    try:
        args.func(ctx, args)
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.returncode)
