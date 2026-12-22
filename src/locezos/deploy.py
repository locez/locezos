"""Remote SSH deployment & Gentoo reinstall orchestrator driven by src/locezos/scripts/*.sh."""

from __future__ import annotations

import argparse
import shlex
import subprocess
import sys
import time
from pathlib import Path

from . import config, grimoire, system, ui
from .context import Context

def detect_local_ssh_pubkey(spec: str | None) -> str | None:
    if spec:
        p = Path(spec).expanduser()
        return (entries[0] if (entries := config.read_entries(p)) else None) if p.is_file() else (spec.strip() or None)
    if (cp := system.run(["ssh-add", "-L"], check=False, capture=True)).returncode == 0:
        if hit := next((s for ln in cp.stdout.splitlines() if (s := ln.strip()).startswith(("ssh-", "ecdsa-", "sk-"))), None):
            return hit
    return next((e[0] for c in ("id_ed25519.pub", "id_rsa.pub") if (e := config.read_entries(Path.home() / ".ssh" / c))), None)

def default_git_https_url(repo_dir: Path, fallback: str | None = None) -> str | None:
    url = (system.git_out(repo_dir, "remote", "get-url", "origin") or "").strip()
    return ("https://github.com/" + url.removeprefix("git@github.com:")) if url.startswith("git@github.com:") else (url if url.startswith(("https://", "http://")) else fallback)
def ssh_target_host(target: str) -> str:
    return target.split("@", 1)[-1]
def ssh_target_user(target: str) -> str:
    return target.split("@", 1)[0] if "@" in target else "root"
def ssh_opts(port: int, *, accept_new: bool = False, ephemeral: bool = False, tty: bool = False) -> list[str]:
    extra = ["-o", "UserKnownHostsFile=/dev/null", "-o", "StrictHostKeyChecking=no", "-o", "LogLevel=ERROR"] if ephemeral else (["-o", "StrictHostKeyChecking=accept-new"] if accept_new else [])
    return ["-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=6", "-p", str(port), *(["-t"] if tty else ["-o", "BatchMode=yes"]), *extra]
def ssh_run_script(target: str, port: int, script_name: str, script_args: list[str] | None = None, *, accept_new: bool = False, ephemeral: bool = False, check: bool = True, capture: bool = False) -> subprocess.CompletedProcess:
    args_str = " ".join(shlex.quote(a) for a in (script_args or []))
    return system.run(["ssh", *ssh_opts(port, accept_new=accept_new, ephemeral=ephemeral), "--", target, f"sh -s -- {args_str}" if args_str else "sh -s"], stdin_text=system.load_script(script_name), check=check, capture=capture)
def ssh_run_cmd(target: str, port: int, argv: list[str], *, accept_new: bool = False, tty: bool = False, check: bool = True) -> subprocess.CompletedProcess:
    return system.run(["ssh", *ssh_opts(port, accept_new=accept_new, tty=tty), "--", target, " ".join(shlex.quote(a) for a in argv)], check=check)
def probe_remote(target: str, port: int, *, accept_new: bool = False, ephemeral: bool = False) -> dict[str, str] | None:
    cp = ssh_run_script(target, port, "probe.sh", accept_new=accept_new, ephemeral=ephemeral, check=False, capture=True)
    data = {k.strip(): v.strip() for ln in cp.stdout.splitlines() if "=" in ln for k, v in (ln.split("=", 1),)} if cp.returncode == 0 else {}
    return data if "ARCH" in data else None
def _resolve_deploy_target(ctx: Context, args: argparse.Namespace) -> tuple[str, int, str | None, str | None]:
    raw, hosts_tbl = args.target, system.load_toml(ctx.garden_root / "garden.toml").get("hosts")
    if isinstance(hosts_tbl, dict) and isinstance(cfg := hosts_tbl.get(raw), dict):
        port = system.parse_port(cfg["port"], f"port for host '{raw}' in garden.toml") if (args.ssh_port == 22 and "port" in cfg) else args.ssh_port
        return str(cfg.get("ssh") or raw), port, (args.name_host or raw), (args.alias or (str(cfg["alias"]) if "alias" in cfg else None))
    return raw, args.ssh_port, args.name_host, args.alias
