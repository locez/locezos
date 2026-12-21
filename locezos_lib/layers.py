"""Non-Portage system layers: whitelisted /etc, systemd services, eselect, and kernel .config."""

from __future__ import annotations

import filecmp
import gzip
from pathlib import Path

from . import config, system, ui


def etc_drift(commons: list[Path], host_dir: Path) -> list[tuple[str, Path, Path, int]]:
    diffs: list[tuple[str, Path, Path, int]] = []
    for rel, src in system.collect_etc_map(commons, host_dir).items():
        dst = Path("/etc") / rel
        want = system.desired_mode(src)
        if not dst.is_file():
            diffs.append(("NEW", dst, src, want))
        elif not filecmp.cmp(src, dst, shallow=False) or system.current_mode(dst) != want:
            diffs.append(("UPDATE", dst, src, want))
    return diffs


def apply_etc(host: str, commons: list[Path], host_dir: Path, dry_run: bool) -> bool:
    ui.heading(f"/etc whitelisted configs ({'preview, ' if dry_run else ''}host={host})")
    diffs = etc_drift(commons, host_dir)
    if not diffs:
        ui.ok("All managed /etc files are already in bloom")
        return False

    for action, dst, src, mode in diffs:
        rel_src = config.rel_display(src)
        if dry_run:
            ui.warn(f"[{action}] {dst} ({mode:o}) <- {rel_src}")
        else:
            ui.info(f"Installing {dst} ({mode:o})")
            system.run(["install", "-D", "-m", f"{mode:o}", "-o", "root", "-g", "root", str(src), str(dst)], sudo=True)

    if not dry_run:
        ui.ok("Applied managed /etc files (reload systemd/sysctl/udev if needed)")
    return True


def systemd_state(unit: str, user: bool) -> str:
    cmd = ["systemctl", "--user", "is-enabled", unit] if user else ["systemctl", "is-enabled", unit]
    cp = system.run(cmd, check=False, capture=True)
    return cp.stdout.strip() or "not-found"


def systemd_failed(unit: str, user: bool) -> bool:
    cmd = ["systemctl", "--user", "is-failed", unit] if user else ["systemctl", "is-failed", unit]
    cp = system.run(cmd, check=False, capture=True)
    return cp.stdout.strip() == "failed"


def inspect_services(host_dir: Path) -> list[tuple[str, bool, bool, str, bool, bool]]:
    """Return list of (unit, is_user, want_disable, state, is_ok, is_failed)."""
    rows: list[tuple[str, bool, bool, str, bool, bool]] = []
    for filename, is_user in (("services", False), ("user-services", True)):
        for entry in system.read_entries(host_dir / filename):
            want_disable = entry.startswith("-")
            unit = entry[1:] if want_disable else entry
            state = systemd_state(unit, is_user)
            if want_disable:
                is_ok = state not in ("enabled", "enabled-runtime")
                is_failed = False
            else:
                is_ok = state in ("enabled", "enabled-runtime", "static")
                is_failed = systemd_failed(unit, is_user) if is_ok else False
            rows.append((unit, is_user, want_disable, state, is_ok, is_failed))
    return rows


def check_or_apply_services(host: str, host_dir: Path, *, apply: bool, dry_run: bool) -> bool:
    ui.heading(f"Systemd services ({'bloom' if apply and not dry_run else 'check'}, host={host})")
    rows = inspect_services(host_dir)
    if not rows:
        ui.info(f"No services declared for host={host}")
        return False

    changed = False
    for unit, is_user, want_disable, state, is_ok, is_failed in rows:
        scope = "user" if is_user else "system"
        if is_failed:
            print(f"  {ui.paint('coral', '✖ fail')}  ({scope}) {unit:<38} ({state}, FAILED!)")
            continue
        if is_ok:
            ui.ok(f"({scope}) {unit:<38} ({state})")
            continue
        if not want_disable and state == "not-found":
            ui.warn(f"[PENDING] ({scope}) {unit:<36} (not installed yet — run '{config.PROG} weave' first)")
            continue
        changed = True
        if want_disable:
            if apply and not dry_run:
                ui.info(f"Disabling ({scope}) {unit}")
                cmd = ["systemctl", "--user", "disable", "--now", unit] if is_user else ["systemctl", "disable", "--now", unit]
                system.run(cmd, sudo=not is_user)
            else:
                ui.warn(f"[DISABLE] ({scope}) {unit:<36} ({state})")
        else:
            if apply and not dry_run:
                ui.info(f"Enabling ({scope}) {unit}")
                cmd = ["systemctl", "--user", "enable", "--now", unit] if is_user else ["systemctl", "enable", unit]
                system.run(cmd, sudo=not is_user)
            else:
                ui.warn(f"[ENABLE]  ({scope}) {unit:<36} ({state})")
    return changed


