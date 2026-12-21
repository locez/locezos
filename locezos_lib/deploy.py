"""Remote SSH deployment & Gentoo reinstall orchestrator (locezos deploy)."""

from __future__ import annotations

import argparse
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

from . import config, system, ui


def detect_local_ssh_pubkey(spec: str | None) -> str | None:
    if spec:
        p = Path(spec).expanduser()
        if p.is_file():
            for line in p.read_text(errors="replace").splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    return line
            return None
        return spec.strip() or None
    cp = system.run(["ssh-add", "-L"], check=False, capture=True)
    if cp.returncode == 0:
        for line in cp.stdout.splitlines():
            line = line.strip()
            if line.startswith(("ssh-", "ecdsa-", "sk-")):
                return line
    for cand in ("id_ed25519.pub", "id_rsa.pub"):
        p = Path.home() / ".ssh" / cand
        if p.is_file():
            for line in p.read_text(errors="replace").splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    return line
    return None


def default_git_https_url(repo_dir: Path, fallback: str | None = None) -> str | None:
    cp = system.run(["git", "-C", str(repo_dir), "remote", "get-url", "origin"], check=False, capture=True)
    url = cp.stdout.strip()
    if url.startswith("git@github.com:"):
        return "https://github.com/" + url.removeprefix("git@github.com:")
    if url.startswith(("https://", "http://")):
        return url
    return fallback


def ssh_target_host(target: str) -> str:
    return target.split("@", 1)[-1]


def ssh_target_user(target: str) -> str:
    return target.split("@", 1)[0] if "@" in target else "root"


def ssh_opts(port: int, *, accept_new: bool = False, ephemeral: bool = False, tty: bool = False) -> list[str]:
    opts = [
        "-o", "ConnectTimeout=10",
        "-o", "ServerAliveInterval=30",
        "-o", "ServerAliveCountMax=6",
        "-p", str(port),
    ]
    if not tty:
        opts.extend(["-o", "BatchMode=yes"])
    else:
        opts.append("-t")
    if ephemeral:
        opts.extend(["-o", "UserKnownHostsFile=/dev/null", "-o", "StrictHostKeyChecking=no", "-o", "LogLevel=ERROR"])
    elif accept_new:
        opts.extend(["-o", "StrictHostKeyChecking=accept-new"])
    return opts


def build_tmux_weave_script(weave_cmd: str, *, attach: bool) -> str:
    """Wrap a long-running remote weave command in a resumable tmux session."""
    session = "locezos-deploy"
    rc_file = "/tmp/locezos-weave.rc"
    log_file = "/tmp/locezos-weave.log"
    inner = f"{weave_cmd}; rc=$?; printf '%s\\n' \"$rc\" > {rc_file}; exit $rc"
    q_inner = shlex.quote(f"sh -c {shlex.quote(inner)}")

    if attach:
        wait_block = (
            f"tmux attach -t {session} || true; "
            f"if tmux has-session -t {session} 2>/dev/null; then "
            f"  echo 'Weave detached — still running remotely in tmux session {session}'; "
            f"  exit 75; "
            f"fi; "
        )
    else:
        wait_block = (
            f"seen=0; "
            f"while tmux has-session -t {session} 2>/dev/null; do "
            f"  if [ -f {log_file} ]; then "
            f"    total=$(wc -l < {log_file}); "
            f"    if [ \"$total\" -gt \"$seen\" ]; then "
            f"      sed -n \"$((seen + 1)),${{total}}p\" {log_file}; "
            f"      seen=$total; "
            f"    fi; "
            f"  fi; "
            f"  sleep 3; "
            f"done; "
            f"if [ -f {log_file} ]; then "
            f"  total=$(wc -l < {log_file}); "
            f"  [ \"$total\" -gt \"$seen\" ] && sed -n \"$((seen + 1)),${{total}}p\" {log_file}; "
            f"fi; "
        )

    return (
        f"if ! command -v tmux >/dev/null 2>&1; then {weave_cmd}; exit $?; fi; "
        f"if tmux has-session -t {session} 2>/dev/null; then "
        f"  echo 'Reattaching to running remote tmux session: {session}'; "
        f"else "
        f"  rm -f {rc_file} {log_file}; "
        f"  tmux new-session -d -s {session} {q_inner}; "
        f"  tmux pipe-pane -t {session} 'cat >> {log_file}' 2>/dev/null || true; "
        f"fi; "
        f"{wait_block}"
        f"rc=$(cat {rc_file} 2>/dev/null || echo 1); exit \"$rc\""
    )


