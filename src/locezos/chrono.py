"""Unified awaken apply, Terraform-style change plan, immutable Rings & atomic rewind."""

from __future__ import annotations

import argparse
import contextlib
from dataclasses import asdict
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile

from . import grimoire, layers, mixins, packages, portage, realm, system, ui
from .context import Context, HostSpec

DEFAULT_RINGS_DIR = Path("/var/lib/locezos/rings")
_RING_FILE_RE, _SHA256_RE = re.compile(r"^ring-(\d+)\.json\Z"), re.compile(r"^[0-9a-f]{64}\Z")
_sha256_bytes = lambda data: hashlib.sha256(data).hexdigest()
_binpkg_enabled = lambda spec: (spec.host_dir / "binrepos.conf").is_dir() or (spec.host_dir / "binrepos.conf").is_file() or grimoire.unified_binhost_enabled(spec.host_dir)
_is_pos_int = lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 1
_json_print = lambda obj: print(json.dumps(obj, indent=2, ensure_ascii=False))
_utc_now = lambda fmt="%Y-%m-%dT%H:%M:%SZ": datetime.datetime.now(datetime.timezone.utc).strftime(fmt)
_git_rev = lambda root: (system.git_out(root, "rev-parse", "HEAD") or "").strip() or None
_fmt_preview = lambda items, n=8: ", ".join(items[:n]) + (" ..." if len(items) > n else "")
_snap_mode = lambda spec: str((cfg.get("storage") if isinstance((cfg := system.load_host_config(spec)).get("storage"), dict) else {}).get("btrfs_snapshots", "none")).strip().lower() or "none"
_remove_file = lambda path, *, sudo=None: system.run(["rm", "-f", str(path)], sudo=True) if _use_sudo(path, sudo) else path.unlink(missing_ok=True)
def resolve_rings_dir(rings_dir: Path | str | None = None) -> Path:
    return Path(rings_dir).expanduser() if rings_dir is not None else (Path(e).expanduser() if (e := os.environ.get("LOCEZOS_RINGS_DIR", "").strip()) else DEFAULT_RINGS_DIR)

def _use_sudo(path: Path, sudo: bool | None) -> bool:
    if sudo is not None or os.geteuid() == 0:
        return bool(sudo) and os.geteuid() != 0
    cur = path.parent
    while not cur.exists() and cur != cur.parent:
        cur = cur.parent
    return not os.access(cur, os.W_OK | os.X_OK)
def _write_bytes_atomic(dst: Path, data: bytes, mode: int, *, sudo: bool | None = None) -> None:
    norm, elev = mode & 0o755, _use_sudo(dst, sudo)
    if not elev:
        dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=None if elev else str(dst.parent), prefix=f".{dst.name}.tmp.")
    dst_tmp = dst.parent / f".{dst.name}.tmp.{os.getpid()}"
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if not elev:
            os.chmod(tmp, norm)
            os.replace(tmp, dst)
        else:
            system.run(["install", "-D", "-m", f"{norm:o}", "-o", "root", "-g", "root", tmp, str(dst_tmp)], sudo=True)
            system.run(["mv", "-f", str(dst_tmp), str(dst)], sudo=True)
    except BaseException:
        if elev:
            system.run(["rm", "-f", str(dst_tmp)], sudo=True, check=False)
        raise
    finally:
        Path(tmp).unlink(missing_ok=True)
def _safe_etc_target(etc_root: Path, rel_str: str) -> Path:
    if not isinstance(rel_str, str) or not rel_str or "\x00" in rel_str:
        raise ValueError(f"invalid /etc relative path: {rel_str!r}")
    rel, root_res, dst = Path(rel_str), etc_root.resolve(), etc_root / Path(rel_str)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts or not dst.parent.resolve().is_relative_to(root_res) or not dst.resolve().is_relative_to(root_res):
        raise ValueError(f"path escapes etc_root: {rel_str!r}")
    return dst
def _ring_path(rings_dir: Path, ring_id: int) -> Path:
    if not _is_pos_int(ring_id):
        raise ValueError(f"invalid ring id: {ring_id!r}")
    return rings_dir / f"ring-{ring_id:04d}.json"
def current_ring_id(rings_dir: Path | str | None = None) -> int | None:
    cur = resolve_rings_dir(rings_dir) / "current"
    try:
        raw = os.readlink(cur) if cur.is_symlink() else (cur.read_text(encoding="utf-8", errors="replace").strip() if cur.is_file() else "")
    except OSError:
        return None
    return int(raw) if raw.isdigit() and int(raw) >= 1 else (int(m.group(1)) if (m := _RING_FILE_RE.match(Path(raw).name)) else None)
