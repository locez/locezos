#!/bin/sh
# Bootstrap LocezOS (and optional garden repo) on a remote Gentoo host.
# Args: $1=repo_url $2=alias $3=garden_url (or empty) $4=garden_dir_name (or empty)
set -eu

REPO_URL=$1
ALIAS=$2
GARDEN_URL=${3:-}
GARDEN_DIR_NAME=${4:-}

SUDO=""
[ "$(id -u)" -ne 0 ] && SUDO="sudo"

need_pkgs=""
command -v git >/dev/null 2>&1 || need_pkgs="$need_pkgs dev-vcs/git"
command -v tmux >/dev/null 2>&1 || need_pkgs="$need_pkgs app-misc/tmux"

if [ -n "$need_pkgs" ]; then
    [ -d /var/db/repos/gentoo/profiles ] || $SUDO emerge-webrsync
    [ -d /etc/portage/gnupg ] || (command -v getuto >/dev/null 2>&1 && $SUDO getuto) || true
    # shellcheck disable=SC2086
    $SUDO emerge --getbinpkg --ask=n $need_pkgs
fi

if [ -d "$HOME/locezos/.git" ]; then
    git -C "$HOME/locezos" pull --ff-only
else
    git clone "$REPO_URL" "$HOME/locezos"
fi
make -C "$HOME/locezos" install "NAME=$ALIAS"

if [ -n "$GARDEN_URL" ] && [ -n "$GARDEN_DIR_NAME" ]; then
    gdir="$HOME/$GARDEN_DIR_NAME"
    if [ -d "$gdir/.git" ]; then
        git -C "$gdir" pull --ff-only
    else
        git clone "$GARDEN_URL" "$gdir"
    fi
    mkdir -p "$HOME/.config/locezos"
    printf '%s\n' "$gdir" > "$HOME/.config/locezos/garden"
    $SUDO mkdir -p /etc/locezos
    printf '%s\n' "$gdir" | $SUDO tee /etc/locezos/garden >/dev/null
fi
