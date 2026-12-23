"""Cordis-inspired spatiotemporal microkernel: revertible effects, fibers, seams & ledger."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import heapq
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any, Callable, ClassVar, Protocol, runtime_checkable

from . import config, system
from .context import Context

DEFAULT_EFFECTS_LEDGER = Path("/var/lib/locezos/effects.json")
_EFFECT_PREFIX_RE = re.compile(r"^[a-z][a-z0-9_-]*\Z")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class EffectCollisionError(ValueError):
    """Raised when two fibers emit conflicting effects targeting the same key."""

    def __init__(self, key: str, first_fiber: str, second_fiber: str, message: str | None = None) -> None:
        self.key, self.first_fiber, self.second_fiber = key, first_fiber, second_fiber
        super().__init__(message or f"effect collision on {key!r}: owned by fiber {first_fiber!r}, conflicting with {second_fiber!r}")


@dataclass(frozen=True, slots=True)
class FileEffect:
    path: Path; root: Path; rel: str; payload: bytes; mode: int; fiber_id: str
    validator: str | None = None; hook_tag: str | None = None; protect: bool = False
    kind: ClassVar[str] = "file"
    @property
    def key(self) -> str: return f"file:{self.path.as_posix()}"


@dataclass(frozen=True, slots=True)
class BlockEffect:
    path: Path; marker: str; lines: tuple[str, ...]; fiber_id: str; mode: int = 0o600
    kind: ClassVar[str] = "block"
    @property
    def key(self) -> str: return f"block:{self.path.as_posix()}#{self.marker}"


@dataclass(frozen=True, slots=True)
class UnitEffect:
    unit: str; scope: str; action: str; fiber_id: str; remote_safe: bool = False
    kind: ClassVar[str] = "unit"
    @property
    def key(self) -> str: return f"unit:{self.scope}:{self.unit}"


@dataclass(frozen=True, slots=True)
class SecretEffect:
    dst: Path; ciphertext: Path | None; fiber_id: str; mode: int = 0o400
    kind: ClassVar[str] = "secret"
    @property
    def key(self) -> str: return f"secret:{self.dst.as_posix()}"


@dataclass(frozen=True, slots=True)
class TreeSyncEffect:
    label: str; dst: Path; src_dirs: tuple[Path, ...]; fiber_id: str
    excludes: tuple[str, ...] = (); delete: bool = True
    kind: ClassVar[str] = "tree"
    @property
    def key(self) -> str: return f"tree:{self.dst.as_posix()}"


Effect = FileEffect | BlockEffect | UnitEffect | SecretEffect | TreeSyncEffect


@dataclass(frozen=True, slots=True)
class FiberSpec:
    name: str
    provides: tuple[str, ...] = ()
    inject: tuple[str, ...] = ()
    optional: tuple[str, ...] = ()
    setup: Callable[[FiberScope], None] | None = None


class FiberScope:
    """Scoped capability handle passed into a fiber's setup callback."""

    __slots__ = ("_spec", "_services", "_service_owners", "_effects", "_effect_owners")

    def __init__(self, spec: FiberSpec, services: dict[str, Any], service_owners: dict[str, str], effects: dict[str, Effect], effect_owners: dict[str, str]) -> None:
        self._spec, self._services, self._service_owners = spec, services, service_owners
        self._effects, self._effect_owners = effects, effect_owners

    @property
    def name(self) -> str: return self._spec.name

    def provide(self, name: str, service: Any) -> None:
        if (prev := self._service_owners.get(name)) is not None and prev != self._spec.name:
            raise ValueError(f"duplicate service provider for {name!r}: {prev!r} and {self._spec.name!r}")
        self._services[name], self._service_owners[name] = service, self._spec.name

    def service(self, name: str) -> Any:
        if name in self._spec.inject:
            return self._services[name]
        if name in self._spec.optional:
            return self._services.get(name)
        raise KeyError(f"fiber {self._spec.name!r} did not declare coeffect {name!r} in inject or optional")

    def emit(self, effect: Effect) -> None:
        owner = effect.fiber_id or self._spec.name
        if (prev := self._effects.get(effect.key)) is not None:
            prev_owner = prev.fiber_id or self._effect_owners[effect.key]
            if self._effect_owners[effect.key] != self._spec.name or prev_owner != owner or prev != effect:
                raise EffectCollisionError(effect.key, prev_owner, owner)
            return
        self._effects[effect.key], self._effect_owners[effect.key] = effect, self._spec.name