def _next_ring_id(rings_dir: Path) -> int:
    ids = [int(m.group(1)) for p in (rings_dir.iterdir() if rings_dir.is_dir() else ()) if (m := _RING_FILE_RE.match(p.name))]
    return max((*ids, *([c] if (c := current_ring_id(rings_dir)) is not None else ())), default=0) + 1
def _declared_profile_packages(spec: HostSpec) -> list[str]:
    pkgs: set[str] = set()
    for base in spec.active_mixins:
        for ln in system.read_entries(base / "packages"):
            if not ln.startswith(("-*", "*")):
                pkgs.discard(ln[1:]) if ln.startswith("-") else pkgs.add(ln)
    if grimoire.is_unified_host(spec.host_dir):
        pt = grimoire.load_host_toml(spec.host_dir).get("portage")
        if isinstance(pt, dict):
            if isinstance(excls := pt.get("exclude"), list):
                pkgs.difference_update(ex for ex in excls if isinstance(ex, str) and ex)
            if isinstance(added := pt.get("packages"), list):
                pkgs.update(a for raw in added if isinstance(raw, str) and (a := raw.partition("::")[0]) and not a.startswith(("-*", "*")))
    else:
        for ln in system.read_entries(spec.prof_dir / "packages"):
            if not ln.startswith(("-*", "*")):
                pkgs.discard(ln[1:]) if ln.startswith("-") else pkgs.add(ln)
    return sorted(pkgs)
def _confirm(prompt: str) -> bool:
    try:
        return input(prompt).strip().lower() in ("y", "yes")
    except EOFError:
        return False

def _plan_realm_summary(ctx: Context, spec: HostSpec, cfg: dict, etc_root: Path) -> list[dict[str, str]]:
    if not any(k in cfg for k in ("system", "users", "storage")):
        return []
    out: list[dict[str, str]] = []
    with contextlib.suppress(OSError, ValueError):
        for a in realm.plan_realm(ctx, spec, etc_root=etc_root):
            k = str(a["kind"])
            s = {"symlink": f"{a.get('dst')} -> {a.get('target')}", "etc": f"[{a.get('action')}] {a.get('dst')} ({int(a.get('mode', 0)):o})", "user_add": f"useradd {a.get('user')}", "user_mod": f"usermod {a.get('user')}", "ssh_keys": f"ssh_keys {a.get('dst')}"}.get(k, k)  # type: ignore[arg-type]
            out.append({"kind": k, "summary": s})
    return out
def _count_veil_secrets(spec: HostSpec) -> int:
    sdir = spec.host_dir / "secrets"
    return sum(1 for e in sdir.iterdir() if e.is_file() and not e.is_symlink() and e.name.endswith(".age")) if (sdir.is_dir() and not sdir.is_symlink()) else 0

def build_awaken_plan(ctx: Context, spec: HostSpec, *, rings_dir: Path | str | None = None, include_weave: bool = True, etc_root: Path = Path("/etc")) -> dict[str, object]:
    lint_issues = [{"repo": lbl, "severity": s, "location": loc, "message": m} for lbl, root, up in ctx.repo_roots for s, loc, m in mixins.lint_repo(ctx, root, is_upstream=up)]
    cfg_err = any(i["severity"] == "ERROR" and ("host.toml" in i["location"] or "mixins.toml" in i["location"]) for i in lint_issues)
    etc_diffs = [] if cfg_err else layers.plan_etc(ctx, spec, etc_root=etc_root)
    svcs = [{**asdict(r), "action": "DISABLE" if r.want_disable else ("FAILED" if r.is_failed else ("PENDING" if r.state == "not-found" else "ENABLE"))} for r in layers.inspect_services(spec) if not r.is_ok or r.is_failed]
    prof, world, missing = portage.load_profile_and_world(ctx) if include_weave else (None, set(), [])
    cfg = {} if cfg_err else system.load_host_config(spec)
    net_pol = {} if cfg_err else system.resolve_network_policy(ctx, [m.name for m in spec.active_mixins], cfg.get("network", {}) if isinstance(cfg.get("network"), dict) else {})
    return {
        "host": spec.host, "include_weave": include_weave, "lint_issues": lint_issues,
        "portage_changes": portage.plan_portage(ctx, spec),
        "etc_changes": layers.etc_change_dicts(ctx, etc_diffs, include_mode=True),
        "etc_hooks": [h.label for h in layers.plan_etc_hooks(layers.etc_changed_rels(etc_diffs, etc_root=etc_root))],
        "services_changes": svcs, "eselect_changes": [asdict(r) for r in layers.inspect_eselect(spec) if not r.is_ok],
        "kernel_status": layers.inspect_kernel(ctx, spec).state,
        "realm_changes": [] if cfg_err else _plan_realm_summary(ctx, spec, cfg, etc_root),
        "veil_secrets_count": _count_veil_secrets(spec),
        "packages_missing": list(missing), "packages_adhoc": list(portage.world_breakdown(prof, world)[2]) if include_weave else [],
        "binpkg_enabled": _binpkg_enabled(spec), "network_policy": net_pol,
        "storage_snapshot_mode": "none" if cfg_err else _snap_mode(spec), "next_ring_id": _next_ring_id(resolve_rings_dir(rings_dir)),
    }

