# Fish shell completions for locezos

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

set -l commands bloom card status diff gather seal crossdev check

# Disable default file completions
complete -c locezos -f

# Global options
complete -c locezos -s H -l host -x -a "(__locezos_hosts)" -d "Target host name"
complete -c locezos -s h -l help -d "Show help message"

# Subcommands
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a bloom    -d "✦ Transform & reconcile declared layers (default: all)"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a card     -d "✿ Display LocezOS host card & active mixins"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a status   -d "✧ Inspect drift across Portage, /etc, services, eselect & @world"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a diff     -d "Show unified diff against /etc/portage and/or /etc"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a gather   -d "✦ Gather zz-autounmask fragments from /etc/portage into repo"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a seal     -d "✦ Seal /etc/portage and world into a backup archive"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a crossdev -d "Provision or preview declared crossdev toolchains"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a check    -d "Run emerge pretend @world and eix-test-obsolete"

# bloom targets & options
set -l bloom_targets all portage etc services eselect
complete -c locezos -n "__fish_seen_subcommand_from bloom; and not __fish_seen_subcommand_from $bloom_targets" -a all      -d "All layers (Portage, /etc, services, eselect)"
complete -c locezos -n "__fish_seen_subcommand_from bloom; and not __fish_seen_subcommand_from $bloom_targets" -a portage  -d "Sync profile repo, make.profile, and /etc/portage"
complete -c locezos -n "__fish_seen_subcommand_from bloom; and not __fish_seen_subcommand_from $bloom_targets" -a etc      -d "Install whitelisted /etc configs (never deletes)"
complete -c locezos -n "__fish_seen_subcommand_from bloom; and not __fish_seen_subcommand_from $bloom_targets" -a services -d "Reconcile system & user systemd units"
complete -c locezos -n "__fish_seen_subcommand_from bloom; and not __fish_seen_subcommand_from $bloom_targets" -a eselect  -d "Apply declared eselect defaults"
complete -c locezos -n "__fish_seen_subcommand_from bloom" -s n -l dry-run -d "Preview changes without modifying the system"

# diff scopes
set -l diff_scopes all portage etc
complete -c locezos -n "__fish_seen_subcommand_from diff; and not __fish_seen_subcommand_from $diff_scopes" -a all     -d "Diff both /etc/portage and whitelisted /etc"
complete -c locezos -n "__fish_seen_subcommand_from diff; and not __fish_seen_subcommand_from $diff_scopes" -a portage -d "Diff /etc/portage overrides"
complete -c locezos -n "__fish_seen_subcommand_from diff; and not __fish_seen_subcommand_from $diff_scopes" -a etc     -d "Diff whitelisted /etc configs"

# crossdev options
complete -c locezos -n "__fish_seen_subcommand_from crossdev" -s n -l dry-run -d "Preview target cfg via crossdev --show-target-cfg"
