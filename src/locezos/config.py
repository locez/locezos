"""Shared paths, constants, presets, mirrors, and garden resolution for LocezOS."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

VERSION = "0.1.0"
PACKAGE_ROOT = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_ROOT.parent.parent
TEMPLATES_DIR = PACKAGE_ROOT / "templates"
SCRIPTS_DIR = PACKAGE_ROOT / "scripts"
LAYER_NAMES = ("portage", "etc", "services", "eselect", "kernel")
VALID_TIERS = ("core", "desktop", "extra", "garden")
VALID_ARCHES = ("amd64", "arm64")

REPO_DST = Path("/var/db/repos/locezos")
GARDEN_CONFIG_PATHS = (
    Path.home() / ".config" / "locezos" / "garden",
    Path("/etc/locezos/garden"),
)

PROG = Path(sys.argv[0]).name or "locezos"
BRAND = "LocezOS" if PROG == "locezos" else PROG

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
DISTRO_OVERLAYS = ("locez",)

HOST_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
REPO_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
ATOM_RE = re.compile(
    r"^-?(?:[<>=~]+)?[A-Za-z0-9_+-]+/[A-Za-z0-9_+.-]+(?::[A-Za-z0-9_.+-]+)?(?:::[A-Za-z0-9_-]+)?$"
)
USE_FLAG_RE = re.compile(r"^-?[A-Za-z0-9][A-Za-z0-9_@+.-]*$")
CFG_PROTECT_RE = re.compile(r"^\._cfg\d{4}_")


def validate_port_spec(token: str) -> bool:
    """Validate a single TCP/UDP port ('443') or inclusive range ('61001-61999')."""
    if "-" in token:
        parts = token.split("-", 1)
        if not (parts[0].isdigit() and parts[1].isdigit()):
            return False
        lo, hi = int(parts[0]), int(parts[1])
        return 1 <= lo <= hi <= 65535
    return token.isdigit() and 1 <= int(token) <= 65535

INIT_PRESETS: dict[str, tuple[str, ...]] = {
    "server": ("binpkg", "base", "tools", "hardening", "tsshd"),
    "desktop": ("binpkg", "base", "tools", "dev", "desktop-plasma", "media"),
    "minimal": ("binpkg", "base"),
}

PRESET_SUMMARIES: dict[str, str] = {
    "server": "VPS & headless servers: signed binpkg, modern CLI, hardening, tsshd & BBR",
    "desktop": "KDE Plasma Wayland workstation: PipeWire, crisp fontconfig, dev & media",
    "minimal": "Minimal Gentoo foundation: signed binpkg + core shell essentials",
}

# (binhost_base, gentoo_mirrors, gentoo_git_sync_uri)
BINHOST_MIRRORS: dict[str, tuple[str, str, str]] = {
    "official": (
        "https://distfiles.gentoo.org",
        "https://distfiles.gentoo.org",
        "https://github.com/gentoo-mirror/gentoo.git",
    ),
    "ustc": (
        "https://mirrors.ustc.edu.cn/gentoo",
        "https://mirrors.ustc.edu.cn/gentoo https://mirrors.tuna.tsinghua.edu.cn/gentoo https://distfiles.gentoo.org",
        "https://mirrors.ustc.edu.cn/gentoo.git",
    ),
    "tuna": (
        "https://mirrors.tuna.tsinghua.edu.cn/gentoo",
        "https://mirrors.tuna.tsinghua.edu.cn/gentoo https://mirrors.ustc.edu.cn/gentoo https://distfiles.gentoo.org",
        "https://mirrors.tuna.tsinghua.edu.cn/git/gentoo-portage.git",
    ),
}

REINSTALL_URLS: dict[str, str] = {
    "official": "https://raw.githubusercontent.com/bin456789/reinstall/main/reinstall.sh",
    "ustc": "https://cnb.cool/bin456789/reinstall/-/git/raw/main/reinstall.sh",
    "tuna": "https://cnb.cool/bin456789/reinstall/-/git/raw/main/reinstall.sh",
}


def locezos_version(repo_root: Path | None = None) -> str:
    root = (repo_root or REPO_ROOT).resolve()
    if (root / ".git").exists() and shutil.which("git"):
        cp = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            check=False,
            capture_output=True,
            text=True,
        )
        sha = cp.stdout.strip()
        if cp.returncode == 0 and sha:
            return f"{VERSION} ({sha})"
    return VERSION


def is_garden_dir(path: Path) -> bool:
    return (path / "hosts").is_dir() and (path / "profiles" / "repo_name").is_file()


def resolve_garden_root(
    explicit: str | Path | None = None,
    *,
    framework_root: Path | None = None,
    config_paths: tuple[Path, ...] | None = None,
) -> Path:
    fw = (framework_root or REPO_ROOT).resolve()
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    env_val = os.environ.get("LOCEZOS_GARDEN", "").strip()
    if env_val:
        return Path(env_val).expanduser().resolve()

    cwd = Path.cwd().resolve()
    for cand in (cwd, *cwd.parents):
        if cand != fw and is_garden_dir(cand):
            return cand

    for cfg in (config_paths if config_paths is not None else GARDEN_CONFIG_PATHS):
        if cfg.is_file():
            for raw in cfg.read_text(encoding="utf-8", errors="replace").splitlines():
                line = raw.strip()
                if line and not line.startswith("#"):
                    cand = Path(line).expanduser().resolve()
                    if cand.is_dir():
                        return cand
                    break
    return fw