def print_awaken_plan(plan: dict[str, object], ctx: Context) -> None:
    ui.banner(f"✦ Awakening Plan · Ring #{plan['next_ring_id']} ✦ host: {plan.get('host', '')} ({ctx.brand})")
    issues: list[dict] = plan["lint_issues"]  # type: ignore[assignment]
    if not issues:
        ui.ok("Preflight lint spotless")
    else:
        errs = sum(i["severity"] == "ERROR" for i in issues)
        ui.heading(f"Preflight Lint ({errs} error(s), {len(issues) - errs} warning(s))")
        for i in issues:
            (ui.fail if i["severity"] == "ERROR" else ui.warn)(f"[{i['repo']}] {i['location']}: {i['message']}")
    pc, ec, sc, es, ks = plan["portage_changes"], plan["etc_changes"], plan["services_changes"], plan["eselect_changes"], plan["kernel_status"]  # type: ignore[assignment]
    rc, vc = plan.get("realm_changes") or [], int(plan.get("veil_secrets_count") or 0)  # type: ignore[arg-type]
    extra_hdr = (f" · realm {len(rc)}" if rc else "") + (f" · veil {vc}" if vc else "")  # type: ignore[arg-type]
    ui.heading(f"Layer Plan (portage {len(pc)} · /etc {len(ec)} · services {len(sc)} · eselect {len(es)}{extra_hdr})")  # type: ignore[arg-type]
    rows = [
        *((ui.warn, f"portage  {ch}") for ch in pc[:12]),  # type: ignore[index]
        *((ui.fail if c["action"] == "CONFLICT_DIR" else ui.warn, f"etc      [{c['action']}] {c['dst']}" + (f" <- {c['src']}" if c.get("src") else "")) for c in ec[:15]),  # type: ignore[index]
        *((ui.info, f"hook     {h}") for h in plan.get("etc_hooks", ())),  # type: ignore[union-attr]
        *((ui.fail if s["action"] == "FAILED" else ui.warn, f"service  [{s['action']}] ({'user' if s['is_user'] else 'system'}) {s['unit']} ({s['state']})") for s in sc),  # type: ignore[attr-defined]
        *((ui.warn, f"eselect  {e['module']} {e['current']} -> {e['target']}") for e in es),  # type: ignore[attr-defined]
        *([(ui.warn, f"kernel   .config status: {ks}")] if ks in ("SEED", "DIFF") else ()),
        *((ui.warn, f"realm    {r['summary']}") for r in rc[:12]),  # type: ignore[index]
        *([(ui.info, f"veil     {vc} encrypted secret(s)")] if vc else ()),
    ]
    for fn, msg in rows or [(ui.ok, "All configuration layers already in full bloom")]:
        fn(msg)
    miss, adhoc, net = plan["packages_missing"], plan["packages_adhoc"], plan["network_policy"]  # type: ignore[assignment]
    ui.heading(f"Packages ({'binpkg ON' if plan['binpkg_enabled'] else 'binpkg OFF (source build)'})")
    (ui.info("Weave skipped (--bloom-only)") if not plan.get("include_weave", True) else ui.warn(f"{len(miss)} package(s) to weave: {_fmt_preview(miss)}") if miss else ui.ok("All @profile packages installed"))  # type: ignore[arg-type]
    if adhoc:
        ui.info(f"{len(adhoc)} ad-hoc @world package(s): {_fmt_preview(adhoc)}")  # type: ignore[arg-type]
    ui.heading("Firewall & Storage Policy")
    if net:
        ui.info(f"ssh={net.get('ssh_port')} · tcp=[{', '.join(net.get('tcp_ports', ())) or 'none'}] · udp=[{', '.join(net.get('udp_ports', ())) or 'none'}] · forward={net.get('forward_policy')} ({net.get('forward_source')})")  # type: ignore[union-attr]
    else:
        ui.warn("Firewall policy unavailable (fix lint errors above)")
    if (smode := plan.get("storage_snapshot_mode", "none")) != "none":
        ui.info(f"storage snapshot hook: {smode}")

