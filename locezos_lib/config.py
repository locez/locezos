"""Shared paths, constants, and preset definitions for LocezOS."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
REPO_DST = Path("/var/db/repos/locezos")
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
