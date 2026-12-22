"""Lightweight CLI schema (`build_parser` & `parse_cli_args`) with zero heavy module imports.

Kept strictly independent of command implementations so `--help`, `--version`, and
`locezos __complete` start in ~12-18ms without loading `curses`, `deploy`, or `mix_tui`.
"""

from __future__ import annotations

import argparse
import socket

from . import config

MIX_USE_OPTS = frozenset({"--rm", "-a", "--apply", "-y", "--yes"})


class _LazyVersionAction(argparse.Action):
    def __init__(self, option_strings, dest=argparse.SUPPRESS, default=argparse.SUPPRESS, brand="LocezOS", help=None):
        super().__init__(option_strings=option_strings, dest=dest, default=default, nargs=0, help=help)
        self._brand = brand

    def __call__(self, parser, namespace, values, option_string=None):
        print(f"✿ {self._brand} {config.locezos_version()}")
        parser.exit()


def build_parser(*, prog: str | None = None, brand: str | None = None) -> argparse.ArgumentParser:
    resolved_prog = prog or config.PROG
    resolved_brand = brand or (
        config.BRAND if prog is None else ("LocezOS" if resolved_prog == "locezos" else resolved_prog)
    )
    desc = (
        "✿ LocezOS — Declarative multi-host Gentoo system manager ✦"
        if resolved_prog == "locezos"
        else f"✿ {resolved_brand} — Declarative Gentoo system manager (powered by LocezOS) ✦"
    )
    p = argparse.ArgumentParser(prog=resolved_prog, description=desc)
    p.add_argument(
        "-V", "--version",
        action=_LazyVersionAction,
        brand=resolved_brand,
        help="Show LocezOS version and exit",
    )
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
    p_bloom.add_argument("target", nargs="?", choices=("all", *config.LAYER_NAMES), default="all")
    p_bloom.add_argument("-n", "--dry-run", action="store_true", help="Preview changes without modifying the system")
    p_bloom.set_defaults(handler="cli:cmd_bloom")

    p_weave = sub.add_parser("weave", help="✦ Sync Portage & weave packages (default: fast @profile; or world)")
    p_weave.add_argument("scope", nargs="?", choices=("profile", "world"), default="profile")
    p_weave.add_argument("-s", "--sync", action="store_true", help="Run eix-sync (fallback: emerge --sync) before weaving")
    p_weave.add_argument("-y", "--yes", action="store_true", help="Pass --ask=n to emerge (non-interactive)")
    p_weave.add_argument("-n", "--dry-run", action="store_true", help="Preview emerge plan (-p) without modifying the system")
    p_weave.set_defaults(handler="packages:cmd_weave")

    p_prune = sub.add_parser("prune", help="✦ Deselect redundant world entries & run emerge --depclean")
    p_prune.add_argument("-n", "--dry-run", action="store_true", help="Preview world deselections & depclean without modifying the system")
    p_prune.set_defaults(handler="packages:cmd_prune")

    p_card = sub.add_parser("card", help="✿ Display LocezOS host card & active mixins")
    p_card.add_argument("--json", action="store_true", help="Output structured JSON instead of terminal card")
    p_card.set_defaults(handler="cli:cmd_card")

    p_status = sub.add_parser("status", help="✧ Inspect drift across Portage, /etc, services, eselect, kernel & @world")
    p_status.add_argument("--json", action="store_true", help="Output structured JSON drift report")
    p_status.set_defaults(handler="cli:cmd_status")

    p_doc = sub.add_parser("doctor", help="✦ Run holistic Gentoo & LocezOS health checks with fix hints")
    p_doc.add_argument("--json", action="store_true", help="Output structured JSON health report")
    p_doc.add_argument("--strict", action="store_true", help="Exit non-zero if any check warns or fails")
    p_doc.set_defaults(handler="doctor:cmd_doctor")

    p_ctx = sub.add_parser("context", help="✧ Emit full host & garden context snapshot (ideal for AI agents via --json)")
    p_ctx.add_argument("--json", action="store_true", help="Output machine-readable JSON snapshot")
    p_ctx.add_argument("--no-doctor", action="store_true", help="Skip doctor health checks for faster output")
    p_ctx.add_argument("--no-probe", action="store_true", help="Skip local hardware probe")
    p_ctx.set_defaults(handler="ai:cmd_context")

    p_ver = sub.add_parser("verify", help="✦ Unified pre-approval gate: strict lint + bloom dry-run + git diff (+ optional emerge -p)")
    p_ver.add_argument("--weave", action="store_true", help="Also run non-destructive 'emerge -pv @profile' dependency resolution check")
    p_ver.add_argument("--no-strict", action="store_true", help="Allow lint warnings without failing exit code")
    p_ver.add_argument("--json", action="store_true", help="Output structured JSON verification report")
    p_ver.set_defaults(handler="ai:cmd_verify")

    p_prb = sub.add_parser("probe", help="✧ Inspect detected local hardware (CPU, RAM, GPU, laptop/BT/Wi-Fi)")
    p_prb.add_argument("--json", action="store_true", help="Output structured JSON hardware profile")
    p_prb.set_defaults(handler="hardware:cmd_probe")

    p_upd = sub.add_parser("update", help="✦ Git-pull LocezOS & garden repos, then bloom configs")
    p_upd.add_argument("--no-bloom", action="store_true", help="Only pull git repositories without running bloom")
    p_upd.add_argument("-n", "--dry-run", action="store_true", help="Preview available git updates and bloom changes")
    p_upd.set_defaults(handler="cli:cmd_update")

    p_gar = sub.add_parser("garden", help="✿ Parallel multi-host fleet orchestration across your garden")
    p_gar.add_argument("garden_action", nargs="?", choices=("status", "doctor", "bloom", "update"), default="status")
    p_gar.add_argument("--hosts", help="Comma-separated subset of fleet hosts (default: all hosts in garden)")
    p_gar.add_argument("--json", action="store_true", help="Output JSON fleet status/doctor report")
    p_gar.add_argument("--strict", action="store_true", help="Exit non-zero if any host warns or fails (for 'garden doctor')")
    p_gar.add_argument("-n", "--dry-run", action="store_true", help="Preview changes across fleet hosts")
    p_gar.set_defaults(handler="fleet:cmd_garden")

    p_diff = sub.add_parser("diff", help="Show unified diff against /etc/portage, /etc, and/or kernel .config")
    p_diff.add_argument("scope", nargs="?", choices=("all", "portage", "etc", "kernel"), default="all")
    p_diff.set_defaults(handler="cli:cmd_diff")

    p_gather = sub.add_parser("gather", help="✦ Gather zz-autounmask fragments and/or kernel .config into repo")
    p_gather.add_argument("scope", nargs="?", choices=("all", "portage", "kernel"), default="all")
    p_gather.add_argument("--running", action="store_true", help="Read live kernel config from /proc/config.gz instead of /usr/src/linux/.config")
    p_gather.set_defaults(handler="packages:cmd_gather")

    sub.add_parser("seal", help="✦ Seal /etc/portage and world into a backup archive under /root/").set_defaults(handler="packages:cmd_seal")

    p_cd = sub.add_parser("crossdev", help="Provision or preview declared crossdev toolchains")
    p_cd.add_argument("-n", "--dry-run", action="store_true", help="Run crossdev --show-target-cfg without sudo")
    p_cd.set_defaults(handler="packages:cmd_crossdev")

    p_seed = sub.add_parser("seed", help="✦ Seed a standalone personal garden repository (with custom mixins support)")
    p_seed.add_argument("path", nargs="?", help=f"Directory for the new garden repo (default: ~/{resolved_prog}-blooms)")
    p_seed.add_argument("--name", help="Portage repo name for this garden (default: directory name)")
    p_seed.add_argument("--no-link", action="store_true", help="Do not bind as the default garden in ~/.config/locezos/garden")
    p_seed.add_argument("--force", action="store_true", help="Overwrite scaffold files if a garden already exists at path")
    p_seed.set_defaults(handler="init_host:cmd_seed")

    p_init = sub.add_parser("init", help="✦ Scaffold a new LocezOS host profile & config (server/desktop/minimal)")
    p_init.add_argument("-H", "--host", dest="init_host", help="Host name to create (default: current hostname)")
    p_init.add_argument("--preset", choices=tuple(config.INIT_PRESETS), default="server", help="Out-of-the-box preset (default: server)")
    p_init.add_argument("--mixins", help="Comma-separated mixin list (overrides --preset)")
    p_init.add_argument("--no-binpkg", action="store_true", help="Compile from source instead of enabling Gentoo binpkg")
    p_init.add_argument("--binhost", choices=tuple(config.BINHOST_MIRRORS), default="official", help="Binpkg mirror region (default: official)")
    p_init.add_argument("--arch", choices=("auto", "amd64", "arm64"), default="auto", help="Target architecture (default: auto)")
    p_init.add_argument("--ssh-port", type=int, default=22, help="SSH port for sshd/fail2ban/nftables hardening (default: 22)")
    v3_grp = p_init.add_mutually_exclusive_group()
    v3_grp.add_argument("--v3", action="store_true", help="Use x86-64-v3 binpkgs & CFLAGS on amd64")
    v3_grp.add_argument("--no-v3", action="store_true", help="Use baseline x86-64 binpkgs & CFLAGS on amd64")
    probe_grp = p_init.add_mutually_exclusive_group()
    probe_grp.add_argument("--probe", action="store_true", help="Probe local hardware (explicit when --host differs from local hostname, e.g. livecd)")
    probe_grp.add_argument("--portable", action="store_true", help="Skip local hardware probing and generate portable generic defaults (for offline scaffolding)")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing host files if present")
    p_init.set_defaults(handler="init_host:cmd_init")

    p_dep = sub.add_parser("deploy", help="✦ Deploy LocezOS to a remote VPS/host over SSH (optional Gentoo reinstall)")
    p_dep.add_argument("target", help="SSH destination (e.g. root@oblivionis.locez.me)")
    p_dep.add_argument("-H", "--host", dest="name_host", help="Host config name under hosts/ (default: remote hostname)")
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
    p_dep.set_defaults(handler="deploy:cmd_deploy")

    p_mix = sub.add_parser("mix", help="✿ Compose host mixins, packages, USE flags, services, network & overlays")
    p_mix.set_defaults(handler="mix:cmd_mix", mix_action="show")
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
    p_mix_ui.add_argument("section", nargs="?", help="Optional starting view (find|packages|use|services|network|overlays) or mixin name")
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
    p_mixins.add_argument("--arch", choices=config.VALID_ARCHES, help="Filter by supported architecture")
    p_mixins.add_argument("--tier", choices=config.VALID_TIERS, help="Filter by tier (core/desktop/extra/garden)")
    p_mixins.add_argument("--pure", action="store_true", help="Only show pure ::gentoo mixins (no external overlays)")
    p_mixins.set_defaults(handler="mixins:cmd_mixins")

    p_lint = sub.add_parser("lint", help="✦ Validate Portage profile syntax, mixins.toml & hygiene rules")
    p_lint.add_argument("--strict", action="store_true", help="Treat warnings as errors")
    p_lint.set_defaults(handler="mixins:cmd_lint")

    p_comp = sub.add_parser("completions", help="✦ Generate thin Fish/Zsh/Bash completions backed by '__complete'")
    p_comp.add_argument("shell", nargs="?", choices=("fish", "zsh", "bash"), default="fish", help="Target shell (fish, zsh, or bash)")
    p_comp.add_argument("--name", help="Command name to bind completions to (default: current command name)")
    p_comp.add_argument("--write", action="store_true", help="Write fish completion into hosts/common/etc/fish/completions/")
    p_comp.set_defaults(handler="completions:cmd_completions")

    sub.add_parser("check", help="Run emerge pretend @world and eix-test-obsolete").set_defaults(handler="packages:cmd_check")
    return p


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