def ssh_run_sh(
    target: str,
    port: int,
    script: str,
    *,
    accept_new: bool = False,
    ephemeral: bool = False,
    tty: bool = False,
    check: bool = True,
    capture: bool = False,
) -> subprocess.CompletedProcess:
    return system.run(
        ["ssh", *ssh_opts(port, accept_new=accept_new, ephemeral=ephemeral, tty=tty), target, f"sh -c {shlex.quote(script)}"],
        check=check,
        capture=capture,
    )


def probe_remote(target: str, port: int, *, accept_new: bool = False, ephemeral: bool = False) -> dict[str, str] | None:
    script = (
        'os_id=$(. /etc/os-release 2>/dev/null && printf "%s" "$ID"); '
        'boot_id=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null || true); '
        'printf "ID=%s\\nBOOT_ID=%s\\nHOSTNAME=%s\\nARCH=%s\\nHAS_GIT=%s\\nHAS_KEYS=%s\\n" '
        '"$os_id" "$boot_id" "$(hostname -s 2>/dev/null || hostname)" "$(uname -m)" '
        '"$(command -v git >/dev/null 2>&1 && echo 1 || echo 0)" '
        '"$(test -s ~/.ssh/authorized_keys && echo 1 || echo 0)"'
    )
    cp = ssh_run_sh(target, port, script, accept_new=accept_new, ephemeral=ephemeral, check=False, capture=True)
    if cp.returncode != 0:
        return None
    data: dict[str, str] = {}
    for line in cp.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            data[k.strip()] = v.strip()
    return data if "ARCH" in data else None


