"""Reproducible garden lockfile (`locezos amber`) & shareable host recipe (`locezos bouquet`)."""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tarfile
import tempfile
import tomllib

from . import config, mixins as mixin_lib, portage, system, ui
from .context import Context, HostSpec

LOCK_SCHEMA_VERSION = 1
_GIT_REV_RE = re.compile(r"^[0-9a-fA-F]{7,64}\Z")
_TOML_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+\Z")
_TOML_ESC = {"\\": "\\\\", '"': '\\"', "\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}
_URL_CREDS_RE = re.compile(r"^(https?://)[^/@\s]+@")
_SENSITIVE_DIRS = frozenset({"secrets"})
_SENSITIVE_GLOBS = ("*.key", "*.pem", "*.age", "id_ed25519*", "id_rsa*", "id_ecdsa*", "id_dsa*", "shadow*", "*.secret", "*.p12", "*.pfx")
_SAFE_HOST_TOML = {"network": frozenset({"ssh_port", "open_tcp_ports", "open_udp_ports", "forward_policy"}), "system": frozenset({"hostname", "timezone", "locale", "keymap", "kernel"}), "storage": frozenset({"trim", "btrfs_snapshots"})}
_SAFE_USER_KEYS = frozenset({"groups", "shell", "sudo"})
_GITHUB_KEY_RE = re.compile(r"^github:[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?\Z")
_LOCK_TOP_ORDER = ("schema_version", "locezos", "garden", "gentoo", "overlays", "hosts")

def default_lock_path(ctx: Context) -> Path:
    return ctx.garden_root / "locezos.lock"
def _jprint(obj: object) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))
def _clean_url(url: str) -> str:
    return _URL_CREDS_RE.sub(r"\1", url.strip()) if url else ""
def _git_info(repo_dir: Path) -> tuple[str, str]:
    return (system.git_out(repo_dir, "rev-parse", "HEAD") or "").strip(), _clean_url(system.git_out(repo_dir, "remote", "get-url", "origin") or "")
def _cli_names(ctx: Context) -> tuple[str, str]:
    return (ctx.prog, ctx.brand) if (config.CMD_NAME_RE.match(ctx.prog) and ctx.prog != "__main__.py") else ("locezos", "LocezOS")
def _detect_host_arch(ctx: Context, spec: HostSpec) -> str:
    want = f"hosts/{spec.host}"
    return next((p[0] for ln in config.read_entries(ctx.garden_root / "profiles/profiles.desc") if len(p := ln.split()) >= 2 and p[1] == want and p[0] in config.VALID_ARCHES), None) or next((a for ln in config.read_entries(spec.prof_dir / "parent") for a in config.VALID_ARCHES if f"/{a}/" in ln), None) or {"x86_64": "amd64", "aarch64": "arm64"}.get(os.uname().machine, "amd64")
def _iter_regular_files(root: Path) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    if root.is_dir():
        for cur, dirs, files in os.walk(root, followlinks=False):
            dirs.sort()
            found.extend((fp.relative_to(root).as_posix(), fp) for n in sorted(files) if not (fp := Path(cur) / n).is_symlink() and fp.is_file())
    return sorted(found, key=lambda x: x[0])
def _atomic_write(path: Path, write_fn) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        write_fn(tmp)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise

def host_recipe_digest(spec: HostSpec) -> str:
    """Compute a deterministic SHA-256 over a host's declarative recipe files."""
    fixed = (("prof/parent", spec.prof_dir / "parent"), ("prof/packages", spec.prof_dir / "packages"), ("prof/make.defaults", spec.prof_dir / "make.defaults"), ("host/host.toml", spec.host_dir / "host.toml"), ("host/services", spec.host_dir / "services"), ("host/user-services", spec.host_dir / "user-services"))
    entries = [(r, p) for r, p in fixed if p.is_file() and not p.is_symlink()]
    if (pu := spec.prof_dir / "package.use").is_file() and not pu.is_symlink():
        entries.append(("prof/package.use", pu))
    elif pu.is_dir() and not pu.is_symlink():
        entries.extend((f"prof/package.use/{r}", p) for r, p in _iter_regular_files(pu))
    entries.extend((f"host/etc/{r}", p) for r, p in _iter_regular_files(spec.host_dir / "etc"))
    h = hashlib.sha256()
    for key, fp in sorted(entries, key=lambda x: x[0]):
        data = fp.read_bytes()
        h.update(f"F:{key}\0{len(data)}\0".encode("utf-8") + data + b"\n")
    return h.hexdigest()

