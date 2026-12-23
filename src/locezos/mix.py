"""CLI subcommands for host composition (`locezos mix`): show, list, inspect, search, add, rm, pick, use, service, adopt, overlay, ui."""

from __future__ import annotations

import importlib
import os
import shutil
import subprocess
import sys

from . import config, grimoire, mix_ops, mixins as mixin_lib, pacman, portage, system, ui
from .context import Context, HostSpec

def _fzf_pick(lines: list[str], prompt: str, header: str) -> list[str] | None:
    cp = subprocess.run(["fzf", "--multi", "--prompt", prompt, "--header", header], input="\n".join(lines) + "\n", text=True, stdout=subprocess.PIPE, env={**os.environ, "SHELL": "/bin/sh"})
    return [ln.strip() for ln in cp.stdout.splitlines() if ln.strip()] if cp.returncode == 0 and cp.stdout.strip() else None
def _print_sec(title: str, lines: list[str], empty: str = "") -> None:
    ui.heading(title)
    print("\n".join(lines)) if lines else (ui.info(empty) if empty else None)
def _cmd_show(ctx: Context, spec: HostSpec) -> None:
    ui.banner(f"✿ {ctx.brand} · Mix ✦ host: {spec.host} ({mix_ops.detect_host_arch(ctx, spec)})")
    parent_refs = {} if grimoire.is_unified_host(spec.host_dir) else {ln.split("mixins/", 1)[1]: ln for ln in config.read_entries(spec.prof_dir / "parent") if "mixins/" in ln}
    g_tag, u_tag = ui.paint("star", f"{'(garden)':<10}"), ui.paint("mist", f"{'(upstream)':<10}")
    mixin_lines: list[str] = []
    for m in system.active_mixin_names(spec):
        is_g = ctx.is_split_garden and (ctx.garden_root / "profiles/mixins" / m).is_dir()
        ref = parent_refs.get(m) or ((f"{ctx.garden_repo_name}:mixins/{m}" if is_g else f"{ctx.repo_dst.name}:mixins/{m}") if ctx.is_split_garden else f"../../mixins/{m}")
        tag = g_tag if (ctx.is_split_garden and (is_g or ref.startswith(("../../", f"{ctx.garden_repo_name}:")))) else u_tag
        mixin_lines.append(f"  {ui.paint('sakura', f'{m:<16}')} {tag}  {ui.paint('mist', ref)}")
    _print_sec("Active mixins", mixin_lines, "No mixins active (base Gentoo profile only)")
    added_s, excl_s = mix_ops.read_host_packages(spec)
    added, excl = sorted(added_s), sorted(excl_s)
    _print_sec(f"Host package overrides ({len(added)} added · {len(excl)} excluded)", [*(f"  {ui.paint('mint', '+')} {a}" for a in added), *(f"  {ui.paint('coral', '-')} {a}" for a in excl)], "No host-only additions or exclusions")
    extra_ov = {k: v for k, v in mix_ops.declared_overlays(spec).items() if k not in ctx.reserved_repos}
    _print_sec(f"Extra overlays ({len(extra_ov)})", [f"  {ui.paint('gold', f'{n:<16}')} {u}  {ui.paint('mist', f'({ctx.rel_display(c)})')}" for n, (_, u, c) in sorted(extra_ov.items())], "No extra overlays declared")
def _cmd_inspect(ctx: Context, spec: HostSpec, mixin_name: str) -> None:
    if (info := mixin_lib.discover_mixins(ctx).get(mixin_name)) is None:
        ui.die(f"unknown mixin '{mixin_name}'")
    det, is_act = mix_ops.collect_mixin_details(ctx, info), mixin_name in set(system.active_mixin_names(spec))
    h_add, h_excl = mix_ops.host_package_state(spec)
    print(f"{ui.paint('sakura', f'✿ Mixin: {info.name}')}  {ui.paint('mint', '✦ active') if is_act else ui.paint('mist', '· inactive')}  {ui.paint('mist', f'[{info.tier} · {info.source}]')}\n  {info.summary}\n  {ui.paint('star', 'Arches:')} {', '.join(info.arches)}   {ui.paint('star', 'Overlays:')} {', '.join(info.overlays) if info.overlays else '::gentoo (pure)'}")
    if det["packages"]:
        _print_sec(f"Packages ({len(det['packages'])})", [f"  {ui.paint('coral', '✖')} {p} {ui.paint('coral', '(excluded)')}" if (is_act and p in h_excl) else (f"  {ui.paint('mint', '✦')} {p} {ui.paint('mint', '(picked)')}" if (not is_act and p in h_add) else f"  • {p}") for p in det["packages"]])
    for key, title in (("services", "Services"), ("etc", "Managed /etc")):
        if det[key]:
            _print_sec(f"{title} ({len(det[key])})", [f"  • {x}" for x in det[key]])
    for key in ("package.use", "package.accept_keywords"):
        if det[key]:
            _print_sec(f"{key} ({len(det[key])} rules)", [*(f"  {ui.paint('mist', r)}" for r in det[key][:12]), *([f"  {ui.paint('mist', f'... (+{len(det[key]) - 12} more)')}"] if len(det[key]) > 12 else [])])
