"""Immutable runtime Context, HostSpec, and typed Layer state dataclasses."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import config


@dataclass(frozen=True)
class Context:
    framework_root: Path
    garden_root: Path
    prog: str = config.PROG
    brand: str = config.BRAND
    portage_dst: Path = config.PORTAGE_DST
    repo_dst: Path = config.REPO_DST
    world_file: Path = config.WORLD_FILE
    kernel_link: Path = config.KERNEL_LINK
    kernel_dotconfig: Path = config.KERNEL_DOTCONFIG
    proc_config_gz: Path = config.PROC_CONFIG_GZ
    etc_manifest_path: Path = Path("/var/lib/locezos/managed-etc.json")

    @classmethod
    def from_cli(
        cls,
        garden_arg: str | Path | None = None,
        *,
        prog: str | None = None,
        brand: str | None = None,
    ) -> Context:
        fw = config.REPO_ROOT.resolve()
        garden = config.resolve_garden_root(garden_arg, framework_root=fw)
        resolved_prog = prog or config.PROG
        resolved_brand = brand or ("LocezOS" if resolved_prog == "locezos" else resolved_prog)
        return cls(
            framework_root=fw,
            garden_root=garden,
            prog=resolved_prog,
            brand=resolved_brand,
        )

    @property
    def reserved_repos(self) -> frozenset[str]:
        return frozenset({"DEFAULT", "gentoo", self.repo_dst.name, self.garden_repo_name})

    @property
    def is_split_garden(self) -> bool:
        return self.garden_root.resolve() != self.framework_root.resolve()

    @property
    def garden_repo_name(self) -> str:
        rn = self.garden_root / "profiles" / "repo_name"
        if rn.is_file():
            name = rn.read_text(encoding="utf-8", errors="replace").strip()
            if name:
                return name
        return self.repo_dst.name

    @property
    def garden_repo_dst(self) -> Path:
        return Path("/var/db/repos") / self.garden_repo_name if self.is_split_garden else self.repo_dst

    @property
    def common_dirs(self) -> tuple[Path, ...]:
        dirs = [self.framework_root / "hosts" / "common"]
        if self.is_split_garden:
            gc = self.garden_root / "hosts" / "common"
            if gc.is_dir():
                dirs.append(gc)
        return tuple(dirs)

    def rel_display(self, path: Path) -> str:
        for base in (self.garden_root, self.framework_root):
            try:
                return str(path.relative_to(base))
            except ValueError:
                pass
        return str(path)


@dataclass(frozen=True)
class HostSpec:
    host: str
    host_dir: Path
    prof_dir: Path
    common_dirs: tuple[Path, ...]
    active_mixins: tuple[Path, ...] = ()


@dataclass(frozen=True)
class EtcChange:
    action: str  # "NEW" | "UPDATE" | "PRUNE" | "KEEP_MODIFIED"
    dst: Path
    src: Path | None
    mode: int
    content: bytes | None = None


@dataclass(frozen=True)
class ServiceStatus:
    unit: str
    is_user: bool
    want_disable: bool
    state: str
    is_ok: bool
    is_failed: bool


@dataclass(frozen=True)
class EselectStatus:
    module: str
    current: str
    target: str
    is_ok: bool


@dataclass(frozen=True)
class KernelStatus:
    state: str  # "NONE" | "SEED" | "NO_LIVE" | "OK" | "DIFF"
    live_src: str | None
    live_text: str | None
    repo_text: str | None
