"""Core CLI subcommands (card, diff, status, bloom, update), lazy command dispatch, and plugin dispatch."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import importlib
import json
import socket
import subprocess
import sys
from pathlib import Path

from . import cli_parser, config, fleet, layers, plugins, portage, system, ui
from .cli_parser import build_parser, parse_cli_args
from .context import Context


def cmd_card(ctx: Context, args: argparse.Namespace) -> None:
    data = layers.collect_card_data(ctx, args.host)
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
        etc_map, tmpl_vars = system.render_etc_map(ctx, spec)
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
        for ch in layers.plan_etc(ctx, spec):
            if ch.action == "PRUNE":
                ui.warn(f"[PRUNE] {ch.dst} (orphaned managed file — run '{ctx.prog} bloom etc' to remove)")
            elif ch.action == "KEEP_MODIFIED":
                ui.warn(f"[KEEP]  {ch.dst} (removed from config, modified on disk — kept untouched)")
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


def cmd_update(ctx: Context, args: argparse.Namespace) -> None:
    fleet.run_update(ctx, args)
    if not args.dry_run:
        cmd_card(ctx, argparse.Namespace(host=args.host, json=False))


def resolve_handler(handler_spec: str):
    """Lazily resolve 'module:function' handler so unused subsystems (curses/deploy/etc.) stay unloaded."""
    mod_name, fn_name = handler_spec.split(":", 1)
    if mod_name == "cli":
        return globals()[fn_name]
    mod = importlib.import_module(f".{mod_name}", __package__)
    return getattr(mod, fn_name)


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
    parser = cli_parser.build_parser()
    plugin_rc = _try_dispatch_plugin(parser, raw_argv)
    if plugin_rc is not None:
        sys.exit(plugin_rc)

    args = cli_parser.parse_cli_args(parser, raw_argv)
    ctx = Context.from_cli(args.garden)
    if args.garden and not ctx.garden_root.is_dir():
        ui.die(f"garden directory not found: {ctx.garden_root}")
    try:
        fn = resolve_handler(args.handler)
        fn(ctx, args)
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.returncode)
