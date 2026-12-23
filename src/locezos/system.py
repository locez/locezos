"""Subprocess helpers, templates, layered file/service resolution, and network policy."""

from __future__ import annotations

import os
import shutil
import stat
from string import Template
import subprocess
import sys
import tempfile
from pathlib import Path

from . import config, grimoire, ui
from .context import Context, HostSpec

class VirtualEtcPath(type(Path())):
    """Path subclass carrying inline/sourced unified host.toml /etc metadata."""

    def __init__(self, *args, data: bytes | None = None, mode: int = 0o644, is_tmpl: bool = False, real_src: Path | None = None) -> None:
        super().__init__(*args)
        self.etc_data = data
        self.etc_mode = mode
        self.etc_is_tmpl = is_tmpl
        self.etc_real_src = real_src

    @property
    def suffix(self) -> str:
        return ".tmpl" if (self.etc_data is not None or self.etc_is_tmpl) else super().suffix

    def read_bytes(self) -> bytes:
        if self.etc_data is not None:
            return self.etc_data
        return self.etc_real_src.read_bytes() if self.etc_real_src is not None else super().read_bytes()

    def read_text(self, encoding: str = "utf-8", errors: str = "strict") -> str:
        return self.read_bytes().decode(encoding, errors)

def run(cmd: list[str], *, sudo: bool = False, check: bool = True, capture: bool = False, stdin_text: str | None = None) -> subprocess.CompletedProcess:
    if not capture:
        sys.stdout.flush()
    return subprocess.run(["sudo", *cmd] if sudo and os.geteuid() != 0 else cmd, input=stdin_text, check=check, text=True, capture_output=capture)
def needs_sudo(path: Path) -> bool:
    if os.geteuid() == 0:
        return False
    cur = path.parent
    while not cur.exists() and cur != cur.parent:
        cur = cur.parent
    return not os.access(cur, os.W_OK | os.X_OK)
def is_canonical_rel(raw: object) -> bool:
    if not isinstance(raw, str) or not raw or "\\" in raw or "\x00" in raw or raw.startswith("/") or raw.endswith("/"):
        return False
    rp = Path(raw)
    return bool(rp.parts) and not rp.is_absolute() and ".." not in rp.parts and "." not in rp.parts and rp.as_posix() == raw
def atomic_write_bytes(path: Path, data: bytes, mode: int = 0o644, *, sudo: bool | None = None) -> None:
    elev = needs_sudo(path) if sudo is None else (bool(sudo) and os.geteuid() != 0)
    if not elev:
        path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=None if elev else str(path.parent), prefix=f".{path.name}.tmp.")
    dst_tmp = path.parent / f".{path.name}.tmp.{os.getpid()}"
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if not elev:
            os.chmod(tmp, mode)
            os.replace(tmp, path)
        else:
            run(["install", "-D", "-m", f"{mode:o}", "-o", "root", "-g", "root", tmp, str(dst_tmp)], sudo=True)
            run(["mv", "-f", str(dst_tmp), str(path)], sudo=True)
    except BaseException:
        if elev:
            run(["rm", "-f", str(dst_tmp)], sudo=True, check=False)
        raise
    finally:
        Path(tmp).unlink(missing_ok=True)
def render_template(rel_path: str, **values: object) -> str:
    return Template((config.TEMPLATES_DIR / rel_path).read_text(encoding="utf-8")).substitute({k: str(v) for k, v in values.items()})
def load_script(name: str) -> str:
    return (config.SCRIPTS_DIR / name).read_text(encoding="utf-8")
def read_entries(path: Path) -> list[str]:
    return config.read_entries(path)
def load_host_config(spec: HostSpec) -> dict:
    return load_toml(spec.host_dir / "host.toml")
def desired_mode(src: Path) -> int:
    if isinstance(src, VirtualEtcPath):
        return src.etc_mode
    return stat.S_IMODE(src.stat().st_mode) & 0o755
def current_mode(dst: Path) -> int:
    return stat.S_IMODE(dst.stat().st_mode)
def etc_rel_path(base: Path, src: Path) -> Path:
    return rel.with_suffix("") if (rel := src.relative_to(base)).suffix == ".tmpl" else rel
def load_toml(path: Path) -> dict:
    if not path.is_file():
        return {}
    import tomllib
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        ui.die(f"{path}: invalid TOML syntax ({exc})")
        raise AssertionError
