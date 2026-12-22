#!/bin/sh
# LocezOS bare-metal / LiveCD / Stage3 & remote Gentoo bootstrapper (strict POSIX sh).
set -eu

LOCEZOS_URL="https://github.com/locez/locezos.git"
GARDEN_URL=""
HOST_NAME=""
PRESET="server"
INSTALL_DIR="${HOME:-/root}/locezos"
DRY_RUN=0
NO_WEAVE=0

usage() {
    cat <<'EOF'
Usage: bootstrap.sh [--garden <url>] [--host <name>] [--preset <name>]
                    [--locezos-url <url>] [--dir <path>] [--dry-run] [--no-weave] [-h|--help]
EOF
}

die() { printf 'error: %s\n' "$1" >&2; exit 1; }
say() { printf '==> %s\n' "$1"; }

valid_name() {
    case "$1" in
        ""|common|.|..|*..*|*/*) return 1 ;;
        [!abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789]*) return 1 ;;
        *[!abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-]*) return 1 ;;
    esac
    return 0
}

run_cmd() {
    if [ "$DRY_RUN" -eq 1 ]; then
        printf '[dry-run]'
        for arg in "$@"; do printf ' %s' "$arg"; done
        printf '\n'
        return 0
    fi
    "$@"
}

run_root() { if [ "$(id -u)" -eq 0 ]; then run_cmd "$@"; else run_cmd sudo "$@"; fi; }

ensure_pkgs() {
    n=$#
    while [ "$n" -gt 0 ]; do
        pair="$1"; shift; n=$((n - 1))
        command -v "${pair%%:*}" >/dev/null 2>&1 || set -- "$@" "${pair#*:}"
    done
    [ $# -gt 0 ] || return 0
    [ -d /var/db/repos/gentoo/profiles ] || run_root emerge-webrsync
    if [ ! -d /etc/portage/gnupg ] && command -v getuto >/dev/null 2>&1; then
        run_root getuto || true
    fi
    run_root emerge --getbinpkg --ask=n "$@"
}

clone_or_pull() {
    if [ -d "$2/.git" ]; then run_cmd git -C "$2" pull --ff-only; else run_cmd git clone -- "$1" "$2"; fi
}

link_garden_files() {
    cfg_dir="${HOME:-/root}/.config/locezos"
    run_cmd mkdir -p "$cfg_dir"
    if [ "$DRY_RUN" -eq 1 ]; then printf '[dry-run] write %s/garden -> %s\n' "$cfg_dir" "$1"; return 0; fi
    printf '%s\n' "$1" > "$cfg_dir/garden"
    run_root mkdir -p /etc/locezos
    printf '%s\n' "$1" | run_root tee /etc/locezos/garden >/dev/null
}

# Backward-compatible mode for `locezos garden deploy`: <repo_url> <alias> [garden_url] [garden_dir_name]
if [ $# -ge 2 ] && [ $# -le 4 ]; then
    case "$1" in -*) ;; *) case "$2" in -*) ;; *)
        valid_name "$2" || die "invalid CLI alias: $2"
        ensure_pkgs git:dev-vcs/git tmux:app-misc/tmux
        clone_or_pull "$1" "$INSTALL_DIR"
        run_cmd make -C "$INSTALL_DIR" install "NAME=$2"
        if [ -n "${3:-}" ] && [ -n "${4:-}" ]; then
            valid_name "$4" || die "invalid garden dir name: $4"
            clone_or_pull "$3" "${HOME:-/root}/$4"
            link_garden_files "${HOME:-/root}/$4"
        fi
        exit 0
    ;; esac ;; esac
fi

while [ $# -gt 0 ]; do
    case "$1" in
        --garden)      [ $# -ge 2 ] || die "--garden requires a URL"; GARDEN_URL="$2"; shift 2 ;;
        --host)        [ $# -ge 2 ] || die "--host requires a name"; HOST_NAME="$2"; shift 2 ;;
        --preset)      [ $# -ge 2 ] || die "--preset requires a name"; PRESET="$2"; shift 2 ;;
        --locezos-url) [ $# -ge 2 ] || die "--locezos-url requires a URL"; LOCEZOS_URL="$2"; shift 2 ;;
        --dir)         [ $# -ge 2 ] || die "--dir requires a path"; INSTALL_DIR="$2"; shift 2 ;;
        --dry-run)     DRY_RUN=1; shift ;;
        --no-weave)    NO_WEAVE=1; shift ;;
        -h|--help)     usage; exit 0 ;;
        *)             die "unknown argument: $1 (run with --help)" ;;
    esac
done

[ -n "$HOST_NAME" ] || HOST_NAME="$(uname -n)"
valid_name "$HOST_NAME" || die "invalid --host '$HOST_NAME' (expected ^[a-zA-Z0-9][a-zA-Z0-9._-]*$, not 'common')"
valid_name "$PRESET" || die "invalid --preset '$PRESET'"
case "$LOCEZOS_URL" in ""|-*) die "invalid --locezos-url '$LOCEZOS_URL'" ;; esac
case "$GARDEN_URL" in -*) die "invalid --garden '$GARDEN_URL'" ;; esac
[ -n "$INSTALL_DIR" ] || die "--dir must not be empty"

say "Bootstrapping LocezOS (host=$HOST_NAME, preset=$PRESET, dir=$INSTALL_DIR)"
ensure_pkgs git:dev-vcs/git python3:dev-lang/python
clone_or_pull "$LOCEZOS_URL" "$INSTALL_DIR"

LOCEZOS_BIN="$INSTALL_DIR/bin/locezos"
if command -v make >/dev/null 2>&1; then
    run_cmd make -C "$INSTALL_DIR" install
else
    run_root mkdir -p /usr/local/bin
    run_root ln -sfn "$LOCEZOS_BIN" /usr/local/bin/locezos
fi

GARDEN_ROOT="$INSTALL_DIR"
if [ -n "$GARDEN_URL" ]; then
    base="${GARDEN_URL%/}"; base="${base##*/}"; base="${base%.git}"
    valid_name "$base" || die "cannot derive valid garden name from URL: $GARDEN_URL"
    GARDEN_ROOT="$(dirname "$INSTALL_DIR")/$base"
    clone_or_pull "$GARDEN_URL" "$GARDEN_ROOT"
    if [ "$DRY_RUN" -eq 1 ] || [ -x "$LOCEZOS_BIN" ]; then
        run_cmd "$LOCEZOS_BIN" garden link "$GARDEN_ROOT"
    else
        link_garden_files "$GARDEN_ROOT"
    fi
fi

[ -d "$GARDEN_ROOT/hosts/$HOST_NAME" ] || run_cmd "$LOCEZOS_BIN" --garden "$GARDEN_ROOT" seed host "$HOST_NAME" --preset "$PRESET" --probe
if [ "$NO_WEAVE" -eq 0 ]; then
    run_cmd "$LOCEZOS_BIN" --garden "$GARDEN_ROOT" --host "$HOST_NAME" weave --bloom
else
    say "Skipping weave (--no-weave)"
fi