def _scan_declared_overlays(ctx: Context, specs: list[HostSpec]) -> dict[str, str]:
    rc_dirs = list(dict.fromkeys([*(d for sp in specs for d in portage.repos_conf_dirs(sp)), *(d for c in ctx.common_dirs if (d := c / "repos.conf").is_dir())]))
    overlays: dict[str, str] = {}
    for conf in [c for d in rc_dirs for c in sorted(d.glob("*.conf"))]:
        sec, kv = None, {}
        for ln in config.read_entries(conf):
            if ln.startswith("[") and ln.endswith("]"):
                kv.setdefault(sec := ln[1:-1].strip(), {})
            elif sec and "=" in ln and not ln.startswith(";"):
                kv[sec][ln.split("=", 1)[0].strip().lower()] = ln.split("=", 1)[1].strip()
        for name, meta in kv.items():
            if name not in ctx.reserved_repos:
                overlays.setdefault(name, _clean_url(meta.get("sync-uri", "")))
    return dict(sorted(overlays.items()))

def build_amber_lock(ctx: Context, *, portage_repos_root: Path = Path("/var/db/repos")) -> dict:
    fw_rev, fw_url = _git_info(ctx.framework_root)
    lock: dict[str, object] = {"schema_version": LOCK_SCHEMA_VERSION, "locezos": {"rev": fw_rev, "url": fw_url}}
    if ctx.is_split_garden:
        g_rev, g_url = _git_info(ctx.garden_root)
        lock["garden"] = {"name": ctx.garden_repo_name, "rev": g_rev, "url": g_url}
    ts_p = portage_repos_root / "gentoo/metadata/timestamp.chk"
    lock["gentoo"] = {"timestamp": ts_p.read_text(encoding="utf-8", errors="replace").strip() if ts_p.is_file() else ""}
    specs = [system.resolve_host(ctx, h) for h in config.list_hosts(ctx.garden_root) if (ctx.garden_root / "profiles/hosts" / h).is_dir()]
    lock["overlays"] = {n: {"rev": (system.git_out(portage_repos_root / n, "rev-parse", "HEAD") or "").strip(), "uri": u} for n, u in _scan_declared_overlays(ctx, specs).items()}
    lock["hosts"] = {sp.host: {"arch": _detect_host_arch(ctx, sp), "digest": host_recipe_digest(sp), "mixins": system.active_mixin_names(sp)} for sp in sorted(specs, key=lambda s: s.host)}
    return lock

def _toml_key(k: object) -> str:
    return sk if _TOML_KEY_RE.match(sk := str(k)) else _toml_val(sk)
def _toml_val(v: object) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_val(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{_toml_key(k)} = {_toml_val(v[k])}" for k in sorted(v)) + " }"
    return '"' + "".join(_TOML_ESC.get(c, f"\\u{ord(c):04x}" if ord(c) < 0x20 or ord(c) == 0x7F else c) for c in str(v)) + '"'
def _emit_toml(lines: list[str], prefix: str, tbl: dict, *, sort_keys: bool = True) -> None:
    keys = sorted(tbl) if sort_keys else list(tbl)
    scalars, subs = [(k, tbl[k]) for k in keys if not isinstance(tbl[k], dict)], [(k, tbl[k]) for k in keys if isinstance(tbl[k], dict)]
    if prefix and (scalars or not subs):
        lines.extend([*([""] if lines and lines[-1] else []), f"[{prefix}]"])
    lines.extend(f"{_toml_key(k)} = {_toml_val(v)}" for k, v in scalars)
    for k, sub in subs:
        _emit_toml(lines, f"{prefix}.{_toml_key(k)}" if prefix else _toml_key(k), sub, sort_keys=True)
