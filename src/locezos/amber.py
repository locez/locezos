"""Sanitized shareable host recipe export (`locezos garden export`)."""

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

from . import config, grimoire, mixins as mixin_lib, system, ui
from .context import Context, HostSpec

_TOML_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+\Z")
_TOML_ESC = {"\\": "\\\\", '"': '\\"', "\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}
_URL_CREDS_RE = re.compile(r"^(https?://)[^/@\s]+@")
_SENSITIVE_DIRS = frozenset({"secrets"})
_SENSITIVE_GLOBS = ("*.key", "*.pem", "*.age", "id_ed25519*", "id_rsa*", "id_ecdsa*", "id_dsa*", "shadow*", "*.secret", "*.p12", "*.pfx")
_SAFE_HOST_TOML = {"network": frozenset({"ssh_port", "open_tcp_ports", "open_udp_ports", "forward_policy"}), "system": frozenset({"hostname", "timezone", "locale", "keymap", "kernel"}), "storage": frozenset({"trim"})}
_SAFE_UNIFIED_SECTIONS = {
    "host": frozenset({"arch", "provider", "mixins"}),
    "hardware": frozenset({"cpu_flags", "video_cards", "input_devices", "make_jobs"}),
    "portage": frozenset({"base_profile", "binhost", "mirror", "emerge_jobs", "v3", "l10n", "frontend", "packages", "exclude", "overlays", "use", "keywords", "mask", "make_conf", "make_defaults", "crossdev", "eselect"}),
    "pacman": frozenset({"packages", "exclude", "aur", "aur_helper", "parallel_downloads", "color", "makepkg_conf"}),
    "services": frozenset({"enable", "disable", "user_enable", "user_disable"}),
}
_SAFE_USER_KEYS = frozenset({"groups", "shell", "sudo"})
_GITHUB_KEY_RE = re.compile(r"^github:[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?\Z")

def _jprint(obj: object) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))
def _clean_url(url: str) -> str:
    return _URL_CREDS_RE.sub(r"\1", url.strip()) if url else ""
def _git_info(repo_dir: Path) -> tuple[str, str]:
    return (system.git_out(repo_dir, "rev-parse", "HEAD") or "").strip(), _clean_url(system.git_out(repo_dir, "remote", "get-url", "origin") or "")
def _cli_names(ctx: Context) -> tuple[str, str]:
    return (ctx.prog, ctx.brand) if (config.CMD_NAME_RE.match(ctx.prog) and ctx.prog != "__main__.py") else ("locezos", "LocezOS")
def _detect_host_arch(ctx: Context, spec: HostSpec) -> str:
    if grimoire.is_unified_host(spec.host_dir):
        if (arch := (grimoire.load_host_toml(spec.host_dir).get("host") or {}).get("arch")) in config.VALID_ARCHES:
            return str(arch)
    want = f"hosts/{spec.host}"
    return next((p[0] for ln in config.read_entries(ctx.garden_root / "profiles/profiles.desc") if len(p := ln.split()) >= 2 and p[1] == want and p[0] in config.VALID_ARCHES), None) or next((a for ln in config.read_entries(spec.prof_dir / "parent") for a in config.VALID_ARCHES if f"/{a}/" in ln), None) or {"x86_64": "amd64", "aarch64": "arm64"}.get(os.uname().machine, "amd64")
def _is_sensitive_rel(rel: str) -> bool:
    parts = Path(rel).parts
    return (not parts) or any(p in _SENSITIVE_DIRS for p in parts[:-1]) or any(fnmatch.fnmatch(parts[-1], pat) for pat in _SENSITIVE_GLOBS)
def _has_symlink_component(host_dir: Path, rel: str) -> bool:
    cur = host_dir
    for part in Path(rel).parts:
        cur = cur / part
        if cur.is_symlink():
            return True
    return False
def _unified_etc_sources(host_dir: Path, data: dict) -> list[tuple[str, Path]]:
    if not grimoire.is_unified_data(data):
        return []
    hres, found = host_dir.resolve(), {}
    for sec_name in ("etc", "files"):
        if not isinstance(sec := data.get(sec_name), dict):
            continue
        for ent in sec.values():
            if isinstance(ent, dict) and isinstance(src := ent.get("source"), str) and src and not src.startswith("/") and ".." not in Path(src).parts and "\x00" not in src:
                raw_p = host_dir / src
                try:
                    if _has_symlink_component(host_dir, src):
                        continue
                    cand = raw_p.resolve()
                    if cand.is_relative_to(hres) and cand.is_file() and not _is_sensitive_rel(rel_pos := cand.relative_to(hres).as_posix()):
                        found[rel_pos] = raw_p
                except OSError:
                    continue
    return sorted(found.items())