def load_merged_toml(ctx: Context, rel_path: str) -> dict[str, dict]:
    merged: dict[str, dict] = {}
    for _, root, _ in ctx.repo_roots:
        for k, v in load_toml(root / rel_path).items():
            if isinstance(v, dict):
                merged[k] = {**merged.get(k, {}), **v}
    return merged
def git_out(repo_dir: Path, *args: str) -> str | None:
    if not (repo_dir / ".git").exists() or not shutil.which("git"):
        return None
    cp = run(["git", "-C", str(repo_dir), *args], check=False, capture=True)
    return cp.stdout if cp.returncode == 0 else None

def _walk_files(root: Path, *, cfg_only: bool = False):
    stack = [str(root)]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                    elif cfg_only:
                        if e.name.startswith("._cfg") and config.CFG_PROTECT_RE.match(e.name):
                            yield e
                    elif e.is_file():
                        yield e
        except OSError:
            continue

def scan_cfg_protect(root: Path, *, limit: int | None = None) -> list[Path]:
    found: list[Path] = []
    if root.is_dir():
        for e in _walk_files(root, cfg_only=True):
            found.append(Path(e.path).relative_to(root))
            if limit is not None and len(found) >= limit:
                break
    return sorted(found)

def scan_pacnew(root: Path, *, limit: int | None = None) -> list[Path]:
    found: list[Path] = []
    if root.is_dir():
        for e in _walk_files(root):
            if e.name.endswith(config.PACNEW_SUFFIXES):
                found.append(Path(e.path).relative_to(root))
                if limit is not None and len(found) >= limit:
                    break
    return sorted(found)

def active_mixin_names(spec: HostSpec) -> list[str]:
    if grimoire.is_unified_host(spec.host_dir):
        raw = (grimoire.load_host_toml(spec.host_dir).get("host") or {}).get("mixins", ())
        return [str(m) for m in raw] if isinstance(raw, list) else []
    return [ln.split("mixins/", 1)[1] for ln in read_entries(spec.prof_dir / "parent") if "mixins/" in ln]

def parse_port(val: object, label: str = "port") -> int:
    if isinstance(val, bool) or not isinstance(val, (int, str)) or not config.validate_port_spec(s := str(val).strip()) or "-" in s:
        ui.die(f"invalid {label} {val!r} (expected integer 1-65535)")
        raise AssertionError
    return int(s)

def walk_profile_dag(root, get_parents) -> list:
    order, visited = [], {root}
    def _walk(cur) -> None:
        if cur in visited:
            return
        visited.add(cur)
        for p in get_parents(cur):
            _walk(p)
        order.append(cur)
    for p in get_parents(root):
        if p in visited:
            if p in order:
                order.remove(p)
                order.append(p)
        else:
            _walk(p)
    return order

