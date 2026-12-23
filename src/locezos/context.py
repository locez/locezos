"""Immutable runtime Context, HostSpec, and typed Layer state dataclasses."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
import os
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
    def from_cli(cls, garden_arg: str | Path | None = None, *, prog: str | None = None, brand: str | None = None) -> Context:
        fw, rp = config.REPO_ROOT.resolve(), prog or config.PROG
        return cls(fw, config.resolve_garden_root(garden_arg, framework_root=fw), rp, brand or config.brand_for(rp))
    @cached_property
    def is_split_garden(self) -> bool:
        return self.garden_root.resolve() != self.framework_root.resolve()
    @cached_property
    def garden_repo_name(self) -> str:
        rn = self.garden_root / "profiles" / "repo_name"
        if rn.is_file() and (name := rn.read_text(encoding="utf-8", errors="replace").strip()):
            if not config.REPO_NAME_RE.match(name):
                raise ValueError(f"invalid repo_name {name!r} in {rn}")
            return name
        return self.repo_dst.name
    @property
    def reserved_repos(self) -> frozenset[str]:
        return frozenset({"DEFAULT", "gentoo", self.repo_dst.name, self.garden_repo_name})
    @property
    def garden_repo_dst(self) -> Path:
        if not self.is_split_garden:
            return self.repo_dst
        base, dst = Path("/var/db/repos"), (Path("/var/db/repos") / self.garden_repo_name).resolve()
        if not dst.is_relative_to(base.resolve()):
            raise ValueError(f"garden_repo_dst escapes {base}: {dst}")
        return dst
    @property
    def repo_roots(self) -> tuple[tuple[str, Path, bool], ...]:
        return ((self.repo_dst.name, self.framework_root, True), *(((self.garden_repo_name, self.garden_root, False),) if self.is_split_garden else ()))
    @cached_property
    def common_dirs(self) -> tuple[Path, ...]:
        gc = self.garden_root / "hosts" / "common"
        return (self.framework_root / "hosts" / "common", *([gc] if self.is_split_garden and gc.is_dir() else []))
    def provider_common_dirs(self, provider: str = "portage") -> tuple[Path, ...]:
        fw = self.framework_root / "providers" / provider / "common"
        gc = self.garden_root / "providers" / provider / "common"
        return (*([fw] if fw.is_dir() else []), *([gc] if self.is_split_garden and gc.is_dir() else []))
    def state_file(self, name: str) -> Path:
        if env_dir := os.environ.get("LOCEZOS_STATE_DIR", "").strip():
            return Path(env_dir).expanduser() / name
        if self.etc_manifest_path != Path("/var/lib/locezos/managed-etc.json"):
            return self.etc_manifest_path.parent / name
        if self.portage_dst != config.PORTAGE_DST:
            return self.portage_dst.parent / f".{name}"
        return Path("/var/lib/locezos") / name
    def rel_display(self, path: Path) -> str:
        for base in (self.garden_root, self.framework_root):
            try:
                return str(path.relative_to(base))
            except ValueError:
                pass
        return str(path)

@dataclass(frozen=True, slots=True)
class HostSpec:
    host: str
    host_dir: Path
    prof_dir: Path
    common_dirs: tuple[Path, ...]
    active_mixins: tuple[Path, ...] = ()
    provider_dirs: tuple[Path, ...] = ()
    provider: str = "portage"
@dataclass(frozen=True, slots=True)
class EtcChange:
    action: str
    dst: Path
    src: Path | None
    mode: int
    content: bytes | None = None
@dataclass(frozen=True, slots=True)
class ServiceStatus:
    unit: str
    is_user: bool
    want_disable: bool
    state: str
    is_ok: bool
    is_failed: bool
@dataclass(frozen=True, slots=True)
class EselectStatus:
    module: str
    current: str
    target: str
    is_ok: bool
@dataclass(frozen=True, slots=True)
class KernelStatus:
    state: str
    live_src: str | None
    live_text: str | None
    repo_text: str | None
