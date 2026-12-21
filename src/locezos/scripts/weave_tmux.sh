#!/bin/sh
# Manage a resumable remote tmux session for `locezos weave`.
# Modes:
#   start <alias> <host_name> [yes_flag]  -> start detached session if not running (exit 127 if no tmux)
#   wait                                  -> stream log until session exits, exit with weave rc
#   check                                 -> exit 75 if still running, else exit with weave rc
set -eu

MODE=$1
SESSION="locezos-deploy"
RC_FILE="/tmp/locezos-weave.rc"
LOG_FILE="/tmp/locezos-weave.log"
RUNNER="/tmp/locezos-weave-runner.sh"

if ! command -v tmux >/dev/null 2>&1; then
    exit 127
fi

case "$MODE" in
    start)
        ALIAS=$2
        HOST_NAME=$3
        YES_FLAG=${4:-}
        if tmux has-session -t "$SESSION" 2>/dev/null; then
            echo "Reattaching to running remote tmux session: $SESSION"
            exit 0
        fi
        rm -f "$RC_FILE" "$LOG_FILE"
        cat > "$RUNNER" <<EOF
#!/bin/sh
"$ALIAS" --host "$HOST_NAME" weave --sync $YES_FLAG
rc=\$?
printf '%s\n' "\$rc" > "$RC_FILE"
exit "\$rc"
EOF
        chmod 700 "$RUNNER"
        tmux new-session -d -s "$SESSION" "$RUNNER"
        tmux pipe-pane -t "$SESSION" "cat >> $LOG_FILE" 2>/dev/null || true
        ;;
    wait)
        seen=0
        while tmux has-session -t "$SESSION" 2>/dev/null; do
            if [ -f "$LOG_FILE" ]; then
                total=$(wc -l < "$LOG_FILE")
                if [ "$total" -gt "$seen" ]; then
                    sed -n "$((seen + 1)),${total}p" "$LOG_FILE"
                    seen=$total
                fi
            fi
            sleep 3
        done
        if [ -f "$LOG_FILE" ]; then
            total=$(wc -l < "$LOG_FILE")
            [ "$total" -gt "$seen" ] && sed -n "$((seen + 1)),${total}p" "$LOG_FILE"
        fi
        rc=$(cat "$RC_FILE" 2>/dev/null || echo 1)
        exit "$rc"
        ;;
    check)
        if tmux has-session -t "$SESSION" 2>/dev/null; then
            exit 75
        fi
        rc=$(cat "$RC_FILE" 2>/dev/null || echo 1)
        exit "$rc"
        ;;
    *)
        echo "Unknown mode: $MODE" >&2
        exit 2
        ;;
esac