def resolve_mixin_chain(ctx: Context, prof_dir: Path, *, host_dir: Path | None = None) -> tuple[Path, ...]:
    up_pfx, g_pfx = f"{ctx.repo_dst.name}:mixins/", (f"{ctx.garden_repo_name}:mixins/" if ctx.is_split_garden else None)
    mroots = {ctx.framework_root: (ctx.framework_root / "profiles" / "mixins").resolve(), ctx.garden_root: (ctx.garden_root / "profiles" / "mixins").resolve()}
    prof_res = prof_dir.resolve()
    hdir = host_dir
    if hdir is None and prof_res.parent == (ctx.garden_root / "profiles" / "hosts").resolve():
        hdir = ctx.garden_root / "hosts" / prof_res.name
    uni_mixins: list[str] | None = None
    if hdir is not None and grimoire.is_unified_host(hdir):
        raw = (grimoire.load_host_toml(hdir).get("host") or {}).get("mixins", ())
        uni_mixins = [str(m) for m in raw] if isinstance(raw, list) else []
    elif not (prof_dir / "parent").is_file():
        return ()

    def _resolve_mixin_name(name: str) -> Path | None:
        if not config.REPO_NAME_RE.match(name):
            return None
        for repo in ((ctx.garden_root, ctx.framework_root) if ctx.is_split_garden else (ctx.framework_root,)):
            m_root, tgt = mroots[repo], (mroots[repo] / name).resolve()
            if tgt.is_dir() and tgt != m_root and tgt.is_relative_to(m_root):
                return tgt
        return None

    def _parents(cur: Path) -> list[Path]:
        if uni_mixins is not None and cur == prof_res:
            return [t for m in uni_mixins if (t := _resolve_mixin_name(m)) is not None]
        repo = ctx.framework_root if cur.is_relative_to(mroots[ctx.framework_root]) else ctx.garden_root
        in_m, refs = cur.is_relative_to(mroots[repo]), []
        for ln in read_entries(cur / "parent"):
            if ln.startswith(up_pfx):
                t_repo, raw = ctx.framework_root, mroots[ctx.framework_root] / ln.removeprefix(up_pfx)
            elif g_pfx and ln.startswith(g_pfx):
                t_repo, raw = ctx.garden_root, mroots[ctx.garden_root] / ln.removeprefix(g_pfx)
            elif ln.startswith("../../mixins/"):
                t_repo, raw = repo, mroots[repo] / ln.removeprefix("../../mixins/")
            elif in_m and ln.startswith("../") and not ln.startswith("../../"):
                t_repo, raw = repo, cur / ln
            else:
                continue
            m_root, tgt = mroots[t_repo], raw.resolve()
            if tgt.is_dir() and tgt != m_root and tgt.is_relative_to(m_root):
                refs.append(tgt)
        return refs
    return tuple(walk_profile_dag(prof_res, _parents))

def resolve_host(ctx: Context, host: str) -> HostSpec:
    if not host or host == "common" or not config.HOST_NAME_RE.match(host):
        ui.die(f"invalid host name '{host}'")
    hosts_base, host_dir, prof_dir = ctx.garden_root / "hosts", ctx.garden_root / "hosts" / host, ctx.garden_root / "profiles" / "hosts" / host
    if not host_dir.is_dir() or not host_dir.resolve().is_relative_to(hosts_base.resolve()):
        avail = config.list_hosts(ctx.garden_root)
        ui.die(f"unknown host '{host}' ({f'available: {", ".join(avail)}' if avail else f'no hosts in {ctx.garden_root} — pass --garden <repo> or run {ctx.prog!r} seed host'})")
    if not prof_dir.is_dir() and not grimoire.is_unified_host(host_dir):
        ui.die(f"missing profile directory: {prof_dir}")
    provider = grimoire.detect_host_provider(grimoire.load_host_toml(host_dir)) if grimoire.is_unified_host(host_dir) else "portage"
    return HostSpec(host, host_dir, prof_dir, ctx.common_dirs, resolve_mixin_chain(ctx, prof_dir, host_dir=host_dir), ctx.provider_common_dirs(provider), provider)

def _to_virtual_etc_path(host_dir: Path, raw_bytes: bytes | None, mode: int, is_tmpl: bool, src_path: Path | None) -> VirtualEtcPath:
    if src_path is not None:
        return VirtualEtcPath(src_path, data=None, mode=mode, is_tmpl=is_tmpl, real_src=src_path)
    return VirtualEtcPath(host_dir / "host.toml", data=raw_bytes, mode=mode, is_tmpl=is_tmpl)

def collect_etc_map(spec: HostSpec) -> dict[Path, Path]:
    result: dict[Path, Path] = {}
    for b in (*spec.provider_dirs[:1], *spec.common_dirs[:1], *spec.active_mixins, *spec.provider_dirs[1:], *spec.common_dirs[1:], spec.host_dir):
        if (etc_dir := b / "etc").is_dir():
            for src in sorted((Path(e.path) for e in _walk_files(etc_dir)), key=lambda p: (p.suffix != ".tmpl", p)):
                rel = etc_rel_path(etc_dir, src)
                if rel.parts[:1] != ("portage",):
                    result[rel] = src
    if grimoire.is_unified_host(spec.host_dir):
        data = grimoire.load_host_toml(spec.host_dir)
        for target_rel, raw_bytes, mode, is_tmpl, src_path in grimoire.resolve_etc_entries(data, spec.host_dir):
            result[Path(target_rel)] = _to_virtual_etc_path(spec.host_dir, raw_bytes, mode, is_tmpl, src_path)
    return dict(sorted(result.items()))

