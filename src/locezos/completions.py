"""Auto-generate shell completions directly from the argparse CLI definition."""

from __future__ import annotations

import argparse

from . import ui
from .context import Context

DYNAMIC_OPTS: dict[tuple[str | None, str], str] = {
    (None, "--host"): '-x -a "(__locezos_hosts)"',
    (None, "--garden"): "-r",
    ("deploy", "--host-name"): '-x -a "(__locezos_hosts)"',
    ("deploy", "--ssh-key"): "-r",
    ("garden", "--hosts"): '-x -a "(__locezos_hosts)"',
}

FISH_HELPERS = r"""function __locezos_framework_dir
    set -l cmd (commandline -opc)[1]
    set -l bin (command -v "$cmd" 2>/dev/null)
    if test -z "$bin"
        set bin (command -v locezos 2>/dev/null)
    end
    if test -n "$bin"
        set -l resolved (realpath "$bin")
        set -l fw (dirname (dirname "$resolved"))
        if not test -d "$fw/profiles"
            set fw (dirname "$resolved")
        end
        echo "$fw"
    end
end

function __locezos_garden_dir
    if set -q LOCEZOS_GARDEN; and test -d "$LOCEZOS_GARDEN"
        echo "$LOCEZOS_GARDEN"
        return
    end
    set -l framework (__locezos_framework_dir)
    set -l dir (pwd -P)
    while test -n "$dir" -a "$dir" != /
        if test "$dir" != "$framework" -a -d "$dir/hosts" -a -f "$dir/profiles/repo_name"
            echo "$dir"
            return
        end
        set dir (dirname "$dir")
    end
    for cfg in "$HOME/.config/locezos/garden" /etc/locezos/garden
        if test -f "$cfg"
            set -l line (string trim -- (string match -v -r '^\s*(#|$)' < "$cfg" | head -n 1))
            if test -n "$line" -a -d "$line"
                echo "$line"
                return
            end
        end
    end
    if test -n "$framework"
        echo "$framework"
    end
end

function __locezos_target_host
    set -l tokens (commandline -opc)
    set -l next_is_host 0
    for t in $tokens[2..-1]
        if test $next_is_host -eq 1
            echo "$t"
            return
        end
        if test "$t" = -H -o "$t" = --host
            set next_is_host 1
        else if string match -q -- '--host=*' "$t"
            string replace -- '--host=' '' "$t"
            return
        end
    end
    hostname
end

function __locezos_hosts
    set -l repo (__locezos_garden_dir)
    if test -n "$repo" -a -d "$repo/hosts"
        set -l dirs "$repo/hosts"/*/
        if set -q dirs[1]
            for name in (path basename $dirs)
                if test "$name" != common
                    echo "$name"
                end
            end
        end
    end
end

function __locezos_plugins
    set -l repo (__locezos_garden_dir)
    if test -n "$repo" -a -d "$repo/plugins"
        for f in "$repo/plugins"/*
            if test -f "$f" -a -x "$f"
                path basename "$f"
            end
        end
    end
end

function __locezos_mixins
    set -l garden (__locezos_garden_dir)
    set -l fw (__locezos_framework_dir)
    set -l dirs "$garden/profiles/mixins"
    if test -n "$fw" -a -d "$fw/profiles/mixins" -a "$fw" != "$garden"
        set -a dirs "$fw/profiles/mixins"
    end
    set -l found
    for base in $dirs
        set -l subs "$base"/*/
        if set -q subs[1]
            set -a found (path basename $subs)
        end
    end
    if set -q found[1]
        printf '%s\n' $found | sort -u
    end
end

function __locezos_mix_subargs
    set -l sub $argv[1]
    set -l tokens (commandline -opc)
    set -l seen_mix 0
    set -l seen_sub 0
    set -l skip_next 0
    for t in $tokens[2..-1]
        if test $skip_next -eq 1
            set skip_next 0
            continue
        end
        if test $seen_sub -eq 1
            if not string match -q -- '-*' "$t"
                echo "$t"
            end
        else if test $seen_mix -eq 1
            if test "$t" = "$sub"
                set seen_sub 1
            end
        else
            if test "$t" = -H -o "$t" = --host -o "$t" = -G -o "$t" = --garden
                set skip_next 1
            else if test "$t" = mix
                set seen_mix 1
            end
        end
    end
end

function __locezos_host_active_mixins
    set -l garden (__locezos_garden_dir)
    set -l host (__locezos_target_host)
    set -l parent "$garden/profiles/hosts/$host/parent"
    if test -f "$parent"
        string match -r -g '^\s*[^#].*mixins/([^\s#]+)' < "$parent"
    end
end

function __locezos_mixin_packages
    set -l mname $argv[1]
    set -l garden (__locezos_garden_dir)
    set -l fw (__locezos_framework_dir)
    set -l files
    if test -n "$fw" -a "$fw" != "$garden" -a -f "$fw/profiles/mixins/$mname/packages"
        set -a files "$fw/profiles/mixins/$mname/packages"
    end
    if test -f "$garden/profiles/mixins/$mname/packages"
        set -a files "$garden/profiles/mixins/$mname/packages"
    end
    set -l pkgs
    for f in $files
        for line in (string trim -- (string match -v -r '^\s*(#|$)' < "$f"))
            if string match -q -- '-*' "$line"
                set -l rm_atom (string sub -s 2 -- "$line")
                set pkgs (string match -v -- "$rm_atom" $pkgs)
            else if not contains -- "$line" $pkgs
                set -a pkgs "$line"
            end
        end
    end
    if set -q pkgs[1]
        printf '%s\n' $pkgs
    end
end

function __locezos_overlay_registry_names
    set -l cache_home "$HOME/.cache"
    if set -q XDG_CACHE_HOME; and test -n "$XDG_CACHE_HOME"
        set cache_home "$XDG_CACHE_HOME"
    end
    set -l xml "$cache_home/eselect-repo/repositories.xml"
    if test -f "$xml"
        string match -r -g '^    <name>([^<]+)</name>' < "$xml"
    end
end

function __locezos_garden_repo_name
    set -l garden (__locezos_garden_dir)
    if test -f "$garden/profiles/repo_name"
        string trim -- (head -n 1 "$garden/profiles/repo_name")
    end
end

function __locezos_mix_add
    set -l tok (commandline -ct)
    set -l used (__locezos_mix_subargs add)
    set -l grepo (__locezos_garden_repo_name)

    # 1) Completing cat/pkg::<overlay> (locally synced overlays first, then Gentoo registry)
    if string match -q -- '*::*' "$tok"
        set -l atom (string split -m 1 '::' -- "$tok")[1]
        set -l local_ovs
        set -l repo_dirs /var/db/repos/*/
        if set -q repo_dirs[1]
            for r in (path basename $repo_dirs)
                if not contains -- "$r" gentoo locezos "$grepo"
                    set -a local_ovs "$r"
                    printf '%s::%s\tSynced overlay\n' "$atom" "$r"
                end
            end
        end
        for ov in (__locezos_overlay_registry_names)
            if not contains -- "$ov" $local_ovs
                printf '%s::%s\tGentoo overlay\n' "$atom" "$ov"
            end
        end
        return
    end

    # 2) Completing cat/pkg (fast targeted eix or zero-fork /var/db/repos glob)
    if string match -q -- '*/*' "$tok"
        set -l parts (string split -m 1 '/' -- "$tok")
        set -l cat $parts[1]
        set -l pkg $parts[2]
        if type -q eix; and test -r /var/cache/eix/portage.eix
            if test -n "$pkg"
                set -l re (string escape --style=regex -- "$pkg")
                EIX_LIMIT=0 eix --pure-packages --format '<category>/<name>\t<description>\n' -C "$cat" -- "^$re" 2>/dev/null
            else
                EIX_LIMIT=0 eix --pure-packages --format '<category>/<name>\t<description>\n' -C "$cat" 2>/dev/null
            end
        else
            set -l matches /var/db/repos/*/"$cat"/"$pkg"*/
            if set -q matches[1]
                for p in (path basename $matches | sort -u)
                    printf '%s/%s\tPackage\n' "$cat" "$p"
                end
            end
        end
        # Also suggest ::overlay atoms for non-gentoo synced repos (instant <2ms)
        set -l repo_dirs /var/db/repos/*/
        if set -q repo_dirs[1]
            for rdir in $repo_dirs
                set -l rname (path basename "$rdir")
                if contains -- "$rname" gentoo locezos "$grepo"
                    continue
                end
                set -l omatches "$rdir/$cat/$pkg"*/
                if set -q omatches[1]
                    for p in (path basename $omatches)
                        printf '%s/%s::%s\tOverlay: %s\n' "$cat" "$p" "$rname" "$rname"
                    end
                end
            end
        end
        return
    end

    # 3) No '/' yet: show unadded mixins first (-k keeps priority), then categories, then fast eix short-name lookup
    set -l active (__locezos_host_active_mixins)
    for m in (__locezos_mixins)
        if not contains -- "$m" $active; and not contains -- "$m" $used
            printf '%s\tMixin\n' "$m"
        end
    end

    set -l cat_files /var/db/repos/*/profiles/categories
    if set -q cat_files[1]
        cat $cat_files 2>/dev/null | string match -v -r '^\s*(#|$)' | sort -u | string replace -r '$' "/\tCategory"
    end

    if test (string length -- "$tok") -ge 2; and type -q eix; and test -r /var/cache/eix/portage.eix
        set -l re (string escape --style=regex -- "$tok")
        EIX_LIMIT=80 eix --pure-packages --format '<category>/<name>\t<description>\n' -- "^$re" 2>/dev/null
    end
end

function __locezos_mix_rm
    set -l used (__locezos_mix_subargs rm)
    set -l garden (__locezos_garden_dir)
    set -l host (__locezos_target_host)
    set -l active (__locezos_host_active_mixins)

    for m in $active
        if not contains -- "$m" $used
            printf '%s\tActive mixin\n' "$m"
        end
    end

    set -l host_pkgs
    set -l excluded
    set -l pfile "$garden/profiles/hosts/$host/packages"
    if test -f "$pfile"
        for line in (string trim -- (string match -v -r '^\s*(#|$)' < "$pfile"))
            if string match -q -- '-*' "$line"
                set -a excluded (string sub -s 2 -- "$line")
            else
                set -a host_pkgs "$line"
                if not contains -- "$line" $used
                    printf '%s\tHost package\n' "$line"
                end
            end
        end
    end

    set -l seen $used $host_pkgs $excluded
    for m in $active
        for pkg in (__locezos_mixin_packages "$m")
            if not contains -- "$pkg" $seen
                set -a seen "$pkg"
                printf '%s\tFrom %s (exclude)\n' "$pkg" "$m"
            end
        end
    end
end

function __locezos_mix_pick
    set -l pargs (__locezos_mix_subargs pick)
    if test (count $pargs) -eq 0
        for m in (__locezos_mixins)
            printf '%s\tMixin\n' "$m"
        end
        return
    end
    set -l mname $pargs[1]
    set -l used $pargs[2..-1]
    for pkg in (__locezos_mixin_packages "$mname")
        if not contains -- "$pkg" $used
            printf '%s\tPackage in %s\n' "$pkg" "$mname"
        end
    end
end

function __locezos_mix_overlay_add
    set -l oargs (__locezos_mix_subargs add)
    if test (count $oargs) -eq 0
        for ov in (__locezos_overlay_registry_names)
            printf '%s\tGentoo overlay\n' "$ov"
        end
    end
end

function __locezos_mix_overlay_rm
    set -l oargs (__locezos_mix_subargs rm)
    if test (count $oargs) -gt 0
        return
    end
    set -l garden (__locezos_garden_dir)
    set -l host (__locezos_target_host)
    set -l grepo (__locezos_garden_repo_name)
    set -l confs "$garden/hosts/$host/repos.conf"/*.conf
    if set -q confs[1]
        for f in $confs
            set -l name (string replace -r '\.conf$' '' -- (path basename "$f"))
            if not contains -- "$name" gentoo locezos "$grepo"
                printf '%s\tHost overlay\n' "$name"
            end
        end
    end
end

function __locezos_mix_use
    set -l uargs (__locezos_mix_subargs use)
    if test (count $uargs) -gt 0
        return
    end
    set -l tok (commandline -ct)
    if string match -q -- '*/*' "$tok"
        set -l parts (string split -m 1 '/' -- "$tok")
        set -l cat $parts[1]
        set -l pkg $parts[2]
        if type -q eix; and test -r /var/cache/eix/portage.eix
            if test -n "$pkg"
                set -l re (string escape --style=regex -- "$pkg")
                EIX_LIMIT=0 eix --pure-packages --format '<category>/<name>\t<description>\n' -C "$cat" -- "^$re" 2>/dev/null
            else
                EIX_LIMIT=0 eix --pure-packages --format '<category>/<name>\t<description>\n' -C "$cat" 2>/dev/null
            end
        end
        return
    end
    set -l cat_files /var/db/repos/*/profiles/categories
    if set -q cat_files[1]
        cat $cat_files 2>/dev/null | string match -v -r '^\s*(#|$)' | sort -u | string replace -r '$' "/\tCategory"
    end
    if test (string length -- "$tok") -ge 2; and type -q eix; and test -r /var/cache/eix/portage.eix
        set -l re (string escape --style=regex -- "$tok")
        EIX_LIMIT=80 eix --pure-packages --format '<category>/<name>\t<description>\n' -- "^$re" 2>/dev/null
    end
end

function __locezos_mix_service
    set -l sargs (__locezos_mix_subargs service)
    if test (count $sargs) -eq 0
        printf 'enable\tEnable systemd unit on host\n'
        printf 'disable\tDisable systemd unit (-unit) on host\n'
        printf 'rm\tRemove host service override\n'
        return
    end
    set -l used $sargs[2..-1]
    set -l dirs /usr/lib/systemd/system /etc/systemd/system
    if contains -- --user (commandline -opc)
        set dirs /usr/lib/systemd/user /etc/systemd/user
    end
    set -l units
    for d in $dirs
        set -l files "$d"/*.service "$d"/*.socket "$d"/*.timer "$d"/*.target
        if set -q files[1]
            set -a units (path basename $files)
        end
    end
    for u in (printf '%s\n' $units | sort -u)
        if not contains -- "$u" $used
            printf '%s\tSystemd unit\n' "$u"
        end
    end
end"""


