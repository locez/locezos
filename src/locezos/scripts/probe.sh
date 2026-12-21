#!/bin/sh
# Probe remote OS, boot_id, hostname, arch, git availability, and SSH authorized_keys.

os_id=$(. /etc/os-release 2>/dev/null && printf '%s' "$ID")
boot_id=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null || true)
hn=$(hostname -s 2>/dev/null || hostname)
arch=$(uname -m)
has_git=$(command -v git >/dev/null 2>&1 && echo 1 || echo 0)
has_keys=$(test -s "$HOME/.ssh/authorized_keys" && echo 1 || echo 0)

printf 'ID=%s\nBOOT_ID=%s\nHOSTNAME=%s\nARCH=%s\nHAS_GIT=%s\nHAS_KEYS=%s\n' \
    "$os_id" "$boot_id" "$hn" "$arch" "$has_git" "$has_keys"
