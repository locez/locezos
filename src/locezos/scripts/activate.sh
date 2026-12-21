#!/bin/sh
# Activate services, sysctl, sshd hardening, nftables, and fail2ban after weave.
# Args: $1=alias $2=host_name
set -eu

ALIAS=$1
HOST_NAME=$2

SUDO=""
[ "$(id -u)" -ne 0 ] && SUDO="sudo"

"$ALIAS" --host "$HOST_NAME" bloom services
$SUDO sysctl --system >/dev/null 2>&1 || true

if [ -f /etc/ssh/sshd_config.d/90-locezos-hardening.conf ] && [ -s "$HOME/.ssh/authorized_keys" ]; then
    $SUDO sshd -t && $SUDO systemctl reload sshd
fi

if [ -f /etc/nftables.conf ] && command -v nft >/dev/null 2>&1; then
    $SUDO nft -c -f /etc/nftables.conf && $SUDO systemctl restart nftables-load.service
fi

if systemctl list-unit-files fail2ban.service >/dev/null 2>&1 && systemctl is-enabled fail2ban.service >/dev/null 2>&1; then
    $SUDO systemctl restart fail2ban.service
fi

"$ALIAS" --host "$HOST_NAME" card
