#!/bin/sh
# Manage a resumable remote tmux session for `locezos weave`.
# Modes:
#   start <alias> <host_name> [yes_flag]  -> start detached session if not running (exit 127 if no tmux)
#   wait                                  -> stream log until session exits, exit with weave rc
#   check                                 -> exit 75 if still running, else exit with weave rc
set -eu

MODE=$1
SESSION="locezos-deploy"
STATE_DIR="${XDG_RUNTIME_DIR:-${TMPDIR:-/tmp}}/locezos-weave-$(id -u)"
RC_FILE="$STATE_DIR/rc"
LOG_FILE="$STATE_DIR/log"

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
        mkdir -p "$STATE_DIR"
        chmod 700 "$STATE_DIR"
        rm -f "$RC_FILE" "$LOG_FILE"
        printf '%s\n' "$ALIAS" > "$STATE_DIR/alias"
        printf '%s\n' "$HOST_NAME" > "$STATE_DIR/host"
        printf '%s\n' "$YES_FLAG" > "$STATE_DIR/yes"
        RUNNER=$(mktemp "$STATE_DIR/runner.XXXXXX")
        cat > "$RUNNER" <<'EOF'
#!/bin/sh
STATE_DIR=$(dirname "$0")
IFS= read -r ALIAS < "$STATE_DIR/alias" || ALIAS=""
IFS= read -r HOST_NAME < "$STATE_DIR/host" || HOST_NAME=""
IFS= read -r YES_FLAG < "$STATE_DIR/yes" || YES_FLAG=""
if [ "$YES_FLAG" = "--yes" ]; then
    "$ALIAS" --host "$HOST_NAME" weave --sync --yes
else
    "$ALIAS" --host "$HOST_NAME" weave --sync
fi
rc=$?
printf '%s\n' "$rc" > "$STATE_DIR/rc"
rm -f "$0"
exit "$rc"
EOF
        chmod 700 "$RUNNER"
        tmux new-session -d -s "$SESSION" "$RUNNER"
        q_log=$(printf '%s' "$LOG_FILE" | sed "s/'/'\\\\''/g")
        tmux pipe-pane -t "$SESSION" "cat >> '$q_log'" 2>/dev/null || true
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