def _detect_host_binhost(spec: HostSpec, hcfg: dict, active_set: set[str]) -> str:
    if grimoire.is_unified_data(hcfg):
        if grimoire.detect_host_provider(hcfg) != "portage":
            return "none"
        pt = hcfg.get("portage") if isinstance(hcfg.get("portage"), dict) else {}
        return str(pt["binhost"]) if "binhost" in pt else ("official" if "binpkg" in active_set else "none")
    if (bdir := spec.host_dir / "binrepos.conf").is_dir():
        for cf in sorted(bdir.glob("*.conf")):
            for ln in config.read_entries(cf):
                if ln.lower().startswith("sync-uri") and "=" in ln:
                    uri = ln.split("=", 1)[1].strip()
                    if m := next((nm for nm, (bu, _, _) in config.BINHOST_MIRRORS.items() if uri.startswith(bu)), None):
                        return m
        return "official"
    return "official" if "binpkg" in active_set else "none"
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
    entries: dict[str, Path] = {r: p for r, p in fixed if p.is_file() and not p.is_symlink()}
    if (pu := spec.prof_dir / "package.use").is_file() and not pu.is_symlink():
        entries["prof/package.use"] = pu
    elif pu.is_dir() and not pu.is_symlink():
        entries.update((f"prof/package.use/{r}", p) for r, p in _iter_regular_files(pu))
    entries.update((f"host/etc/{r}", p) for r, p in _iter_regular_files(spec.host_dir / "etc"))
    if grimoire.is_unified_host(spec.host_dir):
        for rel, fp in _unified_etc_sources(spec.host_dir, grimoire.load_host_toml(spec.host_dir)):
            entries.setdefault(f"host/{rel}", fp)
    h = hashlib.sha256()
    for key, fp in sorted(entries.items()):
        data = fp.read_bytes()
        h.update(f"F:{key}\0{len(data)}\0".encode("utf-8") + data + b"\n")
    return h.hexdigest()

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

def collect_bouquet(ctx: Context, spec: HostSpec) -> dict:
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
    hcfg, vdir = system.load_host_config(spec), spec.host_dir / "secrets"
    if grimoire.is_unified_data(hcfg):
        pt = hcfg.get("portage") if isinstance(hcfg.get("portage"), dict) else {}
        added = {p.partition("::")[0] for p in (pt.get("packages") or ()) if isinstance(p, str)}
        excl = {e for e in (pt.get("exclude") or ()) if isinstance(e, str)}
    else:
        he = config.read_entries(spec.prof_dir / "packages")
        added, excl = {a for a in he if not a.startswith("-")}, {a[1:] for a in he if a.startswith("-")}
    binhost = _detect_host_binhost(spec, hcfg, aset)
    badges = [b for b, on in (("binpkg", binhost != "none"), ("hardening", "hardening" in aset), ("boot-uki", "boot-uki" in aset), ("veil", (spec.host_dir / "veil.pub").is_file() or (vdir.is_dir() and any(vdir.glob("*.age"))))) if on]
    pol = system.resolve_network_policy(ctx, active, hcfg.get("network", {}) if isinstance(hcfg.get("network"), dict) else {})
    raw_u = _git_info(ctx.garden_root)[1]
    g_url = ("https://github.com/" + raw_u.removeprefix("git@github.com:")) if raw_u.startswith("git@github.com:") else raw_u
    return {
        "host": spec.host, "brand": brand, "arch": _detect_host_arch(ctx, spec), "preset": best_p[2] if best_p else None, "binhost": binhost,
        "mixins": [{"name": m, "tier": disc[m].tier if m in disc else "garden", "summary": disc[m].summary if m in disc else "", "overlays": list(disc[m].overlays) if m in disc else []} for m in active],
        "packages": {"declared": len((inh | added) - excl), "inherited": len(inh), "host_added": len(added), "host_excluded": len(excl)},
        "badges": badges, "digest": host_recipe_digest(spec),
        "share": {"garden_url": g_url, "clone_cmd": f"{prog} garden clone {g_url} && {prog} seed host --from {spec.host}" if g_url else f"{prog} seed host --from {spec.host}"},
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
    pk, net = data.get("packages", {}), data.get("network", {})
    preset_s = f" · preset={data['preset']}" if data.get("preset") else ""
    pkg_s = f"{pk.get('declared', 0)} declared ({pk.get('inherited', 0)} mixin, +{pk.get('host_added', 0)}/-{pk.get('host_excluded', 0)} host)"
    udp_s = f" · udp={','.join(net.get('udp_ports', ()))}" if net.get("udp_ports") else ""
    net_s = f"ssh={net.get('ssh_port', 22)} · tcp={','.join(net.get('tcp_ports', ())) or '-'}{udp_s} · fwd={net.get('forward_policy', 'drop')}"
    digest_s = str(data.get("digest", ""))[:16] or "(none)"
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
        f"  {ui.paint('sakura', 'Digest  ')} {digest_s}",
        f"  {ui.paint('sakura', 'Share')}",
        f"    {ui.paint('mist', share_cmd)}" if share_cmd else f"    {ui.paint('mist', '(none)')}",
    ])

