"""Unified Layer protocol, pure inspect/plan helpers, batched systemd checks, and /etc reload hooks."""

from __future__ import annotations

from dataclasses import dataclass
import gzip
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import tempfile
from typing import Protocol

from . import portage, system, ui
from .context import Context, EselectStatus, EtcChange, HostSpec, KernelStatus, ServiceStatus


class Layer(Protocol):
    name: str

    def reconcile(self, ctx: Context, spec: HostSpec, *, dry_run: bool, explicit: bool = False) -> bool:
        ...


@dataclass(frozen=True)
class ReloadHook:
    name: str
    label: str
    apply_cmd: tuple[str, ...]
    validate_cmd: tuple[str, ...] | None = None
    require_bin: str | None = None
    require_active_unit: str | None = None
    require_enabled_or_active_unit: str | None = None


@dataclass(frozen=True)
class EtcHookRule:
    exact: tuple[Path, ...]
    prefixes: tuple[tuple[str, ...], ...]
    hook: ReloadHook


# Declarative /etc path -> safe post-install reload hook table (evaluated in declared order)
ETC_HOOK_RULES: tuple[EtcHookRule, ...] = (
    EtcHookRule(
        exact=(),
        prefixes=(("systemd", "system"), ("systemd", "system.conf.d")),
        hook=ReloadHook(
            name="systemd-reload",
            label="systemctl daemon-reload",
            apply_cmd=("systemctl", "daemon-reload"),
            require_bin="systemctl",
        ),
    ),
    EtcHookRule(
        exact=(Path("sysctl.conf"),),
        prefixes=(("sysctl.d",),),
        hook=ReloadHook(
            name="sysctl",
            label="sysctl --system",
            apply_cmd=("sysctl", "--system"),
            require_bin="sysctl",
        ),
    ),
    EtcHookRule(
        exact=(),
        prefixes=(("udev", "rules.d"),),
        hook=ReloadHook(
            name="udev",
            label="udevadm control --reload-rules",
            apply_cmd=("udevadm", "control", "--reload-rules"),
            require_bin="udevadm",
        ),
    ),
    EtcHookRule(
        exact=(Path("locale.gen"),),
        prefixes=(),
        hook=ReloadHook(
            name="locale-gen",
            label="locale-gen",
            apply_cmd=("locale-gen",),
            require_bin="locale-gen",
        ),
    ),
    EtcHookRule(
        exact=(Path("ssh/sshd_config"),),
        prefixes=(("ssh", "sshd_config.d"),),
        hook=ReloadHook(
            name="sshd",
            label="sshd -t && systemctl reload sshd.service",
            validate_cmd=("sshd", "-t"),
            apply_cmd=("systemctl", "reload", "sshd.service"),
            require_bin="sshd",
            require_active_unit="sshd.service",
        ),
    ),
    EtcHookRule(
        exact=(Path("nftables.conf"),),
        prefixes=(("nftables.d",),),
        hook=ReloadHook(
            name="nftables",
            label="nft -c -f /etc/nftables.conf && systemctl restart nftables-load.service",
            validate_cmd=("nft", "-c", "-f", "/etc/nftables.conf"),
            apply_cmd=("systemctl", "restart", "nftables-load.service"),
            require_bin="nft",
            require_enabled_or_active_unit="nftables-load.service",
        ),
    ),
    EtcHookRule(
        exact=(),
        prefixes=(("fail2ban",),),
        hook=ReloadHook(
            name="fail2ban",
            label="systemctl reload-or-restart fail2ban.service",
            apply_cmd=("systemctl", "reload-or-restart", "fail2ban.service"),
            require_bin="systemctl",
            require_active_unit="fail2ban.service",
        ),
    ),
    EtcHookRule(
        exact=(),
        prefixes=(("systemd", "journald.conf.d"),),
        hook=ReloadHook(
            name="journald",
            label="systemctl reload-or-restart systemd-journald.service",
            apply_cmd=("systemctl", "reload-or-restart", "systemd-journald.service"),
            require_bin="systemctl",
            require_active_unit="systemd-journald.service",
        ),
    ),
    EtcHookRule(
        exact=(),
        prefixes=(("fonts",),),
        hook=ReloadHook(
            name="fontconfig",
            label="fc-cache -f",
            apply_cmd=("fc-cache", "-f"),
            require_bin="fc-cache",
        ),
    ),
)


# ---------------------------------------------------------------------------
# Pure inspection & planning functions (no stdout, no side effects)
# ---------------------------------------------------------------------------

def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_etc_manifest(path: Path) -> dict[str, str]:
    """Read {relative_etc_path: sha256} ownership manifest (empty dict if missing/unreadable)."""
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        files = data.get("files", {})
        return {str(k): str(v) for k, v in files.items()} if isinstance(files, dict) else {}
    except Exception:
        return {}


