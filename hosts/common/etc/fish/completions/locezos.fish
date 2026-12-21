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

set -l commands bloom status diff apply pull backup crossdev check

# Disable default file completions
complete -c locezos -f

# Global options
complete -c locezos -s H -l host -x -a "(__locezos_hosts)" -d "Target host name"
complete -c locezos -s h -l help -d "Show help message"

# Subcommands
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a bloom    -d "✦ Transform & reconcile everything (Portage, /etc, services, eselect)"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a status   -d "Show drift across Portage, /etc, services, eselect, and @world"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a diff     -d "Show unified diff against /etc/portage and/or /etc"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a apply    -d "Apply a specific configuration layer"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a pull     -d "Pull zz-autounmask inboxes into repo"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a backup   -d "Archive /etc/portage and world to /root/"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a crossdev -d "Provision or preview declared crossdev toolchains"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a check    -d "Run emerge pretend @world and eix-test-obsolete"

# bloom options
complete -c locezos -n "__fish_seen_subcommand_from bloom" -s n -l dry-run -d "Preview changes without modifying the system"

# apply targets & options
set -l apply_targets all portage etc services eselect
complete -c locezos -n "__fish_seen_subcommand_from apply; and not __fish_seen_subcommand_from $apply_targets" -a all      -d "All layers (Portage, /etc, services, eselect)"
complete -c locezos -n "__fish_seen_subcommand_from apply; and not __fish_seen_subcommand_from $apply_targets" -a portage  -d "Sync profile repo, make.profile, and /etc/portage"
complete -c locezos -n "__fish_seen_subcommand_from apply; and not __fish_seen_subcommand_from $apply_targets" -a etc      -d "Install whitelisted /etc configs (never deletes)"
complete -c locezos -n "__fish_seen_subcommand_from apply; and not __fish_seen_subcommand_from $apply_targets" -a services -d "Reconcile system & user systemd units"
complete -c locezos -n "__fish_seen_subcommand_from apply; and not __fish_seen_subcommand_from $apply_targets" -a eselect  -d "Apply declared eselect defaults"
complete -c locezos -n "__fish_seen_subcommand_from apply" -s n -l dry-run -d "Preview changes without modifying the system"

# diff scopes
set -l diff_scopes all portage etc
complete -c locezos -n "__fish_seen_subcommand_from diff; and not __fish_seen_subcommand_from $diff_scopes" -a all     -d "Diff both /etc/portage and whitelisted /etc"
complete -c locezos -n "__fish_seen_subcommand_from diff; and not __fish_seen_subcommand_from $diff_scopes" -a portage -d "Diff /etc/portage overrides"
complete -c locezos -n "__fish_seen_subcommand_from diff; and not __fish_seen_subcommand_from $diff_scopes" -a etc     -d "Diff whitelisted /etc configs"

# crossdev options
complete -c locezos -n "__fish_seen_subcommand_from crossdev" -s n -l dry-run -d "Preview target cfg via crossdev --show-target-cfg"
