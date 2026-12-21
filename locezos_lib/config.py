"""Shared paths, constants, and preset definitions for LocezOS."""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
REPO_DST = Path("/var/db/repos/locezos")
FLEET_ROOT = REPO_ROOT
FLEET_CONFIG_PATHS = (
    Path.home() / ".config" / "locezos" / "fleet",
    Path("/etc/locezos/fleet"),
)
PROG = Path(sys.argv[0]).name or "locezos"
BRAND = "LocezOS" if PROG == "locezos" else PROG


def is_fleet_dir(path: Path) -> bool:
    return (path / "hosts").is_dir() and (path / "profiles" / "repo_name").is_file()


def resolve_fleet_root(explicit: str | Path | None = None) -> Path:
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    env_val = os.environ.get("LOCEZOS_FLEET", "").strip()
    if env_val:
        return Path(env_val).expanduser().resolve()

    repo_resolved = REPO_ROOT.resolve()
    cwd = Path.cwd().resolve()
    for cand in (cwd, *cwd.parents):
        if cand != repo_resolved and is_fleet_dir(cand):
            return cand

    for cfg in FLEET_CONFIG_PATHS:
        if cfg.is_file():
            for raw in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw.strip()
                if line and not line.startswith("#"):
                    cand = Path(line).expanduser().resolve()
                    if cand.is_dir():
                        return cand
                    break
    return REPO_ROOT


def set_fleet_root(path: Path) -> None:
    global FLEET_ROOT
    FLEET_ROOT = path.resolve()


def is_split_fleet() -> bool:
    return FLEET_ROOT.resolve() != REPO_ROOT.resolve()


def fleet_repo_name() -> str:
    rn = FLEET_ROOT / "profiles" / "repo_name"
    if rn.is_file():
        name = rn.read_text(encoding="utf-8", errors="replace").strip()
        if name:
            return name
    return REPO_DST.name


def fleet_repo_dst() -> Path:
    return Path("/var/db/repos") / fleet_repo_name() if is_split_fleet() else REPO_DST


def rel_display(path: Path) -> str:
    for base in (FLEET_ROOT, REPO_ROOT):
        try:
            return str(path.relative_to(base))
        except ValueError:
            pass
    return str(path)

PORTAGE_DST = Path("/etc/portage")
WORLD_FILE = Path("/var/lib/portage/world")
KERNEL_LINK = Path("/usr/src/linux")
KERNEL_DOTCONFIG = KERNEL_LINK / ".config"
PROC_CONFIG_GZ = Path("/proc/config.gz")

PORTAGE_FILES = ("make.conf", "sets.conf", "smart-live-rebuild.conf")
PORTAGE_DIRS = (
    "binrepos.conf",
    "package.accept_keywords",
    "package.use",
    "package.mask",
    "package.env",
    "env",
)
PORTAGE_EXCLUDES = ("cross-*", "clang.conf")

INIT_PRESETS: dict[str, tuple[str, ...]] = {
    "vps": ("binpkg", "base", "tools", "hardening"),
    "server": ("binpkg", "base", "tools", "hardening", "containers"),
    "desktop": ("binpkg", "base", "tools", "dev", "desktop-plasma", "input", "media"),
    "minimal": ("binpkg", "base"),
}

BINHOST_MIRRORS: dict[str, tuple[str, str]] = {
    "official": (
        "https://distfiles.gentoo.org",
        "https://distfiles.gentoo.org",
    ),
    "ustc": (
        "https://mirrors.ustc.edu.cn/gentoo",
        "https://mirrors.ustc.edu.cn/gentoo https://mirrors.tuna.tsinghua.edu.cn/gentoo https://distfiles.gentoo.org",
    ),
    "tuna": (
        "https://mirrors.tuna.tsinghua.edu.cn/gentoo",
        "https://mirrors.tuna.tsinghua.edu.cn/gentoo https://mirrors.ustc.edu.cn/gentoo https://distfiles.gentoo.org",
    ),
}

REINSTALL_URLS: dict[str, str] = {
    "official": "https://raw.githubusercontent.com/bin456789/reinstall/main/reinstall.sh",
    "ustc": "https://cnb.cool/bin456789/reinstall/-/git/raw/main/reinstall.sh",
    "tuna": "https://cnb.cool/bin456789/reinstall/-/git/raw/main/reinstall.sh",
}
