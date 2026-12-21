"""Unified Layer protocol and pure inspect/apply implementations for system layers."""

from __future__ import annotations

import filecmp
import gzip
from pathlib import Path
from typing import Protocol

from . import portage, system, ui
from .context import Context, EselectStatus, EtcChange, HostSpec, KernelStatus, ServiceStatus


class Layer(Protocol):
    name: str

    def reconcile(self, ctx: Context, spec: HostSpec, *, dry_run: bool, explicit: bool = False) -> bool:
        ...


# ---------------------------------------------------------------------------
# Pure inspection functions (no stdout, no side effects)
# ---------------------------------------------------------------------------

def plan_etc(spec: HostSpec, etc_root: Path = Path("/etc")) -> list[EtcChange]:
    diffs: list[EtcChange] = []
    for rel, src in system.collect_etc_map(spec).items():
        dst = etc_root / rel
        want = system.desired_mode(src)
        if not dst.is_file():
            diffs.append(EtcChange("NEW", dst, src, want))
        elif not filecmp.cmp(src, dst, shallow=False) or system.current_mode(dst) != want:
            diffs.append(EtcChange("UPDATE", dst, src, want))
    return diffs


def systemd_state(unit: str, user: bool) -> str:
    cmd = ["systemctl", "--user", "is-enabled", unit] if user else ["systemctl", "is-enabled", unit]
    cp = system.run(cmd, check=False, capture=True)
    return cp.stdout.strip() or "not-found"


def systemd_failed(unit: str, user: bool) -> bool:
    cmd = ["systemctl", "--user", "is-failed", unit] if user else ["systemctl", "is-failed", unit]
    cp = system.run(cmd, check=False, capture=True)
    return cp.stdout.strip() == "failed"


def inspect_services(spec: HostSpec) -> list[ServiceStatus]:
    rows: list[ServiceStatus] = []
    for filename, is_user in (("services", False), ("user-services", True)):
        for unit, want_disable in system.collect_service_entries(spec, filename):
            state = systemd_state(unit, is_user)
            if want_disable:
                is_ok = state not in ("enabled", "enabled-runtime")
                is_failed = False
            else:
                is_ok = state in ("enabled", "enabled-runtime", "static")
                is_failed = systemd_failed(unit, is_user) if is_ok else False
            rows.append(ServiceStatus(unit, is_user, want_disable, state, is_ok, is_failed))
    return rows


def inspect_eselect(spec: HostSpec) -> list[EselectStatus]:
    rows: list[EselectStatus] = []
    for entry in system.read_entries(spec.host_dir / "eselect"):
        parts = entry.split(None, 1)
        if len(parts) != 2:
            ui.die(f"invalid eselect entry in {spec.host_dir / 'eselect'}: {entry!r}")
        mod, target = parts
        cp = system.run(["eselect", "--brief", mod, "show"], check=False, capture=True)
        cur = "".join(cp.stdout.split()) or "unset"
        rows.append(EselectStatus(mod, cur, target, cur == target))
    return rows


def kernel_config_path(spec: HostSpec) -> Path:
    return spec.host_dir / "kernel" / "config"


def read_live_kernel_config(ctx: Context, *, prefer_running: bool = False) -> tuple[str | None, str | None]:
    if not prefer_running and ctx.kernel_dotconfig.is_file():
        return ctx.kernel_dotconfig.read_text(errors="replace"), str(ctx.kernel_dotconfig)
    if ctx.proc_config_gz.is_file():
        with gzip.open(ctx.proc_config_gz, "rt", encoding="utf-8", errors="replace") as fh:
            return fh.read(), str(ctx.proc_config_gz)
    return None, None


def inspect_kernel(ctx: Context, spec: HostSpec) -> KernelStatus:
    repo_cfg = kernel_config_path(spec)
    if not repo_cfg.is_file():
        return KernelStatus("NONE", None, None, None)
    repo_text = repo_cfg.read_text(errors="replace")
    if ctx.kernel_link.is_dir() and not ctx.kernel_dotconfig.is_file():
        return KernelStatus("SEED", None, None, repo_text)
    live_text, live_src = read_live_kernel_config(ctx)
    if live_text is None:
        return KernelStatus("NO_LIVE", None, None, repo_text)
    state = "OK" if live_text == repo_text else "DIFF"
    return KernelStatus(state, live_src, live_text, repo_text)


# ---------------------------------------------------------------------------
# Pluggable Layer implementations
# ---------------------------------------------------------------------------

class PortageLayer:
    name = "portage"

    def reconcile(self, ctx: Context, spec: HostSpec, *, dry_run: bool, explicit: bool = False) -> bool:
        return portage.apply_portage(ctx, spec, dry_run=dry_run)


class EtcLayer:
    name = "etc"

    def reconcile(self, ctx: Context, spec: HostSpec, *, dry_run: bool, explicit: bool = False) -> bool:
        ui.heading(f"/etc whitelisted configs ({'preview, ' if dry_run else ''}host={spec.host})")
        diffs = plan_etc(spec)
        if not diffs:
            ui.ok("All managed /etc files are already in bloom")
            return False

        for ch in diffs:
            rel_src = ctx.rel_display(ch.src)
            if dry_run:
                ui.warn(f"[{ch.action}] {ch.dst} ({ch.mode:o}) <- {rel_src}")
            else:
                ui.info(f"Installing {ch.dst} ({ch.mode:o})")
                system.run(
                    ["install", "-D", "-m", f"{ch.mode:o}", "-o", "root", "-g", "root", str(ch.src), str(ch.dst)],
                    sudo=True,
                )

        if not dry_run:
            ui.ok("Applied managed /etc files (reload systemd/sysctl/udev if needed)")
        return True


