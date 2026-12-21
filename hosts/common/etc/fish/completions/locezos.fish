# Fish shell completions for locezos

# Erase stale completions so hot-reloading in an existing shell never leaks old subcommands
complete -c locezos -e

function __locezos_garden_dir
    if set -q LOCEZOS_GARDEN; and test -d "$LOCEZOS_GARDEN"
        echo "$LOCEZOS_GARDEN"
        return
    end
    set -l cmd (commandline -opc)[1]
    set -l bin (command -v "$cmd" 2>/dev/null)
    if test -z "$bin"
        set bin (command -v locezos 2>/dev/null)
    end
    set -l framework ""
    if test -n "$bin"
        set framework (dirname (realpath "$bin"))
    end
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

function __locezos_hosts
    set -l repo (__locezos_garden_dir)
    if test -n "$repo" -a -d "$repo/hosts"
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

set -l commands bloom weave prune seed init deploy mixins lint card status diff gather seal crossdev check

# Disable default file completions
complete -c locezos -f

# Global options
complete -c locezos -s H -l host -x -a "(__locezos_hosts)" -d "Target host name"
complete -c locezos -s G -l garden -r -d "Host garden repository path"
complete -c locezos -s h -l help -d "Show help message"

# Subcommands
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a bloom    -d "✦ Transform & reconcile declared layers (default: all)"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a weave    -d "✦ Sync Portage & weave packages (default: fast @profile; or world)"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a prune    -d "✦ Deselect redundant world entries & run emerge --depclean"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a seed     -d "✦ Seed a standalone personal garden repository (with custom mixins support)"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a init     -d "✦ Scaffold a new LocezOS host profile & config (server/desktop/minimal)"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a deploy   -d "✦ Deploy LocezOS to a remote VPS/host over SSH (optional Gentoo reinstall)"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a mixins   -d "✿ List available mixins (upstream + custom garden) with arches & overlays"
complete -c locezos -n "not __fish_seen_subcommand_from $commands" -a lint     -d "✦ Validate Portage profile syntax, mixins.toml & hygiene rules"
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
complete -c locezos -n "__fish_seen_subcommand_from weave" -s y -l yes     -d "Non-interactive emerge (--ask=n)"
complete -c locezos -n "__fish_seen_subcommand_from weave" -s n -l dry-run -d "Preview emerge plan without modifying the system"

# prune options
complete -c locezos -n "__fish_seen_subcommand_from prune" -s n -l dry-run -d "Preview world deselections & depclean without modifying the system"

# seed options
complete -c locezos -n "__fish_seen_subcommand_from seed" -l name -x -d "Portage repo name for the new garden (default: directory name)"
complete -c locezos -n "__fish_seen_subcommand_from seed" -l no-link -d "Do not write ~/.config/locezos/garden"
complete -c locezos -n "__fish_seen_subcommand_from seed" -l force -d "Overwrite scaffold files if garden exists"

# init options
complete -c locezos -n "__fish_seen_subcommand_from init" -l preset -x -a "server desktop minimal" -d "Out-of-the-box preset (default: server)"
complete -c locezos -n "__fish_seen_subcommand_from init" -l mixins -x -d "Comma-separated mixin list"
complete -c locezos -n "__fish_seen_subcommand_from init" -l binhost -x -a "official ustc tuna" -d "Gentoo binpkg mirror (default: official)"
complete -c locezos -n "__fish_seen_subcommand_from init" -l arch -x -a "auto amd64 arm64" -d "Target architecture (default: auto)"
complete -c locezos -n "__fish_seen_subcommand_from init" -l ssh-port -x -d "SSH port for hardening configs (default: 22)"
complete -c locezos -n "__fish_seen_subcommand_from init" -l no-binpkg -d "Disable Gentoo binary packages (pure source builds)"
complete -c locezos -n "__fish_seen_subcommand_from init" -l v3 -d "Use x86-64-v3 binpkgs & CFLAGS on amd64"
complete -c locezos -n "__fish_seen_subcommand_from init" -l no-v3 -d "Use baseline x86-64 binpkgs & CFLAGS on amd64"
complete -c locezos -n "__fish_seen_subcommand_from init" -l force -d "Overwrite existing host files"

# deploy options
complete -c locezos -n "__fish_seen_subcommand_from deploy" -l host-name -x -a "(__locezos_hosts)" -d "Host config name under hosts/"
complete -c locezos -n "__fish_seen_subcommand_from deploy" -l name -x -d "CLI command alias to install on target"
complete -c locezos -n "__fish_seen_subcommand_from deploy" -l preset -x -a "server desktop minimal" -d "Out-of-the-box preset when initializing (default: server)"
complete -c locezos -n "__fish_seen_subcommand_from deploy" -l mixins -x -d "Comma-separated mixin list"
complete -c locezos -n "__fish_seen_subcommand_from deploy" -l binhost -x -a "official ustc tuna" -d "Gentoo binpkg & reinstall mirror (default: official)"
complete -c locezos -n "__fish_seen_subcommand_from deploy" -l ssh-port -x -d "SSH port (default: 22)"
complete -c locezos -n "__fish_seen_subcommand_from deploy" -l ssh-key -r -d "SSH public key or .pub file for reinstall"
complete -c locezos -n "__fish_seen_subcommand_from deploy" -l repo-url -x -d "Git HTTPS URL for LocezOS framework on remote"
complete -c locezos -n "__fish_seen_subcommand_from deploy" -l garden-url -x -d "Git HTTPS URL for garden host config repo on remote"
complete -c locezos -n "__fish_seen_subcommand_from deploy" -l no-binpkg -d "Compile from source instead of Gentoo binpkg"
complete -c locezos -n "__fish_seen_subcommand_from deploy" -l reinstall -d "Force full wipe & Gentoo reinstall via bin456789/reinstall"
complete -c locezos -n "__fish_seen_subcommand_from deploy" -l skip-weave -d "Stop after blooming configs without running weave"
complete -c locezos -n "__fish_seen_subcommand_from deploy" -s y -l yes -d "Skip interactive confirmation & emerge prompts"
complete -c locezos -n "__fish_seen_subcommand_from deploy" -s n -l dry-run -d "Probe remote & preview deployment plan"

# mixins & lint options
complete -c locezos -n "__fish_seen_subcommand_from mixins" -l arch -x -a "amd64 arm64" -d "Filter by supported architecture"
complete -c locezos -n "__fish_seen_subcommand_from mixins" -l tier -x -a "core desktop extra garden" -d "Filter by tier"
complete -c locezos -n "__fish_seen_subcommand_from mixins" -l pure -d "Only show pure ::gentoo mixins (no overlays)"
complete -c locezos -n "__fish_seen_subcommand_from lint"   -l strict -d "Treat warnings as errors"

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