def _rsync_host_paths(ctx: Context, target: str, port: int, host_name: str, remote_rel_dir: str, *, push: bool, accept_new: bool) -> None:
    ssh_rsh = " ".join(["ssh", *(shlex.quote(o) for o in ssh_opts(port, accept_new=accept_new))])
    if not push:
        for d in ("hosts", "profiles/hosts"):
            (ctx.garden_root / d).mkdir(parents=True, exist_ok=True)
    for local_src, rem_path, local_dst, required in (
        (ctx.garden_root / "hosts" / host_name, f"{remote_rel_dir}/hosts/{'' if push else host_name}", ctx.garden_root / "hosts", True),
        (ctx.garden_root / "profiles/hosts" / host_name, f"{remote_rel_dir}/profiles/hosts/{'' if push else host_name}", ctx.garden_root / "profiles/hosts", False),
        (ctx.garden_root / "profiles/profiles.desc", f"{remote_rel_dir}/profiles/profiles.desc", ctx.garden_root / "profiles/profiles.desc", False),
    ):
        if push and not required and not local_src.exists():
            continue
        rem = f"{target}:{shlex.quote(rem_path)}"
        system.run(["rsync", "-az", "-e", ssh_rsh, "--", *((str(local_src), rem) if push else (rem, str(local_dst)))], check=push)

def _reinstall_and_wait(target: str, port: int, args: argparse.Namespace, *, host_name: str, remote_id: str, old_boot_id: str, pubkey: str) -> None:
    ssh_host = ssh_target_host(target)
    if not args.yes:
        print("\n" + ui.paint("coral", f"⚠  WARNING: This will WIPE ALL DISKS on {target} ({remote_id}) and reinstall Gentoo!"))
        if input(f"Type '{host_name}' to confirm full reinstall: ").strip() != host_name:
            ui.die("aborted by user")
    ui.heading("Installing Gentoo (systemd) via bin456789/reinstall")
    ssh_run_script(target, port, "reinstall.sh", [config.REINSTALL_URLS[args.binhost], ssh_target_user(target), host_name, pubkey, str(port)])
    ssh_run_cmd(target, port, ["sh", "-c", 'SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"; nohup sh -c "sleep 2; $SUDO reboot" >/dev/null 2>&1 &'], check=False)
    ui.ok("Reinstall staged — remote is rebooting into Gentoo installer")
    ui.heading("Waiting for remote Gentoo to come online (up to 30 min)")
    time.sleep(20)
    deadline, seen_inst = time.monotonic() + 1800, False
    while time.monotonic() < deadline:
        if probed := probe_remote(target, port, ephemeral=True):
            if (pid := probed.get("ID") or "") == "gentoo" and (not old_boot_id or probed.get("BOOT_ID") != old_boot_id):
                ui.ok(f"Remote is online with fresh Gentoo ({probed.get('ARCH')})!")
                break
            if pid != "gentoo" and not seen_inst:
                seen_inst = True
                ui.info(f"Remote is in RAM installer ({pid or 'live'}) — installing Gentoo...")
        time.sleep(10)
    else:
        ui.die("timed out waiting for Gentoo to come online after reinstall")
    for kh in (ssh_host, *([f"[{ssh_host}]:{port}"] if port != 22 else [])):
        system.run(["ssh-keygen", "-R", kh], check=False, capture=True)

