"""Remote SSH deployment & Gentoo reinstall orchestrator driven by src/locezos/scripts/*.sh."""

from __future__ import annotations

import argparse
import shlex
import subprocess
import sys
import time
from pathlib import Path

from . import config, system, ui
from .context import Context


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


def ssh_run_script(
    target: str,
    port: int,
    script_name: str,
    script_args: list[str] | None = None,
    *,
    accept_new: bool = False,
    ephemeral: bool = False,
    check: bool = True,
    capture: bool = False,
) -> subprocess.CompletedProcess:
    """Pipe a standalone script from src/locezos/scripts/ into remote `sh -s -- <args>`."""
    args_str = " ".join(shlex.quote(a) for a in (script_args or []))
    remote_cmd = f"sh -s -- {args_str}" if args_str else "sh -s"
    return system.run(
        ["ssh", *ssh_opts(port, accept_new=accept_new, ephemeral=ephemeral), target, remote_cmd],
        stdin_text=system.load_script(script_name),
        check=check,
        capture=capture,
    )


def ssh_run_cmd(
    target: str,
    port: int,
    argv: list[str],
    *,
    accept_new: bool = False,
    tty: bool = False,
    check: bool = True,
) -> subprocess.CompletedProcess:
    remote = " ".join(shlex.quote(a) for a in argv)
    return system.run(
        ["ssh", *ssh_opts(port, accept_new=accept_new, tty=tty), target, remote],
        check=check,
    )


def probe_remote(target: str, port: int, *, accept_new: bool = False, ephemeral: bool = False) -> dict[str, str] | None:
    cp = ssh_run_script(target, port, "probe.sh", accept_new=accept_new, ephemeral=ephemeral, check=False, capture=True)
    if cp.returncode != 0:
        return None
    data: dict[str, str] = {}
    for line in cp.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            data[k.strip()] = v.strip()
    return data if "ARCH" in data else None


# ---------------------------------------------------------------------------
# Staged deployment helpers
# ---------------------------------------------------------------------------

def _print_deploy_plan(
    ctx: Context,
    args: argparse.Namespace,
    *,
    host_name: str,
    alias: str,
    repo_url: str | None,
    garden_url: str | None,
    remote_garden_dir: str,
    need_reinstall: bool,
    pubkey: str | None,
    local_host_exists: bool,
) -> None:
    ui.heading("Deployment plan")
    if need_reinstall:
        ui.warn(f"[REINSTALL] Wipe & install Gentoo (systemd) via bin456789/reinstall ({config.REINSTALL_URLS[args.binhost]})")
        ui.info(f"  --username {ssh_target_user(args.target)} --hostname {host_name} --ssh-port {args.ssh_port} --ssh-key {(pubkey or '')[:48]}...")
    else:
        ui.ok("Remote is already Gentoo — skipping reinstall (in-place deployment)")
    ui.info(f"Repo URL: {repo_url} -> ~/locezos (CLI alias: {alias})")
    if garden_url:
        ui.info(f"Garden URL: {garden_url} -> {remote_garden_dir}")
    if local_host_exists:
        ui.ok(f"Using existing local host config: {ctx.rel_display(ctx.garden_root / 'hosts' / host_name)}")
    else:
        ui.info(f"Will scaffold host on target: {alias} init --host {host_name} --probe --preset {args.preset} --binhost {args.binhost}")
    ui.info(
        f"Will run: {alias} --host {host_name} bloom portage && bloom etc"
        + ("" if args.skip_weave else " && weave --sync (in tmux)")
        + " && bloom services && card"
    )
    print()
    print(ui.paint("gold", f"✧ Preview ready — run '{ctx.prog} deploy {args.target}' to deploy! ✧"))


def _reinstall_and_wait(
    args: argparse.Namespace,
    *,
    host_name: str,
    remote_id: str,
    old_boot_id: str,
    pubkey: str,
) -> None:
    target = args.target
    ssh_host = ssh_target_host(target)
    if not args.yes:
        print()
        print(ui.paint("coral", f"⚠  WARNING: This will WIPE ALL DISKS on {target} ({remote_id}) and reinstall Gentoo!"))
        confirm = input(f"Type '{host_name}' to confirm full reinstall: ").strip()
        if confirm != host_name:
            ui.die("aborted by user")

    ui.heading("Installing Gentoo (systemd) via bin456789/reinstall")
    ssh_run_script(
        target, args.ssh_port, "reinstall.sh",
        [config.REINSTALL_URLS[args.binhost], ssh_target_user(target), host_name, pubkey, str(args.ssh_port)],
    )
    ssh_run_cmd(
        target, args.ssh_port,
        ["sh", "-c", 'SUDO=""; [ "$(id -u)" -ne 0 ] && SUDO="sudo"; nohup sh -c "sleep 2; $SUDO reboot" >/dev/null 2>&1 &'],
        check=False,
    )
    ui.ok("Reinstall staged — remote is rebooting into Gentoo installer")

    ui.heading("Waiting for remote Gentoo to come online (up to 30 min)")
    time.sleep(20)
    deadline = time.monotonic() + 1800
    seen_installer = False
    while time.monotonic() < deadline:
        probed = probe_remote(target, args.ssh_port, ephemeral=True)
        if probed:
            pid = probed.get("ID") or ""
            if pid == "gentoo" and (not old_boot_id or probed.get("BOOT_ID") != old_boot_id):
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