def collect_fhs_extra_map(spec: HostSpec) -> dict[str, dict[Path, Path]]:
    """Collect non-/etc allowlisted FHS root maps (/boot/loader, /usr/local) from unified host.toml [files]."""
    if not grimoire.is_unified_host(spec.host_dir):
        return {}
    fhs = grimoire.resolve_fhs_entries(grimoire.load_host_toml(spec.host_dir), spec.host_dir)
    out: dict[str, dict[Path, Path]] = {}
    for root in config.ALLOWED_FHS_ROOTS:
        if root == "/etc":
            continue
        if entries := fhs.get(root):
            out[root] = dict(sorted(
                (Path(trel), _to_virtual_etc_path(spec.host_dir, raw_bytes, mode, is_tmpl, src_path))
                for trel, raw_bytes, mode, is_tmpl, src_path in entries
            ))
    return out

def resolve_network_policy(ctx: Context, mixin_names: tuple[str, ...] | list[str], net_cfg: dict, *, manifests: dict[str, dict] | None = None) -> dict[str, object]:
    ssh_port = parse_port(net_cfg.get("ssh_port", 22), "ssh_port in host.toml")
    explicit_fwd = "forward_policy" in net_cfg and net_cfg["forward_policy"] is not None
    fwd, fwd_src = (str(net_cfg["forward_policy"]), "host.toml") if explicit_fwd else ("drop", "default")
    if fwd not in ("drop", "accept"):
        ui.die(f"invalid forward_policy {fwd!r} in host.toml (expected 'drop' or 'accept')")
    def _add(dst: list[str], vals: object, lbl: str) -> list[str]:
        if not isinstance(vals, (list, tuple)):
            ui.die(f"invalid {lbl} {vals!r}")
        added = []
        for p in vals:
            if isinstance(p, bool) or not config.validate_port_spec(s := str(p)):
                ui.die(f"invalid port {p!r} in {lbl}")
            if s not in dst:
                dst.append(s)
                added.append(s)
        return added
    tcp, udp, m_tcp, m_udp = [str(ssh_port)], [], [], []
    _add(tcp, net_cfg.get("open_tcp_ports", ()), "host.toml open_tcp_ports")
    _add(udp, net_cfg.get("open_udp_ports", ()), "host.toml open_udp_ports")
    meta_map = load_merged_toml(ctx, "profiles/mixins.toml") if manifests is None else manifests
    for m in mixin_names:
        meta = meta_map.get(m, {})
        m_tcp.extend(f"{s} ({m})" for s in _add(tcp, meta.get("open_tcp", ()), f"mixins.toml[{m}].open_tcp"))
        m_udp.extend(f"{s} ({m})" for s in _add(udp, meta.get("open_udp", ()), f"mixins.toml[{m}].open_udp"))
        if (mfwd := meta.get("forward_policy")) is not None:
            if mfwd not in ("drop", "accept"):
                ui.die(f"invalid forward_policy {mfwd!r} in mixins.toml[{m}]")
            if mfwd == "accept" and not explicit_fwd:
                fwd, fwd_src = "accept", f"mixin:{m}"
    return {"ssh_port": ssh_port, "tcp_ports": tcp, "udp_ports": udp, "mixin_tcp": m_tcp, "mixin_udp": m_udp, "forward_policy": fwd, "forward_source": fwd_src, "explicit_forward_policy": explicit_fwd, "hardening_active": "hardening" in mixin_names}

def build_etc_template_vars(ctx: Context, spec: HostSpec) -> dict[str, str]:
    net = cfg.get("network", {}) if isinstance((cfg := load_host_config(spec)).get("network"), dict) else {}
    pol = resolve_network_policy(ctx, [m.name for m in spec.active_mixins], net)
    sp, udp, fwd = int(pol["ssh_port"]), pol["udp_ports"], str(pol["forward_policy"])  # type: ignore[arg-type]
    udp_blk = ("\n\n        # Open inbound UDP ports (host.toml & active mixins)\n" + "\n".join(f"        udp dport {p} accept" for p in udp)) if udp else ""  # type: ignore[union-attr]
    return {"host": spec.host, "ssh_port": str(sp), "sshd_port_line": f"\nPort {sp}" if sp != 22 else "", "tcp_ports": ", ".join(pol["tcp_ports"]), "udp_block": udp_blk, "fwd_policy": fwd, "fwd_note": "  # allow container/bridge forwarding" if fwd == "accept" else ""}  # type: ignore[arg-type]

