"""Declarative layers, single-pass /etc reconciliation, host inspection & card/status/diff/bloom."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass, make_dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tomllib
from typing import Callable

from . import config, grimoire, portage, realm, system, ui, veil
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
_sha256_bytes = lambda data: hashlib.sha256(data).hexdigest()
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
plan_etc = lambda ctx, spec, etc_root=Path("/etc"): _plan_etc_full(ctx, spec, etc_root)[0]
etc_changed_rels = lambda diffs, etc_root=Path("/etc"): [c.dst.relative_to(etc_root) if c.dst.is_relative_to(etc_root) else Path(c.dst.name) for c in diffs if c.action in ("NEW", "UPDATE") or (c.action == "PRUNE" and c.dst.name != "nftables.conf")]
plan_etc_hooks = lambda changed_rels: [r.hook for r in ETC_HOOK_RULES if any(p in r.exact or any(len(p.parts) >= len(x) and p.parts[: len(x)] == x for x in r.prefixes) for p in changed_rels)]
save_etc_manifest = lambda path, files, *, sudo=True: _install_bytes(path, (json.dumps({"files": dict(sorted(files.items()))}, indent=2) + "\n").encode("utf-8"), 0o644, sudo=sudo)

def _install_bytes(dst: Path, data: bytes, mode: int, *, sudo: bool = True, validate_sudoers: bool = False) -> None:
    if not sudo:
        dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=None if sudo else str(dst.parent), prefix=f".{dst.name}.tmp.")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if validate_sudoers:
            if not (visudo := shutil.which("visudo") or next((p for p in ("/usr/sbin/visudo", "/sbin/visudo") if Path(p).is_file()), None)):
                raise RuntimeError(f"visudo not found; refusing to install unvalidated sudoers file {dst}")
            if (cp := system.run([visudo, "-cf", tmp], check=False, capture=True)).returncode != 0:
                raise ValueError(f"visudo validation failed for {dst}: {' | '.join((cp.stderr or cp.stdout).strip().splitlines()[:2])}")
        if sudo:
            system.run(["install", "-D", "-m", f"{mode:o}", "-o", "root", "-g", "root", tmp, str(dst)], sudo=True)
        else:
            os.chmod(tmp, mode)
            os.replace(tmp, dst)
    finally:
        Path(tmp).unlink(missing_ok=True)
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
            uni_etc = host_cfg.get("etc") if (grimoire.is_unified_data(host_cfg) and isinstance(host_cfg.get("etc"), dict)) else {}
            for rel_str, (data, mode) in realm.render_realm_etc(host_cfg).items():
                if rel_str not in uni_etc and f"{rel_str}.tmpl" not in uni_etc:
                    etc_map[Path(rel_str)] = system.VirtualEtcPath(ht, data=data, mode=mode, is_tmpl=False)
    return dict(sorted(etc_map.items())), tvars

def _plan_etc_full(ctx: Context, spec: HostSpec, etc_root: Path = Path("/etc")) -> tuple[list[EtcChange], dict[str, str]]:
    er, (etc_map, tvars), diffs, wanted = etc_root.resolve(), _collect_managed_etc(ctx, spec), [], {}
    for rel, src in etc_map.items():
        if rel.is_absolute() or ".." in rel.parts or not (etc_root / rel.parent).resolve().is_relative_to(er):
            continue
        dst, mode, data = etc_root / rel, system.desired_mode(src), system.read_etc_content(ctx, spec, src, tvars)
        wanted[rel.as_posix()] = _sha256_bytes(data)
        if dst.is_dir() and not dst.is_symlink():
            diffs.append(EtcChange("CONFLICT_DIR", dst, src, mode, data))
        elif not dst.is_file() or dst.read_bytes() != data or system.current_mode(dst) != mode:
            diffs.append(EtcChange("NEW" if not dst.is_file() else "UPDATE", dst, src, mode, data))
    for rstr, rhash in sorted(load_etc_manifest(ctx.etc_manifest_path).items()):
        if not system.is_canonical_rel(rstr):
            continue
        rp = Path(rstr)
        if rp.as_posix() in wanted or not (dst := etc_root / rp).is_file() or dst.is_symlink() or not dst.resolve().is_relative_to(er):
            continue
        try:
            diffs.append(EtcChange("PRUNE" if _sha256_bytes(dst.read_bytes()) == rhash else "KEEP_MODIFIED", dst, None, 0))
        except OSError:
            continue
    return diffs, wanted
def _parse_systemctl_show(output: str, units: list[str]) -> dict[str, tuple[str, bool, bool]]:
    res = {}
    for u, blk in zip(units, [b for b in output.strip().split("\n\n") if b.strip()]):
        p = dict(ln.split("=", 1) for ln in blk.splitlines() if "=" in ln)
        ls, ufs, act = p.get("LoadState", "not-found").strip(), p.get("UnitFileState", "").strip(), p.get("ActiveState", "").strip()
        res[u] = ("not-found" if (ls == "not-found" or not ufs) else ufs, act == "active", act == "failed")
    return {u: res.get(u, ("not-found", False, False)) for u in units}
def batch_systemd_query(units: list[str], *, user: bool) -> dict[str, tuple[str, bool, bool]]:
    if not units:
        return {}
    if any(not u or u.startswith("-") for u in units):
        ui.die(f"invalid systemd unit in query: {units!r}")
    cp = system.run(["systemctl", *(["--user"] if user else []), "show", "--no-pager", "--property=LoadState,UnitFileState,ActiveState", "--", *units], check=False, capture=True)
    return _parse_systemctl_show(cp.stdout, units) if cp.returncode == 0 and cp.stdout.strip() else {u: ("not-found", False, False) for u in units}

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
    for u in orphans:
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
        es = (grimoire.load_host_toml(spec.host_dir).get("services") or {}).get("eselect")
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
            svcs.append((entries, orphs, is_u, units, _popen(["systemctl", *(["--user"] if is_u else []), "show", "--no-pager", "--property=LoadState,UnitFileState,ActiveState", "--", *units])))
    return svcs, [(m, t, _popen(["eselect", "--brief", m, "show"])) for m, t in _eselect_entries(spec)]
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
        ec, pdiff, kern = plan_etc(ctx, spec), portage.plan_portage(ctx, spec), inspect_kernel(ctx, spec)
    except BaseException:
        if _probes is None:
            _abort_probes(probes)
        raise
    svcs, es = _drain_host_probes(*probes)
    return {"portage": pdiff, "etc": ec, "etc_hooks": plan_etc_hooks(etc_changed_rels(ec)), "services": svcs, "eselect": es, "kernel": kern}

def _card_extras(ctx: Context, spec: HostSpec, active_mixins: list[str]) -> tuple[list[str], dict[str, str] | None]:
    aset, vdir = set(active_mixins), spec.host_dir / "secrets"
    binpkg_on = grimoire.unified_binhost_enabled(spec.host_dir) if grimoire.is_unified_host(spec.host_dir) else ((spec.host_dir / "binrepos.conf").is_dir() or (spec.host_dir / "binrepos.conf").is_file() or "binpkg" in aset)
    veil_on = (spec.host_dir / "veil.pub").is_file() or (vdir.is_dir() and not vdir.is_symlink() and any(vdir.glob("*.age")))
    badges = [b for b, on in (("binpkg", binpkg_on), ("hardening", "hardening" in aset), ("boot-uki", "boot-uki" in aset), ("veil", veil_on)) if on]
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
        prof, world, missing = portage.load_profile_and_world(ctx)
        st = inspect_host_state(ctx, spec, _probes=probes)
    except BaseException:
        _abort_probes(probes)
        raise
    svcs, es, ks = st["services"], st["eselect"], st["kernel"]  # type: ignore[assignment]
    pd, ed, sd, esd, kseed = len(st["portage"]), sum(1 for c in st["etc"] if c.action in ("NEW", "UPDATE", "PRUNE")), sum(1 for r in svcs if not r.is_ok), sum(1 for r in es if not r.is_ok), int(ks.state == "SEED")  # type: ignore[arg-type]
    tot, cur_p = (pd + ed + sd + esd + kseed), (os.readlink(pl) if (pl := ctx.portage_dst / "make.profile").is_symlink() else "unset")
    plbl, prepo = (cur_p.split("profiles/", 1)[-1] if "profiles/" in cur_p else cur_p), (cur_p.split("/repos/", 1)[1].split("/profiles/", 1)[0] if "/repos/" in cur_p and "/profiles/" in cur_p else ctx.garden_repo_dst.name)
    sok, sfail, u = sum(1 for r in svcs if r.is_ok and not r.is_failed), sum(1 for r in svcs if r.is_failed), os.uname()
    code = "drift" if tot else ("service_failed" if sfail else ("weave_pending" if missing else ("kernel_diff" if ks.state == "DIFF" else "in_full_bloom")))
    active_mixins = system.active_mixin_names(spec)
    badges, share_info = _card_extras(ctx, spec, active_mixins)
    return {
        "host": spec.host, "brand": ctx.brand, "arch": u.machine, "kernel": u.release, "kernel_state": ks.state,
        "profile": f"{prepo}:{plbl}", "profile_count": len(prof) if prof is not None else None, "world_count": len(world),
        "missing_packages": len(missing), "services_ok": sok, "services_total": len(svcs), "services_failed": sfail,
        "eselect": {r.module: r.current for r in es}, "mixins": active_mixins, "badges": badges,
        **({"share": share_info} if share_info is not None else {}),
        "drift": {"portage": pd, "etc": ed, "services": sd, "eselect": esd, "kernel_seed": kseed}, "drift_total": tot, "status": code,
    }

def _declared_etc_hashes(ctx: Context, spec: HostSpec, *, skip: set[str] | frozenset[str] = frozenset()) -> dict[str, str]:
    etc_map, tvars = _collect_managed_etc(ctx, spec)
    return {r: _sha256_bytes(system.read_etc_content(ctx, spec, src, tvars)) for rel, src in etc_map.items() if (r := rel.as_posix()) not in skip and not rel.is_absolute() and ".." not in rel.parts}

def _reconcile_etc(ctx: Context, spec: HostSpec, *, dry_run: bool, explicit: bool = False, etc_root: Path = Path("/etc"), run_hooks: bool | None = None) -> bool:
    ui.heading(f"/etc whitelisted configs ({'preview, ' if dry_run else ''}host={spec.host})")
    is_real_etc = etc_root == Path("/etc")
    use_sudo = True if is_real_etc else system.needs_sudo(etc_root / "x")
    diffs = plan_etc(ctx, spec) if is_real_etc else plan_etc(ctx, spec, etc_root=etc_root)
    if not diffs:
        if not dry_run and not ctx.etc_manifest_path.is_file() and (wh := _declared_etc_hashes(ctx, spec)):
            save_etc_manifest(ctx.etc_manifest_path, wh, sudo=use_sudo)
        ui.ok("All managed /etc files are already in bloom")
        return False
    hooks, manifest, mutated, conflicts = plan_etc_hooks(etc_changed_rels(diffs, etc_root)), ({} if dry_run else load_etc_manifest(ctx.etc_manifest_path)), False, set()
    for ch in diffs:
        rstr = ch.dst.relative_to(etc_root).as_posix() if ch.dst.is_relative_to(etc_root) else ch.dst.name
        if ch.action in ("KEEP_MODIFIED", "CONFLICT_DIR"):
            if ch.action == "CONFLICT_DIR":
                conflicts.add(rstr)
            (ui.warn if ch.action == "KEEP_MODIFIED" else ui.fail)(f"[{'KEEP] ' if ch.action == 'KEEP_MODIFIED' else 'CONFLICT]'} {ch.dst}")
        elif dry_run:
            ui.warn(f"[PRUNE] {ch.dst}" if ch.action == "PRUNE" else f"[{ch.action}] {ch.dst} ({ch.mode:o}) <- {ctx.rel_display(ch.src)}")  # type: ignore[arg-type]
        elif ch.action == "PRUNE":
            system.run(["rm", "-f", str(ch.dst)], sudo=True) if use_sudo else ch.dst.unlink(missing_ok=True)
            manifest.pop(rstr, None)
            mutated = True
        else:
            assert ch.src is not None
            is_sudoers = Path(rstr).parts[:1] == ("sudoers.d",)
            payload = ch.content if ch.content is not None else ch.src.read_bytes()
            if is_sudoers or ch.src.suffix == ".tmpl" or not use_sudo:
                _install_bytes(ch.dst, payload, ch.mode, sudo=use_sudo, validate_sudoers=is_sudoers)
            else:
                system.run(["install", "-D", "-m", f"{ch.mode:o}", "-o", "root", "-g", "root", str(ch.src), str(ch.dst)], sudo=True)
            manifest[rstr] = _sha256_bytes(payload)
            mutated = True
    if dry_run:
        for h in hooks:
            ui.info(f"[HOOK] {h.label}")
        return any(c.action in ("NEW", "UPDATE", "PRUNE") for c in diffs)
    if mutated:
        save_etc_manifest(ctx.etc_manifest_path, {**manifest, **_declared_etc_hashes(ctx, spec, skip=conflicts)}, sudo=use_sudo)
        if (etc_root.resolve() == Path("/etc").resolve()) if run_hooks is None else run_hooks:
            run_etc_hooks(hooks)
        ui.ok("Applied managed /etc files")
    return mutated
def _reconcile_services(ctx: Context, spec: HostSpec, *, dry_run: bool, explicit: bool = False, manifest_path: Path | str | None = None) -> bool:
    ui.heading(f"Systemd services ({'check' if dry_run else 'bloom'}, host={spec.host})")
    mpath = resolve_services_manifest_path(ctx, manifest_path)
    old_tracked = load_services_manifest(mpath)
    rows = inspect_services(spec, ctx=ctx, manifest_path=manifest_path) if manifest_path is not None else inspect_services(spec, ctx=ctx)
    if not rows:
        if not dry_run and (old_tracked["system"] or old_tracked["user"]):
            save_services_manifest(mpath, {"system": [], "user": []})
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

@dataclass(frozen=True)
class Layer:
    name: str
    fn: Callable[..., bool]
    def reconcile(self, ctx: Context, spec: HostSpec, *, dry_run: bool, explicit: bool = False) -> bool:
        return self.fn(ctx, spec, dry_run=dry_run, explicit=explicit)

LAYERS: tuple[Layer, ...] = (Layer("portage", lambda ctx, spec, *, dry_run, explicit=False: portage.apply_portage(ctx, spec, dry_run=dry_run)), Layer("etc", _reconcile_etc), Layer("services", _reconcile_services), Layer("eselect", _reconcile_eselect), Layer("kernel", _reconcile_kernel), Layer("realm", _reconcile_realm), Layer("veil", _reconcile_veil))
LAYER_MAP: dict[str, Layer] = {l.name: l for l in LAYERS}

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
    if scope in ("all", "portage"):
        covered: set[str] = set()
        if grimoire.is_unified_host(spec.host_dir):
            compiled = grimoire.compile_host_manifest(ctx, spec.host, grimoire.load_host_toml(spec.host_dir))
            ht_lbl = ctx.rel_display(spec.host_dir / "host.toml")
            for rel, payload in sorted(compiled.portage_files.items()):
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
    if scope in ("all", "kernel"):
        rcfg, ks = kernel_config_path(spec), inspect_kernel(ctx, spec)
        if ks.state == "DIFF" and ks.live_src and ks.live_text is not None and ks.repo_text is not None:
            ui.print_unified_diff(ks.live_text.splitlines(keepends=True), ks.repo_text.splitlines(keepends=True), ks.live_src, ctx.rel_display(rcfg))
        elif ks.state == "SEED" or (scope == "kernel" and ks.state in ("NONE", "NO_LIVE")):
            ui.info(f"{ctx.kernel_dotconfig} missing; run '{ctx.prog} bloom kernel'" if ks.state == "SEED" else f"No live/tracked kernel config for {spec.host}")

cmd_diff = lambda ctx, args: _show_diff_scope(ctx, system.resolve_host(ctx, args.host), args.scope)

def cmd_status(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    if getattr(args, "json", False):
        prof, world, missing = portage.load_profile_and_world(ctx)
        _, overlap, adhoc = portage.world_breakdown(prof, world)
        st = inspect_host_state(ctx, spec)
        print(json.dumps({"host": spec.host, "portage_changes": st["portage"], "etc_changes": etc_change_dicts(ctx, st["etc"], include_mode=True), "services": [asdict(r) for r in st["services"]], "eselect": [asdict(r) for r in st["eselect"]], "kernel": {"state": st["kernel"].state}, "packages": {"profile_count": len(prof) if prof is not None else None, "world_count": len(world), "missing": missing, "overlap": overlap, "adhoc": adhoc}}, indent=2, ensure_ascii=False))  # type: ignore[arg-type,union-attr]
        return
    ui.banner(f"✿ {ctx.brand} · Status ✦ host: {spec.host}")
    for layer in LAYERS:
        layer.reconcile(ctx, spec, dry_run=True, explicit=False)
    portage.check_world_drift(ctx)

def bloom_layers(ctx: Context, spec: HostSpec, target: str = "all", *, dry_run: bool = False, show_diff: bool = False) -> bool:
    ui.banner(f"✿ {ctx.brand} · Bloom ✦ host: {spec.host} [{'preview:' + target if dry_run else target}]")
    changed = any([l.reconcile(ctx, spec, dry_run=dry_run, explicit=(target == l.name)) for l in (LAYERS if target == "all" else (LAYER_MAP[target],))])
    if dry_run and show_diff and changed and target in ("all", "portage", "etc", "kernel"):
        ui.heading("Inline unified diff")
        _show_diff_scope(ctx, spec, target)
    print("\n" + ((ui.paint("gold", f"✧ Preview ready — run '{ctx.prog} bloom' to transform! ✧") if changed else ui.paint("mint", "✧ Already in full bloom! Nothing to change. ✧")) if dry_run else (ui.paint("sakura", f"🌸 ✦ Transformation complete! {spec.host} has bloomed beautifully. ✦") if changed else ui.paint("mint", f"✧ {spec.host} is already in full bloom! ✧"))))
    return changed
