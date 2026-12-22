# LocezOS cross-shell environment defaults (POSIX sh: Bash, Zsh, Dash, login shells)
# Respects user overrides; set LOCEZOS_NO_SHELL_INIT=1 to opt out completely.
if [ -z "${LOCEZOS_NO_SHELL_INIT:-}" ]; then
    if [ -z "${EDITOR:-}" ]; then
        if command -v hx >/dev/null 2>&1; then
            export EDITOR=hx
        elif command -v vim >/dev/null 2>&1; then
            export EDITOR=vim
        fi
    fi
    [ -z "${VISUAL:-}" ] && [ -n "${EDITOR:-}" ] && export VISUAL="$EDITOR"
    [ -z "${PAGER:-}" ] && export PAGER="less -FRX"

    if [ -z "${MANPAGER:-}" ] && command -v bat >/dev/null 2>&1; then
        export MANPAGER="sh -c 'col -bx | bat -l man -p'"
        export MANROFFOPT="-c"
    fi

    if [ -z "${GIT_PAGER:-}" ] && command -v delta >/dev/null 2>&1; then
        export GIT_PAGER=delta
    fi

    if [ -z "${FZF_DEFAULT_COMMAND:-}" ] && command -v fd >/dev/null 2>&1; then
        export FZF_DEFAULT_COMMAND="fd --type f --hidden --exclude .git"
        [ -z "${FZF_CTRL_T_COMMAND:-}" ] && export FZF_CTRL_T_COMMAND="$FZF_DEFAULT_COMMAND"
    fi

    if [ -z "${STARSHIP_CONFIG:-}" ] && [ ! -f "$HOME/.config/starship.toml" ] && [ -f /etc/locezos/starship.toml ]; then
        export STARSHIP_CONFIG=/etc/locezos/starship.toml
    fi
fi
