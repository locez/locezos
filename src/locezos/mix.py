"""CLI subcommands for host composition (`locezos mix`): show, inspect, search, add, rm, pick, use, service, adopt, overlay, ui."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys

from . import config, layers, mix_ops, mix_tui, mixins as mixin_lib, packages, portage, system, ui
from .context import Context, HostSpec


def _cmd_show(ctx: Context, spec: HostSpec) -> None:
    host_arch = mix_ops.detect_host_arch(ctx, spec)
    ui.banner(f"✿ {ctx.brand} · Mix ✦ host: {spec.host} ({host_arch})")

    ui.heading("Active mixins")
    parent_lines = system.read_entries(spec.prof_dir / "parent")
    mixin_refs = [line for line in parent_lines if "mixins/" in line]
    if not mixin_refs:
        ui.info("No mixins active (base Gentoo profile only)")
    else:
        for ref in mixin_refs:
            mname = ref.split("mixins/", 1)[1]
            is_garden = ctx.is_split_garden and (
                ref.startswith("../../") or ref.startswith(f"{ctx.garden_repo_name}:")
            )
            tag = ui.paint("star", f"{'(garden)':<10}") if is_garden else ui.paint("mist", f"{'(upstream)':<10}")
            print(f"  {ui.paint('sakura', f'{mname:<16}')} {tag}  {ui.paint('mist', ref)}")

    _, atoms = mix_ops.read_packages_file(spec.prof_dir / "packages")
    added = [a for a in atoms if not a.startswith("-")]
    excluded = [a for a in atoms if a.startswith("-")]
    ui.heading(f"Host package overrides ({len(added)} added · {len(excluded)} excluded)")
    if not atoms:
        ui.info("No host-only additions or exclusions")
    else:
        for a in added:
            print(f"  {ui.paint('mint', '+')} {a}")
        for a in excluded:
            print(f"  {ui.paint('coral', '-')} {a[1:]}")

    overlays = mix_ops.declared_overlays(spec)
    extra_ov = {k: v for k, v in overlays.items() if k not in ctx.reserved_repos}
    ui.heading(f"Extra overlays ({len(extra_ov)})")
    if not extra_ov:
        ui.info("No extra overlays declared")
    else:
        for name, (_stype, uri, conf) in sorted(extra_ov.items()):
            print(f"  {ui.paint('gold', f'{name:<16}')} {uri}  {ui.paint('mist', f'({ctx.rel_display(conf)})')}")


def _cmd_inspect(ctx: Context, spec: HostSpec, mixin_name: str) -> None:
    info = mixin_lib.discover_mixins(ctx).get(mixin_name)
    if info is None:
        ui.die(f"unknown mixin '{mixin_name}'")

    details = mix_ops.collect_mixin_details(ctx, info)
    active = set(system.active_mixin_names(spec))
    host_added, host_excluded = mix_ops.host_package_state(spec)
    is_active = mixin_name in active
    ov_str = ", ".join(info.overlays) if info.overlays else "::gentoo (pure)"
    state_tag = ui.paint("mint", "✦ active") if is_active else ui.paint("mist", "· inactive")

    print(f"{ui.paint('sakura', f'✿ Mixin: {info.name}')}  {state_tag}  {ui.paint('mist', f'[{info.tier} · {info.source}]')}")
    print(f"  {info.summary}")
    print(f"  {ui.paint('star', 'Arches:')} {', '.join(info.arches)}   {ui.paint('star', 'Overlays:')} {ov_str}")

    if details["packages"]:
        ui.heading(f"Packages ({len(details['packages'])})")
        for p in details["packages"]:
            if is_active and p in host_excluded:
                print(f"  {ui.paint('coral', '✖')} {p} {ui.paint('coral', '(excluded)')}")
            elif not is_active and p in host_added:
                print(f"  {ui.paint('mint', '✦')} {p} {ui.paint('mint', '(picked)')}")
            else:
                print(f"  • {p}")
    for key, title in (("services", "Services"), ("etc", "Managed /etc")):
        if details[key]:
            ui.heading(f"{title} ({len(details[key])})")
            for item in details[key]:
                print(f"  • {item}")
    for key in ("package.use", "package.accept_keywords"):
        if details[key]:
            ui.heading(f"{key} ({len(details[key])} rules)")
            for r in details[key][:12]:
                print(f"  {ui.paint('mist', r)}")
            if len(details[key]) > 12:
                more = len(details[key]) - 12
                print(f"  {ui.paint('mist', f'... (+{more} more)')}")


def _cmd_search(
    ctx: Context,
    spec: HostSpec,
    query: str,
    *,
    pick: bool = False,
    apply: bool = False,
    yes: bool = False,
) -> None:
    results = mix_ops.search_packages(ctx, query)
    if not results:
        ui.warn(f"No packages matched '{query}'")
        return

    pkg_mixins = mix_ops.package_to_mixins_map(ctx)
    if pick:
        if not shutil.which("fzf"):
            ui.die("--pick requires 'fzf' (or use 'locezos mix ui find' with zero external deps!)")
        lines = []
        for atom, desc in results:
            m_tag = f" [mixin: {','.join(pkg_mixins[atom])}]" if atom in pkg_mixins else ""
            lines.append(f"{atom:<36}  {desc}{m_tag}")
        proc = subprocess.run(
            ["fzf", "--multi", "--prompt", f"Add to {spec.host} > ", "--header", "Tab: select packages · Enter: add to host"],
            input="\n".join(lines) + "\n",
            text=True,
            stdout=subprocess.PIPE,
            env={**os.environ, "SHELL": "/bin/sh"},
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            ui.info("Cancelled — no packages added.")
            return
        host_arch = mix_ops.detect_host_arch(ctx, spec)
        for line in proc.stdout.splitlines():
            if line.strip():
                mix_ops.add_package(ctx, spec, host_arch, line.split()[0])
        if apply:
            print()
            apply_after_mix(ctx, spec, "add", new_overlays=[], yes=yes)
        else:
            print()
            ui.info(f"Next: run '{ctx.prog} bloom portage && {ctx.prog} weave' (or pass --apply)")
        return

    ui.banner(f"✿ {ctx.brand} · Search ✦ '{query}' ({len(results)} match(es))")
    for atom, desc in results:
        tag = f" {ui.paint('star', '[mixin: ' + ','.join(pkg_mixins[atom]) + ']')}" if atom in pkg_mixins else ""
        print(f"  {ui.paint('sakura', f'{atom:<34}')} {desc}{tag}")


def _cmd_adopt(ctx: Context, spec: HostSpec, requested: list[str], *, adopt_all: bool = False, apply: bool = False) -> None:
    prof, world, _ = portage.load_profile_and_world(ctx)
    if prof is None:
        ui.die("Portage API unavailable — cannot inspect @world vs @profile")
    adhoc = sorted(p for p in world - prof if not p.startswith("cross-"))

    chosen: list[str]
    if requested:
        chosen = []
        for atom in requested:
            if not config.ATOM_RE.match(atom) or atom.startswith("-"):
                ui.die(f"invalid package atom '{atom}'")
            chosen.append(atom)
    elif not adhoc:
        ui.ok("No ad-hoc packages in /var/lib/portage/world — everything is already declarative!")
        return
    elif adopt_all:
        chosen = adhoc
    elif sys.stdin.isatty() and sys.stdout.isatty() and shutil.which("fzf"):
        proc = subprocess.run(
            ["fzf", "--multi", "--prompt", f"Adopt into {spec.host} > ", "--header", "Tab: select ad-hoc @world packages to adopt · Enter: confirm"],
            input="\n".join(adhoc) + "\n",
            text=True,
            capture_output=True,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            ui.info("No packages selected.")
            return
        chosen = [l.strip() for l in proc.stdout.splitlines() if l.strip()]
    else:
        ui.heading(f"Ad-hoc @world packages not yet in @profile ({len(adhoc)})")
        for a in adhoc:
            print(f"  {ui.paint('gold', '+')} {a}")
        print()
        ui.info(f"Run '{ctx.prog} mix adopt <cat/pkg> ...' or '{ctx.prog} mix adopt --all' (add --apply to bloom & deselect)")
        return

    pkgs_path = spec.prof_dir / "packages"
    header, atoms = mix_ops.read_packages_file(pkgs_path)
    added = 0
    for atom in chosen:
        atoms = [a for a in atoms if a != f"-{atom}"]
        if atom not in atoms:
            atoms.append(atom)
            added += 1
    mix_ops.write_packages_file(pkgs_path, header, atoms, spec.host)
    ui.ok(f"Adopted {added} package(s) into {ctx.rel_display(pkgs_path)}: {', '.join(chosen)}")

    if apply:
        portage.apply_portage(ctx, spec, dry_run=False)
        to_deselect = [a for a in chosen if a in world]
        if to_deselect:
            ui.info(f"Deselecting {len(to_deselect)} adopted package(s) from /var/lib/portage/world")
            system.run(["emerge", "--deselect=y", *to_deselect], sudo=True)
            ui.ok("Deselected adopted packages from @world (now owned by @profile)")


def apply_after_mix(ctx: Context, spec: HostSpec, action: str, *, new_overlays: list[str], yes: bool = False) -> None:
    """Apply Portage/service changes immediately when --apply is passed to 'mix'."""
    spec = system.resolve_host(ctx, spec.host)
    if action == "service":
        layers.ServicesLayer().reconcile(ctx, spec, dry_run=False, explicit=True)
        return
    if action == "overlay":
        portage.apply_portage(ctx, spec, dry_run=False)
        if new_overlays:
            mix_ops.sync_overlays(new_overlays)
        return
    if action == "rm":
        packages.run_prune(ctx, spec, dry_run=False)
        return
    portage.apply_portage(ctx, spec, dry_run=False)
    if new_overlays:
        mix_ops.sync_overlays(new_overlays)
    packages.run_weave(ctx, spec, scope="profile", sync=False, yes=yes, dry_run=False)


def cmd_mix(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    action = args.mix_action or "show"

    if action == "show":
        _cmd_show(ctx, spec)
        return
    if action == "inspect":
        _cmd_inspect(ctx, spec, args.mixin)
        return
    if action == "ui":
        mix_tui.launch_mix_tui(
            ctx,
            spec,
            section=args.section,
            with_overlays=args.with_overlays,
            apply=args.apply,
            yes=args.yes,
        )
        return
    if action == "search":
        _cmd_search(ctx, spec, args.query, pick=args.pick, apply=args.apply, yes=args.yes)
        return

    host_arch = mix_ops.detect_host_arch(ctx, spec)
    ui.banner(f"✿ {ctx.brand} · Mix ✦ host: {spec.host} [{action}]")

    new_overlays: list[str] = []
    if action == "add":
        with_ov = getattr(args, "with_overlays", False)
        for tgt in args.targets:
            if "/" in tgt:
                mix_ops.add_package(ctx, spec, host_arch, tgt)
            else:
                new_overlays.extend(mix_ops.add_mixin(ctx, spec, host_arch, tgt, with_overlays=with_ov))
                spec = system.resolve_host(ctx, spec.host)
    elif action == "rm":
        for tgt in args.targets:
            if "/" in tgt:
                mix_ops.rm_package(ctx, spec, tgt)
            else:
                mix_ops.rm_mixin(ctx, spec, tgt)
                spec = system.resolve_host(ctx, spec.host)
    elif action == "pick":
        new_overlays.extend(mix_ops.pick_from_mixin(ctx, spec, args.mixin, args.packages, with_overlays=getattr(args, "with_overlays", False)))
    elif action == "use":
        mix_ops.set_use_flags(ctx, spec, args.atom, args.flags, remove=args.rm)
    elif action == "service":
        mix_ops.set_service(ctx, spec, args.svc_action, args.units, user=args.user)
    elif action == "adopt":
        _cmd_adopt(ctx, spec, args.packages, adopt_all=args.all, apply=args.apply)
        return
    elif action == "overlay":
        if args.overlay_action == "add":
            mix_ops.add_overlay(ctx, spec, args.name, uri=args.uri, sync_type=args.sync_type, all_keywords=args.all_keywords)
            new_overlays.append(args.name)
        elif args.overlay_action == "rm":
            mix_ops.rm_overlay(ctx, spec, args.name)

    if getattr(args, "apply", False):
        print()
        apply_after_mix(ctx, spec, action, new_overlays=new_overlays, yes=getattr(args, "yes", False))
    else:
        print()
        if action == "service":
            ui.info(f"Next: run '{ctx.prog} bloom services' (or pass --apply next time)")
        elif action == "rm":
            ui.info(f"Next: run '{ctx.prog} bloom portage && {ctx.prog} prune' (or pass --apply)")
        else:
            ui.info(f"Next: run '{ctx.prog} bloom portage && {ctx.prog} weave' (or pass --apply)")
