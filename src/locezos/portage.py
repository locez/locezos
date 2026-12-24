"""Portage profile sync, single-pass planning/apply, and pure-Python Gentoo fast-paths."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
import filecmp
import fnmatch
import json
import os
import re
import shutil
from string import Template
import subprocess
import tempfile
from pathlib import Path

from . import config, grimoire, kernel, system, ui
from .context import Context, HostSpec

@dataclass(frozen=True, slots=True)
class _UnifiedStage:
    repo_stage: Path
    host_portage: Path
    compiled: grimoire.CompiledHost

DEFAULT_PORTAGE_MANIFEST = Path("/var/lib/locezos/managed-portage.json")
_PORTAGE_NEVER_PRUNE = frozenset({"zz-autounmask"})
PROFILE_REPO_EXCLUDES = ("etc/", "services", "user-services", "*.packages", "mixins.toml", "hardware.toml", "presets.toml", "README.md")
_sha256_bytes = kernel.sha256_bytes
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
    return [b / "repos.conf" for b in (spec.host_dir, *reversed(spec.common_dirs[1:]), *reversed(spec.provider_dirs[1:]), *reversed(spec.active_mixins), *spec.common_dirs[:1], *spec.provider_dirs[:1]) if (b / "repos.conf").is_dir()]

def render_portage_entries(ctx: Context, spec: HostSpec, data: dict, compiled: grimoire.CompiledHost) -> dict[str, tuple[bytes, int]]:
    """Resolve final rendered bytes and exact POSIX modes for all compiled /etc/portage files."""
    fhs_portage = grimoire.resolve_fhs_entries(data, spec.host_dir).get("/etc/portage", ())
    meta = {trel: (mode, is_t) for trel, _rb, mode, is_t, _sp in fhs_portage}
    tvars = system.build_etc_template_vars(ctx, spec) if any(is_t for _, is_t in meta.values()) else None
    out: dict[str, tuple[bytes, int]] = {}
    for rel, payload in compiled.portage_files.items():
        mode, is_t = meta.get(rel, (0o644, False))
        if is_t and tvars is not None:
            payload = Template(payload.decode("utf-8")).safe_substitute(tvars).encode("utf-8")
        out[rel] = (payload, mode)
    return out

@contextlib.contextmanager
def _portage_stage(ctx: Context, spec: HostSpec):
    if not grimoire.is_unified_host(spec.host_dir):
        yield None
        return
    data = grimoire.load_host_toml(spec.host_dir)
    compiled = grimoire.compile_host_manifest(ctx, spec.host, data)
    rendered_portage = render_portage_entries(ctx, spec, data, compiled)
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
        for rel, (payload, mode) in rendered_portage.items():
            dst = hport / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(payload)
            dst.chmod(mode)
        if (src_kw := spec.host_dir / "package.accept_keywords").is_dir():
            for fp in sorted(src_kw.rglob("*")):
                if fp.is_file() and (rrel := fp.relative_to(src_kw)) != Path("00-overlays"):
                    out_f = hport / "package.accept_keywords" / rrel
                    if not out_f.exists():
                        out_f.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(fp, out_f)
                        out_f.chmod(system.desired_mode(fp))
        yield _UnifiedStage(rstage, hport, compiled)

def resolve_portage_manifest_path(ctx: Context | None = None, manifest_path: Path | str | None = None) -> Path:
    if manifest_path is not None:
        return Path(manifest_path).expanduser()
    if env_dir := os.environ.get("LOCEZOS_STATE_DIR", "").strip():
        return Path(env_dir).expanduser() / "managed-portage.json"
    if ctx is not None and ctx.etc_manifest_path != Path("/var/lib/locezos/managed-etc.json"):
        return ctx.etc_manifest_path.parent / "managed-portage.json"
    if ctx is not None and ctx.portage_dst != config.PORTAGE_DST:
        return ctx.portage_dst.parent / ".managed-portage.json"
    return DEFAULT_PORTAGE_MANIFEST

def load_portage_manifest(path: Path) -> dict[str, str]:
    try:
        f = json.loads(path.read_text(encoding="utf-8")).get("files", {}) if path.is_file() else {}
        return {k: str(v) for k, v in f.items() if system.is_canonical_rel(k)} if isinstance(f, dict) else {}
    except Exception:
        return {}

def save_portage_manifest(path: Path, files: dict[str, str], *, sudo: bool | None = None) -> None:
    payload = (json.dumps({"files": dict(sorted(files.items()))}, indent=2) + "\n").encode("utf-8")
    system.atomic_write_bytes(path, payload, 0o644, sudo=sudo)

def _sync_portage_ledger(ctx: Context, files: dict[str, str], *, dry_run: bool = False, manifest_path: Path | str | None = None) -> None:
    if dry_run:
        return
    if manifest_path is not None and ctx.etc_manifest_path == Path("/var/lib/locezos/managed-etc.json") and ctx.portage_dst == config.PORTAGE_DST:
        lpath = Path(manifest_path).expanduser().parent / "effects.json"
    else:
        lpath = kernel.resolve_ledger_path(ctx)
    cur = {k: v for k, v in kernel.load_ledger(lpath).items() if not k.startswith("file:/etc/portage/")}
    for rel, fp in sorted(files.items()):
        if system.is_canonical_rel(rel):
            cur[f"file:/etc/portage/{rel}"] = {"root": "/etc/portage", "rel": rel, "path": f"/etc/portage/{rel}", "sha256": fp, "fiber": "provider:portage"}
    with contextlib.suppress(PermissionError, OSError):
        kernel.reconcile_effect_ledger(lpath, cur, dry_run=False)

def _collect_portage_entries(spec: HostSpec, stage: _UnifiedStage | None) -> dict[Path, tuple[bool, str | int, Path]]:
    wanted: dict[Path, tuple[bool, str | int, Path]] = _walk_entries(stage.host_portage, ()) if stage is not None else {}
    rc_dirs = [d for d in repos_conf_dirs(spec) if d.parent != spec.host_dir] if stage is not None else repos_conf_dirs(spec)
    for sr in rc_dirs:
        for rel, meta in _walk_entries(sr, (), Path("repos.conf")).items():
            wanted.setdefault(rel, meta)
    for fn in config.PORTAGE_FILES:
        if (p := Path(fn)) not in wanted:
            src = spec.host_dir / fn
            if src.is_symlink():
                wanted[p] = (True, os.readlink(src), src)
            elif src.is_file():
                wanted[p] = (False, src.stat().st_size, src)
    skip_dirs = ("binrepos.conf", "package.accept_keywords") if stage is not None else ()
    for d in config.PORTAGE_DIRS:
        if d not in skip_dirs and (sdir := spec.host_dir / d).is_dir():
            for rel, meta in _walk_entries(sdir, config.PORTAGE_EXCLUDES, Path(d)).items():
                wanted.setdefault(rel, meta)
    return wanted

def _portage_label(rel: Path) -> tuple[str, str]:
    lbl = "portage" if len(rel.parts) == 1 else ("repos" if rel.parts[0] == "repos.conf" else rel.parts[0])
    return lbl, (rel.name if len(rel.parts) == 1 else rel.relative_to(rel.parts[0]).as_posix())

def _plan_portage_ops(
    ctx: Context,
    spec: HostSpec,
    *,
    stage: _UnifiedStage | None = None,
    manifest_path: Path | str | None = None,
) -> tuple[list[str], list[tuple], dict[str, str], dict[str, str]]:
    changes, ops = [], []
    def add(diff: list[str], op: tuple) -> None:
        if diff:
            changes.extend(diff)
            ops.append(op)
    garden_res = ctx.garden_root.resolve()
    for lbl, rsrc, rdst in managed_repos(ctx):
        r_srcs = [p for p in (stage.repo_stage / "metadata", stage.repo_stage / "profiles") if p.is_dir()] if (stage is not None and rsrc.resolve() == garden_res) else [rsrc / "metadata", rsrc / "profiles"]
        diff = [f"[NEW]    {rdst}/ (profile repository)"] if not rdst.is_dir() else _plan_dir_sync(lbl, r_srcs, rdst, excludes=PROFILE_REPO_EXCLUDES, prefix_name=True)
        add(diff, ("dir", [str(p) for p in r_srcs], rdst, PROFILE_REPO_EXCLUDES))
    want_prof, plink = f"../../{ctx.garden_repo_dst.relative_to('/')}/profiles/hosts/{spec.host}", ctx.portage_dst / "make.profile"
    if (cur_prof := os.readlink(plink) if plink.is_symlink() else "none") != want_prof:
        add([f"profile: {cur_prof} -> {want_prof}"], ("symlink", want_prof, plink))

    reg_desired: dict[str, tuple[bytes, int, Path | None, str | None]] = {}
    link_desired: dict[str, tuple[str, Path]] = {}
    for rel, (is_lnk, val, src) in sorted(_collect_portage_entries(spec, stage).items()):
        rstr = rel.as_posix()
        if is_lnk:
            link_desired[rstr] = (str(val), src)
        else:
            reg_desired[rstr] = (src.read_bytes(), system.desired_mode(src), src, None)

    mpath = resolve_portage_manifest_path(ctx, manifest_path)
    old_manifest = load_portage_manifest(mpath)
    prunable_tracked = {
        k: v for k, v in old_manifest.items()
        if system.is_canonical_rel(k)
        and k not in link_desired
        and Path(k).parts[0] not in ("make.profile", "gnupg")
    }
    file_ops, next_reg_manifest = kernel.plan_file_tree(ctx.portage_dst, reg_desired, prunable_tracked, protect_names=_PORTAGE_NEVER_PRUNE)

    for fop in file_ops:
        lbl, disp = _portage_label(Path(fop.rel))
        if fop.action == "CONFLICT_DIR":
            changes.append(f"[CONFLICT] {fop.dst}")
        elif fop.action in ("NEW", "UPDATE"):
            add([f"{lbl}: [{fop.action}]" + ("    " if fop.action == "NEW" else " ") + disp], ("file_bytes", fop))
        elif fop.action == "PRUNE":
            add([f"[PRUNE] {fop.dst}"], ("prune_file", fop.rel, fop.dst))
        elif fop.action == "KEEP_MODIFIED":
            changes.append(f"[KEEP_MODIFIED] {fop.dst}")

    link_hashes: dict[str, str] = {}
    for rstr, (target, _src) in sorted(link_desired.items()):
        rp, dst = Path(rstr), ctx.portage_dst / rstr
        lbl, disp = _portage_label(rp)
        if dst.is_dir() and not dst.is_symlink():
            changes.append(f"[CONFLICT] {dst}")
            continue
        if rp.name not in _PORTAGE_NEVER_PRUNE:
            link_hashes[rstr] = f"symlink:{target}"
        if not dst.exists() and not dst.is_symlink():
            add([f"{lbl}: [NEW]    {disp}"], ("symlink", target, dst))
        elif not dst.is_symlink() or os.readlink(dst) != target:
            add([f"{lbl}: [UPDATE] {disp}"], ("symlink", target, dst))

    has_binrepos = (stage.host_portage / "binrepos.conf").is_dir() if stage is not None else (spec.host_dir / "binrepos.conf").is_dir()
    if has_binrepos and not (ctx.portage_dst / "gnupg").is_dir():
        add([f"[INIT]   {ctx.portage_dst / 'gnupg'} (run 'getuto' for signed binpkgs)"], ("getuto",))
    return changes, ops, old_manifest, {**next_reg_manifest, **link_hashes}

def plan_portage(ctx: Context, spec: HostSpec, *, manifest_path: Path | str | None = None) -> list[str]:
    with _portage_stage(ctx, spec) as stage:
        return _plan_portage_ops(ctx, spec, stage=stage, manifest_path=manifest_path)[0]
def _rsync(srcs: list[str], dst: Path, *, excludes: tuple[str, ...] = ()) -> None:
    system.run(["mkdir", "-p", str(dst)], sudo=True)
    excl = [a for p in excludes for a in ("--exclude", p)]
    system.run(["rsync", "-rlpci", "--delete", *excl, "--chown=root:root", "--chmod=D755,F644", *srcs, f"{dst}/"], sudo=True)
def apply_portage(ctx: Context, spec: HostSpec, *, dry_run: bool, manifest_path: Path | str | None = None) -> bool:
    ui.heading(f"Portage ({'preview, ' if dry_run else ''}host={spec.host})")
    mpath = resolve_portage_manifest_path(ctx, manifest_path)
    use_sudo = (ctx.portage_dst == config.PORTAGE_DST) or system.needs_sudo(ctx.portage_dst / "x")
    with _portage_stage(ctx, spec) as stage:
        changes, ops, old_manifest, new_manifest = _plan_portage_ops(ctx, spec, stage=stage, manifest_path=mpath)
        if not changes:
            if not dry_run:
                if not mpath.is_file() and new_manifest:
                    save_portage_manifest(mpath, new_manifest)
                _sync_portage_ledger(ctx, new_manifest, dry_run=False, manifest_path=manifest_path)
            ui.ok("Portage profile & /etc/portage are already in bloom")
            return False
        if dry_run:
            for ch in changes:
                ui.warn(ch)
            return bool(ops)
        for ch in changes:
            if ch.startswith(("[KEEP_MODIFIED]", "[CONFLICT]")):
                (ui.fail if ch.startswith("[CONFLICT]") else ui.warn)(ch)
        if not ops:
            return False
        for op in ops:
            if op[0] == "dir":
                _rsync(op[1], op[2], excludes=op[3])
            elif op[0] == "file_bytes":
                fop = op[1]
                assert fop.payload is not None
                kernel.install_file_bytes(fop.dst, fop.payload, fop.mode, sudo=use_sudo)
            elif op[0] == "symlink":
                if not op[2].parent.is_dir():
                    system.run(["mkdir", "-p", str(op[2].parent)], sudo=True) if use_sudo else op[2].parent.mkdir(parents=True, exist_ok=True)
                system.run(["ln", "-sfn", op[1], str(op[2])], sudo=use_sudo)
            elif op[0] == "prune_file":
                dst = op[2]
                system.run(["rm", "-f", str(dst)], sudo=True) if use_sudo else dst.unlink(missing_ok=True)
                kernel.prune_empty_dirs(dst, ctx.portage_dst, sudo=use_sudo)
            elif op[0] == "getuto":
                if shutil.which("getuto"):
                    ui.info("Initializing /etc/portage/gnupg via getuto for signed binpkgs")
                    system.run(["getuto"], sudo=True)
                else:
                    ui.warn("getuto not found; install app-portage/getuto and run 'sudo getuto' for signed binpkgs")
        if new_manifest != old_manifest or (not mpath.is_file() and new_manifest):
            save_portage_manifest(mpath, new_manifest)
        _sync_portage_ledger(ctx, new_manifest, dry_run=False, manifest_path=manifest_path)
    ui.ok(f"Synced Portage config for host={spec.host}")
    return True


def resolve_frontend(spec: HostSpec, *, strict: bool = True) -> str:
    """Resolve active Portage frontend ('mortis' | 'emerge') from env, [portage].frontend & PATH."""
    env_fe = os.environ.get("LOCEZOS_PORTAGE_FRONTEND", "").strip().lower()
    pref = env_fe if env_fe in ("auto", "mortis", "emerge") else grimoire.configured_portage_frontend(spec.host_dir)
    if pref == "emerge":
        return "emerge"
    if shutil.which("mortis"):
        return "mortis"
    if pref == "mortis" and strict:
        ui.die("Portage frontend 'mortis' is configured, but 'mortis' is not on PATH (install app-portage/mortis-bin or app-portage/mortis)")
    return "emerge"


def build_weave_cmd(frontend: str, *, scope: str = "profile", dry_run: bool = False, yes: bool = False) -> list[str]:
    """Build exact weave invocation for mortis or native emerge."""
    fl = ["-pv", "--ask=n"] if dry_run else (["-v", "--ask=n"] if yes else ["-av"])
    prefix = ["mortis", "weave"] if frontend == "mortis" else ["emerge"]
    if scope == "profile":
        return [*prefix, *fl, "--changed-use", "--noreplace", "@profile"]
    return [*prefix, f"{fl[0]}uDN", *fl[1:], "--with-bdeps=y", "@world"]


def build_verify_cmd(frontend: str) -> list[str]:
    """Build read-only @profile SAT/dependency pre-flight command for doctor verify --weave."""
    if frontend == "mortis":
        return ["mortis", "resolve", "--changed-use", "--noreplace", "@profile"]
    return ["emerge", "-pv", "--ask=n", "--changed-use", "--noreplace", "@profile"]


def sync_repos(repos: tuple[str, ...] = (), *, dry_run: bool = False) -> None:
    """Sync all Portage repositories (eix-sync / emerge --sync) or specific named repos/overlays."""
    if repos:
        for repo in dict.fromkeys(repos):
            if not config.REPO_NAME_RE.match(repo):
                ui.die(f"invalid repository/overlay name '{repo}'")
            sc = ["emaint", "sync", "-r", repo] if shutil.which("emaint") else ["emerge", "--sync", repo]
            ui.heading(f"Syncing Portage repository '{repo}' ({' '.join(sc)})")
            ui.warn(f"[SYNC] Would run 'sudo {' '.join(sc)}'") if dry_run else system.run(sc, sudo=True)
        return
    sc = ["eix-sync"] if shutil.which("eix-sync") else ["emerge", "--sync"]
    ui.heading(f"Syncing Portage repositories ({' '.join(sc)})")
    ui.warn(f"[SYNC] Would run 'sudo {' '.join(sc)}'") if dry_run else system.run(sc, sudo=True)


class PortageProvider:
    """Cordis PackageSeam provider for Gentoo Portage profiles, /etc/portage & emerge."""

    @property
    def name(self) -> str:
        return "portage"

    def compile_effects(self, ctx: Context, spec: HostSpec) -> list[kernel.Effect]:
        effects: list[kernel.Effect] = []
        with _portage_stage(ctx, spec) as stage:
            for lbl, rsrc, rdst in managed_repos(ctx):
                effects.append(kernel.TreeSyncEffect(lbl, rdst, (rsrc / "metadata", rsrc / "profiles"), "provider:portage", excludes=PROFILE_REPO_EXCLUDES))
            for rel, (is_lnk, _val, src) in sorted(_collect_portage_entries(spec, stage).items()):
                if not is_lnk:
                    effects.append(kernel.FileEffect(
                        ctx.portage_dst / rel,
                        ctx.portage_dst,
                        rel.as_posix(),
                        src.read_bytes(),
                        system.desired_mode(src),
                        "provider:portage",
                        protect=(rel.name in _PORTAGE_NEVER_PRUNE),
                    ))
        return effects

    def plan(self, ctx: Context, spec: HostSpec) -> list[str]:
        return plan_portage(ctx, spec)

    def apply(self, ctx: Context, spec: HostSpec, *, dry_run: bool = False) -> bool:
        return apply_portage(ctx, spec, dry_run=dry_run)

    def sync(self, ctx: Context, spec: HostSpec, *, repos: tuple[str, ...] = (), dry_run: bool = False) -> None:
        del ctx, spec
        sync_repos(repos, dry_run=dry_run)

    def weave(self, ctx: Context, spec: HostSpec, scope: str = "profile", *, sync: bool = False, dry_run: bool = False) -> None:
        apply_portage(ctx, spec, dry_run=dry_run)
        if sync:
            self.sync(ctx, spec, dry_run=dry_run)
        cmd = build_weave_cmd(resolve_frontend(spec), scope=scope, dry_run=dry_run)
        system.run(cmd, sudo=not dry_run)

    def prune(self, ctx: Context, spec: HostSpec, *, dry_run: bool = False) -> None:
        apply_portage(ctx, spec, dry_run=dry_run)
        prof, world, _ = load_profile_and_world(ctx)
        if prof is not None and not dry_run and (overlap := world_breakdown(prof, world)[1]):
            system.run(["emerge", "--deselect=y", *overlap], sudo=True)
        system.run(["emerge", *(["-p", "--ask=n"] if dry_run else ["-a"]), "--verbose=n", "--depclean"], sudo=not dry_run)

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