class FiberContext:
    """Deterministic, order-independent fiber dependency resolver and effect collector."""

    def __init__(self) -> None:
        self._specs: dict[str, FiberSpec] = {}
        self._external_services: dict[str, Any] = {}
        self._services: dict[str, Any] = {}
        self._effects: dict[str, Effect] = {}
        self._active: tuple[str, ...] = ()
        self._inactive: dict[str, tuple[str, ...]] = {}

    def provide(self, name: str, service: Any) -> None:
        self._external_services[name] = service

    def register(self, spec: FiberSpec) -> None:
        if not spec.name:
            raise ValueError("fiber name must be non-empty")
        if spec.name in self._specs:
            raise ValueError(f"duplicate fiber name: {spec.name!r}")
        self._specs[spec.name] = spec

    def resolve(self) -> tuple[str, ...]:
        provider_of: dict[str, str] = {}
        for name in sorted(self._specs):
            for svc in dict.fromkeys(self._specs[name].provides):
                if svc in provider_of or svc in self._external_services:
                    raise ValueError(f"duplicate service provider for {svc!r}: {provider_of.get(svc, '<external>')!r} and {name!r}")
                provider_of[svc] = name
        adj: dict[str, set[str]] = {n: set() for n in self._specs}
        indeg: dict[str, int] = {n: 0 for n in self._specs}
        for name, spec in self._specs.items():
            for dep in dict.fromkeys((*spec.inject, *spec.optional)):
                if (prov := provider_of.get(dep)) is None:
                    continue
                if prov == name:
                    raise ValueError(f"cyclic fiber dependency: {name!r} depends on its own service {dep!r}")
                if name not in adj[prov]:
                    adj[prov].add(name)
                    indeg[name] += 1
        heap, ordered = [n for n, d in indeg.items() if d == 0], []
        heapq.heapify(heap)
        while heap:
            ordered.append(cur := heapq.heappop(heap))
            for nxt in sorted(adj[cur]):
                indeg[nxt] -= 1
                if indeg[nxt] == 0:
                    heapq.heappush(heap, nxt)
        if len(ordered) != len(self._specs):
            raise ValueError(f"cyclic fiber dependency involving: {', '.join(sorted(n for n, d in indeg.items() if d > 0))}")
        services, service_owners = dict(self._external_services), {k: "<external>" for k in self._external_services}
        effects, effect_owners, active, inactive = {}, {}, [], {}
        for name in ordered:
            spec = self._specs[name]
            if missing := tuple(dict.fromkeys(s for s in spec.inject if s not in services)):
                inactive[name] = missing
                continue
            scope = FiberScope(spec, services, service_owners, effects, effect_owners)
            if spec.setup is not None:
                spec.setup(scope)
            else:
                for svc in spec.provides:
                    scope.provide(svc, True)
            active.append(name)
        self._services, self._effects, self._active, self._inactive = services, effects, tuple(active), inactive
        return self._active

    def service(self, name: str) -> Any: return self._services.get(name)
    def active_fibers(self) -> tuple[str, ...]: return self._active
    def inactive_fibers(self) -> dict[str, tuple[str, ...]]: return dict(self._inactive)
    def effects(self, kind: str | None = None) -> list[Effect]:
        items = self._effects.values() if kind is None else (e for e in self._effects.values() if e.kind == kind)
        return sorted(items, key=lambda e: (e.kind, e.key))


@runtime_checkable
class FhsSeam(Protocol):
    def put_file(self, path: Path, payload: bytes, mode: int = 0o644, *, fiber_id: str = "", validator: str | None = None, hook_tag: str | None = None, protect: bool = False) -> FileEffect: ...
    def put_block(self, path: Path, marker: str, lines: tuple[str, ...], *, fiber_id: str = "", mode: int = 0o600) -> BlockEffect: ...

@runtime_checkable
class PackageSeam(Protocol):
    @property
    def name(self) -> str: ...
    def compile_effects(self, ctx: Context, spec: Any) -> list[Effect]: ...
    def plan(self, ctx: Context, spec: Any) -> list[str]: ...
    def apply(self, ctx: Context, spec: Any, *, dry_run: bool = False) -> bool: ...
    def weave(self, ctx: Context, spec: Any, scope: str = "profile", *, sync: bool = False, dry_run: bool = False) -> None: ...
    def prune(self, ctx: Context, spec: Any, *, dry_run: bool = False) -> None: ...

@runtime_checkable
class InitSeam(Protocol):
    @property
    def name(self) -> str: ...
    def enable(self, unit: str, *, scope: str = "system", fiber_id: str = "") -> UnitEffect: ...
    def disable(self, unit: str, *, scope: str = "system", fiber_id: str = "", remote_safe: bool = False) -> UnitEffect: ...

@runtime_checkable
class FirewallSeam(Protocol):
    @property
    def name(self) -> str: ...
    def open_port(self, proto: str, port: str, source: str) -> None: ...