def save_etc_manifest(path: Path, files: dict[str, str], *, sudo: bool = True) -> None:
    payload = json.dumps({"files": dict(sorted(files.items()))}, indent=2) + "\n"
    if not sudo:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(payload, encoding="utf-8")
        return
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as tf:
        tf.write(payload)
        tmp_path = Path(tf.name)
    try:
        system.run(["install", "-D", "-m", "644", "-o", "root", "-g", "root", str(tmp_path), str(path)], sudo=True)
    finally:
        tmp_path.unlink(missing_ok=True)


def plan_etc(ctx: Context, spec: HostSpec, etc_root: Path = Path("/etc")) -> list[EtcChange]:
    diffs: list[EtcChange] = []
    etc_map, tmpl_vars = system.render_etc_map(ctx, spec)

    for rel, src in etc_map.items():
        dst = etc_root / rel
        want_mode = system.desired_mode(src)
        want_bytes = system.read_etc_content(ctx, spec, src, tmpl_vars)
        if not dst.is_file():
            diffs.append(EtcChange("NEW", dst, src, want_mode, want_bytes))
        elif dst.read_bytes() != want_bytes or system.current_mode(dst) != want_mode:
            diffs.append(EtcChange("UPDATE", dst, src, want_mode, want_bytes))

    # Declarative /etc garbage collection: only prune files previously installed by LocezOS
    # whose live content has NOT been hand-modified by the user.
    prev_manifest = load_etc_manifest(ctx.etc_manifest_path)
    declared_keys = {rel.as_posix() for rel in etc_map}
    for rel_str, recorded_hash in sorted(prev_manifest.items()):
        if rel_str in declared_keys:
            continue
        dst = etc_root / rel_str
        if not dst.is_file():
            continue
        try:
            live_hash = _sha256_bytes(dst.read_bytes())
        except OSError:
            continue
        if live_hash == recorded_hash:
            diffs.append(EtcChange("PRUNE", dst, None, 0))
        else:
            diffs.append(EtcChange("KEEP_MODIFIED", dst, None, 0))
    return diffs


def plan_etc_hooks(changed_rels: list[Path]) -> list[ReloadHook]:
    """Derive safe, ordered post-install reload hooks from changed /etc relative paths."""
    hooks: list[ReloadHook] = []
    for rule in ETC_HOOK_RULES:
        matched = any(
            r in rule.exact or any(len(r.parts) >= len(pfx) and r.parts[: len(pfx)] == pfx for pfx in rule.prefixes)
            for r in changed_rels
        )
        if matched:
            hooks.append(rule.hook)
    return hooks


def _parse_systemctl_show(output: str, units: list[str]) -> dict[str, tuple[str, bool, bool]]:
    """Parse `systemctl show --property=LoadState,UnitFileState,ActiveState` output.

    Returns {unit: (unit_file_state_or_not_found, is_active, is_failed)}.
    """
    blocks = [b for b in output.strip().split("\n\n") if b.strip()]
    result: dict[str, tuple[str, bool, bool]] = {}
    for unit, block in zip(units, blocks):
        props: dict[str, str] = {}
        for line in block.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                props[k.strip()] = v.strip()
        load_state = props.get("LoadState", "not-found")
        ufs = props.get("UnitFileState", "")
        active_state = props.get("ActiveState", "")
        state = "not-found" if (load_state == "not-found" or not ufs) else ufs
        result[unit] = (state, active_state == "active", active_state == "failed")
    for unit in units:
        result.setdefault(unit, ("not-found", False, False))
    return result


def batch_systemd_query(units: list[str], *, user: bool) -> dict[str, tuple[str, bool, bool]]:
    """Query unit file state and runtime status for all units in a single systemctl invocation."""
    if not units:
        return {}
    cmd = [
        "systemctl",
        *(["--user"] if user else []),
        "show",
        "--no-pager",
        "--property=LoadState,UnitFileState,ActiveState",
        *units,
    ]
    cp = system.run(cmd, check=False, capture=True)
    if cp.returncode != 0 or not cp.stdout.strip():
        return {u: ("not-found", False, False) for u in units}
    return _parse_systemctl_show(cp.stdout, units)


def inspect_services(spec: HostSpec) -> list[ServiceStatus]:
    rows: list[ServiceStatus] = []
    for filename, is_user in (("services", False), ("user-services", True)):
        entries = system.collect_service_entries(spec, filename)
        if not entries:
            continue
        queried = batch_systemd_query([unit for unit, _ in entries], user=is_user)
        for unit, want_disable in entries:
            state, _, runtime_failed = queried[unit]
            if want_disable:
                is_ok = state not in ("enabled", "enabled-runtime")
                is_failed = False
            else:
                is_ok = state in ("enabled", "enabled-runtime", "static")
                is_failed = runtime_failed if is_ok else False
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