def cmd_deploy(args: argparse.Namespace) -> None:
    target = args.target
    ssh_host = ssh_target_host(target)
    ui.banner(f"✿ {config.BRAND} · Deploy ✦ target: {target}{' [preview]' if args.dry_run else ''}")

    ui.heading("Probing remote host")
    remote = probe_remote(target, args.ssh_port, accept_new=True)
    if not remote:
        ui.die(f"cannot reach '{target}' over SSH (port {args.ssh_port})")

    remote_id = remote.get("ID") or "unknown"
    remote_arch = remote.get("ARCH") or "unknown"
    remote_hn = remote.get("HOSTNAME") or ssh_host.split(".")[0]
    host_name = args.name_host or (remote_hn if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", remote_hn) else ssh_host.split(".")[0])
    alias = args.alias or config.PROG
    repo_url = args.repo_url or default_git_https_url(config.REPO_ROOT, "https://github.com/locez/locezos.git")
    garden_url = args.garden_url or (default_git_https_url(config.GARDEN_ROOT) if config.is_split_garden() else None)
    garden_dir_name = (
        config.GARDEN_ROOT.name
        if config.is_split_garden()
        else (Path(garden_url.rstrip("/")).stem if garden_url else None)
    )
    remote_garden_dir = f"~/{garden_dir_name}" if garden_dir_name else "~/locezos"
    need_reinstall = args.reinstall or (remote_id != "gentoo")

    ui.ok(f"Connected: OS={remote_id} · arch={remote_arch} · hostname={remote_hn} · host_config={host_name}")

    pubkey = detect_local_ssh_pubkey(args.ssh_key)
    if need_reinstall and not pubkey:
        ui.die("reinstall requires an SSH public key (pass --ssh-key or load a key in ssh-agent)")
    if remote.get("HAS_KEYS") != "1" and not need_reinstall and not pubkey:
        ui.warn("Remote ~/.ssh/authorized_keys is empty; ensure key auth works before enabling SSH password hardening")

    local_host_exists = (config.GARDEN_ROOT / "hosts" / host_name).is_dir() and (config.GARDEN_ROOT / "profiles" / "hosts" / host_name).is_dir()

    if args.dry_run:
        ui.heading("Deployment plan")
        if need_reinstall:
            ui.warn(f"[REINSTALL] Wipe & install Gentoo (systemd) via bin456789/reinstall ({config.REINSTALL_URLS[args.binhost]})")
            ui.info(f"  --username {ssh_target_user(target)} --hostname {host_name} --ssh-port {args.ssh_port} --ssh-key {pubkey[:48]}...")
        else:
            ui.ok("Remote is already Gentoo — skipping reinstall (in-place deployment)")
        ui.info(f"Repo URL: {repo_url} -> ~/locezos (CLI alias: {alias})")
        if garden_url:
            ui.info(f"Garden URL: {garden_url} -> {remote_garden_dir}")
        if local_host_exists:
            ui.ok(f"Using existing local host config: {config.rel_display(config.GARDEN_ROOT / 'hosts' / host_name)}")
        else:
            ui.info(f"Will scaffold host on target: {alias} init {host_name} --preset {args.preset} --binhost {args.binhost}")
        ui.info(f"Will run: {alias} --host {host_name} bloom portage && bloom etc"
                + ("" if args.skip_weave else " && weave --sync")
                + " && bloom services && card")
        print()
        print(ui.paint("gold", f"✧ Preview ready — run '{config.PROG} deploy {target}' to deploy! ✧"))
        return

    accept_new = False
    if need_reinstall:
        if not args.yes:
            print()
            print(ui.paint("coral", f"⚠  WARNING: This will WIPE ALL DISKS on {target} ({remote_id}) and reinstall Gentoo!"))
            confirm = input(f"Type '{host_name}' to confirm full reinstall: ").strip()
            if confirm != host_name:
                ui.die("aborted by user")

        ui.heading("Installing Gentoo (systemd) via bin456789/reinstall")
        reinstall_url = config.REINSTALL_URLS[args.binhost]
        reinstall_args = [
            "bash", "/tmp/reinstall.sh", "gentoo",
            "--username", ssh_target_user(target),
            "--hostname", host_name,
            "--ssh-key", pubkey,
            "--ssh-port", str(args.ssh_port),
        ]
        reinstall_cmd = (
            'set -eu; SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"; '
            f"curl -fsSL {shlex.quote(reinstall_url)} -o /tmp/reinstall.sh; "
            f"$SUDO {' '.join(shlex.quote(a) for a in reinstall_args)}"
        )
        ssh_run_sh(target, args.ssh_port, reinstall_cmd)
        ssh_run_sh(
            target, args.ssh_port,
            'SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"; nohup sh -c "sleep 2; $SUDO reboot" >/dev/null 2>&1 &',
            check=False,
        )
        ui.ok("Reinstall staged — remote is rebooting into Gentoo installer")

        old_boot_id = remote.get("BOOT_ID") or ""
        ui.heading("Waiting for remote Gentoo to come online (up to 30 min)")
        time.sleep(20)
        deadline = time.monotonic() + 1800
        seen_installer = False
        while time.monotonic() < deadline:
            probed = probe_remote(target, args.ssh_port, ephemeral=True)
            if probed:
                pid = probed.get("ID") or ""
                if pid == "gentoo" and (not old_boot_id or probed.get("BOOT_ID") != old_boot_id):
                    remote = probed
                    ui.ok(f"Remote is online with fresh Gentoo ({probed.get('ARCH')})!")
                    break
                if pid != "gentoo" and not seen_installer:
                    seen_installer = True
                    ui.info(f"Remote is in RAM installer ({pid or 'live'}) — installing Gentoo...")
            time.sleep(10)
        else:
            ui.die("timed out waiting for Gentoo to come online after reinstall")

        system.run(["ssh-keygen", "-R", ssh_host], check=False, capture=True)
        if args.ssh_port != 22:
            system.run(["ssh-keygen", "-R", f"[{ssh_host}]:{args.ssh_port}"], check=False, capture=True)
        accept_new = True

    ui.heading(f"Bootstrapping LocezOS on {target} (alias={alias})")
    garden_bootstrap = ""
    if garden_url and garden_dir_name:
        gdir = f'"$HOME/"{shlex.quote(garden_dir_name)}'
        garden_bootstrap = (
            f"if [ -d {gdir}/.git ]; then git -C {gdir} pull --ff-only; "
            f"else git clone {shlex.quote(garden_url)} {gdir}; fi; "
            f"mkdir -p \"$HOME/.config/locezos\"; printf '%s\\n' {gdir} > \"$HOME/.config/locezos/garden\"; "
            f"$SUDO mkdir -p /etc/locezos; printf '%s\\n' {gdir} | $SUDO tee /etc/locezos/garden >/dev/null; "
        )
    bootstrap_sh = (
        'set -eu; SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"; '
        'need_pkgs=""; '
        'command -v git >/dev/null 2>&1 || need_pkgs="$need_pkgs dev-vcs/git"; '
        'command -v tmux >/dev/null 2>&1 || need_pkgs="$need_pkgs app-misc/tmux"; '
        'if [ -n "$need_pkgs" ]; then '
        "  [ -d /var/db/repos/gentoo/profiles ] || $SUDO emerge-webrsync; "
        "  [ -d /etc/portage/gnupg ] || (command -v getuto >/dev/null 2>&1 && $SUDO getuto) || true; "
        "  $SUDO emerge --getbinpkg --ask=n $need_pkgs; "
        "fi; "
        f"if [ -d ~/locezos/.git ]; then git -C ~/locezos pull --ff-only; "
        f"else git clone {shlex.quote(repo_url)} ~/locezos; fi; "
        f"make -C ~/locezos install NAME={shlex.quote(alias)}; "
        f"{garden_bootstrap}"
    )
    ssh_run_sh(target, args.ssh_port, bootstrap_sh, accept_new=accept_new)

    if local_host_exists:
        ui.heading(f"Syncing local host definition ({host_name}) to remote {remote_garden_dir}")
        ssh_rsh = f"ssh {' '.join(ssh_opts(args.ssh_port, accept_new=accept_new))}"
        system.run([
            "rsync", "-az", "-e", ssh_rsh,
            str(config.GARDEN_ROOT / "hosts" / host_name), f"{target}:{remote_garden_dir}/hosts/",
        ])
        system.run([
            "rsync", "-az", "-e", ssh_rsh,
            str(config.GARDEN_ROOT / "profiles" / "hosts" / host_name), f"{target}:{remote_garden_dir}/profiles/hosts/",
        ])
        system.run([
            "rsync", "-az", "-e", ssh_rsh,
            str(config.GARDEN_ROOT / "profiles" / "profiles.desc"), f"{target}:{remote_garden_dir}/profiles/profiles.desc",
        ])
    else:
        ui.heading(f"Scaffolding host '{host_name}' on remote")
        init_cmd = [
            alias, "init", host_name,
            "--preset", args.preset,
            "--binhost", args.binhost,
            "--ssh-port", str(args.ssh_port),
            "--force",
        ]
        if args.mixins:
            init_cmd.extend(["--mixins", args.mixins])
        if args.no_binpkg:
            init_cmd.append("--no-binpkg")
        ssh_run_sh(target, args.ssh_port, " ".join(shlex.quote(a) for a in init_cmd), accept_new=accept_new)

    ui.heading(f"Blooming & weaving {host_name} on {target}")
    q_alias = shlex.quote(alias)
    q_host = shlex.quote(host_name)
    ssh_run_sh(
        target, args.ssh_port,
        f"{q_alias} --host {q_host} bloom portage && {q_alias} --host {q_host} bloom etc",
        accept_new=accept_new,
    )
    if not args.skip_weave:
        weave_yes = " --yes" if args.yes else ""
        weave_cmd = f"{q_alias} --host {q_host} weave --sync{weave_yes}"
        use_attach = sys.stdin.isatty() and sys.stdout.isatty()
        ui.info(f"Running remote weave inside resumable tmux session 'locezos-deploy' (safe across SSH drops)")
        cp = ssh_run_sh(
            target, args.ssh_port,
            build_tmux_weave_script(weave_cmd, attach=use_attach),
            accept_new=accept_new,
            tty=use_attach,
            check=False,
        )
        if cp.returncode in (75, 255):
            reason = "SSH connection dropped" if cp.returncode == 255 else "Detached from tmux"
            ui.warn(f"{reason} — remote weave continues safely inside tmux session 'locezos-deploy' on {target}")
            ui.info(f"Reattach with: ssh -t -p {args.ssh_port} {target} tmux attach -t locezos-deploy")
            ui.info(f"Or re-run '{config.PROG} deploy {target}' later to resume & activate services")
            sys.exit(cp.returncode if cp.returncode == 255 else 0)
        if cp.returncode != 0:
            ui.die(f"remote weave failed (exit {cp.returncode}; inspect /tmp/locezos-weave.log on {target})", cp.returncode)

    activate_sh = (
        'set -eu; SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"; '
        f"{q_alias} --host {q_host} bloom services; "
        "$SUDO sysctl --system >/dev/null 2>&1 || true; "
        "if [ -f /etc/ssh/sshd_config.d/90-locezos-hardening.conf ] && [ -s ~/.ssh/authorized_keys ]; then "
        "  $SUDO sshd -t && $SUDO systemctl reload sshd; "
        "fi; "
        "if [ -f /etc/nftables.conf ] && command -v nft >/dev/null 2>&1; then "
        "  $SUDO nft -c -f /etc/nftables.conf && $SUDO systemctl restart nftables-load.service; "
        "fi; "
        "if systemctl list-unit-files fail2ban.service >/dev/null 2>&1 && systemctl is-enabled fail2ban.service >/dev/null 2>&1; then "
        "  $SUDO systemctl restart fail2ban.service; "
        "fi; "
        f"{q_alias} --host {q_host} card"
    )
    ssh_run_sh(target, args.ssh_port, activate_sh, accept_new=accept_new)
    print()
    print(ui.paint("sakura", f"🌸 ✦ Deployment complete! {host_name} ({target}) has bloomed! ✦"))