def _sanitize_host_toml(raw: dict, *, host_dir: Path | None = None, excluded: list[str] | None = None) -> dict:
    out: dict[str, object] = {}
    if grimoire.is_unified_data(raw):
        for sec, allow in _SAFE_UNIFIED_SECTIONS.items():
            if isinstance(t := raw.get(sec), dict) and (kept := {x: t[x] for x in sorted(t) if x in allow}):
                if sec == "portage" and isinstance(kept.get("mirror"), str):
                    kept["mirror"] = _clean_url(kept["mirror"])
                if sec == "portage" and isinstance(kept.get("overlays"), dict):
                    kept["overlays"] = {k: (_clean_url(v) if isinstance(v, str) and v not in ("auto", "local") else v) for k, v in sorted(kept["overlays"].items())}
                out[sec] = kept
    out.update({s: k for s, allow in _SAFE_HOST_TOML.items() if isinstance(t := raw.get(s), dict) and (k := {x: t[x] for x in sorted(t) if x in allow})})
    if isinstance(users := raw.get("users"), dict):
        safe_u = {u: {**{k: c[k] for k in sorted(c) if k in _SAFE_USER_KEYS}, **({"ssh_keys": gh} if isinstance(ks := c.get("ssh_keys"), list) and (gh := [k for k in ks if isinstance(k, str) and _GITHUB_KEY_RE.match(k)]) else {})} for u, c in sorted(users.items()) if isinstance(c, dict)}
        if safe_u := {u: v for u, v in safe_u.items() if v}:
            out["users"] = safe_u
    if grimoire.is_unified_data(raw):
        hres = host_dir.resolve() if host_dir is not None else None
        for sec_name in ("etc", "files"):
            if not isinstance(sec := raw.get(sec_name), dict):
                continue
            safe_map: dict[str, object] = {}
            for rkey, ent in sorted(sec.items()):
                if not isinstance(rkey, str):
                    continue
                check_rel = (parsed[1] if (parsed := grimoire.is_allowed_fhs_path(rkey)) is not None else "") if sec_name == "files" else rkey
                if not check_rel or _is_sensitive_rel(check_rel):
                    if excluded is not None:
                        excluded.append(ent["source"] if isinstance(ent, dict) and isinstance(ent.get("source"), str) else rkey)
                    continue
                if isinstance(ent, str):
                    safe_map[rkey] = ent
                elif isinstance(ent, dict):
                    if "source" in ent:
                        if not isinstance(srel := ent["source"], str) or not srel or srel.startswith("/") or ".." in Path(srel).parts or "\x00" in srel:
                            raise ValueError(f"invalid [{sec_name}.{rkey!r}] source path {ent['source']!r}")
                        if _is_sensitive_rel(srel):
                            if excluded is not None:
                                excluded.append(srel)
                            continue
                        if host_dir is not None and hres is not None:
                            raw_p = host_dir / srel
                            if _has_symlink_component(host_dir, srel):
                                if excluded is not None:
                                    excluded.append(srel)
                                continue
                            cand = raw_p.resolve()
                            if not cand.is_relative_to(hres) or not cand.is_file():
                                raise ValueError(f"[{sec_name}.{rkey!r}] source {srel!r} missing or escapes {host_dir}")
                            if _is_sensitive_rel(cand.relative_to(hres).as_posix()):
                                if excluded is not None:
                                    excluded.append(srel)
                                continue
                    if clean_e := {k: ent[k] for k in ("content", "source", "mode") if k in ent}:
                        safe_map[rkey] = clean_e
            if safe_map:
                out[sec_name] = safe_map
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