def serialize_amber_lock(lock: dict) -> str:
    lines = ["# LocezOS Amber Lockfile — frozen by `locezos amber`", "# Verify with `locezos amber check` or restore with `locezos amber sync`.", ""]
    keys = [k for k in _LOCK_TOP_ORDER if k in lock] + sorted(k for k in lock if k not in _LOCK_TOP_ORDER)
    _emit_toml(lines, "", {k: lock[k] for k in keys}, sort_keys=False)
    return "\n".join(lines).rstrip("\n") + "\n"

def _load_lockfile(path: Path) -> dict:
    if not path.is_file():
        raise FileNotFoundError(f"amber lockfile not found: {path}")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"invalid amber lockfile {path}: {exc}") from exc
    ver = data.get("schema_version")
    if isinstance(ver, bool) or ver != LOCK_SCHEMA_VERSION:
        raise ValueError(f"unsupported amber lockfile schema_version: {ver!r}")
    for sec in ("locezos", "garden", "gentoo", "overlays", "hosts"):
        if sec in data and not isinstance(data[sec], dict):
            raise ValueError(f"invalid amber lockfile {path}: [{sec}] must be a table")
    for sec in ("overlays", "hosts"):
        for k, v in (data.get(sec) or {}).items():
            if not isinstance(v, dict):
                raise ValueError(f"invalid amber lockfile {path}: [{sec}.{k}] must be a table")
    return data

def check_amber_lock(ctx: Context, lock_path: Path | str | None = None, *, portage_repos_root: Path = Path("/var/db/repos")) -> list[dict]:
    locked = _load_lockfile(Path(lock_path) if lock_path is not None else default_lock_path(ctx))
    live, drifts = build_amber_lock(ctx, portage_repos_root=portage_repos_root), []
    for sc, keys in [("locezos", ("rev", "url")), *([("garden", ("name", "rev", "url"))] if "garden" in locked or "garden" in live else []), ("gentoo", ("timestamp",))]:
        eb, ab = locked.get(sc, {}), live.get(sc, {})
        drifts.extend({"scope": sc, "key": k, "expected": eb.get(k), "actual": ab.get(k)} for k in keys if eb.get(k) != ab.get(k))
    for sc, fields in (("overlays", ("uri", "rev")), ("hosts", ("arch", "mixins", "digest"))):
        em, am = locked.get(sc, {}), live.get(sc, {})
        for n in sorted(set(em) | set(am)):
            ev, av = em.get(n), am.get(n)
            if not isinstance(ev, dict) or not isinstance(av, dict):
                if ev != av:
                    drifts.append({"scope": sc, "key": n, "expected": ev, "actual": av})
            else:
                drifts.extend({"scope": sc, "key": f"{n}.{f}", "expected": ev.get(f), "actual": av.get(f)} for f in fields if ev.get(f) != av.get(f))
    return drifts

def sync_amber_lock(ctx: Context, lock_path: Path | str | None = None, *, dry_run: bool = False, force: bool = False) -> list[dict]:
    locked = _load_lockfile(Path(lock_path) if lock_path is not None else default_lock_path(ctx))
    targets = [("locezos", ctx.framework_root, str(locked.get("locezos", {}).get("rev", "")).strip()), *([("garden", ctx.garden_root, str(locked["garden"].get("rev", "")).strip())] if ctx.is_split_garden and isinstance(locked.get("garden"), dict) else [])]
    plan: list[tuple[str, Path, str, str]] = []
    for lbl, rdir, want in targets:
        if not want:
            plan.append((lbl, rdir, "", ""))
            continue
        if not _GIT_REV_RE.match(want):
            raise ValueError(f"invalid locked git revision for {lbl}: {want!r}")
        if not (rdir / ".git").exists() or (st := system.git_out(rdir, "status", "--porcelain")) is None:
            raise RuntimeError(f"{lbl} ({rdir}) is not a readable git repository")
        if st.strip() and not force:
            raise RuntimeError(f"refusing to sync {lbl} ({rdir}): working tree is dirty (commit/stash or pass --force)")
        cur = (system.git_out(rdir, "rev-parse", "HEAD") or "").strip()
        if cur != want and (system.git_out(rdir, "cat-file", "-t", want) or "").strip() != "commit":
            raise RuntimeError(f"locked revision {want} not found in {lbl} ({rdir}); fetch first")
        plan.append((lbl, rdir, cur, want))
    out: list[dict] = []
    for lbl, rdir, cur, want in plan:
        if not want or cur == want or dry_run:
            out.append({"repo": lbl, "action": "skip" if not want else ("up_to_date" if cur == want else "would_checkout"), "from": cur, "to": want})
        else:
            cp = system.run(["git", "-C", str(rdir), "checkout", "--detach", *(["--force"] if force else []), want], check=False, capture=True)
            if cp.returncode != 0:
                raise RuntimeError(f"git checkout failed for {lbl}: {(cp.stderr or cp.stdout).strip()}")
            out.append({"repo": lbl, "action": "checked_out", "from": cur, "to": want})
    return out

