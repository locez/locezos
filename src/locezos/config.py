"""Shared paths, constants, regexes, presets, mirrors, and garden resolution."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

VERSION = "0.1.0"
PACKAGE_ROOT = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_ROOT.parent.parent
TEMPLATES_DIR, SCRIPTS_DIR = PACKAGE_ROOT / "templates", PACKAGE_ROOT / "scripts"
VALID_TIERS, VALID_ARCHES = ("core", "desktop", "extra", "garden"), ("amd64", "arm64")
VALID_PROVIDERS: tuple[str, ...] = ("portage", "pacman")
BASE_PROFILE: dict[str, str] = {"amd64": "gentoo:default/linux/amd64/23.0/systemd", "arm64": "gentoo:default/linux/arm64/23.0/systemd"}
REPO_DST, PORTAGE_DST = Path("/var/db/repos/locezos"), Path("/etc/portage")
ALLOWED_FHS_ROOTS: tuple[str, ...] = ("/etc", "/boot/loader", "/usr/local")
GARDEN_CONFIG_PATHS = (Path.home() / ".config" / "locezos" / "garden", Path("/etc/locezos/garden"))
WORLD_FILE, KERNEL_LINK = Path("/var/lib/portage/world"), Path("/usr/src/linux")
KERNEL_DOTCONFIG, PROC_CONFIG_GZ = KERNEL_LINK / ".config", Path("/proc/config.gz")
PORTAGE_FILES = ("make.conf", "sets.conf", "smart-live-rebuild.conf")
PORTAGE_DIRS = ("binrepos.conf", "package.accept_keywords", "package.use", "package.mask", "package.env", "env")
PORTAGE_EXCLUDES, DISTRO_OVERLAYS = ("cross-*", "clang.conf"), ("locez",)
HOST_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
REPO_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
CMD_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
ATOM_RE = re.compile(r"^-?(?:[<>=~]+)?[A-Za-z0-9_+-]+/[A-Za-z0-9_+][A-Za-z0-9_+.-]*(?::[A-Za-z0-9_.+-]+)?(?:::[A-Za-z0-9_-]+)?\Z")
PACMAN_PKG_RE = re.compile(r"^[a-z0-9@._+][a-z0-9@._+-]{0,127}\Z")
USE_FLAG_RE = re.compile(r"^-?[A-Za-z0-9][A-Za-z0-9_@+.-]*\Z")
CFG_PROTECT_RE = re.compile(r"^\._cfg\d{4}_")
PACNEW_SUFFIXES: tuple[str, ...] = (".pacnew", ".pacsave")

def brand_for(prog: str) -> str:
    return "LocezOS" if prog == "locezos" else prog

PROG = Path(sys.argv[0]).name or "locezos"
BRAND = brand_for(PROG)
_OFF, _USTC, _TUNA = "https://distfiles.gentoo.org", "https://mirrors.ustc.edu.cn/gentoo", "https://mirrors.tuna.tsinghua.edu.cn/gentoo"
BINHOST_MIRRORS: dict[str, tuple[str, str, str]] = {
    "official": (_OFF, _OFF, "https://github.com/gentoo-mirror/gentoo.git"),
    "ustc": (_USTC, f"{_USTC} {_TUNA} {_OFF}", "https://mirrors.ustc.edu.cn/gentoo.git"),
    "tuna": (_TUNA, f"{_TUNA} {_USTC} {_OFF}", "https://mirrors.tuna.tsinghua.edu.cn/git/gentoo-portage.git"),
}
_CNB = "https://cnb.cool/bin456789/reinstall/-/git/raw/main/reinstall.sh"
REINSTALL_URLS: dict[str, str] = {"official": "https://raw.githubusercontent.com/bin456789/reinstall/main/reinstall.sh", "ustc": _CNB, "tuna": _CNB}

def validate_port_spec(token: str) -> bool:
    if not isinstance(token, str) or not token or not token.isascii():
        return False
    parts = token.split("-", 1) if "-" in token else [token]
    return all(p.isdigit() and 1 <= int(p) <= 65535 for p in parts) and (len(parts) == 1 or int(parts[0]) <= int(parts[1]))
def read_entries(path: Path) -> list[str]:
    return [s for raw in path.read_text(encoding="utf-8", errors="replace").splitlines() if (s := raw.strip()) and not s.startswith("#")] if path.is_file() else []
def _has_unified_host_table(host_dir: Path) -> bool:
    ht = host_dir / "host.toml"
    if not ht.is_file():
        return False
    import tomllib
    try:
        return isinstance(tomllib.loads(ht.read_text(encoding="utf-8")).get("host"), dict)
    except (OSError, tomllib.TOMLDecodeError):
        return False
def list_hosts(garden_root: Path) -> list[str]:
    found: set[str] = set()
    try:
        for e in os.scandir(garden_root / "profiles" / "hosts"):
            if e.name != "common" and e.is_dir() and HOST_NAME_RE.match(e.name):
                found.add(e.name)
    except OSError:
        pass
    try:
        for e in os.scandir(garden_root / "hosts"):
            if e.name != "common" and e.is_dir() and HOST_NAME_RE.match(e.name):
                if e.name in found or _has_unified_host_table(Path(e.path)):
                    found.add(e.name)
    except OSError:
        pass
    return sorted(found)
def load_presets(framework_root: Path | None = None, garden_root: Path | None = None) -> tuple[dict[str, tuple[str, ...]], dict[str, str]]:
    import tomllib
    fw = (framework_root or REPO_ROOT).resolve()
    presets, summaries = {}, {}
    for root in (fw, *([garden_root.resolve()] if garden_root and garden_root.resolve() != fw else [])):
        if (pf := root / "profiles" / "presets.toml").is_file():
            try:
                data = tomllib.loads(pf.read_text(encoding="utf-8"))
            except (OSError, tomllib.TOMLDecodeError) as exc:
                raise ValueError(f"{pf}: invalid presets.toml ({exc})") from exc
            for name, cfg in data.items():
                if isinstance(cfg, dict) and isinstance(cfg.get("mixins"), list):
                    presets[name], summaries[name] = tuple(str(m) for m in cfg["mixins"]), str(cfg.get("summary", ""))
    return presets, summaries
def __getattr__(name: str):
    if name in ("INIT_PRESETS", "PRESET_SUMMARIES"):
        globals()["INIT_PRESETS"], globals()["PRESET_SUMMARIES"] = load_presets()
        return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
def _read_strip(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip() if path.is_file() else ""
    except OSError:
        return ""
def locezos_version(repo_root: Path | None = None) -> str:
    root = (repo_root or REPO_ROOT).resolve()
    dot_git = root / ".git"
    gd = cd = dot_git if dot_git.is_dir() else None
    if gd is None and (txt := _read_strip(dot_git)).startswith("gitdir:"):
        gd = Path(txt[7:].strip())
        gd = gd if gd.is_absolute() else (root / gd).resolve()
        cd = (gd / cdir).resolve() if (cdir := _read_strip(gd / "commondir")) else gd
    if gd and cd and (head := _read_strip(gd / "HEAD")):
        if not head.startswith("ref:") and len(head) >= 7:
            return f"{VERSION} ({head[:7]})"
        if head.startswith("ref:"):
            ref = head[4:].strip()
            if sha := next((s for b in (gd, cd) if (s := _read_strip(b / ref))), ""):
                return f"{VERSION} ({sha[:7]})"
            for ln in _read_strip(cd / "packed-refs").splitlines():
                if not ln.startswith(("#", "^")) and " " in ln and ln.split(" ", 1)[1].strip() == ref:
                    return f"{VERSION} ({ln.split(' ', 1)[0][:7]})"
    return VERSION
def is_garden_dir(path: Path) -> bool:
    return (path / "hosts").is_dir() and (path / "profiles" / "repo_name").is_file()
def resolve_garden_root(explicit: str | Path | None = None, *, framework_root: Path | None = None, config_paths: tuple[Path, ...] | None = None) -> Path:
    fw = (framework_root or REPO_ROOT).resolve()
    if explicit is not None:
        return Path(explicit).expanduser().resolve()
    if env_val := os.environ.get("LOCEZOS_GARDEN", "").strip():
        return Path(env_val).expanduser().resolve()
    cwd = Path.cwd().resolve()
    if found := next((c for c in (cwd, *cwd.parents) if c != fw and is_garden_dir(c)), None):
        return found
    for cfg in (GARDEN_CONFIG_PATHS if config_paths is None else config_paths):
        if (entries := read_entries(cfg)) and (cand := Path(entries[0]).expanduser().resolve()).is_dir():
            return cand
    return fw
