"""Subprocess helpers, template rendering, layered file collection, and hardware detection."""

from __future__ import annotations

import os
import platform
import shutil
import stat
from string import Template
import subprocess
import sys
import tomllib
from pathlib import Path

from . import config, ui
from .context import Context, HostSpec


def run(
    cmd: list[str],
    *,
    sudo: bool = False,
    check: bool = True,
    capture: bool = False,
    stdin_text: str | None = None,
) -> subprocess.CompletedProcess:
    if not capture:
        sys.stdout.flush()
    full = ["sudo", *cmd] if sudo and os.geteuid() != 0 else cmd
    return subprocess.run(full, input=stdin_text, check=check, text=True, capture_output=capture)


def render_template(rel_path: str, **values: object) -> str:
    raw = (config.TEMPLATES_DIR / rel_path).read_text(encoding="utf-8")
    return Template(raw).substitute({k: str(v) for k, v in values.items()})


def load_script(name: str) -> str:
    return (config.SCRIPTS_DIR / name).read_text(encoding="utf-8")


def load_toml(path: Path) -> dict:
    """Load a UTF-8 TOML file if it exists, exiting cleanly on syntax errors."""
    if not path.is_file():
        return {}
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        ui.die(f"{path}: invalid TOML syntax ({exc})")
        raise AssertionError


def scan_cfg_protect(root: Path, *, limit: int | None = None) -> list[Path]:
    """Safely scan a directory tree for Portage `._cfg0000_*` files (returns sorted relative Paths)."""
    found: list[Path] = []
    if not root.is_dir():
        return found
    for dirpath, _dirnames, filenames in os.walk(root, onerror=lambda _err: None):
        for fn in filenames:
            if config.CFG_PROTECT_RE.match(fn):
                found.append(Path(dirpath, fn).relative_to(root))
                if limit is not None and len(found) >= limit:
                    return sorted(found)
    return sorted(found)


def active_mixin_names(spec: HostSpec) -> list[str]:
    """Return ordered active mixin names declared directly in a host's `parent` file."""
    return [
        line.split("mixins/", 1)[1]
        for line in read_entries(spec.prof_dir / "parent")
        if "mixins/" in line
    ]


def etc_rel_path(base: Path, src: Path) -> Path:
    """Return target relative /etc path for `src` under `base`, stripping any `.tmpl` suffix."""
    rel = src.relative_to(base)
    return rel.with_suffix("") if rel.suffix == ".tmpl" else rel


def read_entries(path: Path) -> list[str]:
    if not path.is_file():
        return []
    entries = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            entries.append(line)
    return entries


def resolve_mixin_chain(ctx: Context, prof_dir: Path) -> tuple[Path, ...]:
    """Walk parent files recursively in Portage precedence order (ancestors before children)."""
    ordered: list[Path] = []
    visited: set[Path] = set()
    upstream_prefix = f"{ctx.repo_dst.name}:mixins/"

    def _walk(cur_dir: Path, repo_root: Path) -> None:
        for line in read_entries(cur_dir / "parent"):
            if line.startswith(upstream_prefix):
                name = line.removeprefix(upstream_prefix)
                target = (ctx.framework_root / "profiles" / "mixins" / name).resolve()
                target_repo = ctx.framework_root
            elif line.startswith("../../mixins/"):
                name = line.removeprefix("../../mixins/")
                target = (repo_root / "profiles" / "mixins" / name).resolve()
                target_repo = repo_root
            else:
                continue
            if not target.is_dir() or target in visited:
                continue
            visited.add(target)
            _walk(target, target_repo)
            ordered.append(target)

    _walk(prof_dir, ctx.garden_root)
    return tuple(ordered)


def resolve_host(ctx: Context, host: str) -> HostSpec:
    hosts_base = ctx.garden_root / "hosts"
    host_dir = hosts_base / host
    prof_dir = ctx.garden_root / "profiles" / "hosts" / host
    if not host_dir.is_dir():
        available = (
            sorted(p.name for p in hosts_base.iterdir() if p.is_dir() and p.name != "common")
            if hosts_base.is_dir()
            else []
        )
        hint = (
            f"available: {', '.join(available)}"
            if available
            else f"no hosts in {ctx.garden_root} — pass --garden <repo> or run '{ctx.prog} init'"
        )
        ui.die(f"unknown host '{host}' ({hint})")
    if not prof_dir.is_dir():
        ui.die(f"missing profile directory: {prof_dir}")
    active_mixins = resolve_mixin_chain(ctx, prof_dir)
    return HostSpec(
        host=host,
        host_dir=host_dir,
        prof_dir=prof_dir,
        common_dirs=ctx.common_dirs,
        active_mixins=active_mixins,
    )


def collect_etc_map(spec: HostSpec) -> dict[Path, Path]:
    """Return {relative_etc_path: source_path} merged across 4 layers:

    framework common -> active mixins (DFS order) -> garden common -> host overrides.
    Files ending with `.tmpl` map to the target path without `.tmpl` so static host files
    override templates cleanly.
    """
    bases: list[Path] = []
    if spec.common_dirs:
        bases.append(spec.common_dirs[0] / "etc")
    bases.extend(m / "etc" for m in spec.active_mixins)
    if len(spec.common_dirs) > 1:
        bases.extend(c / "etc" for c in spec.common_dirs[1:])
    bases.append(spec.host_dir / "etc")

    result: dict[Path, Path] = {}
    for base in bases:
        if not base.is_dir():
            continue
        for src in sorted(base.rglob("*")):
            if src.is_file():
                result[etc_rel_path(base, src)] = src
    return dict(sorted(result.items()))