def _fish_quote(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
    return f'"{escaped}"'


def _option_flags(action: argparse.Action, subcmd: str | None) -> str:
    parts: list[str] = []
    long_opt = ""
    for opt in action.option_strings:
        if opt.startswith("--"):
            long_opt = opt
            parts.append(f"-l {opt[2:]}")
        elif opt.startswith("-") and len(opt) == 2:
            parts.append(f"-s {opt[1:]}")

    dyn = DYNAMIC_OPTS.get((subcmd, long_opt))
    if dyn:
        parts.append(dyn)
    elif action.choices:
        choices = " ".join(str(c) for c in action.choices)
        parts.append(f'-x -a "{choices}"')
    elif action.nargs != 0:
        parts.append("-x")

    if action.help and action.help != argparse.SUPPRESS:
        parts.append(f"-d {_fish_quote(action.help)}")
    return " ".join(parts)


def render_fish_completions(parser: argparse.ArgumentParser, cmd_name: str = "locezos") -> str:
    lines = [
        f"# Auto-generated by 'locezos completions fish --name {cmd_name}' — do not edit by hand!",
        "# Regenerate via: make completions",
        "",
        "# Erase stale completions so hot-reloading never leaks old subcommands",
        f"complete -c {cmd_name} -e",
        "",
        FISH_HELPERS,
        "",
    ]

    sub_action = next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)
    subcommands = list(sub_action.choices.keys()) if sub_action else []
    sub_helps = {ca.dest: (ca.help or "") for ca in (sub_action._choices_actions if sub_action else [])}

    lines.append(f"set -l commands {' '.join(subcommands)}")
    lines.append(f"complete -c {cmd_name} -f")
    lines.append("")

    # Global options
    lines.append("# Global options")
    for action in parser._actions:
        if not action.option_strings:
            continue
        lines.append(f"complete -c {cmd_name} {_option_flags(action, None)}")
    lines.append("")

    # Subcommands & garden plugins
    lines.append("# Subcommands")
    for name in subcommands:
        help_str = sub_helps.get(name, "")
        desc = f" -d {_fish_quote(help_str)}" if help_str else ""
        lines.append(f'complete -c {cmd_name} -n "not __fish_seen_subcommand_from $commands" -a {name}{desc}')
    lines.append(
        f'complete -c {cmd_name} -n "not __fish_seen_subcommand_from $commands" '
        '-a "(__locezos_plugins)" -d "✦ Garden plugin"'
    )

    # Per-subcommand positional choices and options
    if sub_action:
        for name, subp in sub_action.choices.items():
            sub_lines: list[str] = []
            for action in subp._actions:
                if not action.option_strings:
                    if isinstance(action, argparse._SubParsersAction):
                        var = f"{name}_args"
                        choices = " ".join(str(c) for c in action.choices)
                        sub_lines.append(f"set -l {var} {choices}")
                        nested_helps = {ca.dest: (ca.help or "") for ca in action._choices_actions}
                        for c, nested_p in action.choices.items():
                            desc = f" -d {_fish_quote(nested_helps[c])}" if nested_helps.get(c) else ""
                            sub_lines.append(
                                f'complete -c {cmd_name} -n "__fish_seen_subcommand_from {name}; '
                                f'and not __fish_seen_subcommand_from ${var}" -a {c}{desc}'
                            )
                            # Auto-emit options for nested subparsers (excluding overlay collisions on add/rm)
                            guard = f"__fish_seen_subcommand_from {name}; and __fish_seen_subcommand_from {c}"
                            if name == "mix" and c in ("add", "rm"):
                                guard += "; and not __fish_seen_subcommand_from overlay"
                            for na in nested_p._actions:
                                if not na.option_strings:
                                    if isinstance(na, argparse._SubParsersAction):
                                        sub2_choices = " ".join(str(k) for k in na.choices)
                                        sub_lines.append(
                                            f'complete -c {cmd_name} -n "{guard}; '
                                            f'and not __fish_seen_subcommand_from {sub2_choices}" -a "{sub2_choices}"'
                                        )
                                        for c2, nested_p2 in na.choices.items():
                                            g2 = f"{guard}; and __fish_seen_subcommand_from {c2}"
                                            for na2 in nested_p2._actions:
                                                if not na2.option_strings or "-h" in na2.option_strings or "--help" in na2.option_strings:
                                                    continue
                                                sub_lines.append(
                                                    f'complete -c {cmd_name} -n "{g2}" {_option_flags(na2, f"{name}.{c}.{c2}")}'
                                                )
                                    continue
                                if "-h" in na.option_strings or "--help" in na.option_strings:
                                    continue
                                sub_lines.append(
                                    f'complete -c {cmd_name} -n "{guard}" {_option_flags(na, f"{name}.{c}")}'
                                )
                    elif action.choices:
                        var = f"{name}_args"
                        choices = " ".join(str(c) for c in action.choices)
                        sub_lines.append(f"set -l {var} {choices}")
                        sub_lines.append(
                            f'complete -c {cmd_name} -n "__fish_seen_subcommand_from {name}; '
                            f'and not __fish_seen_subcommand_from ${var}" -a "{choices}"'
                        )
                    continue
                if "-h" in action.option_strings or "--help" in action.option_strings:
                    continue
                sub_lines.append(
                    f'complete -c {cmd_name} -n "__fish_seen_subcommand_from {name}" {_option_flags(action, name)}'
                )
            if sub_lines:
                lines.append("")
                lines.append(f"# {name}")
                lines.extend(sub_lines)
                if name == "mix":
                    lines.append(
                        f'complete -c {cmd_name} -k -n "__fish_seen_subcommand_from mix; '
                        'and __fish_seen_subcommand_from add; '
                        'and not __fish_seen_subcommand_from overlay" -a "(__locezos_mix_add)"'
                    )
                    lines.append(
                        f'complete -c {cmd_name} -k -n "__fish_seen_subcommand_from mix; '
                        'and __fish_seen_subcommand_from rm; '
                        'and not __fish_seen_subcommand_from overlay" -a "(__locezos_mix_rm)"'
                    )
                    lines.append(
                        f'complete -c {cmd_name} -k -n "__fish_seen_subcommand_from mix; '
                        'and __fish_seen_subcommand_from pick; '
                        'and not __fish_seen_subcommand_from overlay" -a "(__locezos_mix_pick)"'
                    )
                    lines.append(
                        f'complete -c {cmd_name} -n "__fish_seen_subcommand_from mix; '
                        'and __fish_seen_subcommand_from inspect" -a "(__locezos_mixins)" -d "Mixin"'
                    )
                    lines.append(
                        f'complete -c {cmd_name} -n "__fish_seen_subcommand_from mix; '
                        'and __fish_seen_subcommand_from ui" -a "find packages use services overlays" -d "Studio view"'
                    )
                    lines.append(
                        f'complete -c {cmd_name} -n "__fish_seen_subcommand_from mix; '
                        'and __fish_seen_subcommand_from ui" -a "(__locezos_mixins)" -d "Customize mixin"'
                    )
                    lines.append(
                        f'complete -c {cmd_name} -k -n "__fish_seen_subcommand_from mix; '
                        'and __fish_seen_subcommand_from use" -a "(__locezos_mix_use)"'
                    )
                    lines.append(
                        f'complete -c {cmd_name} -k -n "__fish_seen_subcommand_from mix; '
                        'and __fish_seen_subcommand_from service" -a "(__locezos_mix_service)"'
                    )
                    lines.append(
                        f'complete -c {cmd_name} -n "__fish_seen_subcommand_from mix; '
                        'and __fish_seen_subcommand_from overlay; '
                        'and __fish_seen_subcommand_from add" -a "(__locezos_mix_overlay_add)"'
                    )
                    lines.append(
                        f'complete -c {cmd_name} -n "__fish_seen_subcommand_from mix; '
                        'and __fish_seen_subcommand_from overlay; '
                        'and __fish_seen_subcommand_from rm" -a "(__locezos_mix_overlay_rm)"'
                    )

    return "\n".join(lines) + "\n"


def cmd_completions(ctx: Context, args: argparse.Namespace) -> None:
    from . import cli

    cmd_name = args.name or ctx.prog
    script = render_fish_completions(cli.build_parser(), cmd_name)
    if args.write:
        dst = ctx.framework_root / "hosts" / "common" / "etc" / "fish" / "completions" / f"{cmd_name}.fish"
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(script, encoding="utf-8")
        ui.ok(f"Generated {ctx.rel_display(dst)}")
    else:
        print(script, end="")
