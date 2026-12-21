#!/bin/sh
# Stage a Gentoo (systemd) reinstall via bin456789/reinstall.
# Args: $1=reinstall_url $2=username $3=hostname $4=ssh_pubkey $5=ssh_port
set -eu

REINSTALL_URL=$1
USERNAME=$2
HOST_NAME=$3
SSH_PUBKEY=$4
SSH_PORT=$5

SUDO=""
[ "$(id -u)" -ne 0 ] && SUDO="sudo"

curl -fsSL "$REINSTALL_URL" -o /tmp/reinstall.sh
$SUDO bash /tmp/reinstall.sh gentoo \
    --username "$USERNAME" \
    --hostname "$HOST_NAME" \
    --ssh-key "$SSH_PUBKEY" \
    --ssh-port "$SSH_PORT"
