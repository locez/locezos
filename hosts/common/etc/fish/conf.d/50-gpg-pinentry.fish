# Route gpg-agent pinentry between pinentry-qt (GUI) and pinentry-curses (TTY/SSH)
if status is-interactive; and test -t 0
    set -gx GPG_TTY (tty)
    if set -q SSH_CONNECTION; or set -q SSH_TTY; or string match -q '/dev/tty[0-9]*' "$GPG_TTY"; or begin; not set -q WAYLAND_DISPLAY; and not set -q DISPLAY; end
        set -gx PINENTRY_USER_DATA curses
    else
        set -gx PINENTRY_USER_DATA gui
    end

    function __gpg_pinentry_sync
        if command -q gpg-connect-agent; and begin; test -S "$XDG_RUNTIME_DIR/gnupg/S.gpg-agent"; or test -S "$HOME/.gnupg/S.gpg-agent"; end
            gpg-connect-agent -q updatestartuptty /bye >/dev/null 2>&1
        end
    end

    __gpg_pinentry_sync

    function __gpg_pinentry_preexec --on-event fish_preexec
        if string match -qr '^(ssh|scp|sftp|rsync|mosh|tsshd|git|gpg)\b' -- "$argv[1]"
            __gpg_pinentry_sync
        end
    end
end
