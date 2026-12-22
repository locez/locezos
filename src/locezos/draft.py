"""Pure-Python transactional host draft model used by Mix Studio (`locezos mix ui`)."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field

from . import mix, mix_ui, mixins as mixin_lib, system
from .context import Context, HostSpec


@dataclass
class HostDraft:
    host: str
    host_arch: str
    # Initial immutable baseline
    orig_mixins: list[str]
    orig_added: set[str]
    orig_excluded: set[str]
    orig_use: dict[str, list[str]]
    orig_services: dict[str, bool]
    orig_overlays: dict[str, tuple[str, str]]
    # Live mutable working draft
    mixins: list[str] = field(default_factory=list)
    added: set[str] = field(default_factory=set)
    excluded: set[str] = field(default_factory=set)
    use_rules: dict[str, list[str]] = field(default_factory=dict)
    services: dict[str, bool] = field(default_factory=dict)
    overlays: dict[str, tuple[str, str]] = field(default_factory=dict)
    # Auxiliary metadata for newly added items
    picked_from: dict[str, str] = field(default_factory=dict)
    overlay_pkg_kw: dict[str, str] = field(default_factory=dict)
    # Lookup caches
    mixin_pkgs: dict[str, list[str]] = field(default_factory=dict)
    mixin_services_map: dict[str, list[tuple[str, bool]]] = field(default_factory=dict)
    common_overlays: set[str] = field(default_factory=set)

    @classmethod
    def load(cls, ctx: Context, spec: HostSpec) -> HostDraft:
        host_arch = mix.detect_host_arch(ctx, spec)
        orig_mixins = [
            line.split("mixins/", 1)[1]
            for line in system.read_entries(spec.prof_dir / "parent")
            if "mixins/" in line
        ]
        _, atoms = mix._read_packages_file(spec.prof_dir / "packages")
        orig_added = {a for a in atoms if not a.startswith("-")}
        orig_excluded = {a[1:] for a in atoms if a.startswith("-")}

        orig_use: dict[str, list[str]] = {}
        use_path = spec.prof_dir / "package.use"
        if use_path.is_dir():
            use_path = use_path / "90-host-mix"
        if use_path.is_file():
            for line in system.read_entries(use_path):
                parts = line.split()
                if len(parts) >= 2:
                    orig_use[parts[0]] = parts[1:]

        orig_services: dict[str, bool] = {}
        for entry in system.read_entries(spec.host_dir / "services"):
            want_dis = entry.startswith("-")
            orig_services[entry[1:] if want_dis else entry] = want_dis

        reserved = {"DEFAULT", "gentoo", ctx.repo_dst.name, ctx.garden_repo_name}
        declared = mix.declared_overlays(spec)
        orig_overlays: dict[str, tuple[str, str]] = {}
        common_overlays: set[str] = set()
        for name, (uri, conf) in declared.items():
            if name in reserved:
                continue
            if conf.parent == spec.host_dir / "repos.conf" and conf.stem == name:
                orig_overlays[name] = ("git", uri)
            else:
                common_overlays.add(name)

        available = mixin_lib.discover_mixins(ctx)
        mixin_pkgs = {m: mix_ui.collect_mixin_details(ctx, info)["packages"] for m, info in available.items()}

        mixin_services_map: dict[str, list[tuple[str, bool]]] = {}
        for m, info in available.items():
            svcs: list[tuple[str, bool]] = []
            for d in mix._collect_mixin_chain_dirs(ctx, info.path):
                for entry in system.read_entries(d / "services"):
                    want_dis = entry.startswith("-")
                    svcs.append((entry[1:] if want_dis else entry, want_dis))
            mixin_services_map[m] = svcs

        return cls(
            host=spec.host,
            host_arch=host_arch,
            orig_mixins=list(orig_mixins),
            orig_added=set(orig_added),
            orig_excluded=set(orig_excluded),
            orig_use={k: list(v) for k, v in orig_use.items()},
            orig_services=dict(orig_services),
            orig_overlays=dict(orig_overlays),
            mixins=list(orig_mixins),
            added=set(orig_added),
            excluded=set(orig_excluded),
            use_rules={k: list(v) for k, v in orig_use.items()},
            services=dict(orig_services),
            overlays=dict(orig_overlays),
            mixin_pkgs=mixin_pkgs,
            mixin_services_map=mixin_services_map,
            common_overlays=common_overlays,
        )

    def active_inherited_pkgs(self) -> dict[str, str]:
        inherited: dict[str, str] = {}
        for m in self.mixins:
            for p in self.mixin_pkgs.get(m, ()):
                inherited[p] = m
        return inherited

    def effective_services(self) -> dict[str, tuple[bool, str]]:
        """Return {unit: (want_disable, origin)} merging currently active draft mixins + host overrides."""
        merged: dict[str, tuple[bool, str]] = {}
        for m in self.mixins:
            for u, dis in self.mixin_services_map.get(m, ()):
                merged[u] = (dis, f"mixin:{m}")
        for u, dis in self.services.items():
            merged[u] = (dis, "host")
        return merged

    def toggle_mixin(self, name: str) -> str:
        if name in self.mixins:
            self.mixins.remove(name)
            return f"Removed mixin '{name}' (draft)"
        if name in self.orig_mixins:
            idx = self.orig_mixins.index(name)
            pos = sum(1 for m in self.orig_mixins[:idx] if m in self.mixins)
            self.mixins.insert(pos, name)
        else:
            self.mixins.append(name)
        return f"Added mixin '{name}' (draft)"

    def toggle_mixin_package(self, mixin_name: str, atom: str) -> str:
        if mixin_name in self.mixins:
            if atom in self.excluded:
                self.excluded.remove(atom)
                return f"Restored '{atom}' in {mixin_name} (draft)"
            self.excluded.add(atom)
            return f"Excluded '-{atom}' from {mixin_name} (draft)"
        if atom in self.added:
            self.added.remove(atom)
            self.picked_from.pop(atom, None)
            return f"Unpicked '{atom}' (draft)"
        self.added.add(atom)
        self.excluded.discard(atom)
        self.picked_from[atom] = mixin_name
        return f"Cherry-picked '{atom}' from {mixin_name} (+USE/kw on save)"

    def add_host_package(self, raw: str) -> tuple[bool, str]:
        atom = raw.strip()
        ov: str | None = None
        if "::" in atom:
            atom, ov = atom.split("::", 1)
        if atom.startswith("-") or not mixin_lib.ATOM_RE.match(atom):
            return False, f"Invalid atom '{raw}' (expected cat/pkg or cat/pkg::overlay)"
        if ov and (ov == "gentoo" or not mix.OVERLAY_NAME_RE.match(ov)):
            if ov != "gentoo":
                return False, f"Invalid overlay name '{ov}'"
            ov = None
        if atom in self.excluded:
            self.excluded.remove(atom)
            return True, f"Restored excluded package '{atom}' (draft)"
        inherited = self.active_inherited_pkgs()
        if atom in inherited and not ov:
            return True, f"'{atom}' is already inherited from mixin '{inherited[atom]}'"
        self.added.add(atom)
        if ov:
            self.overlay_pkg_kw[atom] = ov
            return True, f"Added '{atom}::{ov}' (single-pkg keyword on save)"
        return True, f"Added package '{atom}' (draft)"

    def remove_or_restore_host_override(self, atom: str, *, is_excluded: bool) -> str:
        if is_excluded:
            self.excluded.discard(atom)
            return f"Restored inherited package '{atom}' (draft)"
        self.added.discard(atom)
        self.picked_from.pop(atom, None)
        self.overlay_pkg_kw.pop(atom, None)
        return f"Removed host package '{atom}' (draft)"

    def set_use_flags(self, atom: str, raw_flags: str) -> tuple[bool, str]:
        atom = atom.strip()
        if atom.startswith("*/*") or atom.startswith("-") or not mixin_lib.ATOM_RE.match(atom):
            return False, "Invalid atom (profile package.use expects 'cat/pkg', no '*/*')"
        flags = raw_flags.split()
        if not flags:
            return False, "Specify at least one USE flag (e.g. 'vaapi -dvd')"
        for fl in flags:
            if ":" in fl or not mix.USE_FLAG_RE.match(fl):
                return False, f"Invalid USE flag '{fl}' (no USE_EXPAND ':' syntax in profile)"
        by_base: dict[str, str] = {}
        for f in [*self.use_rules.get(atom, []), *flags]:
            by_base[f.lstrip("-")] = f
        self.use_rules[atom] = [by_base[k] for k in sorted(by_base)]
        return True, f"Set USE: {atom} {' '.join(self.use_rules[atom])} (draft)"

    def remove_use_rule(self, atom: str) -> str:
        self.use_rules.pop(atom, None)
        return f"Removed USE rule for '{atom}' (draft)"

    def toggle_service(self, unit: str) -> str:
        eff = self.effective_services()
        from_mixin = any(u == unit for m in self.mixins for u, _ in self.mixin_services_map.get(m, ()))
        if from_mixin or self.orig_services.get(unit) is True:
            cur_dis = eff[unit][0] if unit in eff else False
            new_dis = not cur_dis
            mixin_default = next((d for m in reversed(self.mixins) for u, d in self.mixin_services_map.get(m, ()) if u == unit), None)
            if mixin_default is not None and new_dis == mixin_default and unit not in self.orig_services:
                self.services.pop(unit, None)
            else:
                self.services[unit] = new_dis
            return f"{'Disabled' if new_dis else 'Enabled'} {unit} (draft)"

        if unit in self.services and not self.services[unit]:
            del self.services[unit]
            return f"Unchecked {unit} (draft)"
        self.services[unit] = False
        return f"Enabled {unit} (draft)"

    def disable_service(self, unit: str) -> str:
        self.services[unit] = True
        return f"Force-disabled -{unit} (draft)"

    def clear_service_override(self, unit: str) -> str:
        if unit in self.services:
            del self.services[unit]
            return f"Cleared host override for {unit} (draft)"
        return f"'{unit}' has no host override to clear"

    def toggle_overlay(self, name: str, registry_map: dict[str, tuple[str, str, str, str]]) -> str:
        if name in self.overlays:
            del self.overlays[name]
            return f"Removed overlay '{name}' (draft)"
        if name in self.orig_overlays:
            self.overlays[name] = self.orig_overlays[name]
            return f"Restored overlay '{name}' (draft)"
        if name in registry_map:
            _, _, stype, suri = registry_map[name]
            self.overlays[name] = (stype, suri)
            return f"Declared overlay '{name}' (draft)"
        return f"'{name}' is declared in shared/common repos.conf"

    def add_overlay(self, name: str, sync_type: str, sync_uri: str) -> tuple[bool, str]:
        name = name.strip()
        if not mix.OVERLAY_NAME_RE.match(name) or name in ("DEFAULT", "gentoo", "locezos"):
            return False, f"Invalid overlay name '{name}'"
        self.overlays[name] = (sync_type, sync_uri)
        return True, f"Declared overlay '{name}' (draft)"

    def remove_overlay(self, name: str) -> str:
        if name in self.overlays:
            del self.overlays[name]
            return f"Removed overlay '{name}' (draft)"
        return f"'{name}' is managed outside host repos.conf"

    def diff_lines(self) -> list[tuple[str, str]]:
        """Return ordered [(tag, human_description)] representing exact unsaved changes."""
        ops: list[tuple[str, str]] = []
        orig_m = set(self.orig_mixins)
        cur_m = set(self.mixins)
        for m in self.mixins:
            if m not in orig_m:
                ops.append(("+", f"Add mixin '{m}'"))
        for m in self.orig_mixins:
            if m not in cur_m:
                ops.append(("-", f"Remove mixin '{m}'"))

        for a in sorted(self.added - self.orig_added):
            if a in self.picked_from:
                ops.append(("+", f"Pick '{a}' from mixin '{self.picked_from[a]}' (+USE/keywords)"))
            elif a in self.overlay_pkg_kw:
                ops.append(("+", f"Add '{a}::{self.overlay_pkg_kw[a]}' (single-pkg keyword)"))
            else:
                ops.append(("+", f"Add host package '{a}'"))
        for a in sorted(self.orig_added - self.added):
            ops.append(("-", f"Remove host package '{a}'"))

        for a in sorted(self.excluded - self.orig_excluded):
            ops.append(("-", f"Exclude inherited package '-{a}'"))
        for a in sorted(self.orig_excluded - self.excluded):
            ops.append(("+", f"Restore inherited package '{a}'"))

        for atom in sorted(set(self.use_rules) | set(self.orig_use)):
            if self.use_rules.get(atom) != self.orig_use.get(atom):
                if atom not in self.use_rules:
                    ops.append(("-", f"Remove USE rule for '{atom}'"))
                else:
                    ops.append(("~", f"USE {atom} {' '.join(self.use_rules[atom])}"))

        for unit in sorted(set(self.services) | set(self.orig_services)):
            if self.services.get(unit) != self.orig_services.get(unit):
                if unit not in self.services:
                    ops.append(("~", f"Clear service override '{unit}'"))
                elif self.services[unit]:
                    ops.append(("-", f"Disable service '-{unit}'"))
                else:
                    ops.append(("+", f"Enable service '{unit}'"))

        for ov in sorted(set(self.overlays) - set(self.orig_overlays)):
            ops.append(("+", f"Declare overlay '{ov}' ({self.overlays[ov][1]})"))
        for ov in sorted(set(self.orig_overlays) - set(self.overlays)):
            ops.append(("-", f"Remove overlay '{ov}'"))
        return ops

    def commit(self, ctx: Context, spec: HostSpec, *, with_overlays: bool = False) -> dict[str, object]:
        """Persist only the changed operations onto disk via mix.py primitives."""
        changed_portage = False
        changed_services = False
        did_add_or_use = False
        did_remove = False
        new_overlays: list[str] = []

        orig_m = set(self.orig_mixins)
        cur_m = set(self.mixins)
        for m in self.mixins:
            if m not in orig_m:
                new_overlays.extend(mix._add_mixin(ctx, spec, self.host_arch, m, with_overlays=with_overlays))
                spec = system.resolve_host(ctx, spec.host)
                changed_portage = True
                did_add_or_use = True
        for m in self.orig_mixins:
            if m not in cur_m:
                mix._rm_mixin(ctx, spec, m)
                spec = system.resolve_host(ctx, spec.host)
                changed_portage = True
                did_remove = True

        for ov in sorted(set(self.overlays) - set(self.orig_overlays)):
            stype, suri = self.overlays[ov]
            mix._cmd_overlay_add(ctx, spec, argparse.Namespace(name=ov, uri=suri, sync_type=stype, all_keywords=False))
            new_overlays.append(ov)
            changed_portage = True
        for ov in sorted(set(self.orig_overlays) - set(self.overlays)):
            mix._cmd_overlay_rm(ctx, spec, ov)
            changed_portage = True

        for a in sorted(self.added - self.orig_added):
            if a in self.picked_from:
                new_overlays.extend(mix._cmd_pick(ctx, spec, self.picked_from[a], [a], with_overlays=with_overlays))
            elif a in self.overlay_pkg_kw:
                mix._add_package(ctx, spec, self.host_arch, f"{a}::{self.overlay_pkg_kw[a]}")
            else:
                mix._add_package(ctx, spec, self.host_arch, a)
            changed_portage = True
            did_add_or_use = True
        for a in sorted(self.orig_added - self.added):
            mix._rm_package(ctx, spec, a)
            changed_portage = True
            did_remove = True
        for a in sorted(self.excluded - self.orig_excluded):
            mix._rm_package(ctx, spec, a)
            changed_portage = True
            did_remove = True
        for a in sorted(self.orig_excluded - self.excluded):
            mix._add_package(ctx, spec, self.host_arch, a)
            changed_portage = True
            did_add_or_use = True

        for atom in sorted(set(self.use_rules) | set(self.orig_use)):
            if self.use_rules.get(atom) != self.orig_use.get(atom):
                if atom not in self.use_rules:
                    mix._cmd_use(ctx, spec, atom, [], remove=True)
                else:
                    mix._cmd_use(ctx, spec, atom, [], remove=True)
                    mix._cmd_use(ctx, spec, atom, self.use_rules[atom], remove=False)
                    did_add_or_use = True
                changed_portage = True

        for unit in sorted(set(self.services) | set(self.orig_services)):
            if self.services.get(unit) != self.orig_services.get(unit):
                if unit not in self.services:
                    mix._cmd_service(ctx, spec, "rm", [unit], user=False)
                elif self.services[unit]:
                    mix._cmd_service(ctx, spec, "disable", [unit], user=False)
                else:
                    mix._cmd_service(ctx, spec, "enable", [unit], user=False)
                changed_services = True

        return {
            "changed_portage": changed_portage,
            "changed_services": changed_services,
            "did_add_or_use": did_add_or_use,
            "did_remove": did_remove,
            "new_overlays": new_overlays,
        }