def run_etc_hooks(hooks: list[ReloadHook]) -> None:
    if not hooks:
        return
    need_units = sorted({
        u
        for h in hooks
        for u in (h.require_active_unit, h.require_enabled_or_active_unit)
        if u
    })
    unit_info = batch_systemd_query(need_units, user=False) if need_units else {}

    for hook in hooks:
        if hook.require_bin and not shutil.which(hook.require_bin):
            ui.info(f"Skipped hook '{hook.name}' ({hook.require_bin} not installed yet)")
            continue
        if hook.require_active_unit:
            _, is_active, _ = unit_info.get(hook.require_active_unit, ("not-found", False, False))
            if not is_active:
                ui.info(f"Skipped hook '{hook.name}' ({hook.require_active_unit} not active)")
                continue
        if hook.require_enabled_or_active_unit:
            ufs, is_active, _ = unit_info.get(hook.require_enabled_or_active_unit, ("not-found", False, False))
            if not is_active and ufs not in ("enabled", "enabled-runtime"):
                ui.info(f"Skipped hook '{hook.name}' ({hook.require_enabled_or_active_unit} not enabled)")
                continue

        if hook.validate_cmd:
            vcp = system.run(list(hook.validate_cmd), sudo=True, check=False, capture=True)
            if vcp.returncode != 0:
                detail = (vcp.stderr or vcp.stdout).strip().splitlines()[:2]
                ui.fail(f"Validation failed for '{hook.name}' — skipped reload: {' | '.join(detail)}")
                continue

        ui.info(f"Running hook: {hook.label}")
        system.run(list(hook.apply_cmd), sudo=True)
        ui.ok(f"Applied hook '{hook.name}'")


# ---------------------------------------------------------------------------
# Pluggable Layer implementations
# ---------------------------------------------------------------------------

class PortageLayer:
    name = "portage"

    def reconcile(self, ctx: Context, spec: HostSpec, *, dry_run: bool, explicit: bool = False) -> bool:
        return portage.apply_portage(ctx, spec, dry_run=dry_run)


def collect_card_data(ctx: Context, host: str) -> dict:
    """Gather structured host health & profile metrics for `card`, `--json`, and `garden status`."""
    spec = system.resolve_host(ctx, host)
    mixin_names = system.active_mixin_names(spec)
    prof, world, missing = portage.load_profile_and_world(ctx)
    svc_rows = inspect_services(spec)
    es_rows = inspect_eselect(spec)
    ks = inspect_kernel(ctx, spec)
    p_drift = len(portage.plan_portage(ctx, spec))
    e_drift = sum(1 for ch in plan_etc(ctx, spec) if ch.action != "KEEP_MODIFIED")
    s_drift = sum(1 for r in svc_rows if not r.is_ok)
    es_drift = sum(1 for r in es_rows if not r.is_ok)
    k_seed = 1 if ks.state == "SEED" else 0
    total_drift = p_drift + e_drift + s_drift + es_drift + k_seed

    profile_link = ctx.portage_dst / "make.profile"
    cur_prof = os.readlink(profile_link) if profile_link.is_symlink() else "unset"
    prof_label = cur_prof.split("profiles/", 1)[-1] if "profiles/" in cur_prof else cur_prof
    prof_repo = (
        cur_prof.split("/repos/", 1)[1].split("/profiles/", 1)[0]
        if "/repos/" in cur_prof and "/profiles/" in cur_prof
        else ctx.garden_repo_dst.name
    )

    svc_ok = sum(1 for r in svc_rows if r.is_ok and not r.is_failed)
    svc_failed = sum(1 for r in svc_rows if r.is_failed)

    if total_drift > 0:
        status_code = "drift"
    elif svc_failed:
        status_code = "service_failed"
    elif missing:
        status_code = "weave_pending"
    elif ks.state == "DIFF":
        status_code = "kernel_diff"
    else:
        status_code = "in_full_bloom"

    return {
        "host": spec.host,
        "brand": ctx.brand,
        "arch": platform.machine(),
        "kernel": platform.release(),
        "kernel_state": ks.state,
        "profile": f"{prof_repo}:{prof_label}",
        "profile_count": len(prof) if prof is not None else None,
        "world_count": len(world),
        "missing_packages": len(missing),
        "services_ok": svc_ok,
        "services_total": len(svc_rows),
        "services_failed": svc_failed,
        "eselect": {r.module: r.current for r in es_rows},
        "mixins": mixin_names,
        "drift": {
            "portage": p_drift,
            "etc": e_drift,
            "services": s_drift,
            "eselect": es_drift,
            "kernel_seed": k_seed,
        },
        "drift_total": total_drift,
        "status": status_code,
    }


