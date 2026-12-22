"""Mixin inspector, fast package search, and Mix Studio TUI entrypoint."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

from . import mix, mixins as mixin_lib, system, ui
from .context import Context, HostSpec


def _host_package_state(spec: HostSpec) -> tuple[set[str], set[str]]:
    _, atoms = mix._read_packages_file(spec.prof_dir / "packages")
    added = {a for a in atoms if not a.startswith("-")}
    excluded = {a[1:] for a in atoms if a.startswith("-")}
    return added, excluded


def _active_mixin_names(spec: HostSpec) -> set[str]:
    return {
        line.split("mixins/", 1)[1]
        for line in system.read_entries(spec.prof_dir / "parent")
        if "mixins/" in line
    }


def _list_installed_system_units() -> list[str]:
    units: set[str] = set()
    for base in (Path("/usr/lib/systemd/system"), Path("/etc/systemd/system")):
        if not base.is_dir():
            continue
        for pat in ("*.service", "*.socket", "*.timer"):
            for p in base.glob(pat):
                if "@" not in p.name:
                    units.add(p.name)
    return sorted(units)


def collect_mixin_details(ctx: Context, info: mixin_lib.MixinInfo) -> dict[str, list[str]]:
    """Aggregate effective packages, USE flags, keywords, services, and /etc files across a mixin chain."""
    dirs = mix._collect_mixin_chain_dirs(ctx, info.path)
    pkgs: list[str] = []
    use_rules: list[str] = []
    kw_rules: list[str] = []
    svcs: list[str] = []
    etc_files: list[str] = []

    for d in dirs:
        for line in system.read_entries(d / "packages"):
            if line.startswith("-"):
                pkgs = [p for p in pkgs if p != line[1:]]
            elif line not in pkgs:
                pkgs.append(line)
        use_rules.extend(system.read_entries(d / "package.use"))
        kw_rules.extend(system.read_entries(d / "package.accept_keywords"))
        for sf, tag in (("services", ""), ("user-services", " (user)")):
            for s in system.read_entries(d / sf):
                svcs.append(f"{s}{tag}")
        etc_dir = d / "etc"
        if etc_dir.is_dir():
            for f in sorted(etc_dir.rglob("*")):
                if f.is_file():
                    etc_files.append("/etc/" + f.relative_to(etc_dir).as_posix())

    return {
        "packages": sorted(pkgs),
        "package.use": use_rules,
        "package.accept_keywords": kw_rules,
        "services": list(dict.fromkeys(svcs)),
        "etc": sorted(set(etc_files)),
    }


def cmd_mix_inspect(ctx: Context, spec: HostSpec, mixin_name: str) -> None:
    available = mixin_lib.discover_mixins(ctx)
    info = available.get(mixin_name)
    if info is None:
        ui.die(f"unknown mixin '{mixin_name}'")

    details = collect_mixin_details(ctx, info)
    active = _active_mixin_names(spec)
    host_added, host_excluded = _host_package_state(spec)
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
    if details["services"]:
        ui.heading(f"Services ({len(details['services'])})")
        for s in details["services"]:
            print(f"  • {s}")
    if details["etc"]:
        ui.heading(f"Managed /etc ({len(details['etc'])})")
        for e in details["etc"]:
            print(f"  • {e}")
    if details["package.use"]:
        ui.heading(f"package.use ({len(details['package.use'])} rules)")
        for r in details["package.use"][:12]:
            print(f"  {ui.paint('mist', r)}")
        if len(details["package.use"]) > 12:
            more = len(details["package.use"]) - 12
            print(f"  {ui.paint('mist', f'... (+{more} more)')}")
    if details["package.accept_keywords"]:
        ui.heading(f"package.accept_keywords ({len(details['package.accept_keywords'])} rules)")
        for r in details["package.accept_keywords"][:12]:
            print(f"  {ui.paint('mist', r)}")


def cmd_mix_ui(
    ctx: Context,
    spec: HostSpec,
    *,
    section: str | None = None,
    with_overlays: bool = False,
    apply: bool = False,
    yes: bool = False,
) -> None:
    from . import mix_tui

    mix_tui.launch_mix_tui(
        ctx,
        spec,
        section=section,
        with_overlays=with_overlays,
        apply=apply,
        yes=yes,
    )


def _package_to_mixins_map(ctx: Context) -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    for name, info in mixin_lib.discover_mixins(ctx).items():
        for atom in collect_mixin_details(ctx, info)["packages"]:
            mapping.setdefault(atom, []).append(name)
    return mapping


def search_packages(ctx: Context, query: str, *, limit: int = 80) -> list[tuple[str, str]]:
    """Search Portage packages quickly via eix -A (fallback: direct /var/db/repos scan)."""
    if shutil.which("eix") and Path("/var/cache/eix/portage.eix").is_file():
        env = {**os.environ, "EIX_LIMIT": str(limit)}
        cp = subprocess.run(
            ["eix", "--pure-packages", "--format", "<category>/<name>\t<description>\n", "-A", "--", query],
            capture_output=True,
            text=True,
            env=env,
        )
        if cp.returncode == 0:
            results: list[tuple[str, str]] = []
            for line in cp.stdout.splitlines():
                if "\t" in line:
                    atom, desc = line.split("\t", 1)
                    results.append((atom.strip(), desc.strip()))
            return results

    q_low = query.lower()
    found: dict[str, str] = {}
    repos_root = Path("/var/db/repos")
    if repos_root.is_dir():
        for repo in sorted(repos_root.iterdir()):
            if not repo.is_dir():
                continue
            for cat in sorted(repo.iterdir()):
                if not cat.is_dir() or cat.name in ("eclass", "licenses", "metadata", "profiles", "scripts") or cat.name.startswith("."):
                    continue
                for pkg in sorted(cat.iterdir()):
                    if pkg.is_dir():
                        atom = f"{cat.name}/{pkg.name}"
                        if q_low in atom.lower() and atom not in found:
                            found[atom] = f"({repo.name})"
                            if len(found) >= limit:
                                return sorted(found.items())
    return sorted(found.items())


def cmd_mix_search(
    ctx: Context,
    spec: HostSpec,
    query: str,
    *,
    pick: bool = False,
    apply: bool = False,
    yes: bool = False,
) -> None:
    results = search_packages(ctx, query)
    if not results:
        ui.warn(f"No packages matched '{query}'")
        return

    pkg_mixins = _package_to_mixins_map(ctx)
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
        host_arch = mix.detect_host_arch(ctx, spec)
        for line in proc.stdout.splitlines():
            if line.strip():
                mix._add_package(ctx, spec, host_arch, line.split()[0])
        if apply:
            print()
            mix.apply_after_mix(ctx, spec, "add", new_overlays=[], yes=yes)
        else:
            print()
            ui.info(f"Next: run '{ctx.prog} bloom portage && {ctx.prog} weave' (or pass --apply)")
        return

    ui.banner(f"✿ {ctx.brand} · Search ✦ '{query}' ({len(results)} match(es))")
    for atom, desc in results:
        tag = f" {ui.paint('star', '[mixin: ' + ','.join(pkg_mixins[atom]) + ']')}" if atom in pkg_mixins else ""
        print(f"  {ui.paint('sakura', f'{atom:<34}')} {desc}{tag}")