def _cmd_search(ctx: Context, spec: HostSpec, query: str, *, pick: bool = False, apply: bool = False, yes: bool = False) -> None:
    if not (results := mix_ops.search_packages(ctx, query)):
        return ui.warn(f"No packages matched '{query}'")
    pmap = mix_ops.package_to_mixins_map(ctx)
    if not pick:
        ui.banner(f"✿ {ctx.brand} · Search ✦ '{query}' ({len(results)} match(es))")
        return print("\n".join(f"  {ui.paint('sakura', f'{a:<34}')} {d}{' ' + ui.paint('star', '[mixin: ' + ','.join(pmap[a]) + ']') if a in pmap else ''}" for a, d in results))
    if not shutil.which("fzf"):
        ui.die("--pick requires 'fzf' (or use 'locezos mix ui find' with zero external deps!)")
    if not (chosen := _fzf_pick([f"{a:<36}  {d}{' [mixin: ' + ','.join(pmap[a]) + ']' if a in pmap else ''}" for a, d in results], f"Add to {spec.host} > ", "Tab: select packages · Enter: add to host")):
        return ui.info("Cancelled — no packages added.")
    arch = mix_ops.detect_host_arch(ctx, spec)
    for line in chosen:
        mix_ops.add_package(ctx, spec, arch, line.split()[0])
    print()
    apply_after_mix(ctx, spec, "add", new_overlays=[], yes=yes) if apply else ui.info(f"Next: run '{ctx.prog} bloom portage && {ctx.prog} weave' (or pass --apply)")
def _cmd_adopt(ctx: Context, spec: HostSpec, requested: list[str], *, adopt_all: bool = False, apply: bool = False) -> None:
    if spec.provider == "pacman":
        _, world, _, adhoc = pacman.load_declared_and_installed(spec)
        if requested:
            if (bad := next((p for p in requested if not config.PACMAN_PKG_RE.match(p)), None)) is not None:
                ui.die(f"invalid pacman package '{bad}'")
            chosen = list(requested)
        elif not adhoc:
            return ui.ok("No ad-hoc explicit pacman packages — everything is already declarative!")
        elif adopt_all:
            chosen = adhoc
        else:
            _print_sec(f"Ad-hoc explicit pacman packages ({len(adhoc)})", [f"  {ui.paint('gold', '+')} {a}" for a in adhoc])
            return ui.info(f"\nRun '{ctx.prog} mix adopt <pkg> ...' or '{ctx.prog} mix adopt --all'")
        arch = mix_ops.detect_host_arch(ctx, spec)
        for p in chosen:
            mix_ops.add_package(ctx, spec, arch, p)
        if apply:
            pacman.apply_pacman(ctx, spec, dry_run=False)
        return
    prof, world, _ = portage.load_profile_and_world(ctx)
    if prof is None:
        ui.die("Portage API unavailable — cannot inspect @world vs @profile")
    _, _, adhoc = portage.world_breakdown(prof, world)
    if requested:
        if (bad := next((a for a in requested if not config.ATOM_RE.match(a) or a.startswith("-")), None)) is not None:
            ui.die(f"invalid package atom '{bad}'")
        chosen = list(requested)
    elif not adhoc:
        return ui.ok("No ad-hoc packages in /var/lib/portage/world — everything is already declarative!")
    elif adopt_all:
        chosen = adhoc
    elif sys.stdin.isatty() and sys.stdout.isatty() and shutil.which("fzf"):
        if not (chosen := _fzf_pick(adhoc, f"Adopt into {spec.host} > ", "Tab: select ad-hoc @world packages to adopt · Enter: confirm") or []):
            return ui.info("No packages selected.")
    else:
        _print_sec(f"Ad-hoc @world packages not yet in @profile ({len(adhoc)})", [f"  {ui.paint('gold', '+')} {a}" for a in adhoc])
        return ui.info(f"\nRun '{ctx.prog} mix adopt <cat/pkg> ...' or '{ctx.prog} mix adopt --all' (add --apply to bloom & deselect)")
    mix_ops.adopt_packages(ctx, spec, chosen)
    if apply:
        portage.apply_portage(ctx, spec, dry_run=False)
        if to_desel := [a for a in chosen if a in world]:
            ui.info(f"Deselecting {len(to_desel)} adopted package(s) from /var/lib/portage/world")
            system.run(["emerge", "--deselect=y", *to_desel], sudo=True)
            ui.ok("Deselected adopted packages from @world (now owned by @profile)")
