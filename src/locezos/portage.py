"""Portage profile sync, single-pass planning/apply, and pure-Python Gentoo fast-paths."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
import filecmp
import fnmatch
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import config, grimoire, system, ui
from .context import Context, HostSpec

@dataclass(frozen=True, slots=True)
class _UnifiedStage:
    repo_stage: Path
    host_portage: Path
    compiled: grimoire.CompiledHost

PROFILE_REPO_EXCLUDES = ("etc/", "services", "user-services", "mixins.toml", "hardware.toml", "presets.toml", "README.md")
_USE_DESC_CACHE: dict[str, str] | None = None
_USE_EXPAND_CACHE: tuple[str, ...] | None = None
_PVR_RE = re.compile(r"^\d+(?:\.\d+)*[a-z]?(?:_(?:alpha|beta|pre|rc|p)\d*)*(?:-r\d+)?\Z")
_VER_SPLIT_RE = re.compile(r"^(\d+(?:\.\d+)*)([a-z]?)(.*)")
_VER_SUF_RE = re.compile(r"_(alpha|beta|pre|rc|p)(\d*)")
_VER_RANK = {"alpha": -4, "beta": -3, "pre": -2, "rc": -1, "p": 1}

def _dir_names(path: Path) -> list[str]:
    try:
        return [e.name for e in os.scandir(path) if e.is_dir()]
    except OSError:
        return []
def _excluded(name: str, rel_px: str, is_dir: bool, excludes: tuple[str, ...]) -> bool:
    return any((is_dir and name == p[:-1]) if p.endswith("/") else (fnmatch.fnmatch(name, p) or fnmatch.fnmatch(rel_px, p)) for p in excludes)
def _walk_entries(root: Path, excludes: tuple[str, ...], prefix: Path | None = None) -> dict[Path, tuple[bool, str | int, Path]]:
    out, stack = {}, [(str(root), prefix or Path())] if root.is_dir() else []
    while stack:
        cur, rbase = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    rel, is_lnk = (rbase / e.name) if rbase.parts else Path(e.name), e.is_symlink()
                    is_dir = not is_lnk and e.is_dir(follow_symlinks=False)
                    if _excluded(e.name, rel.as_posix(), is_dir, excludes):
                        continue
                    if is_dir:
                        stack.append((e.path, rel))
                    elif is_lnk:
                        out[rel] = (True, os.readlink(e.path), Path(e.path))
                    elif e.is_file(follow_symlinks=False):
                        out[rel] = (False, e.stat(follow_symlinks=False).st_size, Path(e.path))
        except OSError:
            continue
    return out
def _plan_file_sync(label: str, src: Path, dst: Path) -> list[str]:
    if not dst.is_file():
        return [f"{label}: [NEW]    {src.name}"]
    try:
        return [] if src.stat().st_size == dst.stat().st_size and filecmp.cmp(src, dst, shallow=False) else [f"{label}: [UPDATE] {src.name}"]
    except OSError:
        return [f"{label}: [CHECK]  {src.name}"]
def _plan_dir_sync(label: str, srcs: list[Path], dst: Path, *, excludes: tuple[str, ...] = (), prefix_name: bool = False) -> list[str]:
    if not dst.is_dir():
        return [] if not srcs else [f"[NEW]    {dst}/"]
    wanted: dict[Path, tuple[bool, str | int, Path]] = {}
    for sr in srcs:
        for rel, meta in _walk_entries(sr, excludes, Path(sr.name) if prefix_name else None).items():
            wanted.setdefault(rel, meta)
    existing = _walk_entries(dst, excludes)
    changes = [f"{label}: [DELETE] {r.as_posix()}" for r in sorted(existing.keys() - wanted.keys())]
    for rel in sorted(wanted):
        wl, wv, wp = wanted[rel]
        if (ex := existing.get(rel)) is None:
            changes.append(f"{label}: [NEW]    {rel.as_posix()}")
        elif wl != ex[0] or wv != ex[1]:
            changes.append(f"{label}: [UPDATE] {rel.as_posix()}")
        elif not wl:
            try:
                if not filecmp.cmp(wp, ex[2], shallow=False):
                    changes.append(f"{label}: [UPDATE] {rel.as_posix()}")
            except OSError:
                changes.append(f"{label}: [CHECK]  {rel.as_posix()}")
    return changes
def managed_repos(ctx: Context) -> list[tuple[str, Path, Path]]:
    return [(ctx.repo_dst.name, ctx.framework_root, ctx.repo_dst), *([(ctx.garden_repo_name, ctx.garden_root, ctx.garden_repo_dst)] if ctx.is_split_garden else [])]
def repos_conf_dirs(spec: HostSpec) -> list[Path]:
    return [b / "repos.conf" for b in (spec.host_dir, *reversed(spec.common_dirs[1:]), *reversed(spec.active_mixins), *spec.common_dirs[:1]) if (b / "repos.conf").is_dir()]

@contextlib.contextmanager
def _portage_stage(ctx: Context, spec: HostSpec):
    if not grimoire.is_unified_host(spec.host_dir):
        yield None
        return
    compiled = grimoire.compile_host_manifest(ctx, spec.host, grimoire.load_host_toml(spec.host_dir))
    with tempfile.TemporaryDirectory(prefix="locezos-grimoire-") as tmp:
        base = Path(tmp)
        rstage, hport = base / "repo", base / "host_portage"
        rstage.mkdir()
        hport.mkdir()
        g_meta, g_prof = ctx.garden_root / "metadata", ctx.garden_root / "profiles"
        if g_meta.is_dir():
            shutil.copytree(g_meta, rstage / "metadata", symlinks=True)
        if g_prof.is_dir():
            def _ignore_prof(cur_dir: str, names: list[str]) -> list[str]:
                rel_dir = Path(cur_dir).relative_to(g_prof)
                ignored = [n for n in names if _excluded(n, (rel_dir / n).as_posix(), (Path(cur_dir) / n).is_dir(), PROFILE_REPO_EXCLUDES)]
                if rel_dir == Path("hosts") and spec.host in names:
                    ignored.append(spec.host)
                return ignored
            shutil.copytree(g_prof, rstage / "profiles", symlinks=True, ignore=_ignore_prof)
        else:
            (rstage / "profiles").mkdir(parents=True, exist_ok=True)
        p_host = rstage / "profiles" / "hosts" / spec.host
        p_host.mkdir(parents=True, exist_ok=True)
        for rel, payload in compiled.profile_files.items():
            (p_host / rel).write_bytes(payload)
        desc_src = g_prof / "profiles.desc"
        old_lines = desc_src.read_text(encoding="utf-8", errors="replace").splitlines() if desc_src.is_file() else []
        target = f"hosts/{spec.host}"
        kept = [ln for ln in old_lines if not (len(p := ln.split()) >= 2 and not ln.lstrip().startswith("#") and p[1] == target)]
        (rstage / "profiles" / "profiles.desc").write_text("\n".join([*kept, compiled.profiles_desc_line]) + "\n", encoding="utf-8")
        for rel, payload in compiled.portage_files.items():
            dst = hport / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(payload)
        if (src_kw := spec.host_dir / "package.accept_keywords").is_dir():
            for fp in sorted(src_kw.rglob("*")):
                if fp.is_file() and (rrel := fp.relative_to(src_kw)) != Path("00-overlays"):
                    out_f = hport / "package.accept_keywords" / rrel
                    out_f.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(fp, out_f)
        yield _UnifiedStage(rstage, hport, compiled)

def _plan_portage_ops(ctx: Context, spec: HostSpec, *, stage: _UnifiedStage | None = None) -> tuple[list[str], list[tuple]]:
    changes, ops = [], []
    def add(diff: list[str], op: tuple) -> None:
        if diff:
            changes.extend(diff)
            ops.append(op)
    garden_res = ctx.garden_root.resolve()
    for lbl, rsrc, rdst in managed_repos(ctx):
        if stage is not None and rsrc.resolve() == garden_res:
            r_srcs = [p for p in (stage.repo_stage / "metadata", stage.repo_stage / "profiles") if p.is_dir()]
        else:
            r_srcs = [rsrc / "metadata", rsrc / "profiles"]
        diff = [f"[NEW]    {rdst}/ (profile repository)"] if not rdst.is_dir() else _plan_dir_sync(lbl, r_srcs, rdst, excludes=PROFILE_REPO_EXCLUDES, prefix_name=True)
        add(diff, ("dir", [str(p) for p in r_srcs], rdst, PROFILE_REPO_EXCLUDES))
    want_prof, plink = f"../../{ctx.garden_repo_dst.relative_to('/')}/profiles/hosts/{spec.host}", ctx.portage_dst / "make.profile"
    if (cur_prof := os.readlink(plink) if plink.is_symlink() else "none") != want_prof:
        add([f"profile: {cur_prof} -> {want_prof}"], ("symlink", want_prof, plink))
    if stage is not None:
        rc_dirs = [*( [stage.host_portage / "repos.conf"] if (stage.host_portage / "repos.conf").is_dir() else () ), *(b / "repos.conf" for b in (*reversed(spec.common_dirs[1:]), *reversed(spec.active_mixins), *spec.common_dirs[:1]) if (b / "repos.conf").is_dir())]
    else:
        rc_dirs = repos_conf_dirs(spec)
    add(_plan_dir_sync("repos", rc_dirs, rdst := ctx.portage_dst / "repos.conf"), ("dir", [f"{d}/" for d in rc_dirs], rdst, ()))
    for fn in config.PORTAGE_FILES:
        src = (stage.host_portage / fn) if (stage is not None and (stage.host_portage / fn).is_file()) else (spec.host_dir / fn)
        if src.is_file():
            add(_plan_file_sync("portage", src, dst := ctx.portage_dst / fn), ("file", src, dst))
    for d in config.PORTAGE_DIRS:
        ddir = ctx.portage_dst / d
        if stage is not None and d in ("binrepos.conf", "package.accept_keywords"):
            sdir = stage.host_portage / d
        else:
            sdir = spec.host_dir / d
        if sdir.is_dir():
            add(_plan_dir_sync(d, [sdir], ddir, excludes=config.PORTAGE_EXCLUDES), ("dir", [f"{sdir}/"], ddir, config.PORTAGE_EXCLUDES))
        elif ddir.is_dir():
            add(_plan_dir_sync(d, [], ddir, excludes=config.PORTAGE_EXCLUDES), ("prune_dir", ddir, config.PORTAGE_EXCLUDES))
    has_binrepos = (stage.host_portage / "binrepos.conf").is_dir() if stage is not None else (spec.host_dir / "binrepos.conf").is_dir()
    if has_binrepos and not (ctx.portage_dst / "gnupg").is_dir():
        add([f"[INIT]   {ctx.portage_dst / 'gnupg'} (run 'getuto' for signed binpkgs)"], ("getuto",))
    return changes, ops

def plan_portage(ctx: Context, spec: HostSpec) -> list[str]:
    with _portage_stage(ctx, spec) as stage:
        return _plan_portage_ops(ctx, spec, stage=stage)[0]
def _rsync(srcs: list[str], dst: Path, *, excludes: tuple[str, ...] = (), is_file: bool = False) -> None:
    if not is_file:
        system.run(["mkdir", "-p", str(dst)], sudo=True)
    excl = [a for p in excludes for a in ("--exclude", p)]
    system.run(["rsync", "-rlpci", *([] if is_file else ["--delete"]), *excl, "--chown=root:root", "--chmod=" + ("F644" if is_file else "D755,F644"), *srcs, str(dst) if is_file else f"{dst}/"], sudo=True)
def apply_portage(ctx: Context, spec: HostSpec, *, dry_run: bool) -> bool:
    ui.heading(f"Portage ({'preview, ' if dry_run else ''}host={spec.host})")
    with _portage_stage(ctx, spec) as stage:
        changes, ops = _plan_portage_ops(ctx, spec, stage=stage)
        if not changes:
            ui.ok("Portage profile & /etc/portage are already in bloom")
            return False
        if dry_run:
            for ch in changes:
                ui.warn(ch)
            return True
        for op in ops:
            if op[0] == "dir":
                _rsync(op[1], op[2], excludes=op[3])
            elif op[0] == "file":
                _rsync([str(op[1])], op[2], is_file=True)
            elif op[0] == "symlink":
                system.run(["ln", "-sfn", op[1], str(op[2])], sudo=True)
            elif op[0] == "prune_dir":
                with tempfile.TemporaryDirectory() as empty:
                    _rsync([f"{empty}/"], op[1], excludes=op[2])
                if op[1].is_dir() and not any(os.scandir(op[1])):
                    system.run(["rmdir", str(op[1])], sudo=True, check=False)
            elif op[0] == "getuto":
                if shutil.which("getuto"):
                    ui.info("Initializing /etc/portage/gnupg via getuto for signed binpkgs")
                    system.run(["getuto"], sudo=True)
                else:
                    ui.warn("getuto not found; install app-portage/getuto and run 'sudo getuto' for signed binpkgs")
    ui.ok(f"Synced Portage config for host={spec.host}")
    return True

def _portage_set_query(set_name: str):
    try:
        import portage as portage_api
        from portage._sets import load_default_config
        trees = portage_api.create_trees()
        return load_default_config(portage_api.config(), trees["/"]).getSetAtoms(set_name), trees["/"]["vartree"].dbapi
    except Exception:
        return None
def preserved_rebuild_atoms() -> list[str]:
    reg = Path("/var/lib/portage/preserved_libs_registry")
    try:
        if reg.stat().st_size <= 2:
            return []
        import json
        if not json.loads(reg.read_text(encoding="utf-8", errors="replace")):
            return []
    except OSError:
        return []
    except Exception:
        pass
    res = _portage_set_query("preserved-rebuild")
    return sorted(str(a) for a in res[0]) if res is not None else []
def _parse_repos_locations(portage_dst: Path) -> dict[str, Path]:
    rc = portage_dst / "repos.conf"
    files = [rc] if rc.is_file() else (sorted(rc.glob("*.conf")) if rc.is_dir() else [])
    repos: dict[str, Path] = {}
    for f in files:
        sec: str | None = None
        for s in config.read_entries(f):
            if s.startswith("[") and s.endswith("]"):
                sec = s[1:-1].strip()
            elif sec and "=" in s and not s.startswith(";"):
                k, v = (x.strip() for x in s.split("=", 1))
                if k == "location" and v:
                    repos[sec] = Path(v)
    return repos
def _compiled_lines(raw: bytes) -> list[str]:
    return [s for ln in raw.decode("utf-8", errors="replace").splitlines() if (s := ln.strip()) and not s.startswith("#")]

def _fast_load_profile(portage_dst: Path, *, ctx: Context | None = None, host: str | None = None, vdb: Path = Path("/var/db/pkg")) -> tuple[set[str], list[str]] | None:
    if not vdb.is_dir():
        return None
    plink = portage_dst / "make.profile"
    mp = plink.resolve()
    repos = _parse_repos_locations(portage_dst)
    compiled: grimoire.CompiledHost | None = None
    if not mp.is_dir():
        if ctx is None:
            return None
        target_host = host
        if target_host is None and plink.is_symlink():
            lnk = os.readlink(plink)
            if "profiles/hosts/" in lnk:
                target_host = lnk.rsplit("profiles/hosts/", 1)[1].strip("/")
        if not target_host or not grimoire.is_unified_host(hdir := ctx.garden_root / "hosts" / target_host):
            return None
        try:
            compiled = grimoire.compile_host_manifest(ctx, target_host, grimoire.load_host_toml(hdir))
        except ValueError:
            return None
        mp = (ctx.garden_root / "profiles" / "hosts" / target_host).resolve()
        repos.setdefault(ctx.repo_dst.name, ctx.framework_root)
        repos.setdefault(ctx.garden_repo_name, ctx.garden_root)
    ok = True
    def _parents(d: Path) -> list[Path]:
        nonlocal ok
        if not ok:
            return []
        if compiled is not None and d == mp:
            lines = _compiled_lines(compiled.profile_files["parent"])
        elif d.is_dir():
            lines = config.read_entries(d / "parent")
        else:
            return []
        out = []
        for ln in lines:
            if ":" in ln:
                rn, rel = ln.split(":", 1)
                if rn not in repos:
                    if compiled is not None and rn == "gentoo":
                        continue
                    ok = False
                    return []
                p = (repos[rn] / "profiles" / rel).resolve()
            else:
                p = (d / ln).resolve()
            if p.is_dir():
                out.append(p)
        return out
    order = [*system.walk_profile_dag(mp, _parents), mp]
    if not ok:
        return None
    lcache: dict[Path, bool] = {}
    prof: set[str] = set()
    for d in order:
        if compiled is not None and d == mp:
            for s in _compiled_lines(compiled.profile_files["packages"]):
                if not s.startswith(("-*", "*")):
                    prof.discard(s[1:]) if s.startswith("-") else prof.add(s)
            continue
        if not (rr := next((p for p in (d, *d.parents) if (p / "metadata" / "layout.conf").is_file()), None)):
            continue
        if rr not in lcache:
            lcache[rr] = any("profile-set" in ln.split("=", 1)[1].split() for ln in config.read_entries(rr / "metadata" / "layout.conf") if ln.startswith("profile-formats") and "=" in ln)
        if lcache[rr]:
            for s in config.read_entries(d / "packages"):
                if not s.startswith(("-*", "*")):
                    prof.discard(s[1:]) if s.startswith("-") else prof.add(s)
    if any(any(c in a for c in "<>=~:*!") or "/" not in a for a in prof):
        return None
    ccache: dict[str, list[str]] = {}
    missing = [a for a in sorted(prof) for cat, pkg in [a.split("/", 1)] if not any(n.startswith(f"{pkg}-") and _PVR_RE.match(n[len(pkg) + 1:]) for n in ccache.setdefault(cat, _dir_names(vdb / cat)))]
    return prof, missing

def load_profile_and_world(ctx: Context) -> tuple[set[str] | None, set[str], list[str]]:
    world = set(config.read_entries(ctx.world_file)) if ctx.world_file.is_file() else set()
    if fast := _fast_load_profile(ctx.portage_dst, ctx=ctx):
        return fast[0], world, fast[1]
    res = _portage_set_query("profile")
    return (None, world, []) if res is None else ({str(a) for a in res[0]}, world, sorted(str(a) for a in res[0] if not res[1].match(a)))
def world_breakdown(prof: set[str] | None, world: set[str]) -> tuple[list[str], list[str], list[str]]:
    cross = sorted(p for p in world if p.startswith("cross-"))
    return (cross, [], []) if prof is None else (cross, sorted(world & prof), sorted(p for p in (world - prof) if not p.startswith("cross-")))
def _ver_key(ver: str) -> tuple:
    rev = 0
    if "-r" in ver and (rp := ver.rsplit("-r", 1))[1].isdigit():
        ver, rev = rp[0], int(rp[1])
    if not (m := _VER_SPLIT_RE.match(ver)):
        return ((0,), "", ((0, 0),), rev)
    sufs = (*((_VER_RANK[k], int(n) if n else 0) for k, n in _VER_SUF_RE.findall(m.group(3))), (0, 0))
    return (tuple(int(x) for x in m.group(1).split(".")), m.group(2), sufs, rev)
def _load_global_use_desc(gentoo_loc: Path) -> dict[str, str]:
    global _USE_DESC_CACHE
    if _USE_DESC_CACHE is None:
        _USE_DESC_CACHE = {k.strip(): v.strip() for ln in config.read_entries(gentoo_loc / "profiles" / "use.desc") if " - " in ln for k, v in [ln.split(" - ", 1)]}
    return _USE_DESC_CACHE
def _parse_metadata_use_desc(meta_path: Path) -> dict[str, str]:
    if not meta_path.is_file():
        return {}
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(meta_path.read_text(encoding="utf-8", errors="replace"))
    except ET.ParseError:
        return {}
    return {nm: " ".join("".join(el.itertext()).split()) for el in root.findall("./use/flag") if (nm := (el.attrib.get("name") or "").strip())}
def _format_use_flags(iuse_raw: str, base: str, rloc: Path | None, gloc: Path | None, exp_pfx: tuple[str, ...]) -> list[tuple[str, bool, str]]:
    ld, gd = (_parse_metadata_use_desc(rloc / base / "metadata.xml") if rloc else {}), (_load_global_use_desc(gloc) if gloc else {})
    flags = {n: (t.startswith("+"), ld.get(n) or gd.get(n) or "") for t in iuse_raw.split() if (n := t.lstrip("+-")) and not (exp_pfx and n.startswith(exp_pfx))}
    return [(n, d, desc) for n, (d, desc) in sorted(flags.items())]

def _fast_query_use_flags(atom: str, portage_dst: Path = config.PORTAGE_DST) -> list[tuple[str, bool, str]] | None:
    global _USE_EXPAND_CACHE
    base, _, want_repo = atom.partition("::")
    if "/" not in base or any(c in base for c in "<>=~:*") or not (repos := _parse_repos_locations(portage_dst)):
        return None
    cat, pkg, gloc = *base.split("/", 1), repos.get("gentoo")
    order = [(want_repo, repos[want_repo])] if want_repo in repos else ([("gentoo", gloc)] if gloc else []) + [(r, p) for r, p in repos.items() if r != "gentoo"]
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(os.uname().machine, "amd64")
    mc, kw_p = portage_dst / "make.conf", portage_dst / "package.accept_keywords"
    unstable = (mc.is_file() and f"~{arch}" in mc.read_text(encoding="utf-8", errors="replace")) or any(
        f.is_file() and any((t := ln.split()[0]) == base or t.startswith((f"{base}::", f"={base}-", f">={base}-")) or (want_repo and t == f"*/*::{want_repo}") for ln in config.read_entries(f))
        for f in ([kw_p] if kw_p.is_file() else (sorted(kw_p.rglob("*")) if kw_p.is_dir() else []))
    )
    best_vis, best_any, pfx = None, None, f"{pkg}-"
    for _, rloc in order:
        if not (pdir := rloc / cat / pkg).is_dir():
            continue
        for e in os.scandir(pdir):
            if not (e.name.endswith(".ebuild") and e.name.startswith(pfx)):
                continue
            if not (cf := rloc / "metadata" / "md5-cache" / cat / e.name[:-7]).is_file():
                return None
            kv = dict(ln.split("=", 1) for ln in cf.read_text(encoding="utf-8", errors="replace").splitlines() if ln.startswith(("IUSE=", "KEYWORDS=")))
            cand, kws = (_ver_key(e.name[len(pfx):-7]), kv.get("IUSE", ""), rloc), set(kv.get("KEYWORDS", "").split())
            if best_any is None or cand[0] > best_any[0]:
                best_any = cand
            if (arch in kws or (unstable and f"~{arch}" in kws)) and (best_vis is None or cand[0] > best_vis[0]):
                best_vis = cand
    if (chosen := best_vis or best_any) is None:
        return None
    if _USE_EXPAND_CACHE is None and gloc and (gloc / "profiles" / "desc").is_dir():
        _USE_EXPAND_CACHE = tuple(f"{e.name[:-5]}_" for e in os.scandir(gloc / "profiles" / "desc") if e.name.endswith(".desc"))
    return _format_use_flags(chosen[1], base, chosen[2], gloc, _USE_EXPAND_CACHE or ())

def query_package_use_flags(atom: str) -> list[tuple[str, bool, str]]:
    if (fast := _fast_query_use_flags(atom)) is not None:
        return fast
    try:
        import portage as portage_api
        settings, db = portage_api.config(), portage_api.db["/"]["porttree"].dbapi
        if not (cpv := db.xmatch("bestmatch-visible", atom) or (m[-1] if (m := db.xmatch("match-all", atom)) else "")):
            return []
        iuse_raw, rname = db.aux_get(cpv, ["IUSE", "repository"])
        exp_pfx = tuple(f"{p.lower()}_" for p in settings.get("USE_EXPAND", "").split() if p)
        return _format_use_flags(iuse_raw, atom.split("::", 1)[0], Path(db.repositories[rname].location) if rname in db.repositories else None, Path(db.repositories["gentoo"].location) if "gentoo" in db.repositories else None, exp_pfx)
    except Exception:
        return []

def _ensure_pkg_index() -> tuple[Path, Path, bytes] | None:
    try:
        st = Path("/var/cache/eix/portage.eix").stat()
        hdr = f"# {st.st_mtime_ns}:{st.st_size}\n".encode()
        cdir = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "locezos"
        by_cat, by_name = cdir / "pkg-by-cat.tsv", cdir / "pkg-by-name.tsv"
        if by_cat.is_file() and by_name.is_file():
            with by_cat.open("rb") as fh:
                if fh.readline() == hdr:
                    return by_cat, by_name, hdr
        if not shutil.which("eix"):
            return None
        cp = subprocess.run(["eix", "--pure-packages", "--format", "<category>/<name>\t<description>\n"], capture_output=True, text=True, env={**os.environ, "EIX_LIMIT": "0"})
        if cp.returncode != 0:
            return None
        pairs = [(a.strip(), d.strip()) for ln in cp.stdout.splitlines() if "\t" in ln for a, d in [ln.split("\t", 1)]]
        cdir.mkdir(parents=True, exist_ok=True)
        for dst, rows in ((by_cat, sorted(f"{a}\t{d}\n" for a, d in pairs)), (by_name, sorted(f"{a.split('/', 1)[-1]}\t{a}\t{d}\n" for a, d in pairs))):
            tmp = dst.with_suffix(f".tmp.{os.getpid()}")
            tmp.write_bytes(hdr + "".join(rows).encode("utf-8"))
            os.replace(tmp, dst)
        return by_cat, by_name, hdr
    except OSError:
        return None
def _mmap_prefix(path: Path, hdr: bytes, key: bytes, limit: int) -> list[bytes] | None:
    import mmap
    try:
        with path.open("rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as mm:
            if mm[: (hl := len(hdr))] != hdr:
                return None
            lo, hi, sz = hl, len(mm), len(mm)
            while lo < hi:
                mid = (lo + hi) // 2
                pos = sz if (nl := mm.find(b"\n", mid)) < 0 else nl + 1
                end = mm.find(b"\n", pos) if pos < sz else -1
                lo, hi = (pos, hi) if (pos < sz and mm[pos : sz if end < 0 else end] < key) else (lo, mid)
            pos, out = (hl if (p := mm.rfind(b"\n", hl, lo)) < 0 else p + 1), []
            while pos < sz:
                end = mm.find(b"\n", pos)
                line, pos = mm[pos : sz if end < 0 else end], (sz if end < 0 else end + 1)
                if line >= key:
                    if not line.startswith(key):
                        break
                    out.append(line)
                    if limit and len(out) >= limit:
                        break
            return out
    except (OSError, ValueError):
        return None
def pkg_index_search(query: str, *, cat: str | None = None, prefix: bool = False, limit: int = 80) -> list[tuple[str, str]]:
    if idx := _ensure_pkg_index():
        by_cat, by_name, hdr = idx
        if prefix and (raw := _mmap_prefix(by_cat if cat else by_name, hdr, (f"{cat}/{query}" if cat else query).encode("utf-8"), limit)) is not None:
            return [(p[-2], p[-1]) for ln in raw for p in [ln.decode("utf-8", "replace").split("\t", 1 if cat else 2)]]
        if not prefix:
            try:
                pat = re.compile(query, re.IGNORECASE)
            except re.error:
                pat = re.compile(re.escape(query), re.IGNORECASE)
            out: list[tuple[str, str]] = []
            with by_cat.open("r", encoding="utf-8", errors="replace") as fh:
                fh.readline()
                for ln in fh:
                    atom, _, desc = ln.rstrip("\n").partition("\t")
                    if (cat is None or atom.startswith(f"{cat}/")) and pat.search(atom):
                        out.append((atom, desc))
                        if limit and len(out) >= limit:
                            break
            return out
    if shutil.which("eix") and Path("/var/cache/eix/portage.eix").is_file():
        cmd = ["eix", "--pure-packages", "--format", "<category>/<name>\t<description>\n", *(["-C", cat] if cat else [])]
        if query or not cat:
            cmd.extend(["--", f"^{re.escape(query)}"] if prefix else (["--", query] if cat else ["-A", "--", query]))
        cp = subprocess.run(cmd, capture_output=True, text=True, env={**os.environ, "EIX_LIMIT": str(limit)})
        if cp.returncode == 0:
            return [(a.strip(), d.strip()) for ln in cp.stdout.splitlines() if "\t" in ln for a, d in [ln.split("\t", 1)]]
    found, ql, skip = {}, query.lower(), {"eclass", "licenses", "metadata", "profiles", "scripts"}
    for rname in sorted(_dir_names(rr := Path("/var/db/repos"))):
        for cn in ([cat] if cat else sorted(c for c in _dir_names(rr / rname) if c not in skip and not c.startswith("."))):
            for pkg in sorted(_dir_names(rr / rname / cn)):
                atom = f"{cn}/{pkg}"
                if (pkg.startswith(query) if prefix else ql in atom.lower()) and atom not in found:
                    found[atom] = f"({rname})"
                    if limit and len(found) >= limit:
                        return sorted(found.items())
    return sorted(found.items())
def eix_search(query: str, *, cat: str | None = None, limit: int = 80) -> list[tuple[str, str]]:
    return pkg_index_search(query, cat=cat, prefix=False, limit=limit)
def autounmask_drift(ctx: Context, spec: HostSpec) -> list[str]:
    return [r for r in ("package.use/zz-autounmask", "package.accept_keywords/zz-autounmask") if (lv := ctx.portage_dst / r).is_file() and (not (rp := spec.host_dir / r).is_file() or not filecmp.cmp(lv, rp, shallow=False))]

def check_world_drift(ctx: Context) -> None:
    ui.heading("@profile vs /var/lib/portage/world")
    if not ctx.world_file.is_file():
        ui.info(f"{ctx.world_file} not found")
        return
    prof, world, missing = load_profile_and_world(ctx)
    if prof is None:
        ui.info("Skipped @profile check (Portage API unavailable)")
        return
    cross, overlap, adhoc = world_breakdown(prof, world)
    ui.ok(f"@profile declares {len(prof)} packages; world has {len(world)} entries ({len(cross)} crossdev)")
    if missing:
        ui.warn(f"{len(missing)} @profile package(s) not yet installed: {', '.join(missing[:8])}{' ...' if len(missing) > 8 else ''} (run '{ctx.prog} weave')")
    if overlap:
        ui.warn(f"{len(overlap)} world entries already covered by @profile: {', '.join(overlap[:8])}{' ...' if len(overlap) > 8 else ''} (run '{ctx.prog} prune')")
    if adhoc:
        ui.info(f"{len(adhoc)} ad-hoc world package(s) not in mixins: {', '.join(adhoc)}")