def cmd_amber(ctx: Context, args: argparse.Namespace) -> None:
    act = getattr(args, "amber_action", None) or getattr(args, "action", None) or "lock"
    raw_lp, as_json, (_, brand) = (getattr(args, "file", None) or getattr(args, "lock_file", None)), bool(getattr(args, "json", False)), _cli_names(ctx)
    lp = Path(raw_lp).expanduser() if raw_lp else default_lock_path(ctx)
    try:
        if act == "lock":
            lock = build_amber_lock(ctx)
            _atomic_write(lp, lambda t: t.write_text(serialize_amber_lock(lock), encoding="utf-8"))
            if as_json:
                _jprint({"path": str(lp), "lock": lock})
                return
            ui.banner(f"✿ {brand} · Amber ✦ garden frozen in amber")
            ui.ok(f"Lockfile   {ctx.rel_display(lp)} ({len(lock['overlays'])} overlay(s), {len(lock['hosts'])} host(s))")
            ui.info(f"locezos    {lock['locezos']['rev'][:12] or '(untracked)'} · gentoo {lock['gentoo']['timestamp'] or '(unavailable)'}")
        elif act == "check":
            drifts = check_amber_lock(ctx, lp)
            if as_json:
                _jprint({"ok": not drifts, "path": str(lp), "drifts": drifts})
            else:
                ui.banner(f"✿ {brand} · Amber Check ✦ {ctx.rel_display(lp)}")
                if not drifts:
                    ui.ok("Garden matches amber lockfile with zero drift")
                for d in drifts:
                    ui.warn(f"[{d['scope']}] {d['key']}: locked={d['expected']!r} live={d['actual']!r}")
            if drifts and getattr(args, "strict", False):
                raise SystemExit(1)
        elif act == "sync":
            dry, force = bool(getattr(args, "dry_run", False)), bool(getattr(args, "force", False))
            rows = sync_amber_lock(ctx, lp, dry_run=dry, force=force)
            if as_json:
                _jprint({"ok": True, "dry_run": dry, "actions": rows})
                return
            ui.banner(f"✿ {brand} · Amber Sync ✦ {'preview' if dry else 'applied'}")
            for r in rows:
                (ui.ok if r["action"] in ("up_to_date", "checked_out") else ui.info)(f"{r['repo']:<10} {r['action']} ({r['from'][:12] or '-'} -> {r['to'][:12] or '-'})")
        else:
            ui.die(f"unknown amber action: {act!r} (expected lock, check, or sync)")
    except (OSError, ValueError, RuntimeError) as exc:
        ui.die(str(exc))