def maybe_create_storage_snapshot(spec: HostSpec, ring_id: int, *, dry_run: bool = False, note: str | None = None) -> str | None:
    mode = _snap_mode(spec)
    if dry_run or mode in ("", "none", "false"):
        return None
    if mode not in ("auto", "btrfs", "snapper"):
        ui.warn(f"Unknown [storage].btrfs_snapshots mode {mode!r}; skipping snapshot")
        return None
    desc = f"locezos-ring-{ring_id:04d}" + (f": {note}" if note else "")
    try:
        if mode == "snapper" or (mode == "auto" and shutil.which("snapper")):
            if not shutil.which("snapper"):
                ui.warn("snapper not found on PATH; skipping storage snapshot")
            elif (cp := system.run(["snapper", "create", "--type", "single", "--print-number", "--description", desc], sudo=True, check=False, capture=True)).returncode == 0 and (num := cp.stdout.strip()):
                return f"snapper:{num}"
            else:
                ui.warn(f"snapper snapshot skipped: {(cp.stderr or cp.stdout).strip()[:120] or f'rc={cp.returncode}'}")
        elif shutil.which("btrfs"):
            if system.run(["btrfs", "subvolume", "show", "/"], sudo=True, check=False, capture=True).returncode != 0:
                ui.warn("Root filesystem '/' is not a Btrfs subvolume; skipping Btrfs snapshot")
            else:
                snap = f"/.snapshots/locezos-ring-{ring_id:04d}-{_utc_now('%Y%m%dT%H%M%SZ')}"
                system.run(["mkdir", "-p", "/.snapshots"], sudo=True, check=False, capture=True)
                if (cp := system.run(["btrfs", "subvolume", "snapshot", "-r", "/", snap], sudo=True, check=False, capture=True)).returncode == 0:
                    return snap
                ui.warn(f"Btrfs snapshot skipped: {(cp.stderr or cp.stdout).strip()[:120] or f'rc={cp.returncode}'}")
        elif mode == "btrfs":
            ui.warn("btrfs tool not found on PATH; skipping storage snapshot")
    except OSError as exc:
        ui.warn(f"Storage snapshot skipped ({exc})")
    return None

def list_rings(rings_dir: Path | str | None = None) -> list[dict[str, object]]:
    rdir, found = resolve_rings_dir(rings_dir), []
    for p in (rdir.iterdir() if rdir.is_dir() else ()):
        if (m := _RING_FILE_RE.match(p.name)) and p.is_file():
            with contextlib.suppress(OSError, json.JSONDecodeError):
                if isinstance(data := json.loads(p.read_text(encoding="utf-8")), dict) and _is_pos_int(data.get("id")):
                    found.append((int(m.group(1)), data))
    return [d for _, d in sorted(found, key=lambda x: x[0])]
def _validate_ring_data(data: object, label: str) -> dict[str, object]:
    if not isinstance(data, dict) or not _is_pos_int(data.get("id")):
        raise ValueError(f"invalid ring metadata in {label}")
    if "etc_snapshot" in data and not isinstance(data["etc_snapshot"], dict):
        raise ValueError(f"invalid etc_snapshot in {label} (expected object)")
    if "services" in data and (not isinstance(data["services"], dict) or any(k in data["services"] and not isinstance(data["services"][k], list) for k in ("system", "user"))):
        raise ValueError(f"invalid services in {label} (expected object of lists)")
    for k in ("active_mixins", "profile_packages"):
        if k in data and not isinstance(data[k], list):
            raise ValueError(f"invalid {k} in {label} (expected list)")
    return data
def load_ring(ring_id: int, *, rings_dir: Path | str | None = None) -> dict[str, object]:
    if not (path := _ring_path(resolve_rings_dir(rings_dir), ring_id)).is_file():
        raise FileNotFoundError(f"Ring #{ring_id} not found ({path})")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Ring #{ring_id} JSON is corrupted: {exc}") from exc
    valid = _validate_ring_data(data, str(path))
    if valid.get("id") != ring_id:
        raise ValueError(f"Ring #{ring_id} metadata mismatch in {path}")
    return valid