def export_bouquet(ctx: Context, spec: HostSpec, dest: Path | str, *, single_file: bool = False) -> dict:
    dst = Path(dest)
    if dst.exists():
        raise FileExistsError(f"bouquet export destination already exists: {dst}")
    is_tar, is_unified, bq, excluded = dst.name.endswith(".tar.gz"), grimoire.is_unified_host(spec.host_dir), collect_bouquet(ctx, spec), []
    as_single = bool(single_file or is_unified)
    with tempfile.TemporaryDirectory(prefix="locezos-bouquet-") as tmp:
        stage = Path(tmp) / f"{spec.host}-bouquet"
        stage.mkdir(parents=True, exist_ok=True)
        if as_single:
            raw_cfg = grimoire.load_host_toml(spec.host_dir) if is_unified else grimoire.distill_legacy_host(ctx, spec.host)
            sanitized = _sanitize_host_toml(raw_cfg, host_dir=spec.host_dir, excluded=excluded)
            out_ht = stage / "hosts" / spec.host / "host.toml"
            out_ht.parent.mkdir(parents=True, exist_ok=True)
            out_ht.write_text("# Sanitized host.toml exported by `locezos garden export`\n\n" + grimoire.dump_host_toml(sanitized), encoding="utf-8")
            for rel, src_fp in _unified_etc_sources(spec.host_dir, sanitized):
                (out_fp := stage / "hosts" / spec.host / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_fp, out_fp)
            if (vp := spec.host_dir / "veil.pub").is_file() and not vp.is_symlink():
                shutil.copy2(vp, stage / "hosts" / spec.host / "veil.pub")
            if (spec.host_dir / "secrets").exists():
                excluded.append("secrets/")
            for rel_s, _ in _iter_regular_files(spec.host_dir):
                if not rel_s.startswith("secrets/") and _is_sensitive_rel(rel_s):
                    excluded.append(rel_s)
        else:
            _copy_sanitized_tree(spec.prof_dir, stage / "profiles/hosts" / spec.host, excluded)
            _copy_sanitized_tree(spec.host_dir, stage / "hosts" / spec.host, excluded, skip_host_toml=True)
            if (ht := spec.host_dir / "host.toml").is_file() and not ht.is_symlink():
                try:
                    raw_cfg = tomllib.loads(ht.read_text(encoding="utf-8"))
                except (OSError, tomllib.TOMLDecodeError) as exc:
                    raise ValueError(f"invalid host.toml in {ht}: {exc}") from exc
                tlines = ["# Sanitized host.toml exported by `locezos garden export`", ""]
                _emit_toml(tlines, "", _sanitize_host_toml(raw_cfg), sort_keys=True)
                (out_ht := stage / "hosts" / spec.host / "host.toml").parent.mkdir(parents=True, exist_ok=True)
                out_ht.write_text("\n".join(tlines).rstrip("\n") + "\n", encoding="utf-8")
        petals, g_url = (", ".join(f"`{m['name']}`" for m in bq["mixins"]) or "(none)"), bq["share"]["garden_url"]
        boot = f"sh bootstrap.sh --garden {g_url} --host {spec.host}" if g_url else f"sh bootstrap.sh --host {spec.host}"
        (stage / "BOUQUET.md").write_text("\n".join([f"# ✿ {bq['brand']} Bouquet · `{spec.host}`", "", f"- **Arch**: `{bq['arch']}` · **Preset**: `{bq['preset'] or 'custom'}`", f"- **Petals**: {petals}", f"- **Digest**: `{bq['digest']}`", "", "## Reproduce", "", "```sh", bq["share"]["clone_cmd"], boot, "```", ""]), encoding="utf-8")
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
    return {"host": spec.host, "dest": str(dst), "format": "tar.gz" if is_tar else "dir", "files": exported_files, "excluded": sorted(set(excluded)), "single_file": as_single, "digest": bq["digest"]}

def cmd_export(ctx: Context, args: argparse.Namespace) -> None:
    spec, as_json, single_file, (_, brand) = system.resolve_host(ctx, args.host), bool(getattr(args, "json", False)), bool(getattr(args, "single_file", False)), _cli_names(ctx)
    try:
        res = export_bouquet(ctx, spec, Path(args.dest).expanduser(), single_file=single_file)
    except (FileExistsError, ValueError, OSError) as exc:
        ui.die(str(exc))
        return
    if as_json:
        _jprint(res)
        return
    ui.banner(f"✿ {brand} · Garden Export ✦ {spec.host}")
    ui.ok(f"Exported   {res['dest']} ({res['format']}, {len(res['files'])} file(s))" + (f" · excluded {len(res['excluded'])} sensitive path(s)" if res["excluded"] else ""))