def _snapshot_etc_hashes(ctx: Context, spec: HostSpec) -> dict[str, str]:
    etc_map, tmpl_vars = system.render_etc_map(ctx, spec)
    return {
        rel.as_posix(): _sha256_bytes(system.read_etc_content(ctx, spec, src, tmpl_vars))
        for rel, src in etc_map.items()
    }


class EtcLayer:
    name = "etc"

    def reconcile(self, ctx: Context, spec: HostSpec, *, dry_run: bool, explicit: bool = False) -> bool:
        ui.heading(f"/etc whitelisted configs ({'preview, ' if dry_run else ''}host={spec.host})")
        diffs = plan_etc(ctx, spec)
        if not diffs:
            if not dry_run and not ctx.etc_manifest_path.is_file():
                save_etc_manifest(ctx.etc_manifest_path, _snapshot_etc_hashes(ctx, spec), sudo=True)
            ui.ok("All managed /etc files are already in bloom")
            return False

        changed_rels = [
            ch.dst.relative_to(Path("/etc"))
            for ch in diffs
            if ch.action in ("NEW", "UPDATE") or (ch.action == "PRUNE" and ch.dst.name != "nftables.conf")
        ]
        hooks = plan_etc_hooks(changed_rels)

        for ch in diffs:
            if ch.action == "PRUNE":
                if dry_run:
                    ui.warn(f"[PRUNE] {ch.dst} (no longer declared by active mixins/host)")
                else:
                    ui.info(f"Pruning orphaned {ch.dst}")
                    system.run(["rm", "-f", str(ch.dst)], sudo=True)
            elif ch.action == "KEEP_MODIFIED":
                ui.warn(f"[KEEP]  {ch.dst} (removed from config, but modified on disk — remove manually if unwanted)")
            else:
                assert ch.src is not None
                rel_src = ctx.rel_display(ch.src)
                if dry_run:
                    ui.warn(f"[{ch.action}] {ch.dst} ({ch.mode:o}) <- {rel_src}")
                else:
                    ui.info(f"Installing {ch.dst} ({ch.mode:o})")
                    if ch.src.suffix == ".tmpl" and ch.content is not None:
                        with tempfile.NamedTemporaryFile("wb", delete=False) as tf:
                            tf.write(ch.content)
                            tmp_path = Path(tf.name)
                        try:
                            system.run(
                                ["install", "-D", "-m", f"{ch.mode:o}", "-o", "root", "-g", "root", str(tmp_path), str(ch.dst)],
                                sudo=True,
                            )
                        finally:
                            tmp_path.unlink(missing_ok=True)
                    else:
                        system.run(
                            ["install", "-D", "-m", f"{ch.mode:o}", "-o", "root", "-g", "root", str(ch.src), str(ch.dst)],
                            sudo=True,
                        )

        if dry_run:
            for hook in hooks:
                ui.info(f"[HOOK] {hook.label}")
        else:
            save_etc_manifest(ctx.etc_manifest_path, _snapshot_etc_hashes(ctx, spec), sudo=True)
            run_etc_hooks(hooks)
            ui.ok("Applied managed /etc files")
        return any(ch.action != "KEEP_MODIFIED" for ch in diffs)


class ServicesLayer:
    name = "services"

    def reconcile(self, ctx: Context, spec: HostSpec, *, dry_run: bool, explicit: bool = False) -> bool:
        ui.heading(f"Systemd services ({'check' if dry_run else 'bloom'}, host={spec.host})")
        rows = inspect_services(spec)
        if not rows:
            ui.info(f"No services declared for host={spec.host}")
            return False

        changed = False
        to_enable: dict[bool, list[str]] = {False: [], True: []}
        to_disable: dict[bool, list[str]] = {False: [], True: []}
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
                if dry_run:
                    ui.warn(f"[DISABLE] ({scope}) {row.unit:<36} ({row.state})")
                else:
                    to_disable[row.is_user].append(row.unit)
            else:
                if dry_run:
                    ui.warn(f"[ENABLE]  ({scope}) {row.unit:<36} ({row.state})")
                else:
                    to_enable[row.is_user].append(row.unit)

        for is_user in (False, True):
            scope = "user" if is_user else "system"
            base_cmd = ["systemctl", "--user"] if is_user else ["systemctl"]
            if to_disable[is_user]:
                ui.info(f"Disabling ({scope}): {', '.join(to_disable[is_user])}")
                system.run([*base_cmd, "disable", "--now", *to_disable[is_user]], sudo=not is_user)
            if to_enable[is_user]:
                if is_user:
                    ui.info(f"Enabling (user): {', '.join(to_enable[is_user])}")
                    system.run([*base_cmd, "enable", "--now", *to_enable[is_user]], sudo=False)
                else:
                    ui.info(f"Enabling (system): {', '.join(to_enable[is_user])}")
                    system.run([*base_cmd, "enable", *to_enable[is_user]], sudo=True)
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