def record_ring(ctx: Context, spec: HostSpec, *, rings_dir: Path | str | None = None, etc_root: Path = Path("/etc"), note: str | None = None, btrfs_snapshot: str | None = None, sudo: bool | None = None) -> dict[str, object]:
    rdir = resolve_rings_dir(rings_dir)
    ring_id, blobs_dir = _next_ring_id(rdir), rdir / "blobs"
    if (rpath := _ring_path(rdir, ring_id)).exists():
        raise FileExistsError(f"Ring #{ring_id} already exists: {rpath}")
    manifest, declared, etc_snap = layers.load_etc_manifest(ctx.etc_manifest_path), {r.as_posix() for r in system.collect_etc_map(spec)}, {}
    for rel_str in sorted(declared | set(manifest)):
        with contextlib.suppress(ValueError):
            if (dst := _safe_etc_target(etc_root, rel_str)).is_file() and not dst.is_symlink():
                digest = _sha256_bytes(data := dst.read_bytes())
                if rel_str in declared or manifest.get(rel_str) == digest:
                    mode, blob = system.current_mode(dst) & 0o755, blobs_dir / digest
                    if not blob.is_file() or _sha256_bytes(blob.read_bytes()) != digest:
                        _write_bytes_atomic(blob, data, 0o600 if (mode & 0o004) == 0 else 0o644, sudo=sudo)
                    etc_snap[rel_str] = {"sha256": digest, "mode": mode}
    prof, htoml = portage.load_profile_and_world(ctx)[0], spec.host_dir / "host.toml"
    ring: dict[str, object] = {
        "id": ring_id, "created_at": _utc_now(), "host": spec.host, "locezos_rev": _git_rev(ctx.framework_root), "garden_rev": _git_rev(ctx.garden_root),
        "active_mixins": system.active_mixin_names(spec), "profile_packages": sorted(prof) if prof is not None else _declared_profile_packages(spec),
        "host_toml_sha256": _sha256_bytes(htoml.read_bytes()) if htoml.is_file() else None, "etc_snapshot": etc_snap,
        "services": {k: sorted(f"-{u}" if dis else u for u, dis in system.collect_service_entries(spec, fn)) for k, fn in (("system", "services"), ("user", "user-services"))},
        "btrfs_snapshot": btrfs_snapshot, "note": note,
    }
    _write_bytes_atomic(rpath, (json.dumps(ring, indent=2, ensure_ascii=False) + "\n").encode("utf-8"), 0o644, sudo=sudo)
    _write_bytes_atomic(rdir / "current", f"{ring_id}\n".encode("utf-8"), 0o644, sudo=sudo)
    return ring
def diff_rings(ring_a: dict[str, object] | int, ring_b: dict[str, object] | int, *, rings_dir: Path | str | None = None) -> dict[str, object]:
    a = load_ring(ring_a, rings_dir=rings_dir) if _is_pos_int(ring_a) else _validate_ring_data(ring_a, "ring_a")
    b = load_ring(ring_b, rings_dir=rings_dir) if _is_pos_int(ring_b) else _validate_ring_data(ring_b, "ring_b")
    sd = lambda xs, ys: {"added": sorted(set(ys) - set(xs)), "removed": sorted(set(xs) - set(ys))}
    ea, eb, sa, sb = a.get("etc_snapshot", {}), b.get("etc_snapshot", {}), a.get("services", {}), b.get("services", {})  # type: ignore[assignment]
    etc_d = {"added": sorted(set(eb) - set(ea)), "removed": sorted(set(ea) - set(eb)), "modified": sorted(k for k in (set(ea) & set(eb)) if ea[k] != eb[k])}
    svc_d = {k: sd(sa.get(k, ()), sb.get(k, ())) for k in ("system", "user")}
    mix_d, pkg_d, ht_ch = sd(a.get("active_mixins", ()), b.get("active_mixins", ())), sd(a.get("profile_packages", ()), b.get("profile_packages", ())), a.get("host_toml_sha256") != b.get("host_toml_sha256")
    has_ch = bool(ht_ch or a.get("locezos_rev") != b.get("locezos_rev") or a.get("garden_rev") != b.get("garden_rev") or any((*mix_d.values(), *pkg_d.values(), *etc_d.values(), *svc_d["system"].values(), *svc_d["user"].values())))
    return {"from_id": a.get("id"), "to_id": b.get("id"), "locezos_rev": [a.get("locezos_rev"), b.get("locezos_rev")], "garden_rev": [a.get("garden_rev"), b.get("garden_rev")], "mixins": mix_d, "packages": pkg_d, "etc": etc_d, "services": svc_d, "host_toml_changed": ht_ch, "has_changes": has_ch}
