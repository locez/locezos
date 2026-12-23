"""Declarative layers, single-pass /etc reconciliation, host inspection & card/status/diff/bloom."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, make_dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tomllib
from typing import Callable

from . import config, grimoire, kernel, pacman, portage, realm, system, ui, veil
from .context import Context, EselectStatus, EtcChange, HostSpec, KernelStatus, ServiceStatus

DEFAULT_SERVICES_MANIFEST = Path("/var/lib/locezos/managed-services.json")
REMOTE_TRANSPORT_UNITS = frozenset({
    "sshd.service",
    "ssh.service",
    "tailscaled.service",
    "tsshd.service",
    "systemd-networkd.service",
    "NetworkManager.service",
})
_REMOTE_TRANSPORT_CANON = frozenset({*(u.lower() for u in REMOTE_TRANSPORT_UNITS), "sshd.socket", "ssh.socket"})
_SAFE_UNIT_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.:@-]*\Z")

ReloadHook = make_dataclass("ReloadHook", [("name", str), ("label", str), ("apply_cmd", tuple[str, ...]), ("validate_cmd", tuple[str, ...] | None, None), ("require_bin", str | None, None), ("require_active_unit", str | None, None), ("require_enabled_or_active_unit", str | None, None)], frozen=True)
EtcHookRule = make_dataclass("EtcHookRule", [("exact", tuple[Path, ...]), ("prefixes", tuple[tuple[str, ...], ...]), ("hook", ReloadHook)], frozen=True)
_hr = lambda ex, pf, nm, cmd, rb, val=None, act=None, en=None: EtcHookRule(tuple(Path(p) for p in ex), pf, ReloadHook(nm, f"{' '.join(val)} && {' '.join(cmd)}" if val else " ".join(cmd), cmd, val, rb, act, en))
ETC_HOOK_RULES: tuple[EtcHookRule, ...] = (
    _hr((), (("systemd", "system"), ("systemd", "system.conf.d")), "systemd-reload", ("systemctl", "daemon-reload"), "systemctl"),
    _hr(("sysctl.conf",), (("sysctl.d",),), "sysctl", ("sysctl", "--system"), "sysctl"),
    _hr((), (("udev", "rules.d"),), "udev", ("udevadm", "control", "--reload-rules"), "udevadm"),
    _hr(("locale.gen",), (), "locale-gen", ("locale-gen",), "locale-gen"),
    _hr(("ssh/sshd_config",), (("ssh", "sshd_config.d"),), "sshd", ("systemctl", "reload", "sshd.service"), "sshd", ("sshd", "-t"), act="sshd.service"),
    _hr(("nftables.conf",), (("nftables.d",),), "nftables", ("systemctl", "restart", "nftables-load.service"), "nft", ("nft", "-c", "-f", "/etc/nftables.conf"), en="nftables-load.service"),
    _hr((), (("fail2ban",),), "fail2ban", ("systemctl", "reload-or-restart", "fail2ban.service"), "systemctl", act="fail2ban.service"),
    _hr((), (("systemd", "journald.conf.d"),), "journald", ("systemctl", "reload-or-restart", "systemd-journald.service"), "systemctl", act="systemd-journald.service"),
    _hr((), (("fonts",),), "fontconfig", ("fc-cache", "-f"), "fc-cache"),
)

_URL_CREDS_RE = re.compile(r"^(https?://)[^/@\s]+@")
_sha256_bytes = kernel.sha256_bytes
_norm_unit = lambda u: u if "." in u else f"{u}.service"
def _clean_manifest_unit(raw: object) -> str | None:
    if not isinstance(raw, str) or not (u := raw.strip()) or ".." in u or not _SAFE_UNIT_RE.match(u):
        return None
    return _norm_unit(u)
def _is_remote_transport(unit: str) -> bool:
    if not isinstance(unit, str) or not (u := unit.strip()):
        return False
    stem, _, kind = _norm_unit(u).lower().rpartition(".")
    return f"{stem.split('@', 1)[0]}.{kind}" in _REMOTE_TRANSPORT_CANON
kernel_config_path = lambda spec: spec.host_dir / "kernel" / "config"
etc_change_dicts = lambda ctx, changes, *, include_mode=False: [{"action": c.action, "dst": str(c.dst), "src": ctx.rel_display(c.src) if c.src else None, **({"mode": f"{c.mode:o}"} if include_mode else {})} for c in changes]
def plan_etc(ctx: Context, spec: HostSpec, etc_root: Path = Path("/etc"), *, fhs_roots: dict[str, Path] | None = None) -> list[EtcChange]:
    return _plan_etc_full(ctx, spec, etc_root, fhs_roots)[0]
etc_changed_rels = lambda diffs, etc_root=Path("/etc"): [c.dst.relative_to(etc_root) if c.dst.is_relative_to(etc_root) else Path(c.dst.name) for c in diffs if c.action in ("NEW", "UPDATE") or (c.action == "PRUNE" and c.dst.name != "nftables.conf")]
plan_etc_hooks = lambda changed_rels: [r.hook for r in ETC_HOOK_RULES if any(p in r.exact or any(len(p.parts) >= len(x) and p.parts[: len(x)] == x for x in r.prefixes) for p in changed_rels)]
save_etc_manifest = lambda path, files, *, sudo=True: _install_bytes(path, (json.dumps({"files": dict(sorted(files.items()))}, indent=2) + "\n").encode("utf-8"), 0o644, sudo=sudo)

def _install_bytes(dst: Path, data: bytes, mode: int, *, sudo: bool = True, validate_sudoers: bool = False) -> None:
    kernel.install_file_bytes(dst, data, mode, sudo=sudo, validator="visudo" if validate_sudoers else None)
def load_etc_manifest(path: Path) -> dict[str, str]:
    try:
        f = json.loads(path.read_text(encoding="utf-8")).get("files", {}) if path.is_file() else {}
        return {k: str(v) for k, v in f.items() if system.is_canonical_rel(k)} if isinstance(f, dict) else {}
    except Exception:
        return {}

def resolve_services_manifest_path(ctx: Context | None = None, manifest_path: Path | str | None = None) -> Path:
    if manifest_path is not None:
        return Path(manifest_path).expanduser()
    if env_dir := os.environ.get("LOCEZOS_STATE_DIR", "").strip():
        return Path(env_dir).expanduser() / "managed-services.json"
    if ctx is not None and ctx.etc_manifest_path != Path("/var/lib/locezos/managed-etc.json"):
        return ctx.etc_manifest_path.parent / "managed-services.json"
    if ctx is not None and ctx.portage_dst != config.PORTAGE_DST:
        return ctx.portage_dst.parent / ".managed-services.json"
    return DEFAULT_SERVICES_MANIFEST

def load_services_manifest(path: Path) -> dict[str, list[str]]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        if not isinstance(raw, dict):
            return {"system": [], "user": []}
        return {k: (sorted({nu for u in vals if (nu := _clean_manifest_unit(u)) is not None}) if isinstance(vals := raw.get(k, []), list) else []) for k in ("system", "user")}
    except Exception:
        return {"system": [], "user": []}

def save_services_manifest(path: Path, data: dict[str, list[str]], *, sudo: bool | None = None) -> None:
    norm = {k: (sorted({nu for u in vals if (nu := _clean_manifest_unit(u)) is not None}) if isinstance(vals := data.get(k, []), list) else []) for k in ("system", "user")}
    system.atomic_write_bytes(path, (json.dumps(norm, indent=2) + "\n").encode("utf-8"), 0o644, sudo=sudo)

def _collect_managed_etc(ctx: Context, spec: HostSpec) -> tuple[dict[Path, Path], dict[str, str] | None]:
    etc_map, tvars = system.render_etc_map(ctx, spec)
    if (ht := spec.host_dir / "host.toml").is_file():
        host_cfg = system.load_host_config(spec)
        if "system" in host_cfg or "users" in host_cfg:
            is_uni = grimoire.is_unified_data(host_cfg)
            uni_etc = host_cfg.get("etc") if (is_uni and isinstance(host_cfg.get("etc"), dict)) else {}
            uni_files = host_cfg.get("files") if (is_uni and isinstance(host_cfg.get("files"), dict)) else {}
            for rel_str, (data, mode) in realm.render_realm_etc(host_cfg).items():
                if (
                    rel_str not in uni_etc
                    and f"{rel_str}.tmpl" not in uni_etc
                    and f"/etc/{rel_str}" not in uni_files
                    and f"/etc/{rel_str}.tmpl" not in uni_files
                ):
                    etc_map[Path(rel_str)] = system.VirtualEtcPath(ht, data=data, mode=mode, is_tmpl=False)
    return dict(sorted(etc_map.items())), tvars

def _resolve_extra_fhs_roots(etc_root: Path, fhs_roots: dict[str, Path] | None) -> dict[str, Path]:
    allowed = tuple(r for r in config.ALLOWED_FHS_ROOTS if r != "/etc")
    if fhs_roots is not None:
        return {r: Path(fhs_roots[r]) for r in allowed if r in fhs_roots}
    return {r: Path(r) for r in allowed} if etc_root == Path("/etc") else {}

def _extra_fhs_desired(
    ctx: Context, spec: HostSpec, root_map: dict[str, Path], tvars: dict[str, str] | None = None
) -> dict[str, dict[str, tuple[bytes, int, Path | None, str | None]]]:
    extra_maps = system.collect_fhs_extra_map(spec)
    if not extra_maps:
        return {}
    if tvars is None and any(
        (p.etc_is_tmpl if isinstance(p, system.VirtualEtcPath) else p.suffix == ".tmpl")
        for r in root_map for p in extra_maps.get(r, {}).values()
    ):
        tvars = system.build_etc_template_vars(ctx, spec)
    return {
        lroot: {
            rel.as_posix(): (system.read_etc_content(ctx, spec, src, tvars), system.desired_mode(src), src, None)
            for rel, src in entries.items()
            if not rel.is_absolute() and ".." not in rel.parts
        }
        for lroot in root_map
        if (entries := extra_maps.get(lroot))
    }

def _ledger_tracked_for_root(ledger: dict[str, dict], lroot: str) -> dict[str, str]:
    prefix = f"file:{lroot}/"
    return {
        rel: str(meta["sha256"])
        for key, meta in ledger.items()
        if key.startswith(prefix) and isinstance(meta, dict) and isinstance(meta.get("sha256"), str) and system.is_canonical_rel(rel := key[len(prefix):])
    }

def _sync_ledger_scope(
    ctx: Context,
    drop_pred: Callable[[str], bool],
    entries: dict[str, dict[str, object]],
    *,
    dry_run: bool = False,
    sudo: bool | None = None,
    ledger_path: Path | None = None,
) -> None:
    if dry_run:
        return
    lpath = kernel.resolve_ledger_path(ctx, ledger_path)
    cur = {k: v for k, v in kernel.load_ledger(lpath).items() if not drop_pred(k)}
    cur.update(entries)
    try:
        kernel.reconcile_effect_ledger(lpath, cur, dry_run=False, sudo=sudo)
    except (PermissionError, OSError):
        if lpath != kernel.DEFAULT_EFFECTS_LEDGER:
            raise

def _plan_etc_full(
    ctx: Context, spec: HostSpec, etc_root: Path = Path("/etc"), fhs_roots: dict[str, Path] | None = None
) -> tuple[list[EtcChange], dict[str, str]]:
    etc_map, tvars = _collect_managed_etc(ctx, spec)
    desired_etc = {
        rel.as_posix(): (system.read_etc_content(ctx, spec, src, tvars), system.desired_mode(src), src, "visudo" if rel.parts[:1] == ("sudoers.d",) else None)
        for rel, src in etc_map.items()
        if not rel.is_absolute() and ".." not in rel.parts
    }
    etc_ops, next_etc_tracked = kernel.plan_file_tree(etc_root, desired_etc, load_etc_manifest(ctx.etc_manifest_path))
    diffs = [EtcChange(op.action, op.dst, op.src, op.mode, op.payload) for op in etc_ops]
    if root_map := _resolve_extra_fhs_roots(etc_root, fhs_roots):
        ledger = kernel.load_ledger(kernel.resolve_ledger_path(ctx))
        desired_by_root = _extra_fhs_desired(ctx, spec, root_map, tvars)
        for lroot, aroot in sorted(root_map.items()):
            tracked_r, desired_r = _ledger_tracked_for_root(ledger, lroot), desired_by_root.get(lroot, {})
            if desired_r or tracked_r:
                ops_r, _ = kernel.plan_file_tree(aroot, desired_r, tracked_r)
                diffs.extend(EtcChange(op.action, op.dst, op.src, op.mode, op.payload) for op in ops_r)
    return diffs, {k: v for k, v in next_etc_tracked.items() if k in desired_etc}
class _SystemdQueryResult(dict):
    """dict[str, (state, active, failed)] carrying vendor-preset-enabled unit names."""

    def __init__(self, data: dict[str, tuple[str, bool, bool]], preset_enabled: frozenset[str] = frozenset()) -> None:
        super().__init__(data)
        self.preset_enabled = preset_enabled

def _parse_systemctl_show(output: str, units: list[str]) -> dict[str, tuple[str, bool, bool]]:
    res: dict[str, tuple[str, bool, bool]] = {}
    preset_on: set[str] = set()
    for u, blk in zip(units, [b for b in output.strip().split("\n\n") if b.strip()]):
        p = dict(ln.split("=", 1) for ln in blk.splitlines() if "=" in ln)
        ls, ufs, act = p.get("LoadState", "not-found").strip(), p.get("UnitFileState", "").strip(), p.get("ActiveState", "").strip()
        res[u] = ("not-found" if (ls == "not-found" or not ufs) else ufs, act == "active", act == "failed")
        if p.get("UnitFilePreset", "").strip() == "enabled":
            preset_on.add(u)
    return _SystemdQueryResult({u: res.get(u, ("not-found", False, False)) for u in units}, frozenset(preset_on))
def batch_systemd_query(units: list[str], *, user: bool) -> dict[str, tuple[str, bool, bool]]:
    if not units:
        return _SystemdQueryResult({})
    if any(not u or u.startswith("-") for u in units):
        ui.die(f"invalid systemd unit in query: {units!r}")
    cp = system.run(["systemctl", *(["--user"] if user else []), "show", "--no-pager", "--property=LoadState,UnitFileState,ActiveState,UnitFilePreset", "--", *units], check=False, capture=True)
    return _parse_systemctl_show(cp.stdout, units) if cp.returncode == 0 and cp.stdout.strip() else _SystemdQueryResult({u: ("not-found", False, False) for u in units})

def _service_entries(spec: HostSpec, is_user: bool) -> list[tuple[str, bool]]:
    entries = system.collect_service_entries(spec, "user-services" if is_user else "services")
    if is_user or not (ht := spec.host_dir / "host.toml").is_file():
        return entries
    try:
        cfg = tomllib.loads(ht.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return entries
    if not cfg.get("storage") or realm.lint_host_realm(cfg):
        return entries
    uni = grimoire.extract_service_entries(cfg, user=False) if grimoire.is_unified_data(cfg) else ()
    return list(dict([*entries, *realm.realm_services(cfg), *system.read_service_map(spec.host_dir / "services").items(), *uni]).items())
def _svc_rows(entries: list[tuple[str, bool]], is_user: bool, q: dict[str, tuple[str, bool, bool]], orphans: list[str] = ()) -> list[ServiceStatus]:  # type: ignore[assignment]
    rows = [ServiceStatus(u, is_user, dis, st, ok := (st not in ("enabled", "enabled-runtime")) if dis else (st in ("enabled", "enabled-runtime", "static")), (rf if ok else False) if not dis else False) for u, dis in entries for st, _, rf in [q[u]]]
    preset_on = getattr(q, "preset_enabled", frozenset())
    for u in orphans:
        if u in preset_on:
            continue
        st, active, _ = q[u]
        if st in ("enabled", "enabled-runtime") or (active and st != "not-found"):
            rows.append(ServiceStatus(u, is_user, True, "ORPHAN", False, False))
    return rows
def inspect_services(spec: HostSpec, *, ctx: Context | None = None, manifest_path: Path | str | None = None) -> list[ServiceStatus]:
    tracked = load_services_manifest(resolve_services_manifest_path(ctx, manifest_path))
    rows: list[ServiceStatus] = []
    for is_u in (False, True):
        entries = _service_entries(spec, is_u)
        decl = {u for u, _ in entries}
        orphs = [u for u in tracked["user" if is_u else "system"] if u not in decl]
        if all_u := [u for u, _ in entries] + orphs:
            rows.extend(_svc_rows(entries, is_u, batch_systemd_query(all_u, user=is_u), orphs))
    return rows
def _eselect_entries(spec: HostSpec) -> list[tuple[str, str]]:
    merged: dict[str, str] = {}
    for entry in system.read_entries(spec.host_dir / "eselect"):
        if len(p := entry.split(None, 1)) != 2:
            ui.die(f"invalid eselect entry in {spec.host_dir / 'eselect'}: {entry!r}")
        merged[p[0]] = p[1]
    if grimoire.is_unified_host(spec.host_dir):
        es = (grimoire.load_host_toml(spec.host_dir).get("portage") or {}).get("eselect")
        if isinstance(es, dict):
            merged.update((str(k), str(v)) for k, v in sorted(es.items()))
    return list(merged.items())
def inspect_eselect(spec: HostSpec) -> list[EselectStatus]:
    return [EselectStatus(m, cur := "".join(system.run(["eselect", "--brief", m, "show"], check=False, capture=True).stdout.split()) or "unset", t, cur == t) for m, t in _eselect_entries(spec)]
def read_live_kernel_config(ctx: Context, *, prefer_running: bool = False) -> tuple[str | None, str | None]:
    if not prefer_running and ctx.kernel_dotconfig.is_file():
        return ctx.kernel_dotconfig.read_text(errors="replace"), str(ctx.kernel_dotconfig)
    if ctx.proc_config_gz.is_file():
        import gzip
        return gzip.decompress(ctx.proc_config_gz.read_bytes()).decode("utf-8", "replace"), str(ctx.proc_config_gz)
    return None, None
def inspect_kernel(ctx: Context, spec: HostSpec) -> KernelStatus:
    if not (rcfg := kernel_config_path(spec)).is_file():
        return KernelStatus("NONE", None, None, None)
    rtxt = rcfg.read_text(errors="replace")
    if ctx.kernel_link.is_dir() and not ctx.kernel_dotconfig.is_file():
        return KernelStatus("SEED", None, None, rtxt)
    ltxt, lsrc = read_live_kernel_config(ctx)
    return KernelStatus("NO_LIVE", None, None, rtxt) if ltxt is None else KernelStatus("OK" if ltxt == rtxt else "DIFF", lsrc, ltxt, rtxt)
def run_etc_hooks(hooks: list[ReloadHook]) -> None:
    if not hooks:
        return
    need = sorted({u for h in hooks for u in (h.require_active_unit, h.require_enabled_or_active_unit) if u})
    uinfo = batch_systemd_query(need, user=False) if need else {}
    def _u(name: str) -> tuple[str, bool, bool]:
        return uinfo.get(name, ("not-found", False, False))
    for h in hooks:
        au, eu = h.require_active_unit, h.require_enabled_or_active_unit
        if h.require_bin and not shutil.which(h.require_bin):
            ui.info(f"Skipped hook '{h.name}' ({h.require_bin} not installed)")
        elif (au and not _u(au)[1]) or (eu and not (_u(eu)[1] or _u(eu)[0] in ("enabled", "enabled-runtime"))):
            ui.info(f"Skipped hook '{h.name}' ({au or eu} inactive)")
        elif h.validate_cmd and (vcp := system.run(list(h.validate_cmd), sudo=True, check=False, capture=True)).returncode != 0:
            ui.fail(f"Validation failed for '{h.name}' — skipped reload: {' | '.join((vcp.stderr or vcp.stdout).strip().splitlines()[:2])}")
        else:
            ui.info(f"Running hook: {h.label}")
            system.run(list(h.apply_cmd), sudo=True)
            ui.ok(f"Applied hook '{h.name}'")
def _popen(cmd: list[str]) -> subprocess.Popen | None:
    try:
        return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except OSError:
        return None
def pkg_provider(spec: HostSpec) -> kernel.PackageSeam:
    """Resolve the Cordis PackageSeam provider for the given host."""
    return pacman.PacmanProvider() if spec.provider == "pacman" else portage.PortageProvider()

def _spawn_host_probes(spec: HostSpec, *, ctx: Context | None = None, manifest_path: Path | str | None = None):
    tracked = load_services_manifest(resolve_services_manifest_path(ctx, manifest_path))
    svcs = []
    for is_u in (False, True):
        entries = _service_entries(spec, is_u)
        decl = {u for u, _ in entries}
        orphs = [u for u in tracked["user" if is_u else "system"] if u not in decl]
        if units := [x for x, _ in entries] + orphs:
            if any(not u or u.startswith("-") for u in units):
                ui.die(f"invalid systemd unit in query: {units!r}")
            svcs.append((entries, orphs, is_u, units, _popen(["systemctl", *(["--user"] if is_u else []), "show", "--no-pager", "--property=LoadState,UnitFileState,ActiveState,UnitFilePreset", "--", *units])))
    es = [] if spec.provider != "portage" else [(m, t, _popen(["eselect", "--brief", m, "show"])) for m, t in _eselect_entries(spec)]
    return svcs, es
def _drain_host_probes(svcs, es) -> tuple[list[ServiceStatus], list[EselectStatus]]:
    srows = [r for entries, orphs, is_u, units, p in svcs for out, rc in [(p.communicate()[0], p.returncode) if p else ("", 1)] for r in _svc_rows(entries, is_u, _parse_systemctl_show(out, units) if rc == 0 and out.strip() else {u: ("not-found", False, False) for u in units}, orphs)]
    erows = [EselectStatus(m, cur := ("".join(p.communicate()[0].split()) or "unset") if p else "unset", t, cur == t) for m, t, p in es]
    return srows, erows
def _abort_probes(probes) -> None:
    for p in (*(x[4] for x in probes[0]), *(x[2] for x in probes[1])):
        if p is not None and p.poll() is None:
            p.terminate()
            p.communicate()
def inspect_host_state(ctx: Context, spec: HostSpec, *, _probes=None) -> dict[str, object]:
    probes = _spawn_host_probes(spec, ctx=ctx) if _probes is None else _probes
    try:
        ec = plan_etc(ctx, spec)
        pdiff = pkg_provider(spec).plan(ctx, spec)
        kern = inspect_kernel(ctx, spec) if spec.provider == "portage" else KernelStatus("NONE", None, None, None)
    except BaseException:
        if _probes is None:
            _abort_probes(probes)
        raise
    svcs, es = _drain_host_probes(*probes)
    return {"provider": spec.provider, "package": pdiff, "portage": pdiff if spec.provider == "portage" else [], "pacman": pdiff if spec.provider == "pacman" else [], "etc": ec, "etc_hooks": plan_etc_hooks(etc_changed_rels(ec)), "services": svcs, "eselect": es, "kernel": kern}

def _card_extras(ctx: Context, spec: HostSpec, active_mixins: list[str]) -> tuple[list[str], dict[str, str] | None]:
    aset, vdir = set(active_mixins), spec.host_dir / "secrets"
    binpkg_on = (grimoire.unified_binhost_enabled(spec.host_dir) if grimoire.is_unified_host(spec.host_dir) else ((spec.host_dir / "binrepos.conf").is_dir() or (spec.host_dir / "binrepos.conf").is_file() or "binpkg" in aset)) if spec.provider == "portage" else False
    veil_on = (spec.host_dir / "veil.pub").is_file() or (vdir.is_dir() and not vdir.is_symlink() and any(vdir.glob("*.age")))
    badges = [b for b, on in (("pacman", spec.provider == "pacman"), ("binpkg", binpkg_on), ("hardening", "hardening" in aset), ("boot-uki", "boot-uki" in aset), ("veil", veil_on)) if on]
    share_info: dict[str, str] | None = None
    if ctx.is_split_garden and (git_p := ctx.garden_root / ".git").exists():
        cfg_p = git_p / "config"
        has_origin = (not cfg_p.is_file()) or ('[remote "origin"]' in cfg_p.read_text(encoding="utf-8", errors="replace"))
        if has_origin and (raw_u := _URL_CREDS_RE.sub(r"\1", (system.git_out(ctx.garden_root, "remote", "get-url", "origin") or "").strip())):
            g_url = ("https://github.com/" + raw_u.removeprefix("git@github.com:")) if raw_u.startswith("git@github.com:") else raw_u
            prog = ctx.prog if (config.CMD_NAME_RE.match(ctx.prog) and "." not in ctx.prog) else "locezos"
            share_info = {"garden_url": g_url, "clone_cmd": f"{prog} garden clone {g_url} && {prog} seed host --from {spec.host}"}
    return badges, share_info

def collect_card_data(ctx: Context, host: str) -> dict:
    spec = system.resolve_host(ctx, host)
    probes = _spawn_host_probes(spec, ctx=ctx)
    try:
        if spec.provider == "pacman":
            prof, world, missing, _ = pacman.load_declared_and_installed(spec)
        else:
            prof, world, missing = portage.load_profile_and_world(ctx)
        st = inspect_host_state(ctx, spec, _probes=probes)
    except BaseException:
        _abort_probes(probes)
        raise
    svcs, es, ks = st["services"], st["eselect"], st["kernel"]  # type: ignore[assignment]
    pd, ed, sd, esd, kseed = len(st["package"]), sum(1 for c in st["etc"] if c.action in ("NEW", "UPDATE", "PRUNE")), sum(1 for r in svcs if not r.is_ok), sum(1 for r in es if not r.is_ok), int(ks.state == "SEED")  # type: ignore[arg-type]
    if spec.provider == "pacman":
        profile_str = f"pacman:{spec.host}"
    else:
        cur_p = os.readlink(pl) if (pl := ctx.portage_dst / "make.profile").is_symlink() else "unset"
        plbl, prepo = (cur_p.split("profiles/", 1)[-1] if "profiles/" in cur_p else cur_p), (cur_p.split("/repos/", 1)[1].split("/profiles/", 1)[0] if "/repos/" in cur_p and "/profiles/" in cur_p else ctx.garden_repo_dst.name)
        profile_str = f"{prepo}:{plbl}"
    tot = pd + ed + sd + esd + kseed
    sok, sfail, u = sum(1 for r in svcs if r.is_ok and not r.is_failed), sum(1 for r in svcs if r.is_failed), os.uname()
    code = "drift" if tot else ("service_failed" if sfail else ("weave_pending" if missing else ("kernel_diff" if ks.state == "DIFF" else "in_full_bloom")))
    active_mixins = system.active_mixin_names(spec)
    badges, share_info = _card_extras(ctx, spec, active_mixins)
    return {
        "host": spec.host, "brand": ctx.brand, "provider": spec.provider, "arch": u.machine, "kernel": u.release, "kernel_state": ks.state,
        "profile": profile_str, "profile_count": len(prof) if prof is not None else None, "world_count": len(world),
        "missing_packages": len(missing), "services_ok": sok, "services_total": len(svcs), "services_failed": sfail,
        "eselect": {r.module: r.current for r in es}, "mixins": active_mixins, "badges": badges,
        **({"share": share_info} if share_info is not None else {}),
        "drift": {"portage": pd if spec.provider == "portage" else 0, "package": pd, "etc": ed, "services": sd, "eselect": esd, "kernel_seed": kseed}, "drift_total": tot, "status": code,
    }

def _declared_etc_hashes(ctx: Context, spec: HostSpec, *, skip: set[str] | frozenset[str] = frozenset()) -> dict[str, str]:
    etc_map, tvars = _collect_managed_etc(ctx, spec)
    return {r: _sha256_bytes(system.read_etc_content(ctx, spec, src, tvars)) for rel, src in etc_map.items() if (r := rel.as_posix()) not in skip and not rel.is_absolute() and ".." not in rel.parts}

def _reconcile_etc(
    ctx: Context,
    spec: HostSpec,
    *,
    dry_run: bool,
    explicit: bool = False,
    etc_root: Path = Path("/etc"),
    run_hooks: bool | None = None,
    fhs_roots: dict[str, Path] | None = None,
) -> bool:
    del explicit
    ui.heading(f"/etc whitelisted configs ({'preview, ' if dry_run else ''}host={spec.host})")
    is_real_etc = etc_root == Path("/etc")
    use_sudo = True if is_real_etc else system.needs_sudo(etc_root / "x")
    root_map = _resolve_extra_fhs_roots(etc_root, fhs_roots)
    fhs_prefixes = tuple(f"file:{r}/" for r in root_map)
    drop_fhs = lambda k: (k.startswith("file:/etc/") and not k.startswith("file:/etc/portage/")) or any(k.startswith(p) for p in fhs_prefixes)

    def _fhs_ledger_entries(etc_hashes: dict[str, str], extra_conflicts: dict[str, set[str]], extra_kept: dict[str, dict[str, str]]) -> dict[str, dict[str, object]]:
        out: dict[str, dict[str, object]] = {
            f"file:/etc/{r}": {"root": "/etc", "rel": r, "path": f"/etc/{r}", "sha256": h, "fiber": "provider:fhs"}
            for r, h in sorted(etc_hashes.items())
            if system.is_canonical_rel(r) and not r.startswith("portage/")
        }
        if root_map:
            desired_by_root = _extra_fhs_desired(ctx, spec, root_map, None)
            for lroot in sorted(root_map):
                for r, (data, mode, _src, _v) in sorted(desired_by_root.get(lroot, {}).items()):
                    if r not in extra_conflicts.get(lroot, set()):
                        out[f"file:{lroot}/{r}"] = {"root": lroot, "rel": r, "path": f"{lroot}/{r}", "sha256": kernel.sha256_bytes(data), "mode": f"{mode:o}", "fiber": "host:files"}
                for r, h in sorted(extra_kept.get(lroot, {}).items()):
                    out.setdefault(f"file:{lroot}/{r}", {"root": lroot, "rel": r, "path": f"{lroot}/{r}", "sha256": h, "fiber": "host:files"})
        return out

    diffs = plan_etc(ctx, spec) if (is_real_etc and fhs_roots is None) else plan_etc(ctx, spec, etc_root=etc_root, fhs_roots=fhs_roots)
    if not diffs:
        if not dry_run:
            wh = _declared_etc_hashes(ctx, spec)
            if not ctx.etc_manifest_path.is_file() and wh:
                save_etc_manifest(ctx.etc_manifest_path, wh, sudo=use_sudo)
            entries = _fhs_ledger_entries(wh, {}, {})
            if entries or any(drop_fhs(k) for k in kernel.load_ledger(kernel.resolve_ledger_path(ctx))):
                _sync_ledger_scope(ctx, drop_fhs, entries, dry_run=False, sudo=None)
        ui.ok("All managed /etc files are already in bloom")
        return False

    etc_only_diffs = [ch for ch in diffs if not any(ch.dst.is_relative_to(ar) for ar in root_map.values())]
    hooks = plan_etc_hooks(etc_changed_rels(etc_only_diffs, etc_root))
    manifest = {} if dry_run else load_etc_manifest(ctx.etc_manifest_path)
    old_ledger = {} if (dry_run or not root_map) else kernel.load_ledger(kernel.resolve_ledger_path(ctx))
    etc_mutated = extra_mutated = False
    etc_conflicts: set[str] = set()
    extra_conflicts: dict[str, set[str]] = {}
    extra_kept: dict[str, dict[str, str]] = {}

    for ch in diffs:
        lroot, aroot, rstr = "/etc", etc_root, (ch.dst.relative_to(etc_root).as_posix() if ch.dst.is_relative_to(etc_root) else ch.dst.name)
        for lr, ar in root_map.items():
            if ch.dst.is_relative_to(ar):
                lroot, aroot, rstr = lr, ar, ch.dst.relative_to(ar).as_posix()
                break
        ch_sudo = use_sudo if lroot == "/etc" else ((aroot == Path(lroot)) or system.needs_sudo(aroot / "x"))
        if ch.action in ("KEEP_MODIFIED", "CONFLICT_DIR"):
            if ch.action == "CONFLICT_DIR":
                (etc_conflicts if lroot == "/etc" else extra_conflicts.setdefault(lroot, set())).add(rstr)
            elif lroot != "/etc" and isinstance(meta := old_ledger.get(f"file:{lroot}/{rstr}"), dict) and isinstance(meta.get("sha256"), str):
                extra_kept.setdefault(lroot, {})[rstr] = str(meta["sha256"])
            (ui.warn if ch.action == "KEEP_MODIFIED" else ui.fail)(f"[{'KEEP] ' if ch.action == 'KEEP_MODIFIED' else 'CONFLICT]'} {ch.dst}")
        elif dry_run:
            ui.warn(f"[PRUNE] {ch.dst}" if ch.action == "PRUNE" else f"[{ch.action}] {ch.dst} ({ch.mode:o}) <- {ctx.rel_display(ch.src)}")  # type: ignore[arg-type]
        elif ch.action == "PRUNE":
            system.run(["rm", "-f", str(ch.dst)], sudo=True) if ch_sudo else ch.dst.unlink(missing_ok=True)
            kernel.prune_empty_dirs(ch.dst, aroot, sudo=ch_sudo)
            if lroot == "/etc":
                manifest.pop(rstr, None)
                etc_mutated = True
            else:
                extra_mutated = True
        else:
            assert ch.src is not None
            is_sudoers = lroot == "/etc" and Path(rstr).parts[:1] == ("sudoers.d",)
            payload = ch.content if ch.content is not None else ch.src.read_bytes()
            kernel.install_file_bytes(ch.dst, payload, ch.mode, sudo=ch_sudo, validator="visudo" if is_sudoers else None)
            if lroot == "/etc":
                manifest[rstr] = kernel.sha256_bytes(payload)
                etc_mutated = True
            else:
                extra_mutated = True
    if dry_run:
        for h in hooks:
            ui.info(f"[HOOK] {h.label}")
        return any(c.action in ("NEW", "UPDATE", "PRUNE") for c in diffs)
    if etc_mutated or extra_mutated:
        final_etc = {**manifest, **_declared_etc_hashes(ctx, spec, skip=etc_conflicts)}
        if etc_mutated:
            save_etc_manifest(ctx.etc_manifest_path, final_etc, sudo=use_sudo)
        _sync_ledger_scope(ctx, drop_fhs, _fhs_ledger_entries(final_etc, extra_conflicts, extra_kept), dry_run=False, sudo=None)
        if etc_mutated and ((etc_root.resolve() == Path("/etc").resolve()) if run_hooks is None else run_hooks):
            run_etc_hooks(hooks)
        ui.ok("Applied managed /etc files")
    return etc_mutated or extra_mutated

def _sync_services_ledger(ctx: Context, tracked: dict[str, list[str]], *, manifest_path: Path | str | None = None) -> None:
    lpath = (Path(manifest_path).expanduser().parent / "effects.json") if (manifest_path is not None and ctx.etc_manifest_path == Path("/var/lib/locezos/managed-etc.json") and ctx.portage_dst == config.PORTAGE_DST) else None
    entries: dict[str, dict[str, object]] = {
        f"unit:{sc}:{u}": {"scope": sc, "unit": u, "action": "enable", "fiber": "provider:systemd"}
        for sc in ("system", "user")
        for u in tracked.get(sc, ())
    }
    _sync_ledger_scope(ctx, lambda k: k.startswith("unit:"), entries, dry_run=False, sudo=None, ledger_path=lpath)

def _reconcile_services(ctx: Context, spec: HostSpec, *, dry_run: bool, explicit: bool = False, manifest_path: Path | str | None = None) -> bool:
    ui.heading(f"Systemd services ({'check' if dry_run else 'bloom'}, host={spec.host})")
    mpath = resolve_services_manifest_path(ctx, manifest_path)
    old_tracked = load_services_manifest(mpath)
    rows = inspect_services(spec, ctx=ctx, manifest_path=manifest_path) if manifest_path is not None else inspect_services(spec, ctx=ctx)
    if not rows:
        if not dry_run and (old_tracked["system"] or old_tracked["user"]):
            save_services_manifest(mpath, {"system": [], "user": []})
            _sync_services_ledger(ctx, {"system": [], "user": []}, manifest_path=manifest_path)
        ui.info(f"No services declared for host={spec.host}")
        return False
    changed = False
    en: dict[bool, list[str]] = {False: [], True: []}
    exp_dis_safe: dict[bool, list[str]] = {False: [], True: []}
    exp_dis_now: dict[bool, list[str]] = {False: [], True: []}
    orph_dis_safe: dict[bool, list[str]] = {False: [], True: []}
    orph_dis_now: dict[bool, list[str]] = {False: [], True: []}
    target_tracked: dict[str, list[str]] = {"system": [], "user": []}
    for r in rows:
        sc = "user" if r.is_user else "system"
        if not r.want_disable and r.state not in ("not-found", "static"):
            target_tracked[sc].append(r.unit)
        if r.is_failed or r.is_ok:
            (ui.fail if r.is_failed else ui.ok)(f"({sc}) {r.unit:<38} ({r.state}{', FAILED!' if r.is_failed else ''})")
        elif not r.want_disable and r.state == "not-found":
            ui.warn(f"[PENDING] ({sc}) {r.unit:<36} (run '{ctx.prog} weave' first)")
        else:
            changed = True
            is_transport = _is_remote_transport(r.unit)
            if dry_run:
                note = " — kept active to avoid cutting remote session" if (r.want_disable and is_transport) else ""
                ui.warn(f"[{'DISABLE' if r.want_disable else 'ENABLE':<7}] ({sc}) {r.unit:<36} ({r.state}{note})")
            elif not r.want_disable:
                en[r.is_user].append(r.unit)
            elif r.state == "ORPHAN":
                (orph_dis_safe if is_transport else orph_dis_now)[r.is_user].append(r.unit)
            else:
                (exp_dis_safe if is_transport else exp_dis_now)[r.is_user].append(r.unit)
    if dry_run:
        return changed
    for u in (False, True):
        base = ["systemctl", "--user"] if u else ["systemctl"]
        if en[u]:
            system.run([*base, "enable", *(["--now"] if u else []), "--", *en[u]], sudo=not u)
    for u in (False, True):
        base = ["systemctl", "--user"] if u else ["systemctl"]
        if exp_dis_safe[u]:
            system.run([*base, "disable", "--", *exp_dis_safe[u]], sudo=not u)
            for unit in exp_dis_safe[u]:
                ui.info(f"Disabled {unit} (kept active to avoid cutting remote session; stop manually or reboot)")
        if exp_dis_now[u]:
            system.run([*base, "disable", "--now", "--", *exp_dis_now[u]], sudo=not u)
    target_tracked = {k: sorted(set(v)) for k, v in target_tracked.items()}
    if target_tracked != old_tracked:
        save_services_manifest(mpath, target_tracked)
        _sync_services_ledger(ctx, target_tracked, manifest_path=manifest_path)
    failed_orphans: dict[str, list[str]] = {"system": [], "user": []}
    for u in (False, True):
        sc, base = ("user" if u else "system"), (["systemctl", "--user"] if u else ["systemctl"])
        for unit in orph_dis_safe[u]:
            cp = system.run([*base, "disable", "--", unit], sudo=not u, check=False)
            if cp is not None and cp.returncode != 0:
                failed_orphans[sc].append(unit)
                ui.warn(f"Failed to disable orphan {unit} (rc={cp.returncode}); kept in managed-services.json for retry")
            else:
                ui.info(f"Disabled orphan {unit} (kept active to avoid cutting remote session; stop manually or reboot)")
        for unit in orph_dis_now[u]:
            cp = system.run([*base, "disable", "--now", "--", unit], sudo=not u, check=False)
            if cp is not None and cp.returncode != 0:
                failed_orphans[sc].append(unit)
                ui.warn(f"Failed to disable orphan {unit} (rc={cp.returncode}); kept in managed-services.json for retry")
    if failed_orphans["system"] or failed_orphans["user"]:
        retry_tracked = {k: sorted(set(target_tracked[k]) | set(failed_orphans[k])) for k in ("system", "user")}
        save_services_manifest(mpath, retry_tracked)
        _sync_services_ledger(ctx, retry_tracked, manifest_path=manifest_path)
    return changed
def _reconcile_eselect(ctx: Context, spec: HostSpec, *, dry_run: bool, explicit: bool = False) -> bool:
    ui.heading(f"eselect defaults ({'check' if dry_run else 'bloom'}, host={spec.host})")
    if not (rows := inspect_eselect(spec)):
        ui.info(f"No eselect defaults declared for host={spec.host}")
        return False
    for r in rows:
        ui.ok(f"{r.module:<14} {r.current}") if r.is_ok else (ui.warn(f"[SET] {r.module:<10} {r.current} -> {r.target}") if dry_run else system.run(["eselect", r.module, "set", r.target], sudo=True))
    return any(not r.is_ok for r in rows)
def _reconcile_kernel(ctx: Context, spec: HostSpec, *, dry_run: bool, explicit: bool = False) -> bool:
    ui.heading(f"Kernel .config ({'preview, ' if dry_run else ''}host={spec.host})")
    rcfg, ks = kernel_config_path(spec), inspect_kernel(ctx, spec)
    if ks.state == "NONE":
        ui.info(f"No kernel config tracked for host={spec.host}")
        return False
    rel = ctx.rel_display(rcfg)
    if (explicit and not ctx.kernel_link.is_dir()) or ks.state in ("OK", "NO_LIVE") or (ks.state == "DIFF" and not explicit):
        (ui.ok if ks.state == "OK" else (ui.warn if ks.state == "DIFF" else ui.info))(f"{ks.live_src} {'matches' if ks.state == 'OK' else 'differs from'} {rel}" if ks.state in ("OK", "DIFF") else f"Skipped kernel ({rel})")
        return False
    if dry_run:
        ui.warn(f"[{'SEED' if ks.state == 'SEED' else 'UPDATE'}] {ctx.kernel_dotconfig} (644) <- {rel}")
        return True
    system.run(["install", "-m", "644", "-o", "root", "-g", "root", str(rcfg), str(ctx.kernel_dotconfig)], sudo=True)
    ui.ok(f"{'Seeded' if ks.state == 'SEED' else 'Deployed'} {ctx.kernel_dotconfig} <- {rel}")
    return True

def _reconcile_realm(ctx: Context, spec: HostSpec, *, dry_run: bool, explicit: bool = False) -> bool:
    if not ((spec.host_dir / "host.toml").is_file() and any(k in system.load_host_config(spec) for k in ("system", "users", "storage"))):
        if explicit:
            ui.heading(f"Host realm ({'preview, ' if dry_run else ''}host={spec.host})")
            ui.info(f"No host realm declared for host={spec.host}")
        return False
    try:
        return realm.reconcile_realm(ctx, spec, dry_run=dry_run, explicit=explicit)
    except (PermissionError, RuntimeError) as exc:
        if dry_run:
            ui.warn(f"Skipped host realm preview ({exc})")
            return False
        raise
def _reconcile_veil(ctx: Context, spec: HostSpec, *, dry_run: bool, explicit: bool = False, out_dir: Path | None = None) -> bool:
    sdir, target_out = spec.host_dir / "secrets", (veil.DEFAULT_OUT_DIR if out_dir is None else Path(out_dir))
    has_age = sdir.is_dir() and not sdir.is_symlink() and any(sdir.glob("*.age"))
    try:
        has_live = veil.has_live_secrets(target_out) if not has_age else False
    except PermissionError as exc:
        if dry_run:
            if explicit or (spec.host_dir / "veil.pub").is_file():
                ui.heading(f"Veil secrets ({'preview, ' if dry_run else ''}host={spec.host})")
                ui.warn(f"Skipped Veil preview ({exc}; re-run with sudo)")
            return False
        raise
    if not has_age and not has_live and not (explicit and (spec.host_dir / "veil.pub").is_file()):
        if explicit:
            ui.heading(f"Veil secrets ({'preview, ' if dry_run else ''}host={spec.host})")
            ui.info(f"No Veil secrets declared for host={spec.host}")
        return False
    ui.heading(f"Veil secrets ({'preview, ' if dry_run else ''}host={spec.host})")
    try:
        kw = {"out_dir": target_out} if out_dir is not None else {}
        changed = veil.reveal_secrets(ctx, spec, dry_run=dry_run, explicit=explicit, **kw)
    except PermissionError as exc:
        if dry_run:
            ui.warn(f"Skipped Veil preview ({exc}; re-run with sudo)")
            return False
        raise
    if not dry_run:
        ui.ok(f"Reconciled Veil secrets in {target_out}" if changed else "Veil secrets are already up to date")
    return changed

class _FhsProvider:
    def __init__(self, etc_root: Path, fhs_roots: dict[str, Path]) -> None:
        self._roots = sorted((etc_root, *fhs_roots.values()), key=lambda p: len(p.as_posix()), reverse=True)

    def put_file(self, path: Path, payload: bytes, mode: int = 0o644, *, fiber_id: str = "", validator: str | None = None, hook_tag: str | None = None, protect: bool = False) -> kernel.FileEffect:
        root = next((r for r in self._roots if path.is_relative_to(r)), path.parent)
        return kernel.FileEffect(path, root, path.relative_to(root).as_posix(), payload, mode, fiber_id, validator, hook_tag, protect)

    def put_block(self, path: Path, marker: str, lines: tuple[str, ...], *, fiber_id: str = "", mode: int = 0o600) -> kernel.BlockEffect:
        return kernel.BlockEffect(path, marker, lines, fiber_id, mode)


class _SystemdProvider:
    @property
    def name(self) -> str:
        return "systemd"

    def enable(self, unit: str, *, scope: str = "system", fiber_id: str = "") -> kernel.UnitEffect:
        return kernel.UnitEffect(_norm_unit(unit), scope, "enable", fiber_id, remote_safe=False)

    def disable(self, unit: str, *, scope: str = "system", fiber_id: str = "", remote_safe: bool = False) -> kernel.UnitEffect:
        nu = _norm_unit(unit)
        return kernel.UnitEffect(nu, scope, "disable", fiber_id, remote_safe=remote_safe or _is_remote_transport(nu))


class _NftablesProvider:
    def __init__(self) -> None:
        self.rules: list[tuple[str, str, str]] = []

    @property
    def name(self) -> str:
        return "nftables"

    def open_port(self, proto: str, port: str, source: str) -> None:
        entry = (proto, str(port), source)
        if entry not in self.rules:
            self.rules.append(entry)


def _walk_etc_dir(base: Path) -> dict[Path, Path]:
    out: dict[Path, Path] = {}
    if not (ed := base / "etc").is_dir():
        return out
    for src in sorted((p for p in ed.rglob("*") if p.is_file()), key=lambda p: (p.suffix != ".tmpl", p)):
        rel = system.etc_rel_path(ed, src)
        if rel.parts[:1] != ("portage",):
            out[rel] = src
    return out


def build_host_fibers(
    ctx: Context,
    spec: HostSpec,
    *,
    etc_root: Path = Path("/etc"),
    fhs_roots: dict[str, Path] | None = None,
) -> kernel.FiberContext:
    """Resolve Three-Role Seam providers, active mixin consumers & host:files via Cordis FiberContext."""
    fctx = kernel.FiberContext()
    host_cfg = system.load_host_config(spec) if (spec.host_dir / "host.toml").is_file() else {}
    is_uni = grimoire.is_unified_data(host_cfg)
    mixins_meta = system.load_merged_toml(ctx, "profiles/mixins.toml")
    base_etc_map, tvars = system.render_etc_map(ctx, spec)
    extra_roots = {r: Path(fhs_roots[r]) for r in config.ALLOWED_FHS_ROOTS if r != "/etc" and fhs_roots and r in fhs_roots}
    for r in config.ALLOWED_FHS_ROOTS:
        if r != "/etc":
            extra_roots.setdefault(r, Path(r))

    mixin_dirs: dict[str, list[Path]] = {}
    ancestors: dict[str, set[str]] = {}
    for mdir in spec.active_mixins:
        mixin_dirs.setdefault(mdir.name, []).append(mdir)
        ancestors.setdefault(mdir.name, set()).update(a.name for a in system.resolve_mixin_chain(ctx, mdir) if a.name != mdir.name)
    active_names = list(mixin_dirs)
    descendants = {m: {o for o in active_names if m in ancestors.get(o, set())} for m in active_names}

    mixin_etc: dict[str, dict[Path, Path]] = {}
    mixin_sys: dict[str, dict[str, bool]] = {}
    mixin_usr: dict[str, dict[str, bool]] = {}
    for mname, mdirs in mixin_dirs.items():
        em, sm, um = {}, {}, {}
        for md in mdirs:
            em.update(_walk_etc_dir(md))
            sm.update(system.read_service_map(md / "services"))
            um.update(system.read_service_map(md / "user-services"))
        mixin_etc[mname], mixin_sys[mname], mixin_usr[mname] = em, sm, um

    host_etc: dict[Path, Path] = _walk_etc_dir(spec.host_dir)
    if is_uni:
        for trel, rbytes, mode, is_t, src_p in grimoire.resolve_etc_entries(host_cfg, spec.host_dir):
            host_etc[Path(trel)] = system.VirtualEtcPath(src_p or (spec.host_dir / "host.toml"), data=None if src_p else rbytes, mode=mode, is_tmpl=is_t, real_src=src_p)
    host_sys = {**system.read_service_map(spec.host_dir / "services"), **(dict(grimoire.extract_service_entries(host_cfg, user=False)) if is_uni else {})}
    host_usr = {**system.read_service_map(spec.host_dir / "user-services"), **(dict(grimoire.extract_service_entries(host_cfg, user=True)) if is_uni else {})}

    has_realm = bool(host_cfg and any(k in host_cfg for k in ("system", "users", "storage")) and not realm.lint_host_realm(host_cfg))
    realm_etc = {Path(r): v for r, v in realm.render_realm_etc(host_cfg).items() if Path(r) not in host_etc} if has_realm else {}
    realm_svcs = [it for it in realm.realm_services(host_cfg) if it[0] not in host_sys] if has_realm else []
    realm_sys = {u for u, _ in realm_svcs}

    owned_etc = set(host_etc) | set(realm_etc) | {r for em in mixin_etc.values() for r in em}
    common_etc: dict[Path, Path] = {}
    for cdir in spec.common_dirs:
        for rel, src in _walk_etc_dir(cdir).items():
            if rel not in owned_etc:
                common_etc[rel] = src
    provider_etc: dict[Path, Path] = {}
    for pdir in spec.provider_dirs:
        for rel, src in _walk_etc_dir(pdir).items():
            if rel not in owned_etc and rel not in common_etc:
                provider_etc[rel] = src

    net_cfg = host_cfg.get("network") if isinstance(host_cfg.get("network"), dict) else {}
    has_firewall = ("hardening" in active_names) or bool(net_cfg) or (Path("nftables.conf") in base_etc_map)
    sdir = spec.host_dir / "secrets"
    has_veil = (spec.host_dir / "veil.pub").is_file() or (sdir.is_dir() and not sdir.is_symlink() and any(sdir.glob("*.age")))

    def _setup_fhs(scope: kernel.FiberScope) -> None:
        prov = _FhsProvider(etc_root, extra_roots)
        scope.provide("fhs", prov)
        for rel, src in sorted(common_etc.items()):
            scope.emit(prov.put_file(etc_root / rel, system.read_etc_content(ctx, spec, src, tvars), system.desired_mode(src), fiber_id="provider:fhs"))

    def _setup_pkg(scope: kernel.FiberScope) -> None:
        prov = pkg_provider(spec)
        fid = f"provider:{prov.name}"
        scope.provide("package", prov)
        effs = prov.compile_effects(ctx, spec, etc_root=etc_root) if isinstance(prov, pacman.PacmanProvider) else prov.compile_effects(ctx, spec)
        for eff in effs:
            scope.emit(eff)
        if (fhs := scope.service("fhs")) is not None:
            for rel, src in sorted(provider_etc.items()):
                scope.emit(fhs.put_file(etc_root / rel, system.read_etc_content(ctx, spec, src, tvars), system.desired_mode(src), fiber_id=fid))

    def _setup_systemd(scope: kernel.FiberScope) -> None:
        prov = _SystemdProvider()
        scope.provide("init", prov)
        for sc, smap in (("system", host_sys), ("user", host_usr)):
            for unit, dis in sorted(smap.items()):
                scope.emit(prov.disable(unit, scope=sc, fiber_id="provider:systemd") if dis else prov.enable(unit, scope=sc, fiber_id="provider:systemd"))

    def _setup_firewall(scope: kernel.FiberScope) -> None:
        prov = _NftablesProvider()
        scope.provide("firewall", prov)
        prov.open_port("tcp", str(net_cfg.get("ssh_port", 22)), "host:network")
        for p in net_cfg.get("open_tcp_ports", ()):
            prov.open_port("tcp", str(p), "host:network")
        for p in net_cfg.get("open_udp_ports", ()):
            prov.open_port("udp", str(p), "host:network")

    def _setup_realm(scope: kernel.FiberScope) -> None:
        scope.provide("realm", True)
        if (fhs := scope.service("fhs")) is not None:
            for rel, (data, mode) in sorted(realm_etc.items()):
                scope.emit(fhs.put_file(etc_root / rel, data, mode, fiber_id="provider:realm", validator="visudo" if rel.parts[:1] == ("sudoers.d",) else None))
            for uname, ucfg in sorted((host_cfg.get("users") or {}).items()):
                if isinstance(ucfg, dict) and isinstance(ks := ucfg.get("ssh_keys"), list) and ks:
                    scope.emit(fhs.put_block(Path(f"/home/{uname}/.ssh/authorized_keys"), realm.AUTH_KEYS_BEGIN, tuple(str(k) for k in ks), fiber_id="provider:realm"))
        if (init := scope.service("init")) is not None:
            for unit, dis in realm_svcs:
                scope.emit(init.disable(unit, scope="system", fiber_id="provider:realm") if dis else init.enable(unit, scope="system", fiber_id="provider:realm"))

    def _setup_veil(scope: kernel.FiberScope) -> None:
        scope.provide("veil", True)
        if sdir.is_dir() and not sdir.is_symlink():
            for fp in sorted(sdir.glob("*.age")):
                if fp.is_file() and not fp.is_symlink():
                    scope.emit(kernel.SecretEffect(veil.DEFAULT_OUT_DIR / fp.name.removesuffix(".age"), fp, "provider:veil"))

    def _make_mixin_setup(mname: str) -> Callable[[kernel.FiberScope], None]:
        desc = descendants[mname]
        desc_etc = {r for d in desc for r in mixin_etc[d]}
        desc_sys = {u for d in desc for u in mixin_sys[d]}
        desc_usr = {u for d in desc for u in mixin_usr[d]}

        def _setup(scope: kernel.FiberScope) -> None:
            if (fw := scope.service("firewall")) is not None and isinstance(meta := mixins_meta.get(mname), dict):
                for p in meta.get("open_tcp", ()):
                    fw.open_port("tcp", str(p), f"mixin:{mname}")
                for p in meta.get("open_udp", ()):
                    fw.open_port("udp", str(p), f"mixin:{mname}")
            if (fhs := scope.service("fhs")) is not None:
                for rel, src in sorted(mixin_etc[mname].items()):
                    if rel not in desc_etc and rel not in host_etc and rel not in realm_etc:
                        scope.emit(fhs.put_file(etc_root / rel, system.read_etc_content(ctx, spec, src, tvars), system.desired_mode(src), fiber_id=f"mixin:{mname}", validator="visudo" if rel.parts[:1] == ("sudoers.d",) else None))
            if (init := scope.service("init")) is not None:
                for sc, smap, dskip, hskip in (("system", mixin_sys[mname], desc_sys | realm_sys, host_sys), ("user", mixin_usr[mname], desc_usr, host_usr)):
                    for unit, dis in sorted(smap.items()):
                        if unit not in dskip and unit not in hskip:
                            scope.emit(init.disable(unit, scope=sc, fiber_id=f"mixin:{mname}") if dis else init.enable(unit, scope=sc, fiber_id=f"mixin:{mname}"))

        return _setup

    def _setup_host_files(scope: kernel.FiberScope) -> None:
        fhs = scope.service("fhs")
        for rel, src in sorted(host_etc.items()):
            scope.emit(fhs.put_file(etc_root / rel, system.read_etc_content(ctx, spec, src, tvars), system.desired_mode(src), fiber_id="host:files", validator="visudo" if rel.parts[:1] == ("sudoers.d",) else None))
        extra_desired = _extra_fhs_desired(ctx, spec, extra_roots, tvars)
        for lroot, desired_r in sorted(extra_desired.items()):
            aroot = extra_roots[lroot]
            for rstr, (payload, mode, _src, _v) in sorted(desired_r.items()):
                scope.emit(fhs.put_file(aroot / rstr, payload, mode, fiber_id="host:files"))

    fctx.register(kernel.FiberSpec("provider:fhs", provides=("fhs",), setup=_setup_fhs))
    fctx.register(kernel.FiberSpec(f"provider:{spec.provider}", provides=("package",), inject=("fhs",), setup=_setup_pkg))
    fctx.register(kernel.FiberSpec("provider:systemd", provides=("init",), setup=_setup_systemd))
    if has_firewall:
        fctx.register(kernel.FiberSpec("provider:firewall", provides=("firewall",), setup=_setup_firewall))
    if has_realm:
        fctx.register(kernel.FiberSpec("provider:realm", provides=("realm",), optional=("fhs", "init"), setup=_setup_realm))
    if has_veil:
        fctx.register(kernel.FiberSpec("provider:veil", provides=("veil",), setup=_setup_veil))
    for mname in active_names:
        fctx.register(kernel.FiberSpec(f"mixin:{mname}", optional=("firewall", "fhs", "init"), setup=_make_mixin_setup(mname)))
    fctx.register(kernel.FiberSpec("host:files", inject=("fhs",), setup=_setup_host_files))
    fctx.resolve()
    return fctx


@dataclass(frozen=True)
class Layer:
    name: str
    fn: Callable[..., bool]
    def reconcile(self, ctx: Context, spec: HostSpec, *, dry_run: bool, explicit: bool = False) -> bool:
        return self.fn(ctx, spec, dry_run=dry_run, explicit=explicit)

LAYERS: tuple[Layer, ...] = (
    Layer("portage", lambda ctx, spec, *, dry_run, explicit=False: portage.apply_portage(ctx, spec, dry_run=dry_run)),
    Layer("pacman", lambda ctx, spec, *, dry_run, explicit=False: pacman.apply_pacman(ctx, spec, dry_run=dry_run)),
    Layer("etc", _reconcile_etc),
    Layer("services", _reconcile_services),
    Layer("eselect", _reconcile_eselect),
    Layer("kernel", _reconcile_kernel),
    Layer("realm", _reconcile_realm),
    Layer("veil", _reconcile_veil),
)
LAYER_MAP: dict[str, Layer] = {l.name: l for l in LAYERS}

def layers_for_host(spec: HostSpec) -> tuple[Layer, ...]:
    names = ("pacman", "etc", "services", "realm", "veil") if spec.provider == "pacman" else ("portage", "etc", "services", "eselect", "kernel", "realm", "veil")
    return tuple(LAYER_MAP[n] for n in names)

def cmd_card(ctx: Context, args: argparse.Namespace) -> None:
    d = collect_card_data(ctx, args.host)
    if getattr(args, "json", False):
        print(json.dumps(d, indent=2, ensure_ascii=False))
        return
    art = ("      ✧    ✿    ✧  ", "    ╭───✦───✦───╮  ", "    │  ✿ ✦ ✿ ✦  │  ", "    ╰─────┬─────╯  ", "        ✧ │ ✧      ", "          │        ", "          ✦        ")
    miss = f" ({ui.paint('gold', f'{d['missing_packages']} to weave')})" if d["missing_packages"] else ""
    pkg_v = f"@profile {d['profile_count']}{miss} · world {d['world_count']}" if d["profile_count"] is not None else f"world {d['world_count']}"
    svc_v = (f"{d['services_ok']}/{d['services_total']} ready" if d["services_total"] else "none") + (f" ({ui.paint('coral', f'{d['services_failed']} failed')})" if d["services_failed"] else "")
    kt = {"OK": ui.paint("mint", "config ✓"), "SEED": ui.paint("gold", "seed ready"), "DIFF": ui.paint("gold", "config diff")}
    kv = f"{d['arch']} · {d['kernel']}" + (f" ({kt[d['kernel_state']]})" if d["kernel_state"] in kt else "")
    sm = {"drift": ui.paint("gold", f"✿ {d['drift_total']} change(s) pending (run '{ctx.prog} bloom')"), "service_failed": ui.paint("coral", f"✖ {d['services_failed']} service(s) failed"), "weave_pending": ui.paint("gold", f"✿ {d['missing_packages']} package(s) to weave"), "kernel_diff": ui.paint("gold", "✿ kernel .config drifted"), "in_full_bloom": ui.paint("mint", "✦ In full bloom")}
    ml: list[str] = []
    for m in d["mixins"]:
        ml.append(m) if (not ml or len(ml[-1]) + 3 + len(m) > 46) else ml.__setitem__(-1, f"{ml[-1]} · {m}")
    ml = ml or ["(none)"]
    hdr = ui.paint("sakura", f"✿ {ctx.brand}") + ui.paint("mist", " · ") + ui.paint("star", d["host"]) + (ui.paint("mist", " (powered by LocezOS)") if ctx.prog != "locezos" else "")
    extra_lines: list[str] = []
    if d.get("badges"):
        extra_lines.append(f"{ui.paint('sakura', 'Badges  ')} {ui.paint('mint', ' '.join(f'✦{b}' for b in d['badges']))}")
    if sh := d.get("share"):
        extra_lines.append(f"{ui.paint('sakura', 'Share   ')} {ui.paint('mist', sh['clone_cmd'])}")
    lines = [hdr, ui.paint("petal", "─" * ui.rule_width(hdr, min_width=48, margin=len(art[0]) + 2)), f"{ui.paint('sakura', 'Kernel  ')} {kv}", f"{ui.paint('sakura', 'Profile ')} {d['profile']}", f"{ui.paint('sakura', 'Packages')} {pkg_v}", f"{ui.paint('sakura', 'Services')} {svc_v}", f"{ui.paint('sakura', 'eselect ')} {', '.join(f'{k}={v}' for k, v in d['eselect'].items()) or 'none'}", f"{ui.paint('sakura', 'Mixins  ')} {ui.paint('star', ml[0])}", *(f"         {ui.paint('star', x)}" for x in ml[1:]), *extra_lines, f"{ui.paint('sakura', 'Status  ')} {sm[d['status']]}"]
    print("\n" + "\n".join(f"{ui.paint('petal', art[i]) if i < len(art) else ' ' * len(art[0])}  {lines[i] if i < len(lines) else ''}" for i in range(max(len(art), len(lines)))) + "\n")

def _show_diff_scope(ctx: Context, spec: HostSpec, scope: str) -> None:
    if scope in ("all", "pacman") and spec.provider == "pacman":
        if grimoire.is_unified_host(spec.host_dir):
            data = grimoire.load_host_toml(spec.host_dir)
            ht_lbl = ctx.rel_display(spec.host_dir / "host.toml")
            for rel, (payload, _mode) in sorted(pacman.compile_pacman_files(spec.host, data).items()):
                dst = Path("/etc") / rel
                live = dst.read_text(encoding="utf-8", errors="replace") if dst.is_file() else ""
                want = payload.decode("utf-8", errors="replace")
                if live != want:
                    ui.print_unified_diff(live.splitlines(keepends=True), want.splitlines(keepends=True), str(dst) if dst.is_file() else f"{dst} (missing)", f"{ht_lbl} ({rel})")
        for ch in pacman.plan_pacman(ctx, spec):
            if ch.startswith(("[PRUNE]", "[KEEP_MODIFIED]")):
                ui.warn(ch)
    if scope in ("all", "portage") and spec.provider == "portage":
        covered: set[str] = set()
        if grimoire.is_unified_host(spec.host_dir):
            data = grimoire.load_host_toml(spec.host_dir)
            compiled = grimoire.compile_host_manifest(ctx, spec.host, data)
            ht_lbl = ctx.rel_display(spec.host_dir / "host.toml")
            for rel, (payload, _mode) in sorted(portage.render_portage_entries(ctx, spec, data, compiled).items()):
                covered.add(rel)
                dst = ctx.portage_dst / rel
                live = dst.read_text(encoding="utf-8", errors="replace") if dst.is_file() else ""
                want = payload.decode("utf-8", errors="replace")
                if live != want:
                    ui.print_unified_diff(live.splitlines(keepends=True), want.splitlines(keepends=True), str(dst) if dst.is_file() else f"{dst} (missing)", f"{ht_lbl} ({rel})")
        for rel, src, dst in [(fn, spec.host_dir / fn, ctx.portage_dst / fn) for fn in config.PORTAGE_FILES if (spec.host_dir / fn).is_file()] + [(f"{d}/{s.relative_to(spec.host_dir / d).as_posix()}", s, ctx.portage_dst / d / s.relative_to(spec.host_dir / d)) for d in config.PORTAGE_DIRS if (spec.host_dir / d).is_dir() for s in sorted((spec.host_dir / d).rglob("*")) if s.is_file()]:
            if rel not in covered:
                ui.show_unified_diff(ctx, src, dst)
        for ch in portage.plan_portage(ctx, spec):
            if ch.startswith(("[PRUNE]", "[KEEP_MODIFIED]")):
                ui.warn(ch)
    if scope in ("all", "etc"):
        for ch in plan_etc(ctx, spec):
            if ch.action in ("NEW", "UPDATE") and ch.src is not None:
                if ch.src.suffix == ".tmpl" and ch.content is not None:
                    live, want = (ch.dst.read_text(encoding="utf-8", errors="replace") if ch.dst.is_file() else ""), ch.content.decode("utf-8", errors="replace")
                    if live != want:
                        ui.print_unified_diff(live.splitlines(keepends=True), want.splitlines(keepends=True), str(ch.dst), f"{ctx.rel_display(ch.src)} (rendered)")
                else:
                    ui.show_unified_diff(ctx, ch.src, ch.dst)
            elif ch.action in ("PRUNE", "KEEP_MODIFIED", "CONFLICT_DIR"):
                (ui.fail if ch.action == "CONFLICT_DIR" else ui.warn)(f"[{'PRUNE' if ch.action == 'PRUNE' else ('KEEP' if ch.action == 'KEEP_MODIFIED' else 'CONFLICT')}] {ch.dst}")
    if scope in ("all", "kernel") and spec.provider == "portage":
        rcfg, ks = kernel_config_path(spec), inspect_kernel(ctx, spec)
        if ks.state == "DIFF" and ks.live_src and ks.live_text is not None and ks.repo_text is not None:
            ui.print_unified_diff(ks.live_text.splitlines(keepends=True), ks.repo_text.splitlines(keepends=True), ks.live_src, ctx.rel_display(rcfg))
        elif ks.state == "SEED" or (scope == "kernel" and ks.state in ("NONE", "NO_LIVE")):
            ui.info(f"{ctx.kernel_dotconfig} missing; run '{ctx.prog} bloom kernel'" if ks.state == "SEED" else f"No live/tracked kernel config for {spec.host}")

cmd_diff = lambda ctx, args: _show_diff_scope(ctx, system.resolve_host(ctx, args.host), args.scope)

def cmd_status(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    if getattr(args, "json", False):
        if spec.provider == "pacman":
            prof, world, missing, adhoc = pacman.load_declared_and_installed(spec)
            overlap: list[str] = []
        else:
            prof, world, missing = portage.load_profile_and_world(ctx)
            _, overlap, adhoc = portage.world_breakdown(prof, world)
        st = inspect_host_state(ctx, spec)
        print(json.dumps({"host": spec.host, "provider": spec.provider, "package_changes": st["package"], "portage_changes": st["portage"], "etc_changes": etc_change_dicts(ctx, st["etc"], include_mode=True), "services": [asdict(r) for r in st["services"]], "eselect": [asdict(r) for r in st["eselect"]], "kernel": {"state": st["kernel"].state}, "packages": {"profile_count": len(prof) if prof is not None else None, "world_count": len(world), "missing": missing, "overlap": overlap, "adhoc": adhoc}}, indent=2, ensure_ascii=False))  # type: ignore[arg-type,union-attr]
        return
    ui.banner(f"✿ {ctx.brand} · Status ✦ host: {spec.host}")
    for layer in layers_for_host(spec):
        layer.reconcile(ctx, spec, dry_run=True, explicit=False)
    if spec.provider == "portage":
        portage.check_world_drift(ctx)

def bloom_layers(ctx: Context, spec: HostSpec, target: str = "all", *, dry_run: bool = False, show_diff: bool = False) -> bool:
    ui.banner(f"✿ {ctx.brand} · Bloom ✦ host: {spec.host} [{'preview:' + target if dry_run else target}]")
    active_layers = layers_for_host(spec) if target == "all" else (LAYER_MAP[target],)
    changed = any([l.reconcile(ctx, spec, dry_run=dry_run, explicit=(target == l.name)) for l in active_layers])
    if not dry_run:
        if target in ("all", "veil"):
            sdir = spec.host_dir / "secrets"
            sec_entries: dict[str, dict[str, object]] = {
                f"secret:{(veil.DEFAULT_OUT_DIR / fp.name.removesuffix('.age')).as_posix()}": {"path": (veil.DEFAULT_OUT_DIR / fp.name.removesuffix(".age")).as_posix(), "fiber": "provider:veil"}
                for fp in (sorted(sdir.glob("*.age")) if (sdir.is_dir() and not sdir.is_symlink()) else ())
                if fp.is_file() and not fp.is_symlink()
            }
            if sec_entries or any(k.startswith("secret:") for k in kernel.load_ledger(kernel.resolve_ledger_path(ctx))):
                _sync_ledger_scope(ctx, lambda k: k.startswith("secret:"), sec_entries, dry_run=False, sudo=None)
        if target in ("all", "realm") and (spec.host_dir / "host.toml").is_file():
            hcfg = system.load_host_config(spec)
            blk_entries: dict[str, dict[str, object]] = {
                f"block:/home/{u}/.ssh/authorized_keys#{realm.AUTH_KEYS_BEGIN}": {"path": f"/home/{u}/.ssh/authorized_keys", "fiber": "provider:realm"}
                for u, uc in sorted((hcfg.get("users") or {}).items())
                if isinstance(uc, dict) and isinstance(uc.get("ssh_keys"), list) and uc["ssh_keys"]
            }
            if blk_entries or any(k.startswith("block:") for k in kernel.load_ledger(kernel.resolve_ledger_path(ctx))):
                _sync_ledger_scope(ctx, lambda k: k.startswith("block:"), blk_entries, dry_run=False, sudo=None)
    if dry_run and show_diff and changed and target in ("all", "portage", "pacman", "etc", "kernel"):
        ui.heading("Inline unified diff")
        _show_diff_scope(ctx, spec, target)
    print("\n" + ((ui.paint("gold", f"✧ Preview ready — run '{ctx.prog} bloom' to transform! ✧") if changed else ui.paint("mint", "✧ Already in full bloom! Nothing to change. ✧")) if dry_run else (ui.paint("sakura", f"🌸 ✦ Transformation complete! {spec.host} has bloomed beautifully. ✦") if changed else ui.paint("mint", f"✧ {spec.host} is already in full bloom! ✧"))))
    return changed