@dataclass(frozen=True, slots=True)
class FileOp:
    action: str; rel: str; dst: Path; payload: bytes | None; mode: int
    src: Path | None = None; validator: str | None = None


def _is_canonical_effect_key(key: object) -> bool:
    if not isinstance(key, str) or ":" not in key or "\\" in key or any(ord(c) < 0x20 or ord(c) == 0x7F for c in key):
        return False
    prefix, rest = key.split(":", 1)
    if not _EFFECT_PREFIX_RE.match(prefix) or not rest:
        return False
    if prefix in ("file", "block", "secret", "tree"):
        if prefix == "block":
            if "#" not in rest or not (bp := rest.split("#", 1))[1]:
                return False
            path_part = bp[0]
        else:
            path_part = rest
        if not path_part.startswith("/") or "//" in path_part or path_part.endswith("/"):
            return False
        segs = path_part.split("/")[1:]
        return bool(segs) and all(p not in ("", ".", "..") for p in segs)
    return ".." not in rest.split("/")


def _sanitize_ledger_entries(raw: object, order: list[str] | None = None) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        return {}
    ordered = [*(k for k in (order or ()) if isinstance(k, str) and k in raw), *(k for k in raw if k not in (order or ()))]
    clean: dict[str, dict[str, Any]] = {}
    for k in ordered:
        v = raw.get(k)
        if not _is_canonical_effect_key(k) or not isinstance(v, dict):
            continue
        if "rel" in v and not system.is_canonical_rel(v["rel"]):
            continue
        if "path" in v and (not isinstance(vp := v["path"], str) or not vp.startswith("/") or "\\" in vp or "\x00" in vp or ".." in Path(vp).parts):
            continue
        clean[k] = dict(v)
    return clean


def resolve_ledger_path(ctx: Context | None = None, ledger_path: Path | str | None = None) -> Path:
    if ledger_path is not None:
        return Path(ledger_path).expanduser()
    if env_dir := os.environ.get("LOCEZOS_STATE_DIR", "").strip():
        return Path(env_dir).expanduser() / "effects.json"
    if ctx is not None and ctx.etc_manifest_path != Path("/var/lib/locezos/managed-etc.json"):
        return ctx.etc_manifest_path.parent / "effects.json"
    if ctx is not None and ctx.portage_dst != config.PORTAGE_DST:
        return ctx.portage_dst.parent / ".effects.json"
    return DEFAULT_EFFECTS_LEDGER


def load_ledger(path: Path) -> dict[str, dict[str, Any]]:
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    if "effects" in raw or "version" in raw:
        if raw.get("version", 1) != 1 or not isinstance(raw.get("effects"), dict):
            return {}
        raw_ord = raw.get("order")
        return _sanitize_ledger_entries(raw["effects"], [k for k in raw_ord if isinstance(k, str)] if isinstance(raw_ord, list) else None)
    return _sanitize_ledger_entries(raw)


def save_ledger(path: Path, data: dict[str, dict[str, Any]], *, sudo: bool | None = None) -> None:
    clean = _sanitize_ledger_entries(data)
    doc = {"version": 1, "order": list(clean.keys()), "effects": clean}
    system.atomic_write_bytes(path, (json.dumps(doc, indent=2) + "\n").encode("utf-8"), 0o644, sudo=sudo)


def reconcile_effect_ledger(ledger_path: Path, active_keys: dict[str, dict[str, Any]], *, dry_run: bool = False, sudo: bool | None = None) -> tuple[list[str], list[str]]:
    """Record active effect keys and compute orphan keys to revert in LIFO order."""
    old, clean_active = load_ledger(ledger_path), _sanitize_ledger_entries(active_keys)
    changed = [k for k, meta in clean_active.items() if old.get(k) != meta]
    orphans = [k for k in reversed(list(old.keys())) if k not in clean_active]
    next_ledger: dict[str, dict[str, Any]] = {k: clean_active[k] for k in old if k in clean_active}
    for k, meta in clean_active.items():
        next_ledger.setdefault(k, meta)
    if not dry_run and (next_ledger != old or list(next_ledger) != list(old) or (not ledger_path.is_file() and bool(next_ledger))):
        save_ledger(ledger_path, next_ledger, sudo=sudo)
    return changed, orphans


def _safe_under(path: Path, root_res: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root_res)
    except OSError:
        return False