def prune_rings(rings_dir: Path | str | None = None, *, keep: int = 10, dry_run: bool = False, sudo: bool | None = None) -> dict[str, object]:
    if not _is_pos_int(keep):
        raise ValueError(f"keep must be a positive integer (got {keep!r})")
    rdir, rings = resolve_rings_dir(rings_dir), list_rings(rings_dir)
    cur_id, ids = current_ring_id(rdir), [int(r["id"]) for r in rings]
    keep_ids: set[int] = {cur_id} if cur_id is not None and cur_id in ids else set()
    for rid in reversed(ids):
        if len(keep_ids) < keep:
            keep_ids.add(rid)
    removed_ids = [rid for rid in ids if rid not in keep_ids]
    ref = {str(m["sha256"]) for r in rings if int(r["id"]) in keep_ids and isinstance(r.get("etc_snapshot"), dict) for m in r["etc_snapshot"].values() if isinstance(m, dict) and isinstance(m.get("sha256"), str)}  # type: ignore[union-attr]
    blobs_dir = rdir / "blobs"
    removed_blobs = sorted(p.name for p in (blobs_dir.iterdir() if blobs_dir.is_dir() else ()) if p.is_file() and not p.is_symlink() and p.name not in ref)
    if not dry_run:
        for p in (*(_ring_path(rdir, rid) for rid in removed_ids), *(blobs_dir / d for d in removed_blobs)):
            _remove_file(p, sudo=sudo)
    return {"kept_rings": sorted(keep_ids), "removed_rings": removed_ids, "removed_blobs": removed_blobs, "current_ring": cur_id, "dry_run": dry_run}

def rewind_to_ring(ctx: Context, target_id: int, *, rings_dir: Path | str | None = None, etc_root: Path = Path("/etc"), dry_run: bool = False, run_hooks: bool = True, sudo: bool | None = None) -> dict[str, object]:
    rdir = resolve_rings_dir(rings_dir)
    blobs_dir, target, cur_id, cur_ring = rdir / "blobs", load_ring(target_id, rings_dir=rdir), current_ring_id(rdir), None
    if cur_id is not None:
        with contextlib.suppress(FileNotFoundError, ValueError):
            cur_ring = load_ring(cur_id, rings_dir=rdir)
    if not isinstance(t_snap := target.get("etc_snapshot", {}), dict):
        raise ValueError(f"Ring #{target_id} has invalid etc_snapshot")
    c_snap = cur_ring.get("etc_snapshot", {}) if isinstance(cur_ring, dict) and isinstance(cur_ring.get("etc_snapshot"), dict) else {}
    staged, to_remove, kept_mod, to_restore, unchanged = [], [], [], [], []
    for rel_str, meta in sorted(t_snap.items()):
        dst = _safe_etc_target(etc_root, rel_str)
        if dst.is_dir() and not dst.is_symlink():
            raise ValueError(f"cannot restore file over existing directory: {dst}")
        if not isinstance(meta, dict) or not isinstance(sha := meta.get("sha256"), str) or not _SHA256_RE.match(sha) or isinstance(raw_m := meta.get("mode", 0o644), bool) or not isinstance(raw_m, int):
            raise ValueError(f"invalid etc_snapshot entry for {rel_str!r}")
        if not (blob := blobs_dir / sha).is_file() or _sha256_bytes(data := blob.read_bytes()) != sha:
            raise ValueError(f"blob integrity check failed for {rel_str!r} ({sha})")
        staged.append((rel_str, dst, data, sha, raw_m & 0o755))
    for rel_str, cm in sorted(c_snap.items()):
        if rel_str not in t_snap and (dst := _safe_etc_target(etc_root, rel_str)).is_file() and not dst.is_symlink():
            rec = cm.get("sha256") if isinstance(cm, dict) else None
            (to_remove.append((rel_str, dst)) if isinstance(rec, str) and _sha256_bytes(dst.read_bytes()) == rec else kept_mod.append(rel_str))
    for rel_str, dst, data, _, mode in staged:
        (unchanged.append(rel_str) if dst.is_file() and not dst.is_symlink() and dst.read_bytes() == data and system.current_mode(dst) == mode else to_restore.append((rel_str, dst, data, mode)))
    r_rels, d_rels = [r for r, _, _, _ in to_restore], [r for r, _ in to_remove]
    hooks = layers.plan_etc_hooks([Path(r) for r in r_rels] + [Path(r) for r in d_rels if Path(r).name != "nftables.conf"])
    if not dry_run:
        for _, dst, data, mode in to_restore:
            _write_bytes_atomic(dst, data, mode, sudo=sudo)
        for _, dst in to_remove:
            _remove_file(dst, sudo=sudo)
        layers.save_etc_manifest(ctx.etc_manifest_path, {r: s for r, _, _, s, _ in staged}, sudo=_use_sudo(ctx.etc_manifest_path, sudo))
        _write_bytes_atomic(rdir / "current", f"{target_id}\n".encode("utf-8"), 0o644, sudo=sudo)
        if run_hooks and hooks and etc_root.resolve() == Path("/etc").resolve():
            layers.run_etc_hooks(hooks)
    return {"from_ring": cur_id, "to_ring": target_id, "restored": r_rels, "removed": d_rels, "kept_modified": kept_mod, "unchanged": unchanged, "hooks": [h.label for h in hooks], "btrfs_snapshot": target.get("btrfs_snapshot"), "dry_run": dry_run}