def inspect_eselect(host_dir: Path) -> list[tuple[str, str, str, bool]]:
    """Return list of (module, current, target, is_ok)."""
    rows: list[tuple[str, str, str, bool]] = []
    for entry in system.read_entries(host_dir / "eselect"):
        parts = entry.split(None, 1)
        if len(parts) != 2:
            ui.die(f"invalid eselect entry in {host_dir / 'eselect'}: {entry!r}")
        mod, target = parts
        cp = system.run(["eselect", "--brief", mod, "show"], check=False, capture=True)
        cur = "".join(cp.stdout.split()) or "unset"
        rows.append((mod, cur, target, cur == target))
    return rows


def check_or_apply_eselect(host: str, host_dir: Path, *, apply: bool, dry_run: bool) -> bool:
    ui.heading(f"eselect defaults ({'bloom' if apply and not dry_run else 'check'}, host={host})")
    rows = inspect_eselect(host_dir)
    if not rows:
        ui.info(f"No eselect defaults declared for host={host}")
        return False

    changed = False
    for mod, cur, target, is_ok in rows:
        if is_ok:
            ui.ok(f"{mod:<14} {cur}")
        else:
            changed = True
            if apply and not dry_run:
                ui.info(f"Setting eselect {mod} -> {target}")
                system.run(["eselect", mod, "set", target], sudo=True)
            else:
                ui.warn(f"[SET] {mod:<10} {cur} -> {target}")
    return changed


def kernel_config_path(host_dir: Path) -> Path:
    return host_dir / "kernel" / "config"


def read_live_kernel_config(*, prefer_running: bool = False) -> tuple[str | None, str | None]:
    if not prefer_running and config.KERNEL_DOTCONFIG.is_file():
        return config.KERNEL_DOTCONFIG.read_text(errors="replace"), str(config.KERNEL_DOTCONFIG)
    if config.PROC_CONFIG_GZ.is_file():
        with gzip.open(config.PROC_CONFIG_GZ, "rt", encoding="utf-8", errors="replace") as fh:
            return fh.read(), str(config.PROC_CONFIG_GZ)
    return None, None


def inspect_kernel(host_dir: Path) -> tuple[str, str | None, str | None, str | None]:
    """Return (state, live_src, live_text, repo_text).

    state is one of: NONE, SEED, NO_LIVE, OK, DIFF.
    """
    repo_cfg = kernel_config_path(host_dir)
    if not repo_cfg.is_file():
        return "NONE", None, None, None
    repo_text = repo_cfg.read_text(errors="replace")
    if config.KERNEL_LINK.is_dir() and not config.KERNEL_DOTCONFIG.is_file():
        return "SEED", None, None, repo_text
    live_text, live_src = read_live_kernel_config()
    if live_text is None:
        return "NO_LIVE", None, None, repo_text
    state = "OK" if live_text == repo_text else "DIFF"
    return state, live_src, live_text, repo_text


def apply_kernel(host: str, host_dir: Path, *, dry_run: bool, explicit: bool) -> bool:
    ui.heading(f"Kernel .config ({'preview, ' if dry_run else ''}host={host})")
    repo_cfg = kernel_config_path(host_dir)
    state, live_src, _, _ = inspect_kernel(host_dir)
    if state == "NONE":
        ui.info(f"No kernel config tracked for host={host}")
        return False

    rel_repo = config.rel_display(repo_cfg)
    if explicit and not config.KERNEL_LINK.is_dir():
        ui.warn(f"{config.KERNEL_LINK} not found; cannot deploy {rel_repo}")
        return False
    if state == "OK":
        ui.ok(f"{live_src} matches {rel_repo}")
        return False
    if state == "NO_LIVE":
        ui.info(f"Neither {config.KERNEL_DOTCONFIG} nor {config.PROC_CONFIG_GZ} found; skipping")
        return False
    if state == "DIFF" and not explicit:
        ui.warn(f"{live_src} differs from {rel_repo} (not overwritten)")
        ui.info(f"Run '{config.PROG} gather kernel' to save live config, or '{config.PROG} bloom kernel' to overwrite")
        return False

    tag = "SEED" if state == "SEED" else "UPDATE"
    if dry_run:
        ui.warn(f"[{tag}] {config.KERNEL_DOTCONFIG} (644) <- {rel_repo}")
        return True
    ui.info(f"Installing {config.KERNEL_DOTCONFIG} (644)")
    system.run(["install", "-m", "644", "-o", "root", "-g", "root", str(repo_cfg), str(config.KERNEL_DOTCONFIG)], sudo=True)
    ui.ok(f"{'Seeded' if state == 'SEED' else 'Deployed'} {config.KERNEL_DOTCONFIG} <- {rel_repo}")
    ui.info(f"Next: cd {config.KERNEL_LINK} && sudo make olddefconfig")
    return True