def _run_remote_weave(ctx: Context, target: str, port: int, args: argparse.Namespace, *, alias: str, host_name: str, accept_new: bool) -> bool:
    def _warn_detached(prefix: str) -> None:
        ui.warn(f"{prefix} — remote weave continues safely inside tmux session 'locezos-deploy' on {target}")
        ui.info(f"Reattach: ssh -t -p {port} -- {shlex.quote(target)} tmux attach -t locezos-deploy  |  or re-run '{ctx.prog} garden deploy {target}'")
    ui.info("Running remote weave inside resumable tmux session 'locezos-deploy' (safe across SSH drops)")
    start_cp = ssh_run_script(target, port, "weave_tmux.sh", ["start", alias, host_name, "--yes" if args.yes else ""], accept_new=accept_new, check=False)
    if start_cp.returncode == 127:
        ssh_run_cmd(target, port, [alias, "--host", host_name, "weave", "--sync", *(["--yes"] if args.yes else [])], accept_new=accept_new, tty=not args.yes)
        return True
    if start_cp.returncode != 0:
        ui.die(f"failed to start remote weave tmux session (exit {start_cp.returncode})", start_cp.returncode)
    if sys.stdin.isatty() and sys.stdout.isatty():
        if ssh_run_cmd(target, port, ["tmux", "attach", "-t", "locezos-deploy"], accept_new=accept_new, tty=True, check=False).returncode == 255:
            _warn_detached("SSH connection dropped")
            sys.exit(255)
        chk_cp = ssh_run_script(target, port, "weave_tmux.sh", ["check"], accept_new=accept_new, check=False)
    else:
        chk_cp = ssh_run_script(target, port, "weave_tmux.sh", ["wait"], accept_new=accept_new, check=False)
    if chk_cp.returncode == 75:
        _warn_detached("Detached")
        return False
    if chk_cp.returncode != 0:
        ui.die(f"remote weave failed (exit {chk_cp.returncode})", chk_cp.returncode)
    return True