def cmd_awaken(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    dry_run, bloom_only, world, sync, yes, as_json = (bool(getattr(args, k, False)) for k in ("dry_run", "bloom_only", "world", "sync", "yes", "json"))
    note, rings_dir, etc_root = getattr(args, "note", None), getattr(args, "rings_dir", None), Path(getattr(args, "etc_root", None) or "/etc")
    plan = build_awaken_plan(ctx, spec, rings_dir=rings_dir, include_weave=not bloom_only, etc_root=etc_root)
    if errs := [i for i in plan["lint_issues"] if i["severity"] == "ERROR"]:  # type: ignore[index]
        if as_json:
            _json_print({"ok": False, "blocked": True, "plan": plan})
            raise SystemExit(1)
        print_awaken_plan(plan, ctx)
        ui.die(f"awaken blocked: {len(errs)} lint error(s) must be fixed first")
    if dry_run:
        if as_json:
            return _json_print({"ok": True, "dry_run": True, "plan": plan})
        print_awaken_plan(plan, ctx)
        return print("\n" + ui.paint("gold", f"✧ Plan ready — run '{ctx.prog} awaken' to awaken Ring #{plan['next_ring_id']}! ✧"))
    if not as_json:
        print_awaken_plan(plan, ctx)
        if not yes and sys.stdin.isatty() and not _confirm(f"\nAwaken Ring #{plan['next_ring_id']} for {spec.host}? [y/N]: "):
            return ui.info("Awakening cancelled.")
    with (contextlib.redirect_stdout(sys.stderr) if as_json else contextlib.nullcontext()):
        layers.cmd_bloom(ctx, argparse.Namespace(host=spec.host, target="all", dry_run=False, diff=False))
        if not bloom_only:
            packages.run_weave(ctx, spec, scope="world" if world else "profile", sync=sync, yes=yes, dry_run=False)
        btrfs_snap = maybe_create_storage_snapshot(spec, int(plan["next_ring_id"]), dry_run=False, note=note)  # type: ignore[arg-type]
    ring = record_ring(ctx, spec, rings_dir=rings_dir, etc_root=etc_root, note=note, btrfs_snapshot=btrfs_snap)
    if as_json:
        return _json_print({"ok": True, "dry_run": False, "ring": ring, "plan": plan})
    ui.banner(f"✿ Ring #{ring['id']} awakened! ✦ host: {spec.host}")
    if btrfs_snap:
        ui.ok(f"Storage snapshot recorded: {btrfs_snap}")
    if note:
        ui.info(f"Note: {note}")

def cmd_rings(ctx: Context, args: argparse.Namespace) -> None:
    action, as_json, rings_dir = getattr(args, "rings_action", None) or getattr(args, "action", None) or "list", bool(getattr(args, "json", False)), getattr(args, "rings_dir", None)
    if action == "list":
        rings, cur_id = list_rings(rings_dir), current_ring_id(rings_dir)
        if as_json:
            return _json_print({"current": cur_id, "rings": rings})
        ui.banner(f"✿ {ctx.brand} · Rings ✦ {len(rings)} generation(s)")
        if not rings:
            return ui.info(f"No rings recorded yet — run '{ctx.prog} awaken' to create Ring #1.")
        for r in rings:
            ext = (f" · snap={r['btrfs_snapshot']}" if r.get("btrfs_snapshot") else "") + (f" · {r['note']}" if r.get("note") else "")
            print(f"  {ui.paint('sakura', '✿') if r['id'] == cur_id else ' '} #{r['id']:<4} {r.get('created_at', '')}  {r.get('host', ''):<12} mixins={len(r.get('active_mixins', ()))}  etc={len(r.get('etc_snapshot', {}))}{ext}")  # type: ignore[arg-type]
    elif action == "diff":
        raw_a, raw_b = getattr(args, "a", None), getattr(args, "b", None)
        try:
            ids = [int(r["id"]) for r in list_rings(rings_dir)] if raw_a is None else []
            id_a = ids[-2] if raw_a is None and len(ids) >= 2 else (int(raw_a) if raw_a is not None else ui.die("need at least two rings to diff"))
            id_b = ids[-1] if raw_a is None else (int(raw_b) if raw_b is not None else (current_ring_id(rings_dir) or ui.die("no active ring found; specify both ring IDs")))
            d = diff_rings(id_a, id_b, rings_dir=rings_dir)  # type: ignore[arg-type]
        except (FileNotFoundError, ValueError) as exc:
            return ui.die(str(exc))
        if as_json:
            return _json_print(d)
        ui.banner(f"✦ Ring Diff · #{d['from_id']} → #{d['to_id']} ✦")
        if not d["has_changes"]:
            return ui.ok("No differences between rings")
        for lbl, grp in (("Mixins", d["mixins"]), ("Packages", d["packages"]), ("/etc", d["etc"]), ("Services (system)", d["services"]["system"]), ("Services (user)", d["services"]["user"])):  # type: ignore[index]
            if any(grp.values()):  # type: ignore[union-attr]
                ui.heading(lbl)
                for fn, sym, k in ((ui.ok, "+", "added"), (ui.fail, "-", "removed"), (ui.warn, "~", "modified")):
                    for p in grp.get(k, ()):  # type: ignore[union-attr]
                        fn(f"{sym} {p}")
        if d["host_toml_changed"]:
            ui.warn("host.toml digest changed")
    elif action == "prune":
        try:
            keep = 10 if getattr(args, "keep", None) is None else int(args.keep)
            res = prune_rings(rings_dir, keep=keep, dry_run=(dry_run := bool(getattr(args, "dry_run", False))))
        except (TypeError, ValueError) as exc:
            return ui.die(str(exc))
        if as_json:
            return _json_print(res)
        ui.banner(f"✿ {ctx.brand} · Prune Rings [{'preview' if dry_run else 'apply'}]")
        ui.ok(f"Kept {len(res['kept_rings'])} ring(s); {'would remove' if dry_run else 'removed'} {len(res['removed_rings'])} ring(s) & {len(res['removed_blobs'])} unreferenced blob(s)")  # type: ignore[arg-type]
    else:
        ui.die(f"unknown rings subaction: {action!r}")

def cmd_rewind(ctx: Context, args: argparse.Namespace) -> None:
    dry_run, yes, as_json = (bool(getattr(args, k, False)) for k in ("dry_run", "yes", "json"))
    rings_dir, etc_root = getattr(args, "rings_dir", None), Path(getattr(args, "etc_root", None) or "/etc")
    raw_t = getattr(args, "target_id", None)
    if (raw_t := getattr(args, "ring", None) if raw_t is None else raw_t) is None:
        if (cur_id := current_ring_id(rings_dir)) is None:
            return ui.die("no active ring found to rewind from")
        if not (prev := [int(r["id"]) for r in list_rings(rings_dir) if int(r["id"]) < cur_id]):
            return ui.die(f"no earlier ring before Ring #{cur_id}")
        target_id = prev[-1]
    else:
        try:
            target_id = int(raw_t)
        except (TypeError, ValueError):
            return ui.die(f"invalid target ring id: {raw_t!r}")
    try:
        if not dry_run and not yes and sys.stdin.isatty() and not as_json:
            pv = rewind_to_ring(ctx, target_id, rings_dir=rings_dir, etc_root=etc_root, dry_run=True)
            ui.info(f"Will restore {len(pv['restored'])} file(s), remove {len(pv['removed'])} file(s), keep {len(pv['kept_modified'])} hand-edited file(s)")  # type: ignore[arg-type]
            if not _confirm(f"Rewind to Ring #{target_id}? [y/N]: "):
                return ui.info("Rewind cancelled.")
        res = rewind_to_ring(ctx, target_id, rings_dir=rings_dir, etc_root=etc_root, dry_run=dry_run)
    except (FileNotFoundError, ValueError) as exc:
        return ui.die(str(exc))
    if as_json:
        return _json_print(res)
    ui.banner(f"{'✦ Rewind Preview' if dry_run else '✿ Rewound'} · Ring #{res['from_ring']} → #{res['to_ring']} ✦")
    for fn, tag, items in ((ui.ok, "WOULD RESTORE" if dry_run else "RESTORE", res["restored"]), (ui.warn, "WOULD REMOVE" if dry_run else "REMOVE", res["removed"]), (ui.warn, "KEEP", res["kept_modified"])):
        for p in items:  # type: ignore[attr-defined]
            fn(f"[{tag}] {etc_root / p}" + (" (hand-edited on disk; preserved)" if tag == "KEEP" else ""))
    if not res["restored"] and not res["removed"]:
        ui.ok(f"Managed /etc files already match Ring #{target_id}")
    if res.get("btrfs_snapshot"):
        ui.info(f"Associated storage snapshot: {res['btrfs_snapshot']}")
