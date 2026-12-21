# Route gpg-agent pinentry between pinentry-qt (GUI) and pinentry-curses (TTY/SSH)
case "$-" in
    *i*)
        if [ -t 0 ]; then
            GPG_TTY="$(tty)"
            export GPG_TTY
            case "$GPG_TTY" in
                /dev/tty[0-9]*) PINENTRY_USER_DATA=curses ;;
                *)
                    if [ -n "${SSH_CONNECTION:-}${SSH_TTY:-}" ] || [ -z "${WAYLAND_DISPLAY:-}${DISPLAY:-}" ]; then
                        PINENTRY_USER_DATA=curses
                    else
                        PINENTRY_USER_DATA=gui
                    fi
                    ;;
            esac
            export PINENTRY_USER_DATA
            if command -v gpg-connect-agent >/dev/null 2>&1 && { [ -S "${XDG_RUNTIME_DIR:-}/gnupg/S.gpg-agent" ] || [ -S "$HOME/.gnupg/S.gpg-agent" ]; }; then
                gpg-connect-agent -q updatestartuptty /bye >/dev/null 2>&1
            fi
        fi
        ;;
esac