class ServicesLayer:
    name = "services"

    def reconcile(self, ctx: Context, spec: HostSpec, *, dry_run: bool, explicit: bool = False) -> bool:
        ui.heading(f"Systemd services ({'check' if dry_run else 'bloom'}, host={spec.host})")
        rows = inspect_services(spec)
        if not rows:
            ui.info(f"No services declared for host={spec.host}")
            return False

        changed = False
        for row in rows:
            scope = "user" if row.is_user else "system"
            if row.is_failed:
                ui.fail(f"({scope}) {row.unit:<38} ({row.state}, FAILED!)")
                continue
            if row.is_ok:
                ui.ok(f"({scope}) {row.unit:<38} ({row.state})")
                continue
            if not row.want_disable and row.state == "not-found":
                ui.warn(f"[PENDING] ({scope}) {row.unit:<36} (not installed yet — run '{ctx.prog} weave' first)")
                continue
            changed = True
            if row.want_disable:
                if not dry_run:
                    ui.info(f"Disabling ({scope}) {row.unit}")
                    cmd = ["systemctl", "--user", "disable", "--now", row.unit] if row.is_user else ["systemctl", "disable", "--now", row.unit]
                    system.run(cmd, sudo=not row.is_user)
                else:
                    ui.warn(f"[DISABLE] ({scope}) {row.unit:<36} ({row.state})")
            else:
                if not dry_run:
                    ui.info(f"Enabling ({scope}) {row.unit}")
                    cmd = ["systemctl", "--user", "enable", "--now", row.unit] if row.is_user else ["systemctl", "enable", row.unit]
                    system.run(cmd, sudo=not row.is_user)
                else:
                    ui.warn(f"[ENABLE]  ({scope}) {row.unit:<36} ({row.state})")
        return changed


class EselectLayer:
    name = "eselect"

    def reconcile(self, ctx: Context, spec: HostSpec, *, dry_run: bool, explicit: bool = False) -> bool:
        ui.heading(f"eselect defaults ({'check' if dry_run else 'bloom'}, host={spec.host})")
        rows = inspect_eselect(spec)
        if not rows:
            ui.info(f"No eselect defaults declared for host={spec.host}")
            return False

        changed = False
        for row in rows:
            if row.is_ok:
                ui.ok(f"{row.module:<14} {row.current}")
                continue
            changed = True
            if not dry_run:
                ui.info(f"Setting eselect {row.module} -> {row.target}")
                system.run(["eselect", row.module, "set", row.target], sudo=True)
            else:
                ui.warn(f"[SET] {row.module:<10} {row.current} -> {row.target}")
        return changed


class KernelLayer:
    name = "kernel"

    def reconcile(self, ctx: Context, spec: HostSpec, *, dry_run: bool, explicit: bool = False) -> bool:
        ui.heading(f"Kernel .config ({'preview, ' if dry_run else ''}host={spec.host})")
        repo_cfg = kernel_config_path(spec)
        ks = inspect_kernel(ctx, spec)
        if ks.state == "NONE":
            ui.info(f"No kernel config tracked for host={spec.host}")
            return False

        rel_repo = ctx.rel_display(repo_cfg)
        if explicit and not ctx.kernel_link.is_dir():
            ui.warn(f"{ctx.kernel_link} not found; cannot deploy {rel_repo}")
            return False
        if ks.state == "OK":
            ui.ok(f"{ks.live_src} matches {rel_repo}")
            return False
        if ks.state == "NO_LIVE":
            ui.info(f"Neither {ctx.kernel_dotconfig} nor {ctx.proc_config_gz} found; skipping")
            return False
        if ks.state == "DIFF" and not explicit:
            ui.warn(f"{ks.live_src} differs from {rel_repo} (not overwritten)")
            ui.info(f"Run '{ctx.prog} gather kernel' to save live config, or '{ctx.prog} bloom kernel' to overwrite")
            return False

        tag = "SEED" if ks.state == "SEED" else "UPDATE"
        if dry_run:
            ui.warn(f"[{tag}] {ctx.kernel_dotconfig} (644) <- {rel_repo}")
            return True
        ui.info(f"Installing {ctx.kernel_dotconfig} (644)")
        system.run(["install", "-m", "644", "-o", "root", "-g", "root", str(repo_cfg), str(ctx.kernel_dotconfig)], sudo=True)
        ui.ok(f"{'Seeded' if ks.state == 'SEED' else 'Deployed'} {ctx.kernel_dotconfig} <- {rel_repo}")
        ui.info(f"Next: cd {ctx.kernel_link} && sudo make olddefconfig")
        return True


LAYERS: tuple[Layer, ...] = (
    PortageLayer(),
    EtcLayer(),
    ServicesLayer(),
    EselectLayer(),
    KernelLayer(),
)
LAYER_MAP: dict[str, Layer] = {layer.name: layer for layer in LAYERS}