def cmd_deploy(ctx: Context, args: argparse.Namespace) -> None:
    target, port, host_hint, alias_hint = _resolve_deploy_target(ctx, args)
    alias = alias_hint or ctx.prog
    port = system.parse_port(port, "SSH port")
    if not target or target.startswith("-") or any(c.isspace() for c in target):
        ui.die(f"invalid SSH target '{target}'")
    if not config.CMD_NAME_RE.match(alias):
        ui.die(f"invalid CLI alias '{alias}'")
    ssh_host = ssh_target_host(target)
    ui.banner(f"✿ {ctx.brand} · Deploy ✦ target: {target}{' [preview]' if args.dry_run else ''}")
    ui.heading("Probing remote host")
    if not (remote := probe_remote(target, port, accept_new=True)):
        ui.die(f"cannot reach '{target}' over SSH (port {port})")
    remote_id, remote_arch, remote_hn = remote.get("ID") or "unknown", remote.get("ARCH") or "unknown", remote.get("HOSTNAME") or ""
    host_name = host_hint or (remote_hn if (remote_hn != "common" and config.HOST_NAME_RE.match(remote_hn)) else ssh_host.split(".")[0])
    repo_url = args.repo_url or default_git_https_url(ctx.framework_root, "https://github.com/locez/locezos.git")
    garden_url = args.garden_url or (default_git_https_url(ctx.garden_root) if ctx.is_split_garden else None)
    garden_dir_name = ctx.garden_root.name if ctx.is_split_garden else (Path(garden_url.rstrip("/")).name.removesuffix(".git") if garden_url else None)
    remote_rel_dir, need_reinstall, pubkey = garden_dir_name or "locezos", args.reinstall or (remote_id != "gentoo"), detect_local_ssh_pubkey(args.ssh_key)
    for bad, msg in (
        (not host_name or host_name == "common" or not config.HOST_NAME_RE.match(host_name), f"invalid host name '{host_name}' (pass --host <valid-name>)"),
        (bool(garden_dir_name) and not config.HOST_NAME_RE.match(garden_dir_name or ""), f"invalid garden directory name '{garden_dir_name}'"),
        (need_reinstall and not pubkey, "reinstall requires an SSH public key (pass --ssh-key or load a key in ssh-agent)"),
    ):
        if bad:
            ui.die(msg)
    ui.ok(f"Connected: OS={remote_id} · arch={remote_arch} · hostname={remote_hn or host_name} · host_config={host_name}")
    if remote.get("HAS_KEYS") != "1" and not need_reinstall and not pubkey:
        ui.warn("Remote ~/.ssh/authorized_keys is empty; ensure key auth works before enabling SSH password hardening")
    local_exists = (hdir := ctx.garden_root / "hosts" / host_name).is_dir() and ((ctx.garden_root / "profiles/hosts" / host_name).is_dir() or grimoire.is_unified_host(hdir))
    if args.dry_run:
        ui.heading("Deployment plan")
        ui.warn(f"[REINSTALL] Wipe & install Gentoo (systemd) via bin456789/reinstall ({config.REINSTALL_URLS[args.binhost]})") if need_reinstall else ui.ok("Remote is already Gentoo — skipping reinstall (in-place deployment)")
        ui.info(f"Repo URL: {repo_url} -> ~/locezos (CLI alias: {alias})" + (f" · Garden: {garden_url} -> ~/{remote_rel_dir}" if garden_url else ""))
        ui.ok(f"Using existing local host config: {ctx.rel_display(ctx.garden_root / 'hosts' / host_name)}") if local_exists else ui.info(f"Will scaffold host on target: {alias} seed host {host_name} --probe --preset {args.preset} --binhost {args.binhost}")
        ui.info(f"Will run: {alias} --host {host_name} bloom portage && bloom etc{'' if args.skip_weave else ' && weave --sync (in tmux)'} && bloom services && card")
        print("\n" + ui.paint("gold", f"✧ Preview ready — run '{ctx.prog} garden deploy {args.target}' to deploy! ✧"))
        return
    accept_new = need_reinstall
    if need_reinstall:
        assert pubkey is not None
        _reinstall_and_wait(target, port, args, host_name=host_name, remote_id=remote_id, old_boot_id=remote.get("BOOT_ID") or "", pubkey=pubkey)
    ui.heading(f"Bootstrapping LocezOS on {target} (alias={alias})")
    ssh_run_script(target, port, "bootstrap.sh", [repo_url or "", alias, garden_url or "", garden_dir_name or ""], accept_new=accept_new)
    if local_exists:
        ui.heading(f"Syncing local host definition ({host_name}) to remote ~/{remote_rel_dir}")
        _rsync_host_paths(ctx, target, port, host_name, remote_rel_dir, push=True, accept_new=accept_new)
    else:
        ui.heading(f"Scaffolding host '{host_name}' on remote")
        ssh_run_cmd(target, port, [alias, "seed", "host", host_name, "--probe", "--preset", args.preset, "--binhost", args.binhost, "--ssh-port", str(port), "--force", *(["--mixins", args.mixins] if args.mixins else []), *(["--no-binpkg"] if args.no_binpkg else [])], accept_new=accept_new)
    ui.heading(f"Blooming & weaving {host_name} on {target}")
    for layer in ("portage", "etc"):
        ssh_run_cmd(target, port, [alias, "--host", host_name, "bloom", layer], accept_new=accept_new)
    if not args.skip_weave and not _run_remote_weave(ctx, target, port, args, alias=alias, host_name=host_name, accept_new=accept_new):
        return
    ssh_run_script(target, port, "activate.sh", [alias, host_name], accept_new=accept_new)
    if not local_exists and not getattr(args, "no_pull_back", False):
        ui.heading(f"Pulling newly scaffolded host '{host_name}' back into local garden")
        _rsync_host_paths(ctx, target, port, host_name, remote_rel_dir, push=False, accept_new=accept_new)
        ui.ok(f"Synced '{host_name}' back into {ctx.garden_root} — review & commit with git")
    print("\n" + ui.paint("sakura", f"🌸 ✦ Deployment complete! {host_name} ({target}) has bloomed! ✦"))