def load_host_config(spec: HostSpec) -> dict:
    """Load optional declarative `hosts/<host>/host.toml` (returns {} if absent)."""
    return load_toml(spec.host_dir / "host.toml")


def build_etc_template_vars(ctx: Context, spec: HostSpec) -> dict[str, str]:
    """Compute cross-module template variables from `host.toml` + active mixins' manifests."""
    host_cfg = load_host_config(spec)
    net = host_cfg.get("network", {}) if isinstance(host_cfg.get("network"), dict) else {}

    ssh_port = int(net.get("ssh_port", 22))
    tcp_ports: list[str] = [str(ssh_port)]
    udp_ports: list[str] = []
    fwd_policy = str(net.get("forward_policy", "drop"))

    for p in net.get("open_tcp_ports", ()):
        s = str(p)
        if s not in tcp_ports:
            tcp_ports.append(s)
    for p in net.get("open_udp_ports", ()):
        s = str(p)
        if s not in udp_ports:
            udp_ports.append(s)

    # Merge cross-module network declarations from active mixins' mixins.toml
    manifests: dict[str, dict] = {}
    for root in ([ctx.framework_root, ctx.garden_root] if ctx.is_split_garden else [ctx.framework_root]):
        for k, v in load_toml(root / "profiles" / "mixins.toml").items():
            if isinstance(v, dict):
                manifests[k] = {**manifests.get(k, {}), **v}

    for mdir in spec.active_mixins:
        meta = manifests.get(mdir.name, {})
        for p in meta.get("open_tcp", ()):
            s = str(p)
            if s not in tcp_ports:
                tcp_ports.append(s)
        for p in meta.get("open_udp", ()):
            s = str(p)
            if s not in udp_ports:
                udp_ports.append(s)
        if meta.get("forward_policy") == "accept" and "forward_policy" not in net:
            fwd_policy = "accept"

    if udp_ports:
        udp_lines = "\n".join(f"        udp dport {p} accept" for p in udp_ports)
        udp_block = f"\n\n        # Open inbound UDP ports (host.toml & active mixins)\n{udp_lines}"
    else:
        udp_block = ""

    return {
        "host": spec.host,
        "ssh_port": str(ssh_port),
        "sshd_port_line": f"\nPort {ssh_port}" if ssh_port != 22 else "",
        "tcp_ports": ", ".join(tcp_ports),
        "udp_block": udp_block,
        "fwd_policy": fwd_policy,
        "fwd_note": "  # allow container/bridge forwarding" if fwd_policy == "accept" else "",
    }


def render_etc_map(ctx: Context, spec: HostSpec) -> tuple[dict[Path, Path], dict[str, str] | None]:
    """Return (etc_map, template_vars_or_None) so callers compute template variables at most once."""
    etc_map = collect_etc_map(spec)
    tmpl_vars = build_etc_template_vars(ctx, spec) if any(p.suffix == ".tmpl" for p in etc_map.values()) else None
    return etc_map, tmpl_vars


def read_etc_content(ctx: Context, spec: HostSpec, src: Path, tmpl_vars: dict[str, str] | None = None) -> bytes:
    """Read raw file bytes, or render `.tmpl` files using cross-module host/mixin variables."""
    if src.suffix == ".tmpl":
        vars_map = tmpl_vars if tmpl_vars is not None else build_etc_template_vars(ctx, spec)
        rendered = Template(src.read_text(encoding="utf-8")).substitute(vars_map)
        return rendered.encode("utf-8")
    return src.read_bytes()


def collect_service_entries(spec: HostSpec, filename: str) -> list[tuple[str, bool]]:
    """Return ordered [(unit, want_disable)] merging active mixins then host overrides.

    A host entry (e.g. '-docker.service') overrides an earlier mixin entry for the same unit.
    """
    merged: dict[str, bool] = {}
    for base in (*spec.active_mixins, spec.host_dir):
        for entry in read_entries(base / filename):
            want_disable = entry.startswith("-")
            unit = entry[1:] if want_disable else entry
            merged[unit] = want_disable
    return list(merged.items())


def desired_mode(src: Path) -> int:
    return 0o755 if os.access(src, os.X_OK) else 0o644


def current_mode(dst: Path) -> int:
    return stat.S_IMODE(dst.stat().st_mode)


def detect_x86_64_v3() -> bool:
    cpuinfo = Path("/proc/cpuinfo")
    if not cpuinfo.is_file():
        return False
    for line in cpuinfo.read_text(errors="replace").splitlines():
        if line.startswith("flags"):
            flags = set(line.split(":", 1)[1].split())
            need = {"avx", "avx2", "bmi1", "bmi2", "f16c", "fma", "movbe", "xsave"}
            return need.issubset(flags) and bool(flags & {"abm", "lzcnt"})
    return False


def detect_arch(requested: str) -> tuple[str, bool]:
    machine_map = {"x86_64": "amd64", "aarch64": "arm64"}
    native = machine_map.get(platform.machine())
    if requested == "auto":
        if not native:
            ui.die(f"unsupported architecture '{platform.machine()}' (pass --arch amd64 or --arch arm64)")
        return native, True
    return requested, (requested == native)


def detect_cpu_flags(is_native: bool) -> str | None:
    if not is_native or not shutil.which("cpuid2cpuflags"):
        return None
    cp = run(["cpuid2cpuflags"], check=False, capture=True)
    line = cp.stdout.strip()
    if ":" not in line:
        return None
    raw_key, val = (part.strip() for part in line.split(":", 1))
    key = raw_key.split()[-1] if raw_key else ""
    return f'{key}="{val}"' if key.startswith("CPU_FLAGS_") and val else None
