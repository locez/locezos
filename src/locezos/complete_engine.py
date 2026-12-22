"""Ultra-fast unified dynamic completion engine (`locezos __complete <shell> <cur> -- <prev...>`).

Single source of truth for Fish, Zsh, and Bash completions with zero shell-script duplication.
Imports only lightweight stdlib + `config` + `cli_parser` (~12-20ms cold start).
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess

from . import cli_parser, config, portage

FILE_DIRECTIVE = "__file__"


def _read_lines(path: Path) -> list[str]:
    if not path.is_file():
        return []
    out: list[str] = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        s = raw.strip()
        if s and not s.startswith("#"):
            out.append(s)
    return out


def _garden_repo_name(garden: Path) -> str:
    rn = garden / "profiles" / "repo_name"
    if rn.is_file():
        line = rn.read_text(encoding="utf-8", errors="replace").strip().splitlines()
        if line:
            return line[0].strip()
    return config.REPO_DST.name


def _list_hosts(garden: Path) -> list[str]:
    hdir = garden / "hosts"
    if not hdir.is_dir():
        return []
    return sorted(p.name for p in hdir.iterdir() if p.is_dir() and p.name != "common")


def _list_plugins(garden: Path) -> list[str]:
    pdir = garden / "plugins"
    if not pdir.is_dir():
        return []
    return sorted(p.name for p in pdir.iterdir() if p.is_file() and os.access(p, os.X_OK))


def _list_mixins(fw: Path, garden: Path) -> list[str]:
    found: set[str] = set()
    for root in (fw, garden):
        mdir = root / "profiles" / "mixins"
        if mdir.is_dir():
            for p in mdir.iterdir():
                if p.is_dir():
                    found.add(p.name)
    return sorted(found)


def _host_active_mixins(garden: Path, host: str) -> list[str]:
    return [
        line.split("mixins/", 1)[1]
        for line in _read_lines(garden / "profiles" / "hosts" / host / "parent")
        if "mixins/" in line
    ]


def _mixin_packages(fw: Path, garden: Path, name: str) -> list[str]:
    pkgs: list[str] = []
    roots = [fw, garden] if garden != fw else [fw]
    for root in roots:
        for line in _read_lines(root / "profiles" / "mixins" / name / "packages"):
            if line.startswith("-"):
                pkgs = [p for p in pkgs if p != line[1:]]
            elif line not in pkgs:
                pkgs.append(line)
    return pkgs


def _overlay_registry_names() -> list[str]:
    cache_home = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    xml_path = cache_home / "eselect-repo" / "repositories.xml"
    if not xml_path.is_file():
        return []
    text = xml_path.read_text(encoding="utf-8", errors="replace")
    return sorted(set(re.findall(r"<name>([^<]+)</name>", text)))


def _eix_cat_pkg(cat: str, pkg_prefix: str) -> list[tuple[str, str]]:
    if shutil.which("eix") and Path("/var/cache/eix/portage.eix").is_file():
        env = {**os.environ, "EIX_LIMIT": "0"}
        cmd = ["eix", "--pure-packages", "--format", "<category>/<name>\t<description>\n", "-C", cat]
        if pkg_prefix:
            cmd.extend(["--", f"^{re.escape(pkg_prefix)}"])
        cp = subprocess.run(cmd, capture_output=True, text=True, env=env)
        if cp.returncode == 0:
            rows: list[tuple[str, str]] = []
            for line in cp.stdout.splitlines():
                if "\t" in line:
                    atom, desc = line.split("\t", 1)
                    rows.append((atom.strip(), desc.strip()))
            return rows

    matches: set[str] = set()
    repos = Path("/var/db/repos")
    if repos.is_dir():
        for r in repos.iterdir():
            cdir = r / cat
            if not cdir.is_dir():
                continue
            for p in cdir.iterdir():
                if p.is_dir() and p.name.startswith(pkg_prefix):
                    matches.add(f"{cat}/{p.name}")
    return [(m, "Package") for m in sorted(matches)]


def _categories_and_short_pkgs(cur: str) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    cats: set[str] = set()
    repos = Path("/var/db/repos")
    if repos.is_dir():
        for r in repos.iterdir():
            for c in _read_lines(r / "profiles" / "categories"):
                cats.add(c)
    for c in sorted(cats):
        val = f"{c}/"
        if val.startswith(cur):
            items.append((val, "Category"))

    if len(cur) >= 2 and shutil.which("eix") and Path("/var/cache/eix/portage.eix").is_file():
        env = {**os.environ, "EIX_LIMIT": "80"}
        cp = subprocess.run(
            ["eix", "--pure-packages", "--format", "<category>/<name>\t<description>\n", "--", f"^{re.escape(cur)}"],
            capture_output=True,
            text=True,
            env=env,
        )
        if cp.returncode == 0:
            for line in cp.stdout.splitlines():
                if "\t" in line:
                    atom, desc = line.split("\t", 1)
                    items.append((atom.strip(), desc.strip()))
    return items


def _complete_comma_list(cur: str, candidates: list[str], desc: str) -> list[tuple[str, str]]:
    prefix, sep, tail = cur.rpartition(",")
    used = {p for p in prefix.split(",") if p}
    lead = f"{prefix}{sep}" if sep else ""
    return [
        (f"{lead}{c}", desc)
        for c in candidates
        if c not in used and c.startswith(tail)
    ]


def _complete_systemd_units(user: bool, used: set[str], cur: str) -> list[tuple[str, str]]:
    dirs = (
        (Path("/usr/lib/systemd/user"), Path("/etc/systemd/user"))
        if user
        else (Path("/usr/lib/systemd/system"), Path("/etc/systemd/system"))
    )
    units: set[str] = set()
    for d in dirs:
        if not d.is_dir():
            continue
        for pat in ("*.service", "*.socket", "*.timer", "*.target"):
            for p in d.glob(pat):
                units.add(p.name)
    return [(u, "Systemd unit") for u in sorted(units) if u not in used and u.startswith(cur)]


def _subparser_action(parser: argparse.ArgumentParser) -> argparse._SubParsersAction | None:
    return next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)


def _options_taking_value(parser: argparse.ArgumentParser) -> dict[str, argparse.Action]:
    out: dict[str, argparse.Action] = {}
    for act in parser._actions:
        if act.option_strings and act.nargs != 0:
            for s in act.option_strings:
                out[s] = act
    return out


def _walk_command_state(
    root_parser: argparse.ArgumentParser,
    prev_tokens: list[str],
) -> tuple[argparse.ArgumentParser, list[str], list[str], str | None, str | None, str | None, set[str]]:
    """Walk prev_tokens against argparse tree.

    Returns (active_parser, cmd_path, pos_args, pending_opt, host_override, garden_override, used_opts).
    """
    cur_p = root_parser
    cmd_path: list[str] = []
    pos_args: list[str] = []
    used_opts: set[str] = set()
    host_override: str | None = None
    garden_override: str | None = None
    pending_opt: str | None = None

    i = 0
    while i < len(prev_tokens):
        tok = prev_tokens[i]
        val_opts = _options_taking_value(cur_p)

        if pending_opt is not None:
            if pending_opt in ("-H", "--host"):
                host_override = tok
            elif pending_opt in ("-G", "--garden"):
                garden_override = tok
            pending_opt = None
            i += 1
            continue

        if tok.startswith("-") and tok != "-":
            opt_name, has_eq, opt_val = tok.partition("=")
            used_opts.add(opt_name)
            if has_eq:
                if opt_name in ("-H", "--host"):
                    host_override = opt_val
                elif opt_name in ("-G", "--garden"):
                    garden_override = opt_val
            elif opt_name in val_opts:
                pending_opt = opt_name
            i += 1
            continue

        sub = _subparser_action(cur_p)
        if sub is not None and tok in sub.choices:
            cmd_path.append(tok)
            cur_p = sub.choices[tok]
            pos_args = []
        else:
            pos_args.append(tok)
        i += 1

    return cur_p, cmd_path, pos_args, pending_opt, host_override, garden_override, used_opts


def _complete_option_value(
    opt: str,
    cur: str,
    active_p: argparse.ArgumentParser,
    fw: Path,
    garden: Path,
) -> list[tuple[str, str]]:
    if opt in ("-H", "--host"):
        return [(h, "Host") for h in _list_hosts(garden) if h.startswith(cur)]
    if opt == "--hosts":
        return _complete_comma_list(cur, _list_hosts(garden), "Fleet host")
    if opt == "--mixins":
        return _complete_comma_list(cur, _list_mixins(fw, garden), "Mixin")
    if opt in ("-G", "--garden", "--ssh-key"):
        return [(FILE_DIRECTIVE, "")]

    val_opts = _options_taking_value(active_p)
    act = val_opts.get(opt)
    if act and act.choices:
        return [(str(c), "") for c in act.choices if str(c).startswith(cur)]
    return []


def _complete_flags(
    active_p: argparse.ArgumentParser,
    cur: str,
    used_opts: set[str],
) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    for act in active_p._actions:
        if not act.option_strings:
            continue
        if any(s in used_opts for s in act.option_strings):
            continue
        help_str = "" if not act.help or act.help == argparse.SUPPRESS else str(act.help)
        for opt in act.option_strings:
            if opt.startswith(cur):
                items.append((opt, help_str))
    return items


def _complete_mix_add(fw: Path, garden: Path, host: str, used: set[str], cur: str) -> list[tuple[str, str]]:
    grepo = _garden_repo_name(garden)
    skip_repos = {"gentoo", config.REPO_DST.name, grepo}

    if "::" in cur:
        atom, ov_prefix = cur.split("::", 1)
        items: list[tuple[str, str]] = []
        local_ovs: set[str] = set()
        repos = Path("/var/db/repos")
        if repos.is_dir():
            for r in sorted(repos.iterdir()):
                if r.is_dir() and r.name not in skip_repos:
                    local_ovs.add(r.name)
                    if r.name.startswith(ov_prefix):
                        items.append((f"{atom}::{r.name}", "Synced overlay"))
        for ov in _overlay_registry_names():
            if ov not in local_ovs and ov.startswith(ov_prefix):
                items.append((f"{atom}::{ov}", "Gentoo overlay"))
        return items

    if "/" in cur:
        cat, pkg = cur.split("/", 1)
        items = _eix_cat_pkg(cat, pkg)
        repos = Path("/var/db/repos")
        if repos.is_dir():
            for r in sorted(repos.iterdir()):
                if not r.is_dir() or r.name in skip_repos:
                    continue
                cdir = r / cat
                if not cdir.is_dir():
                    continue
                for p in sorted(cdir.iterdir()):
                    if p.is_dir() and p.name.startswith(pkg):
                        items.append((f"{cat}/{p.name}::{r.name}", f"Overlay: {r.name}"))
        return items

    active = set(_host_active_mixins(garden, host))
    items = [
        (m, "Mixin")
        for m in _list_mixins(fw, garden)
        if m not in active and m not in used and m.startswith(cur)
    ]
    items.extend(_categories_and_short_pkgs(cur))
    return items


def _complete_mix_rm(fw: Path, garden: Path, host: str, used: set[str], cur: str) -> list[tuple[str, str]]:
    active = _host_active_mixins(garden, host)
    items: list[tuple[str, str]] = [
        (m, "Active mixin") for m in active if m not in used and m.startswith(cur)
    ]

    host_pkgs: set[str] = set()
    excluded: set[str] = set()
    for line in _read_lines(garden / "profiles" / "hosts" / host / "packages"):
        if line.startswith("-"):
            excluded.add(line[1:])
        else:
            host_pkgs.add(line)
            if line not in used and line.startswith(cur):
                items.append((line, "Host package"))

    seen = used | host_pkgs | excluded
    for m in active:
        for pkg in _mixin_packages(fw, garden, m):
            if pkg not in seen:
                seen.add(pkg)
                if pkg.startswith(cur):
                    items.append((pkg, f"From {m} (exclude)"))
    return items


def _complete_mix_use_flags(pos_args: list[str], cur: str) -> list[tuple[str, str]]:
    atom = pos_args[0]
    used_bases = {f.lstrip("-") for f in pos_args[1:]}
    want_neg = cur.startswith("-")
    base_prefix = cur.lstrip("-")
    items: list[tuple[str, str]] = []
    for flag, d_on, desc in portage.query_package_use_flags(atom):
        if flag in used_bases or not flag.startswith(base_prefix):
            continue
        val = f"-{flag}" if want_neg else flag
        d_tag = "default:on" if d_on else "default:off"
        label = f"{desc} ({d_tag})" if desc else d_tag
        items.append((val, label))
    return items


def compute_completions(
    prev_tokens: list[str],
    cur: str,
    *,
    framework_root: Path | None = None,
    garden_root: Path | None = None,
) -> list[tuple[str, str]]:
    """Compute ordered [(value, description)] completion candidates for the current command line."""
    fw = (framework_root or config.REPO_ROOT).resolve()
    root_p = cli_parser.build_parser()
    active_p, cmd_path, pos_args, pending_opt, host_ov, garden_ov, used_opts = _walk_command_state(root_p, prev_tokens)
    garden = (
        garden_root.resolve()
        if garden_root is not None
        else config.resolve_garden_root(garden_ov, framework_root=fw)
    )
    host = host_ov or socket.gethostname()

    # 1. Option value after `--opt <TAB>` or `--opt=<TAB>`
    if pending_opt is not None:
        return _complete_option_value(pending_opt, cur, active_p, fw, garden)
    if cur.startswith("--") and "=" in cur:
        opt_name, _, val_part = cur.partition("=")
        vals = _complete_option_value(opt_name, val_part, active_p, fw, garden)
        return [(f"{opt_name}={v}", d) if v != FILE_DIRECTIVE else (v, d) for v, d in vals]

    # 2. Flag names when cur starts with '-' (for 'mix use <atom> -flag', also include negated USE flags)
    if cur.startswith("-"):
        flags = _complete_flags(active_p, cur, used_opts)
        if cmd_path == ["mix", "use"] and pos_args and not cur.startswith("--"):
            return [*_complete_mix_use_flags(pos_args, cur), *flags]
        return flags

    # 3. Subcommand completion when active parser has subparsers
    sub = _subparser_action(active_p)
    if sub is not None:
        helps = {ca.dest: (ca.help or "") for ca in sub._choices_actions}
        items = [
            (name, helps.get(name, ""))
            for name in sub.choices
            if name.startswith(cur)
        ]
        if not cmd_path:
            for plug in _list_plugins(garden):
                if plug.startswith(cur):
                    items.append((plug, "✦ Garden plugin"))
        return items

    # 4. Context-aware dynamic positional completions
    if cmd_path == ["seed"] and not pos_args:
        return [(FILE_DIRECTIVE, "")]

    if cmd_path == ["mix", "add"]:
        return _complete_mix_add(fw, garden, host, set(pos_args), cur)
    if cmd_path == ["mix", "rm"]:
        return _complete_mix_rm(fw, garden, host, set(pos_args), cur)
    if cmd_path == ["mix", "pick"]:
        if not pos_args:
            return [(m, "Mixin") for m in _list_mixins(fw, garden) if m.startswith(cur)]
        mname = pos_args[0]
        used = set(pos_args[1:])
        return [(p, f"Package in {mname}") for p in _mixin_packages(fw, garden, mname) if p not in used and p.startswith(cur)]
    if cmd_path == ["mix", "inspect"] and not pos_args:
        return [(m, "Mixin") for m in _list_mixins(fw, garden) if m.startswith(cur)]
    if cmd_path == ["mix", "ui"] and not pos_args:
        views = [
            ("find", "Search & add Portage packages"),
            ("packages", "Host package overrides"),
            ("use", "Host package.use flags"),
            ("services", "Systemd system/user units"),
            ("network", "Host firewall & SSH ports (host.toml)"),
            ("overlays", "Third-party Portage overlays"),
        ]
        items = [(v, d) for v, d in views if v.startswith(cur)]
        items.extend((m, "Customize mixin") for m in _list_mixins(fw, garden) if m.startswith(cur))
        return items
    if cmd_path == ["mix", "use"]:
        if not pos_args:
            if "/" in cur:
                cat, pkg = cur.split("/", 1)
                return _eix_cat_pkg(cat, pkg)
            return _categories_and_short_pkgs(cur)
        return _complete_mix_use_flags(pos_args, cur)
    if cmd_path == ["mix", "service"]:
        if not pos_args:
            opts = [
                ("enable", "Enable systemd unit on host"),
                ("disable", "Disable systemd unit (-unit) on host"),
                ("rm", "Remove host service override"),
            ]
            return [(v, d) for v, d in opts if v.startswith(cur)]
        return _complete_systemd_units("--user" in used_opts, set(pos_args[1:]), cur)
    if cmd_path == ["mix", "overlay", "add"] and not pos_args:
        return [(ov, "Gentoo overlay") for ov in _overlay_registry_names() if ov.startswith(cur)]
    if cmd_path == ["mix", "overlay", "rm"] and not pos_args:
        grepo = _garden_repo_name(garden)
        skip = {"gentoo", config.REPO_DST.name, grepo}
        rc_dir = garden / "hosts" / host / "repos.conf"
        if not rc_dir.is_dir():
            return []
        return [
            (p.stem, "Host overlay")
            for p in sorted(rc_dir.glob("*.conf"))
            if p.stem not in skip and p.stem.startswith(cur)
        ]

    # 5. Generic positional choices from argparse (bloom/weave/garden/diff/gather/completions)
    pos_actions = [a for a in active_p._actions if not a.option_strings]
    if len(pos_args) < len(pos_actions):
        act = pos_actions[len(pos_args)]
        if act.choices:
            return [(str(c), "") for c in act.choices if str(c).startswith(cur)]
    return []


def format_completions(shell: str, items: list[tuple[str, str]]) -> str:
    lines: list[str] = []
    for val, desc in items:
        if val == FILE_DIRECTIVE:
            lines.append(FILE_DIRECTIVE)
            continue
        if shell == "bash":
            lines.append(val)
        elif desc:
            clean_desc = desc.replace("\t", " ").replace("\n", " ")
            lines.append(f"{val}\t{clean_desc}")
        else:
            lines.append(val)
    return ("\n".join(lines) + "\n") if lines else ""


def run_complete_cli(argv: list[str]) -> None:
    """Entrypoint for `<prog> __complete <shell> <cur> -- <prev_tokens...>`."""
    if len(argv) < 2:
        return
    shell = argv[0]
    cur = argv[1]
    prev = argv[3:] if len(argv) >= 3 and argv[2] == "--" else argv[2:]
    items = compute_completions(prev, cur)
    out = format_completions(shell, items)
    if out:
        print(out, end="")