def collect_bouquet(ctx: Context, spec: HostSpec, *, portage_repos_root: Path = Path("/var/db/repos")) -> dict:
    prog, brand = _cli_names(ctx)
    disc, active = mixin_lib.discover_mixins(ctx), system.active_mixin_names(spec)
    aset, presets = set(active), config.load_presets(ctx.framework_root, ctx.garden_root)[0]
    best_p = max(((1 if set(pm) == aset else 0, len(set(pm)), n) for n, pm in sorted(presets.items()) if pm and set(pm) <= aset), default=None)
    inh: set[str] = set()
    for mdir in spec.active_mixins:
        for ln in config.read_entries(mdir / "packages"):
            if ln.startswith("-"):
                inh.discard(ln[1:])
            else:
                inh.add(ln)
    he, vdir = config.read_entries(spec.prof_dir / "packages"), spec.host_dir / "secrets"
    added, excl = {a for a in he if not a.startswith("-")}, {a[1:] for a in he if a.startswith("-")}
    badges = [b for b, on in (("binpkg", "binpkg" in aset or (spec.host_dir / "binrepos.conf").is_dir()), ("hardening", "hardening" in aset), ("boot-uki", "boot-uki" in aset), ("veil", (spec.host_dir / "veil.pub").is_file() or (vdir.is_dir() and any(vdir.glob("*.age"))))) if on]
    hcfg = system.load_host_config(spec)
    pol = system.resolve_network_policy(ctx, active, hcfg.get("network", {}) if isinstance(hcfg.get("network"), dict) else {})
    amber_st: dict[str, object] = {"present": False, "status": "unlocked", "drift_count": 0}
    if (lp := default_lock_path(ctx)).is_file():
        try:
            drifts = check_amber_lock(ctx, lp, portage_repos_root=portage_repos_root)
            amber_st = {"present": True, "status": "locked" if not drifts else "drifted", "drift_count": len(drifts)}
        except ValueError:
            amber_st = {"present": True, "status": "invalid", "drift_count": 0}
    raw_u = _git_info(ctx.garden_root)[1]
    g_url = ("https://github.com/" + raw_u.removeprefix("git@github.com:")) if raw_u.startswith("git@github.com:") else raw_u
    return {
        "host": spec.host, "brand": brand, "arch": _detect_host_arch(ctx, spec), "preset": best_p[2] if best_p else None,
        "mixins": [{"name": m, "tier": disc[m].tier if m in disc else "garden", "summary": disc[m].summary if m in disc else "", "overlays": list(disc[m].overlays) if m in disc else []} for m in active],
        "packages": {"declared": len((inh | added) - excl), "inherited": len(inh), "host_added": len(added), "host_excluded": len(excl)},
        "badges": badges, "digest": host_recipe_digest(spec), "amber": amber_st,
        "share": {"garden_url": g_url, "clone_cmd": f"{prog} garden clone {g_url} && {prog} init --from {spec.host}" if g_url else f"{prog} init --from {spec.host}"},
        "network": {"ssh_port": pol["ssh_port"], "tcp_ports": list(pol["tcp_ports"]), "udp_ports": list(pol["udp_ports"]), "forward_policy": pol["forward_policy"], "hardening_active": pol["hardening_active"]},  # type: ignore[arg-type]
    }

def render_bouquet_card(data: dict) -> str:
    brand, host = str(data.get("brand", "LocezOS")), str(data["host"])
    header_plain = f"✿ {brand} Bouquet · {host}"
    header = ui.paint("sakura", f"✿ {brand} Bouquet") + ui.paint("mist", " · ") + ui.paint("star", host)
    rule = ui.paint("petal", "─" * ui.rule_width(header_plain, min_width=48, margin=2))
    plines: list[str] = []
    for name in [m["name"] for m in data.get("mixins", ())]:
        if not plines or len(plines[-1]) + 3 + len(name) > 52:
            plines.append(name)
        else:
            plines[-1] = f"{plines[-1]} · {name}"
    plines, badge_list = (plines or ["(none)"]), list(data.get("badges", ()))
    badges = ui.paint("mint", " ".join(f"✦{b}" for b in badge_list)) if badge_list else ui.paint("mist", "(none)")
    pk, net, amb = data.get("packages", {}), data.get("network", {}), data.get("amber", {})
    preset_s = f" · preset={data['preset']}" if data.get("preset") else ""
    pkg_s = f"{pk.get('declared', 0)} declared ({pk.get('inherited', 0)} mixin, +{pk.get('host_added', 0)}/-{pk.get('host_excluded', 0)} host)"
    udp_s = f" · udp={','.join(net.get('udp_ports', ()))}" if net.get("udp_ports") else ""
    net_s = f"ssh={net.get('ssh_port', 22)} · tcp={','.join(net.get('tcp_ports', ())) or '-'}{udp_s} · fwd={net.get('forward_policy', 'drop')}"
    st = str(amb.get("status", "unlocked"))
    st_lbl = f"drifted ({amb['drift_count']})" if st == "drifted" and amb.get("drift_count") else st
    st_col = "mint" if st == "locked" else ("coral" if st == "invalid" else "gold")
    amb_s = f"{str(data.get('digest', ''))[:16]} · {ui.paint(st_col, st_lbl)}"
    share_cmd = str(data.get("share", {}).get("clone_cmd", "")).strip()
    return "\n".join([
        f"  {header}",
        f"  {rule}",
        f"  {ui.paint('sakura', 'Arch    ')} {data.get('arch', 'amd64')}{preset_s}",
        f"  {ui.paint('sakura', 'Petals  ')} {ui.paint('star', plines[0])}",
        *(f"           {ui.paint('star', x)}" for x in plines[1:]),
        f"  {ui.paint('sakura', 'Badges  ')} {badges}",
        f"  {ui.paint('sakura', 'Packages')} {pkg_s}",
        f"  {ui.paint('sakura', 'Network ')} {net_s}",
        f"  {ui.paint('sakura', 'Amber   ')} {amb_s}",
        f"  {ui.paint('sakura', 'Share')}",
        f"    {ui.paint('mist', share_cmd)}" if share_cmd else f"    {ui.paint('mist', '(none)')}",
    ])