def _sync_or_init_host(
    ctx: Context,
    args: argparse.Namespace,
    *,
    host_name: str,
    alias: str,
    remote_garden_dir: str,
    local_host_exists: bool,
    accept_new: bool,
) -> None:
    if local_host_exists:
        ui.heading(f"Syncing local host definition ({host_name}) to remote {remote_garden_dir}")
        ssh_rsh = f"ssh {' '.join(ssh_opts(args.ssh_port, accept_new=accept_new))}"
        for rel_src, rel_dst in (
            (ctx.garden_root / "hosts" / host_name, f"{remote_garden_dir}/hosts/"),
            (ctx.garden_root / "profiles" / "hosts" / host_name, f"{remote_garden_dir}/profiles/hosts/"),
            (ctx.garden_root / "profiles" / "profiles.desc", f"{remote_garden_dir}/profiles/profiles.desc"),
        ):
            system.run(["rsync", "-az", "-e", ssh_rsh, str(rel_src), f"{args.target}:{rel_dst}"])
        return

    ui.heading(f"Scaffolding host '{host_name}' on remote")
    init_cmd = [
        alias, "init",
        "--host", host_name,
        "--probe",
        "--preset", args.preset,
        "--binhost", args.binhost,
        "--ssh-port", str(args.ssh_port),
        "--force",
    ]
    if args.mixins:
        init_cmd.extend(["--mixins", args.mixins])
    if args.no_binpkg:
        init_cmd.append("--no-binpkg")
    ssh_run_cmd(args.target, args.ssh_port, init_cmd, accept_new=accept_new)


def _run_remote_weave(
    ctx: Context,
    args: argparse.Namespace,
    *,
    alias: str,
    host_name: str,
    accept_new: bool,
) -> bool:
    """Run remote weave inside resumable tmux session. Returns False if detached early."""
    target = args.target
    yes_flag = "--yes" if args.yes else ""
    use_attach = sys.stdin.isatty() and sys.stdout.isatty()
    ui.info("Running remote weave inside resumable tmux session 'locezos-deploy' (safe across SSH drops)")
    start_cp = ssh_run_script(
        target, args.ssh_port, "weave_tmux.sh",
        ["start", alias, host_name, yes_flag],
        accept_new=accept_new,
        check=False,
    )
    if start_cp.returncode == 127:
        direct = [alias, "--host", host_name, "weave", "--sync", *(["--yes"] if args.yes else [])]
        ssh_run_cmd(target, args.ssh_port, direct, accept_new=accept_new, tty=not args.yes)
        return True
    if start_cp.returncode != 0:
        ui.die(f"failed to start remote weave tmux session (exit {start_cp.returncode})", start_cp.returncode)

    if use_attach:
        att_cp = ssh_run_cmd(
            target, args.ssh_port, ["tmux", "attach", "-t", "locezos-deploy"],
            accept_new=accept_new, tty=True, check=False,
        )
        if att_cp.returncode == 255:
            ui.warn(f"SSH connection dropped — remote weave continues safely inside tmux session 'locezos-deploy' on {target}")
            ui.info(f"Reattach with: ssh -t -p {args.ssh_port} {target} tmux attach -t locezos-deploy")
            ui.info(f"Or re-run '{ctx.prog} deploy {target}' later to resume & activate services")
            sys.exit(255)
        chk_cp = ssh_run_script(target, args.ssh_port, "weave_tmux.sh", ["check"], accept_new=accept_new, check=False)
    else:
        chk_cp = ssh_run_script(target, args.ssh_port, "weave_tmux.sh", ["wait"], accept_new=accept_new, check=False)

    if chk_cp.returncode == 75:
        ui.warn(f"Detached — remote weave continues safely inside tmux session 'locezos-deploy' on {target}")
        ui.info(f"Reattach with: ssh -t -p {args.ssh_port} {target} tmux attach -t locezos-deploy")
        ui.info(f"Or re-run '{ctx.prog} deploy {target}' later to resume & activate services")
        return False
    if chk_cp.returncode != 0:
        ui.die(f"remote weave failed (exit {chk_cp.returncode}; inspect /tmp/locezos-weave.log on {target})", chk_cp.returncode)
    return True