def apply_after_mix(ctx: Context, spec: HostSpec, action: str, *, new_overlays: list[str], yes: bool = False, changed_mixins: bool = False) -> None:
    layers_mod, packages_mod = importlib.import_module(".layers", __package__), importlib.import_module(".packages", __package__)
    spec = system.resolve_host(ctx, spec.host)
    if action == "service":
        return layers_mod.LAYER_MAP["services"].reconcile(ctx, spec, dry_run=False, explicit=True)
    if action == "rm":
        packages_mod.run_prune(ctx, spec, dry_run=False)
    else:
        layers_mod.pkg_provider(spec).apply(ctx, spec, dry_run=False)
        if new_overlays and spec.provider == "portage":
            mix_ops.sync_overlays(new_overlays)
        if action != "overlay":
            packages_mod.run_weave(ctx, spec, scope="profile", sync=False, yes=yes, dry_run=False)
    if changed_mixins:
        for lname in ("etc", "services"):
            layers_mod.LAYER_MAP[lname].reconcile(ctx, spec, dry_run=False, explicit=False)

def cmd_mix(ctx: Context, args) -> None:
    if (action := args.mix_action or "show") == "list":
        return mixin_lib.cmd_mixins(ctx, args)
    spec = system.resolve_host(ctx, args.host)
    if action in ("show", "inspect", "ui", "search"):
        return _cmd_show(ctx, spec) if action == "show" else (_cmd_inspect(ctx, spec, args.mixin) if action == "inspect" else (_cmd_search(ctx, spec, args.query, pick=args.pick, apply=args.apply, yes=args.yes) if action == "search" else importlib.import_module(".mix_tui", __package__).launch_mix_tui(ctx, spec, section=args.section, with_overlays=args.with_overlays, apply=args.apply, yes=args.yes)))
    arch, new_ov, chg_m = mix_ops.detect_host_arch(ctx, spec), [], False
    ui.banner(f"✿ {ctx.brand} · Mix ✦ host: {spec.host} [{action}]")
    if action == "adopt":
        return _cmd_adopt(ctx, spec, args.packages, adopt_all=args.all, apply=args.apply)
    if action in ("add", "rm"):
        known_mixins = set(mixin_lib.discover_mixins(ctx)) if spec.provider == "pacman" else set()
        for tgt in args.targets:
            is_pkg = ("/" in tgt) if spec.provider == "portage" else (tgt not in known_mixins)
            if is_pkg:
                mix_ops.add_package(ctx, spec, arch, tgt) if action == "add" else mix_ops.rm_package(ctx, spec, tgt)
            else:
                new_ov.extend(mix_ops.add_mixin(ctx, spec, arch, tgt, with_overlays=getattr(args, "with_overlays", False))) if action == "add" else mix_ops.rm_mixin(ctx, spec, tgt)
                spec, chg_m = system.resolve_host(ctx, spec.host), True
    elif action in ("pick", "use", "overlay") and spec.provider != "portage":
        ui.die(f"'mix {action}' is only supported on portage hosts")
    elif action == "pick":
        new_ov.extend(mix_ops.pick_from_mixin(ctx, spec, args.mixin, args.packages, with_overlays=getattr(args, "with_overlays", False)))
    elif action == "use":
        mix_ops.set_use_flags(ctx, spec, args.atom, args.flags, remove=args.rm)
    elif action == "service":
        mix_ops.set_service(ctx, spec, args.svc_action, args.units, user=args.user)
    elif action == "overlay":
        (mix_ops.add_overlay(ctx, spec, args.name, uri=args.uri, sync_type=args.sync_type, all_keywords=args.all_keywords), new_ov.append(args.name)) if args.overlay_action == "add" else mix_ops.rm_overlay(ctx, spec, args.name)
    print()
    if getattr(args, "apply", False):
        apply_after_mix(ctx, spec, action, new_overlays=new_ov, yes=getattr(args, "yes", False), changed_mixins=chg_m)
    else:
        pkg_layer = spec.provider
        ui.info(f"Next: run '{ctx.prog} {'bloom services' if action == 'service' else (f'bloom {pkg_layer} && {ctx.prog} prune' if action == 'rm' else f'bloom {pkg_layer} && {ctx.prog} weave')}' (or pass --apply)")
