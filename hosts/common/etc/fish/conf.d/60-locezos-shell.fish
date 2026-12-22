# LocezOS out-of-the-box modern interactive shell defaults
# Respects user dotfiles (~/.config/*); set LOCEZOS_NO_SHELL_INIT=1 to opt out completely.
if status is-interactive; and not set -q LOCEZOS_NO_SHELL_INIT
    set -g fish_greeting ""

    # Modern editor & pager defaults
    if not set -q EDITOR
        if type -q hx
            set -gx EDITOR hx
        else if type -q vim
            set -gx EDITOR vim
        end
    end
    if not set -q VISUAL; and set -q EDITOR
        set -gx VISUAL $EDITOR
    end
    if not set -q PAGER
        set -gx PAGER "less -FRX"
    end

    # Colored man pages via bat (MANROFFOPT=-c required for modern groff >= 1.23)
    if not set -q MANPAGER; and type -q bat
        set -gx MANPAGER "sh -c 'col -bx | bat -l man -p'"
        set -gx MANROFFOPT "-c"
    end

    # Syntax-highlighted git diffs via delta when installed
    if not set -q GIT_PAGER; and type -q delta
        set -gx GIT_PAGER delta
    end

    # Fast fd-backed fzf defaults + shell keybindings (Ctrl-R / Ctrl-T / Alt-C)
    if type -q fd
        if not set -q FZF_DEFAULT_COMMAND
            set -gx FZF_DEFAULT_COMMAND "fd --type f --hidden --exclude .git"
        end
        if not set -q FZF_CTRL_T_COMMAND
            set -gx FZF_CTRL_T_COMMAND "$FZF_DEFAULT_COMMAND"
        end
    end
    if type -q fzf
        fzf --fish 2>/dev/null | source
    end

    # Sakura Starship theme only if user hasn't provided their own starship.toml
    if type -q starship
        if not set -q STARSHIP_CONFIG; and not test -f "$HOME/.config/starship.toml"; and test -f /etc/locezos/starship.toml
            set -gx STARSHIP_CONFIG /etc/locezos/starship.toml
        end
        starship init fish | source
    end

    if type -q zoxide
        zoxide init fish | source
    end

    if type -q atuin
        atuin init fish | source
    end

    # Modern directory listing helpers via eza (never clobbers user-defined functions)
    if type -q eza
        if not functions -q ll
            function ll --wraps=eza --description "Long listing with git status (eza)"
                eza -lh --git --group-directories-first $argv
            end
        end
        if not functions -q la
            function la --wraps=eza --description "All files long listing (eza)"
                eza -lah --git --group-directories-first $argv
            end
        end
        if not functions -q lt
            function lt --wraps=eza --description "Tree view (eza)"
                eza --tree --level=3 --group-directories-first $argv
            end
        end
    end

    # Sakura fastfetch shortcut
    if type -q fastfetch; and test -f /etc/locezos/fastfetch.jsonc; and not functions -q ff
        function ff --wraps=fastfetch --description "LocezOS Sakura fastfetch"
            fastfetch -c /etc/locezos/fastfetch.jsonc $argv
        end
    end
end