def _pull_back_host(
    ctx: Context,
    args: argparse.Namespace,
    *,
    host_name: str,
    remote_garden_dir: str,
    accept_new: bool,
) -> None:
    ui.heading(f"Pulling newly scaffolded host '{host_name}' back into local garden")
    ssh_rsh = f"ssh {' '.join(ssh_opts(args.ssh_port, accept_new=accept_new))}"
    (ctx.garden_root / "hosts").mkdir(parents=True, exist_ok=True)
    (ctx.garden_root / "profiles" / "hosts").mkdir(parents=True, exist_ok=True)
    for remote_src, local_dst in (
        (f"{remote_garden_dir}/hosts/{host_name}", ctx.garden_root / "hosts"),
        (f"{remote_garden_dir}/profiles/hosts/{host_name}", ctx.garden_root / "profiles/hosts"),
        (f"{remote_garden_dir}/profiles/profiles.desc", ctx.garden_root / "profiles/profiles.desc"),
    ):
        system.run(["rsync", "-az", "-e", ssh_rsh, f"{args.target}:{remote_src}", str(local_dst)], check=False)
    ui.ok(f"Synced '{host_name}' back into {ctx.garden_root} — review & commit with git")


def cmd_deploy(ctx: Context, args: argparse.Namespace) -> None:
    target = args.target
    ssh_host = ssh_target_host(target)
    ui.banner(f"✿ {ctx.brand} · Deploy ✦ target: {target}{' [preview]' if args.dry_run else ''}")

    ui.heading("Probing remote host")
    remote = probe_remote(target, args.ssh_port, accept_new=True)
    if not remote:
        ui.die(f"cannot reach '{target}' over SSH (port {args.ssh_port})")

    remote_id = remote.get("ID") or "unknown"
    remote_arch = remote.get("ARCH") or "unknown"
    remote_hn = remote.get("HOSTNAME") or ssh_host.split(".")[0]
    host_name = args.name_host or (remote_hn if config.HOST_NAME_RE.match(remote_hn) else ssh_host.split(".")[0])
    alias = args.alias or ctx.prog
    repo_url = args.repo_url or default_git_https_url(ctx.framework_root, "https://github.com/locez/locezos.git")
    garden_url = args.garden_url or (default_git_https_url(ctx.garden_root) if ctx.is_split_garden else None)
    garden_dir_name = (
        ctx.garden_root.name
        if ctx.is_split_garden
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

    local_host_exists = (ctx.garden_root / "hosts" / host_name).is_dir() and (ctx.garden_root / "profiles" / "hosts" / host_name).is_dir()

    if args.dry_run:
        _print_deploy_plan(
            ctx, args,
            host_name=host_name, alias=alias, repo_url=repo_url, garden_url=garden_url,
            remote_garden_dir=remote_garden_dir, need_reinstall=need_reinstall,
            pubkey=pubkey, local_host_exists=local_host_exists,
        )
        return

    accept_new = False
    if need_reinstall:
        assert pubkey is not None
        _reinstall_and_wait(args, host_name=host_name, remote_id=remote_id, old_boot_id=remote.get("BOOT_ID") or "", pubkey=pubkey)
        accept_new = True

    ui.heading(f"Bootstrapping LocezOS on {target} (alias={alias})")
    ssh_run_script(
        target, args.ssh_port, "bootstrap.sh",
        [repo_url or "", alias, garden_url or "", garden_dir_name or ""],
        accept_new=accept_new,
    )

    _sync_or_init_host(
        ctx, args,
        host_name=host_name, alias=alias, remote_garden_dir=remote_garden_dir,
        local_host_exists=local_host_exists, accept_new=accept_new,
    )

    ui.heading(f"Blooming & weaving {host_name} on {target}")
    ssh_run_cmd(target, args.ssh_port, [alias, "--host", host_name, "bloom", "portage"], accept_new=accept_new)
    ssh_run_cmd(target, args.ssh_port, [alias, "--host", host_name, "bloom", "etc"], accept_new=accept_new)

    if not args.skip_weave:
        if not _run_remote_weave(ctx, args, alias=alias, host_name=host_name, accept_new=accept_new):
            return

    ssh_run_script(target, args.ssh_port, "activate.sh", [alias, host_name], accept_new=accept_new)

    if not local_host_exists and not getattr(args, "no_pull_back", False):
        _pull_back_host(ctx, args, host_name=host_name, remote_garden_dir=remote_garden_dir, accept_new=accept_new)

    print()
    print(ui.paint("sakura", f"🌸 ✦ Deployment complete! {host_name} ({target}) has bloomed! ✦"))