def render_etc_map(ctx: Context, spec: HostSpec) -> tuple[dict[Path, Path], dict[str, str] | None]:
    etc_map = collect_etc_map(spec)
    need_tmpl = any(p.etc_is_tmpl if isinstance(p, VirtualEtcPath) else p.suffix == ".tmpl" for p in etc_map.values())
    return etc_map, (build_etc_template_vars(ctx, spec) if need_tmpl else None)
def read_etc_content(ctx: Context, spec: HostSpec, src: Path, tmpl_vars: dict[str, str] | None = None) -> bytes:
    if isinstance(src, VirtualEtcPath):
        raw = src.read_bytes()
        if not src.etc_is_tmpl:
            return raw
        return Template(raw.decode("utf-8")).safe_substitute(build_etc_template_vars(ctx, spec) if tmpl_vars is None else tmpl_vars).encode("utf-8")
    if src.suffix != ".tmpl":
        return src.read_bytes()
    return Template(src.read_text(encoding="utf-8")).safe_substitute(build_etc_template_vars(ctx, spec) if tmpl_vars is None else tmpl_vars).encode("utf-8")
def normalize_service_unit(raw: str) -> tuple[str, bool]:
    entry = raw.strip()
    want_dis = entry.startswith("-")
    unit = entry[1:] if want_dis else entry
    if not unit or unit.startswith("-") or "/" in unit or any(ch.isspace() for ch in unit):
        ui.die(f"invalid systemd unit name {raw!r}")
    return (unit if "." in unit else f"{unit}.service"), want_dis
def read_service_map(path: Path) -> dict[str, bool]:
    return dict(normalize_service_unit(e) for e in read_entries(path))
def collect_service_entries(spec: HostSpec, filename: str) -> list[tuple[str, bool]]:
    merged: dict[str, bool] = {}
    for base in (*spec.active_mixins, spec.host_dir):
        merged.update(read_service_map(base / filename))
    if filename in ("services", "user-services") and grimoire.is_unified_host(spec.host_dir):
        merged.update(grimoire.extract_service_entries(grimoire.load_host_toml(spec.host_dir), user=(filename == "user-services")))
    return list(merged.items())
def read_use_rules(path: Path) -> dict[str, list[str]]:
    files = [path] if path.is_file() else (sorted(Path(e.path) for e in _walk_files(path)) if path.is_dir() else [])
    by_atom: dict[str, dict[str, str]] = {}
    for f in files:
        for ln in read_entries(f):
            if len(parts := ln.split()) >= 2:
                by_atom.setdefault(parts[0], {}).update({fl.lstrip("-"): fl for fl in parts[1:]})
    return {a: [m[k] for k in sorted(m)] for a, m in by_atom.items()}
def list_systemd_units(*, user: bool = False, include_targets: bool = False, include_templates: bool = False) -> list[str]:
    dirs = (Path("/usr/lib/systemd/user"), Path("/etc/systemd/user")) if user else (Path("/usr/lib/systemd/system"), Path("/etc/systemd/system"))
    exts = (".service", ".socket", ".timer", ".target") if include_targets else (".service", ".socket", ".timer")
    units: set[str] = set()
    for d in dirs:
        try:
            units.update(e.name for e in os.scandir(d) if e.name.endswith(exts) and (include_templates or "@" not in e.name))
        except OSError:
            continue
    return sorted(units)
def detect_arch(requested: str) -> tuple[str, bool]:
    native = {"x86_64": "amd64", "aarch64": "arm64"}.get(os.uname().machine)
    if requested == "auto":
        if not native:
            ui.die(f"unsupported architecture '{os.uname().machine}' (pass --arch amd64 or --arch arm64)")
        return native, True
    return requested, (requested == native)
def detect_cpu_flags(is_native: bool) -> str | None:
    if not is_native or not shutil.which("cpuid2cpuflags") or ":" not in (line := run(["cpuid2cpuflags"], check=False, capture=True).stdout.strip()):
        return None
    raw_k, val = (p.strip() for p in line.split(":", 1))
    key = raw_k.split()[-1] if raw_k else ""
    return f'{key}="{val}"' if key.startswith("CPU_FLAGS_") and val else None
