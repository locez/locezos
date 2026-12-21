"""Subprocess helpers, host path resolution, and hardware detection."""

from __future__ import annotations

import os
import platform
import shutil
import stat
import subprocess
import sys
from pathlib import Path

from . import config, ui


def run(cmd: list[str], *, sudo: bool = False, check: bool = True, capture: bool = False) -> subprocess.CompletedProcess:
    if not capture:
        sys.stdout.flush()
    full = ["sudo", *cmd] if sudo and os.geteuid() != 0 else cmd
    return subprocess.run(full, check=check, text=True, capture_output=capture)


def common_dirs() -> list[Path]:
    dirs = [config.REPO_ROOT / "hosts" / "common"]
    if config.is_split_garden():
        garden_common = config.GARDEN_ROOT / "hosts" / "common"
        if garden_common.is_dir():
            dirs.append(garden_common)
    return dirs


def host_paths(host: str) -> tuple[list[Path], Path, Path]:
    commons = common_dirs()
    hosts_base = config.GARDEN_ROOT / "hosts"
    host_dir = hosts_base / host
    prof_dir = config.GARDEN_ROOT / "profiles" / "hosts" / host
    if not host_dir.is_dir():
        available = sorted(
            p.name for p in hosts_base.iterdir()
            if p.is_dir() and p.name != "common"
        ) if hosts_base.is_dir() else []
        hint = f"available: {', '.join(available)}" if available else f"no hosts in {config.GARDEN_ROOT} — pass --garden <repo> or run '{config.PROG} init'"
        ui.die(f"unknown host '{host}' ({hint})")
    if not prof_dir.is_dir():
        ui.die(f"missing profile directory: {prof_dir}")
    return commons, host_dir, prof_dir


def read_entries(path: Path) -> list[str]:
    if not path.is_file():
        return []
    entries = []
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            entries.append(line)
    return entries


def collect_etc_map(commons: list[Path], host_dir: Path) -> dict[Path, Path]:
    """Return {relative_etc_path: source_path}, with host overriding garden/framework common."""
    result: dict[Path, Path] = {}
    for base in [*(c / "etc" for c in commons), host_dir / "etc"]:
        if not base.is_dir():
            continue
        for src in sorted(base.rglob("*")):
            if src.is_file():
                result[src.relative_to(base)] = src
    return dict(sorted(result.items()))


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
