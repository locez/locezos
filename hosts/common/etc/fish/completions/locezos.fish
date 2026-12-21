# Fish shell completions for locezos

# Erase stale completions so hot-reloading in an existing shell never leaks old subcommands
complete -c locezos -e

function __locezos_hosts
    set -l bin (command -v locezos 2>/dev/null)
    if test -n "$bin"
        set -l repo (dirname (realpath "$bin"))
        if test -d "$repo/hosts"
            for d in "$repo/hosts"/*
                if test -d "$d"
                    set -l name (basename "$d")
                    if test "$name" != common
                        echo "$name"
                    end
                end
            end
        end
    end
end

set -l commands bloom weave prune card status diff gather seal crossdev check

# Disable default file completions
complete -c locezos -f

# Global options
complete -c locezos -s H -l host -x -a "(__locezos_hosts)" -d "Target host name"
complete -c locezos -s h -l help -d "Show help message"

# Subcommands
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a bloom    -d "✦ Transform & reconcile declared layers (default: all)"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a weave    -d "✦ Sync Portage & weave packages (default: fast @profile; or world)"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a prune    -d "✦ Deselect redundant world entries & run emerge --depclean"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a card     -d "✿ Display LocezOS host card & active mixins"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a status   -d "✧ Inspect drift across Portage, /etc, services, eselect, kernel & @world"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a diff     -d "Show unified diff against /etc/portage, /etc, and/or kernel .config"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a gather   -d "✦ Gather zz-autounmask fragments and/or kernel .config into repo"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a seal     -d "✦ Seal /etc/portage and world into a backup archive"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a crossdev -d "Provision or preview declared crossdev toolchains"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a check    -d "Run emerge pretend @world and eix-test-obsolete"

# bloom targets & options
set -l bloom_targets all portage etc services eselect kernel
complete -c locezos -n "__fish_seen_subcommand_from bloom; and not __fish_seen_subcommand_from $bloom_targets" -a all      -d "All layers (Portage, /etc, services, eselect, seed kernel)"
complete -c locezos -n "__fish_seen_subcommand_from bloom; and not __fish_seen_subcommand_from $bloom_targets" -a portage  -d "Sync profile repo, make.profile, and /etc/portage"
complete -c locezos -n "__fish_seen_subcommand_from bloom; and not __fish_seen_subcommand_from $bloom_targets" -a etc      -d "Install whitelisted /etc configs (never deletes)"
complete -c locezos -n "__fish_seen_subcommand_from bloom; and not __fish_seen_subcommand_from $bloom_targets" -a services -d "Reconcile system & user systemd units"
complete -c locezos -n "__fish_seen_subcommand_from bloom; and not __fish_seen_subcommand_from $bloom_targets" -a eselect  -d "Apply declared eselect defaults"
complete -c locezos -n "__fish_seen_subcommand_from bloom; and not __fish_seen_subcommand_from $bloom_targets" -a kernel   -d "Deploy tracked kernel .config into /usr/src/linux/.config"
complete -c locezos -n "__fish_seen_subcommand_from bloom" -s n -l dry-run -d "Preview changes without modifying the system"

# weave scopes & options
set -l weave_scopes profile world
complete -c locezos -n "__fish_seen_subcommand_from weave; and not __fish_seen_subcommand_from $weave_scopes" -a profile -d "Fast weave: install missing & changed-use @profile packages"
complete -c locezos -n "__fish_seen_subcommand_from weave; and not __fish_seen_subcommand_from $weave_scopes" -a world   -d "Full weave: emerge -avuDN --with-bdeps=y @world"
complete -c locezos -n "__fish_seen_subcommand_from weave" -s s -l sync    -d "Run eix-sync (fallback: emerge --sync) before weaving"
complete -c locezos -n "__fish_seen_subcommand_from weave" -s n -l dry-run -d "Preview emerge plan without modifying the system"

# prune options
complete -c locezos -n "__fish_seen_subcommand_from prune" -s n -l dry-run -d "Preview world deselections & depclean without modifying the system"

# diff scopes
set -l diff_scopes all portage etc kernel
complete -c locezos -n "__fish_seen_subcommand_from diff; and not __fish_seen_subcommand_from $diff_scopes" -a all     -d "Diff /etc/portage, whitelisted /etc, and kernel .config"
complete -c locezos -n "__fish_seen_subcommand_from diff; and not __fish_seen_subcommand_from $diff_scopes" -a portage -d "Diff /etc/portage overrides"
complete -c locezos -n "__fish_seen_subcommand_from diff; and not __fish_seen_subcommand_from $diff_scopes" -a etc     -d "Diff whitelisted /etc configs"
complete -c locezos -n "__fish_seen_subcommand_from diff; and not __fish_seen_subcommand_from $diff_scopes" -a kernel  -d "Diff tracked kernel .config against live kernel config"

# gather scopes & options
set -l gather_scopes all portage kernel
complete -c locezos -n "__fish_seen_subcommand_from gather; and not __fish_seen_subcommand_from $gather_scopes" -a all     -d "Gather autounmask fragments & tracked kernel .config"
complete -c locezos -n "__fish_seen_subcommand_from gather; and not __fish_seen_subcommand_from $gather_scopes" -a portage -d "Gather zz-autounmask fragments from /etc/portage"
complete -c locezos -n "__fish_seen_subcommand_from gather; and not __fish_seen_subcommand_from $gather_scopes" -a kernel  -d "Gather live kernel .config (/usr/src/linux/.config or /proc/config.gz)"
complete -c locezos -n "__fish_seen_subcommand_from gather" -l running -d "Read kernel config from /proc/config.gz instead of /usr/src/linux/.config"

# crossdev options
complete -c locezos -n "__fish_seen_subcommand_from crossdev" -s n -l dry-run -d "Preview target cfg via crossdev --show-target-cfg"