def _sanitize_host_toml(raw: dict) -> dict:
    out: dict[str, object] = {s: k for s, allow in _SAFE_HOST_TOML.items() if isinstance(t := raw.get(s), dict) and (k := {x: t[x] for x in sorted(t) if x in allow})}
    if isinstance(users := raw.get("users"), dict):
        safe_u = {u: {**{k: c[k] for k in sorted(c) if k in _SAFE_USER_KEYS}, **({"ssh_keys": gh} if isinstance(ks := c.get("ssh_keys"), list) and (gh := [k for k in ks if isinstance(k, str) and _GITHUB_KEY_RE.match(k)]) else {})} for u, c in sorted(users.items()) if isinstance(c, dict)}
        if safe_u := {u: v for u, v in safe_u.items() if v}:
            out["users"] = safe_u
    return out

def _copy_sanitized_tree(src: Path, dst: Path, excluded: list[str], *, skip_host_toml: bool = False) -> None:
    if not src.is_dir():
        return
    for cur, dirs, files in os.walk(src, followlinks=False):
        cur_p, kept = Path(cur), []
        for d in sorted(dirs):
            if d in _SENSITIVE_DIRS or (cur_p / d).is_symlink():
                excluded.append((cur_p / d).relative_to(src).as_posix() + "/")
            else:
                kept.append(d)
        dirs[:] = kept
        for name in sorted(files):
            fp, rel = (cur_p / name), (cur_p / name).relative_to(src)
            if skip_host_toml and rel == Path("host.toml"):
                continue
            if fp.is_symlink() or any(fnmatch.fnmatch(name, pat) for pat in _SENSITIVE_GLOBS):
                excluded.append(rel.as_posix())
                continue
            (out_fp := dst / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(fp, out_fp)

def export_bouquet(ctx: Context, spec: HostSpec, dest: Path | str, *, include_lock: bool = True, portage_repos_root: Path = Path("/var/db/repos")) -> dict:
    dst = Path(dest)
    if dst.exists():
        raise FileExistsError(f"bouquet export destination already exists: {dst}")
    is_tar, bq, excluded = dst.name.endswith(".tar.gz"), collect_bouquet(ctx, spec, portage_repos_root=portage_repos_root), []
    with tempfile.TemporaryDirectory(prefix="locezos-bouquet-") as tmp:
        stage = Path(tmp) / f"{spec.host}-bouquet"
        stage.mkdir(parents=True, exist_ok=True)
        _copy_sanitized_tree(spec.prof_dir, stage / "profiles/hosts" / spec.host, excluded)
        _copy_sanitized_tree(spec.host_dir, stage / "hosts" / spec.host, excluded, skip_host_toml=True)
        if (ht := spec.host_dir / "host.toml").is_file() and not ht.is_symlink():
            try:
                raw_cfg = tomllib.loads(ht.read_text(encoding="utf-8"))
            except (OSError, tomllib.TOMLDecodeError) as exc:
                raise ValueError(f"invalid host.toml in {ht}: {exc}") from exc
            tlines = ["# Sanitized host.toml exported by `locezos bouquet`", ""]
            _emit_toml(tlines, "", _sanitize_host_toml(raw_cfg), sort_keys=True)
            (out_ht := stage / "hosts" / spec.host / "host.toml").parent.mkdir(parents=True, exist_ok=True)
            out_ht.write_text("\n".join(tlines).rstrip("\n") + "\n", encoding="utf-8")
        if include_lock:
            lp = default_lock_path(ctx)
            lock = _load_lockfile(lp) if lp.is_file() else build_amber_lock(ctx, portage_repos_root=portage_repos_root)
            if isinstance(lock.get("hosts"), dict) and spec.host in lock["hosts"]:
                lock = {**lock, "hosts": {spec.host: lock["hosts"][spec.host]}}
            (stage / "locezos.lock").write_text(serialize_amber_lock(lock), encoding="utf-8")
        petals, g_url = (", ".join(f"`{m['name']}`" for m in bq["mixins"]) or "(none)"), bq["share"]["garden_url"]
        boot = f"sh bootstrap.sh --garden {g_url} --host {spec.host}" if g_url else f"sh bootstrap.sh --host {spec.host}"
        (stage / "BOUQUET.md").write_text("\n".join([f"# ✿ {bq['brand']} Bouquet · `{spec.host}`", "", f"- **Arch**: `{bq['arch']}` · **Preset**: `{bq['preset'] or 'custom'}`", f"- **Petals**: {petals}", f"- **Digest**: `{bq['digest']}`", "", "## Reproduce", "", "```sh", bq["share"]["clone_cmd"], *(["locezos amber check"] if include_lock else []), boot, "```", ""]), encoding="utf-8")
        if bad := [f"{r}: {lbl}" for r, fp in _iter_regular_files(stage) for txt in (fp.read_text(encoding="utf-8", errors="replace"),) for lbl, rx in mixin_lib.PRIVACY_PATTERNS if rx.search(txt)]:
            raise ValueError(f"privacy guard refused bouquet export ({len(bad)} issue(s)): {'; '.join(bad[:6])}")
        exported_files = [r for r, _ in _iter_regular_files(stage)]
        if is_tar:
            def _tar_to(tmp_tar: Path) -> None:
                with tarfile.open(tmp_tar, "w:gz") as tf:
                    for rel, fp in _iter_regular_files(stage):
                        ti = tf.gettarinfo(str(fp), arcname=f"{spec.host}-bouquet/{rel}")
                        ti.uid = ti.gid = 0
                        ti.uname = ti.gname = ""
                        with fp.open("rb") as fh:
                            tf.addfile(ti, fh)
            _atomic_write(dst, _tar_to)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(stage, dst)
    return {"host": spec.host, "dest": str(dst), "format": "tar.gz" if is_tar else "dir", "files": exported_files, "excluded": sorted(excluded), "include_lock": include_lock, "digest": bq["digest"]}

def cmd_bouquet(ctx: Context, args: argparse.Namespace) -> None:
    spec, as_json, (_, brand) = system.resolve_host(ctx, args.host), bool(getattr(args, "json", False)), _cli_names(ctx)
    if export_dest := getattr(args, "export", None):
        try:
            res = export_bouquet(ctx, spec, Path(export_dest).expanduser(), include_lock=not bool(getattr(args, "no_lock", False)))
        except (FileExistsError, ValueError, OSError) as exc:
            ui.die(str(exc))
            return
        if as_json:
            _jprint(res)
            return
        ui.banner(f"✿ {brand} · Bouquet Export ✦ {spec.host}")
        ui.ok(f"Exported   {res['dest']} ({res['format']}, {len(res['files'])} file(s))" + (f" · excluded {len(res['excluded'])} sensitive path(s)" if res["excluded"] else ""))
        return
    data = collect_bouquet(ctx, spec)
    if as_json:
        _jprint(data)
    else:
        print(f"\n{render_bouquet_card(data)}\n")