def plan_file_tree(
    root: Path,
    desired: dict[str, tuple[bytes, int, Path | None, str | None]],
    tracked: dict[str, str],
    *,
    protect_names: frozenset[str] = frozenset(),
) -> tuple[list[FileOp], dict[str, str]]:
    """Plan deterministic SHA-256 add/update/prune/conflict operations under a single FHS root."""
    root_res, ops, wanted_hashes, wanted_rels, kept_modified = root.resolve(), [], {}, set(), {}
    for rstr in sorted(desired):
        if not system.is_canonical_rel(rstr):
            continue
        dst = root / rstr
        if not _safe_under(dst.parent, root_res) or (dst.exists() and not dst.is_symlink() and not _safe_under(dst, root_res)):
            continue
        payload, mode, src, validator = desired[rstr]
        wanted_rels.add(rstr)
        if dst.is_dir() and not dst.is_symlink():
            ops.append(FileOp("CONFLICT_DIR", rstr, dst, payload, mode, src, validator))
            continue
        if Path(rstr).name not in protect_names:
            wanted_hashes[rstr] = sha256_bytes(payload)
        if not dst.exists() and not dst.is_symlink():
            ops.append(FileOp("NEW", rstr, dst, payload, mode, src, validator))
        elif dst.is_symlink() or not dst.is_file():
            ops.append(FileOp("UPDATE", rstr, dst, payload, mode, src, validator))
        else:
            try:
                changed = dst.read_bytes() != payload or system.current_mode(dst) != mode
            except OSError:
                changed = True
            if changed:
                ops.append(FileOp("UPDATE", rstr, dst, payload, mode, src, validator))

    for rstr, rhash in sorted(tracked.items()):
        if not system.is_canonical_rel(rstr) or rstr in wanted_rels or Path(rstr).name in protect_names:
            continue
        dst = root / rstr
        if not _safe_under(dst.parent, root_res):
            continue
        if dst.is_symlink():
            if not rhash.startswith("symlink:"):
                continue
            try:
                same = f"symlink:{os.readlink(dst)}" == rhash
            except OSError:
                continue
        elif dst.is_file() and _safe_under(dst, root_res):
            try:
                same = sha256_bytes(dst.read_bytes()) == rhash
            except OSError:
                continue
        else:
            continue
        ops.append(FileOp("PRUNE" if same else "KEEP_MODIFIED", rstr, dst, None, 0))
        if not same:
            kept_modified[rstr] = rhash
    return ops, {**wanted_hashes, **kept_modified}


def prune_empty_dirs(path: Path, stop_root: Path, *, sudo: bool = False) -> None:
    """Remove empty parent subdirectories stopping strictly below stop_root."""
    stop_res = stop_root.resolve()
    cur = path.parent if (not path.exists() and not path.is_symlink()) else path
    while not cur.is_symlink() and cur.is_dir() and _safe_under(cur, stop_res):
        try:
            if cur.resolve() == stop_res:
                break
            with os.scandir(cur) as it:
                if next(it, None) is not None:
                    break
        except OSError:
            break
        if sudo and os.geteuid() != 0:
            if system.run(["rmdir", str(cur)], sudo=True, check=False).returncode != 0:
                break
        else:
            try:
                cur.rmdir()
            except OSError:
                break
        cur = cur.parent


def validate_sudoers_bytes(dst: Path, tmp_path: str) -> None:
    """Validate staged sudoers content with visudo -cf before installation."""
    visudo = shutil.which("visudo") or next((p for p in ("/usr/sbin/visudo", "/sbin/visudo") if Path(p).is_file()), None)
    if not visudo:
        raise RuntimeError(f"visudo not found; refusing to install unvalidated sudoers file {dst}")
    if (cp := system.run([visudo, "-cf", tmp_path], check=False, capture=True)).returncode != 0:
        raise ValueError(f"visudo validation failed for {dst}: {' | '.join((cp.stderr or cp.stdout).strip().splitlines()[:2])}")


def _ensure_parent_dirs(parent: Path, mode: int = 0o755) -> None:
    missing: list[Path] = []
    cur = parent
    while not cur.exists() and cur != cur.parent:
        missing.append(cur)
        cur = cur.parent
    for d in reversed(missing):
        d.mkdir(mode=mode, exist_ok=True)
        os.chmod(d, mode)


def install_file_bytes(dst: Path, data: bytes, mode: int, *, sudo: bool = True, validator: str | None = None) -> None:
    """Atomically stage, optionally validate, and install file bytes with exact mode."""
    if not sudo:
        _ensure_parent_dirs(dst.parent, 0o755)
    fd, tmp = tempfile.mkstemp(dir=None if sudo else str(dst.parent), prefix=f".{dst.name}.tmp.")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if validator == "visudo":
            validate_sudoers_bytes(dst, tmp)
        elif validator is not None:
            raise ValueError(f"unknown file validator: {validator!r}")
        if sudo:
            system.run(["install", "-DT", "-m", f"{mode:o}", "-o", "root", "-g", "root", tmp, str(dst)], sudo=True)
        else:
            os.chmod(tmp, mode)
            os.replace(tmp, dst)
    finally:
        Path(tmp).unlink(missing_ok=True)
