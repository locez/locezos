"""Pure-Python transactional host draft model used by Mix Studio (`locezos mix ui`)."""

from __future__ import annotations

from dataclasses import dataclass, field

from . import config, mix_ops, mixins as mixin_lib, system
from .context import Context, HostSpec


@dataclass
class HostDraft:
    host: str
    host_arch: str
    reserved_repos: frozenset[str]
    # Initial immutable baseline
    orig_mixins: list[str]
    orig_added: set[str]
    orig_excluded: set[str]
    orig_use: dict[str, list[str]]
    orig_services: dict[str, bool]
    orig_user_services: dict[str, bool]
    orig_overlays: dict[str, tuple[str, str]]
    orig_ssh_port: int = 22
    orig_open_tcp: list[str] = field(default_factory=list)
    orig_open_udp: list[str] = field(default_factory=list)
    orig_fwd_policy: str = "drop"
    # Live mutable working draft
    mixins: list[str] = field(default_factory=list)
    added: set[str] = field(default_factory=set)
    excluded: set[str] = field(default_factory=set)
    use_rules: dict[str, list[str]] = field(default_factory=dict)
    services: dict[str, bool] = field(default_factory=dict)
    user_services: dict[str, bool] = field(default_factory=dict)
    overlays: dict[str, tuple[str, str]] = field(default_factory=dict)
    ssh_port: int = 22
    open_tcp: list[str] = field(default_factory=list)
    open_udp: list[str] = field(default_factory=list)
    fwd_policy: str = "drop"
    # Auxiliary metadata for newly added items
    picked_from: dict[str, str] = field(default_factory=dict)
    overlay_pkg_kw: dict[str, str] = field(default_factory=dict)
    # Lookup caches
    mixin_pkgs: dict[str, list[str]] = field(default_factory=dict)
    mixin_services_map: dict[str, list[tuple[str, bool]]] = field(default_factory=dict)
    mixin_user_services_map: dict[str, list[tuple[str, bool]]] = field(default_factory=dict)
    mixin_net_meta: dict[str, dict] = field(default_factory=dict)
    common_overlays: set[str] = field(default_factory=set)

    @classmethod
    def load(cls, ctx: Context, spec: HostSpec) -> HostDraft:
        host_arch = mix_ops.detect_host_arch(ctx, spec)
        orig_mixins = system.active_mixin_names(spec)
        orig_added, orig_excluded = mix_ops.host_package_state(spec)

        orig_use: dict[str, list[str]] = {}
        use_path = spec.prof_dir / "package.use"
        if use_path.is_dir():
            use_path = use_path / "90-host-mix"
        if use_path.is_file():
            for line in system.read_entries(use_path):
                parts = line.split()
                if len(parts) >= 2:
                    orig_use[parts[0]] = parts[1:]

        def _read_svcs(filename: str) -> dict[str, bool]:
            out: dict[str, bool] = {}
            for entry in system.read_entries(spec.host_dir / filename):
                want_dis = entry.startswith("-")
                out[entry[1:] if want_dis else entry] = want_dis
            return out

        orig_services = _read_svcs("services")
        orig_user_services = _read_svcs("user-services")

        host_cfg = system.load_host_config(spec)
        net = host_cfg.get("network", {}) if isinstance(host_cfg.get("network"), dict) else {}
        orig_ssh_port = int(net.get("ssh_port", 22))
        orig_open_tcp = [str(p) for p in net.get("open_tcp_ports", ())]
        orig_open_udp = [str(p) for p in net.get("open_udp_ports", ())]
        orig_fwd_policy = str(net.get("forward_policy", "drop"))

        declared = mix_ops.declared_overlays(spec)
        orig_overlays: dict[str, tuple[str, str]] = {}
        common_overlays: set[str] = set()
        for name, (stype, uri, conf) in declared.items():
            if name in ctx.reserved_repos:
                continue
            if conf.parent == spec.host_dir / "repos.conf" and conf.stem == name:
                orig_overlays[name] = (stype, uri)
            else:
                common_overlays.add(name)

        available = mixin_lib.discover_mixins(ctx)
        mixin_pkgs = {m: mix_ops.collect_mixin_details(ctx, info)["packages"] for m, info in available.items()}

        mixin_services_map: dict[str, list[tuple[str, bool]]] = {}
        mixin_user_services_map: dict[str, list[tuple[str, bool]]] = {}
        for m, info in available.items():
            sys_svcs: list[tuple[str, bool]] = []
            usr_svcs: list[tuple[str, bool]] = []
            for d in mix_ops.collect_mixin_chain_dirs(ctx, info.path):
                for entry in system.read_entries(d / "services"):
                    want_dis = entry.startswith("-")
                    sys_svcs.append((entry[1:] if want_dis else entry, want_dis))
                for entry in system.read_entries(d / "user-services"):
                    want_dis = entry.startswith("-")
                    usr_svcs.append((entry[1:] if want_dis else entry, want_dis))
            mixin_services_map[m] = sys_svcs
            mixin_user_services_map[m] = usr_svcs

        mixin_net_meta: dict[str, dict] = {}
        for root in ([ctx.framework_root, ctx.garden_root] if ctx.is_split_garden else [ctx.framework_root]):
            for k, v in system.load_toml(root / "profiles" / "mixins.toml").items():
                if isinstance(v, dict):
                    mixin_net_meta[k] = {**mixin_net_meta.get(k, {}), **v}

        return cls(
            host=spec.host,
            host_arch=host_arch,
            reserved_repos=ctx.reserved_repos,
            orig_mixins=list(orig_mixins),
            orig_added=set(orig_added),
            orig_excluded=set(orig_excluded),
            orig_use={k: list(v) for k, v in orig_use.items()},
            orig_services=dict(orig_services),
            orig_user_services=dict(orig_user_services),
            orig_overlays=dict(orig_overlays),
            orig_ssh_port=orig_ssh_port,
            orig_open_tcp=list(orig_open_tcp),
            orig_open_udp=list(orig_open_udp),
            orig_fwd_policy=orig_fwd_policy,
            mixins=list(orig_mixins),
            added=set(orig_added),
            excluded=set(orig_excluded),
            use_rules={k: list(v) for k, v in orig_use.items()},
            services=dict(orig_services),
            user_services=dict(orig_user_services),
            overlays=dict(orig_overlays),
            ssh_port=orig_ssh_port,
            open_tcp=list(orig_open_tcp),
            open_udp=list(orig_open_udp),
            fwd_policy=orig_fwd_policy,
            mixin_pkgs=mixin_pkgs,
            mixin_services_map=mixin_services_map,
            mixin_user_services_map=mixin_user_services_map,
            mixin_net_meta=mixin_net_meta,
            common_overlays=common_overlays,
        )

    def active_inherited_pkgs(self) -> dict[str, str]:
        inherited: dict[str, str] = {}
        for m in self.mixins:
            for p in self.mixin_pkgs.get(m, ()):
                inherited[p] = m
        return inherited

    def effective_services(self, *, user: bool = False) -> dict[str, tuple[bool, str]]:
        """Return {unit: (want_disable, origin)} merging active draft mixins + host overrides."""
        m_map = self.mixin_user_services_map if user else self.mixin_services_map
        host_map = self.user_services if user else self.services
        merged: dict[str, tuple[bool, str]] = {}
        for m in self.mixins:
            for u, dis in m_map.get(m, ()):
                merged[u] = (dis, f"mixin:{m}")
        for u, dis in host_map.items():
            merged[u] = (dis, "host")
        return merged

    def effective_network_summary(self) -> dict[str, object]:
        """Compute effective firewall view merging `host.toml` draft + active mixins' network metadata."""
        tcp = [str(self.ssh_port)]
        udp: list[str] = []
        fwd = self.fwd_policy
        fwd_src = "host.toml" if self.fwd_policy != "drop" else "default"

        for p in self.open_tcp:
            if p not in tcp:
                tcp.append(p)
        for p in self.open_udp:
            if p not in udp:
                udp.append(p)

        mixin_udp: list[str] = []
        mixin_tcp: list[str] = []
        for m in self.mixins:
            meta = self.mixin_net_meta.get(m, {})
            for p in meta.get("open_tcp", ()):
                s = str(p)
                if s not in tcp:
                    tcp.append(s)
                    mixin_tcp.append(f"{s} ({m})")
            for p in meta.get("open_udp", ()):
                s = str(p)
                if s not in udp:
                    udp.append(s)
                    mixin_udp.append(f"{s} ({m})")
            if meta.get("forward_policy") == "accept" and self.fwd_policy == "drop":
                fwd = "accept"
                fwd_src = f"mixin:{m}"

        return {
            "ssh_port": self.ssh_port,
            "tcp_ports": tcp,
            "udp_ports": udp,
            "mixin_tcp": mixin_tcp,
            "mixin_udp": mixin_udp,
            "forward_policy": fwd,
            "forward_source": fwd_src,
            "hardening_active": "hardening" in self.mixins,
        }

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
        if atom.startswith("-") or not config.ATOM_RE.match(atom):
            return False, f"Invalid atom '{raw}' (expected cat/pkg or cat/pkg::overlay)"
        if ov and (ov == "gentoo" or not config.REPO_NAME_RE.match(ov)):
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

    def set_use_flags(self, atom: str, raw_flags: str, *, replace: bool = False) -> tuple[bool, str]:
        atom = atom.strip()
        if atom.startswith("*/*") or atom.startswith("-") or not config.ATOM_RE.match(atom):
            return False, "Invalid atom (profile package.use expects 'cat/pkg', no '*/*')"
        flags = raw_flags.split()
        if not flags:
            if replace:
                self.use_rules.pop(atom, None)
                return True, f"Cleared USE overrides for '{atom}' (draft)"
            return False, "Specify at least one USE flag (e.g. 'vaapi -dvd')"
        for fl in flags:
            if ":" in fl or not config.USE_FLAG_RE.match(fl):
                return False, f"Invalid USE flag '{fl}' (no USE_EXPAND ':' syntax in profile)"
        by_base: dict[str, str] = {}
        for f in [*([] if replace else self.use_rules.get(atom, [])), *flags]:
            by_base[f.lstrip("-")] = f
        self.use_rules[atom] = [by_base[k] for k in sorted(by_base)]
        return True, f"Set USE: {atom} {' '.join(self.use_rules[atom])} (draft)"

    def remove_use_rule(self, atom: str) -> str:
        self.use_rules.pop(atom, None)
        return f"Removed USE rule for '{atom}' (draft)"

    def toggle_service(self, unit: str, *, user: bool = False) -> str:
        eff = self.effective_services(user=user)
        m_map = self.mixin_user_services_map if user else self.mixin_services_map
        host_map = self.user_services if user else self.services
        orig_map = self.orig_user_services if user else self.orig_services
        scope = " (user)" if user else ""

        from_mixin = any(u == unit for m in self.mixins for u, _ in m_map.get(m, ()))
        if from_mixin or orig_map.get(unit) is True:
            cur_dis = eff[unit][0] if unit in eff else False
            new_dis = not cur_dis
            mixin_default = next((d for m in reversed(self.mixins) for u, d in m_map.get(m, ()) if u == unit), None)
            if mixin_default is not None and new_dis == mixin_default and unit not in orig_map:
                host_map.pop(unit, None)
            else:
                host_map[unit] = new_dis
            return f"{'Disabled' if new_dis else 'Enabled'} {unit}{scope} (draft)"

        if unit in host_map and not host_map[unit]:
            del host_map[unit]
            return f"Unchecked {unit}{scope} (draft)"
        host_map[unit] = False
        return f"Enabled {unit}{scope} (draft)"

    def disable_service(self, unit: str, *, user: bool = False) -> str:
        host_map = self.user_services if user else self.services
        host_map[unit] = True
        return f"Force-disabled -{unit}{' (user)' if user else ''} (draft)"

    def clear_service_override(self, unit: str, *, user: bool = False) -> str:
        host_map = self.user_services if user else self.services
        if unit in host_map:
            del host_map[unit]
            return f"Cleared host override for {unit}{' (user)' if user else ''} (draft)"
        return f"'{unit}' has no host override to clear"

    def set_ssh_port(self, raw: str) -> tuple[bool, str]:
        s = raw.strip()
        if not s.isdigit() or not (1 <= int(s) <= 65535):
            return False, f"Invalid SSH port '{raw}' (expected 1-65535)"
        self.ssh_port = int(s)
        return True, f"Set SSH port = {self.ssh_port} (draft)"

    def set_open_ports(self, proto: str, raw: str) -> tuple[bool, str]:
        tokens = [t.strip() for t in raw.replace(",", " ").split() if t.strip()]
        for tok in tokens:
            if not mix_ops.validate_port_spec(tok):
                return False, f"Invalid {proto.upper()} port '{tok}' (expected e.g. '443' or '61001-61999')"
        deduped = list(dict.fromkeys(tokens))
        if proto == "tcp":
            self.open_tcp = deduped
        else:
            self.open_udp = deduped
        lbl = ", ".join(deduped) if deduped else "(none)"
        return True, f"Set open_{proto}_ports = {lbl} (draft)"

    def toggle_forward_policy(self) -> str:
        self.fwd_policy = "accept" if self.fwd_policy == "drop" else "drop"
        return f"Set forward_policy = {self.fwd_policy} (draft)"

    def reset_network_field(self, field_name: str) -> str:
        if field_name == "ssh_port":
            self.ssh_port = 22
            return "Reset SSH port to 22 (draft)"
        if field_name == "open_tcp":
            self.open_tcp = []
            return "Cleared host open_tcp_ports (draft)"
        if field_name == "open_udp":
            self.open_udp = []
            return "Cleared host open_udp_ports (draft)"
        if field_name == "forward_policy":
            self.fwd_policy = "drop"
            return "Reset forward_policy to drop (draft)"
        return ""

    def network_changed(self) -> bool:
        return (
            self.ssh_port != self.orig_ssh_port
            or self.open_tcp != self.orig_open_tcp
            or self.open_udp != self.orig_open_udp
            or self.fwd_policy != self.orig_fwd_policy
        )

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
        if not config.REPO_NAME_RE.match(name) or name in self.reserved_repos:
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

        for cur_map, orig_map, tag_sfx in (
            (self.services, self.orig_services, ""),
            (self.user_services, self.orig_user_services, " (user)"),
        ):
            for unit in sorted(set(cur_map) | set(orig_map)):
                if cur_map.get(unit) != orig_map.get(unit):
                    if unit not in cur_map:
                        ops.append(("~", f"Clear service override '{unit}'{tag_sfx}"))
                    elif cur_map[unit]:
                        ops.append(("-", f"Disable service '-{unit}'{tag_sfx}"))
                    else:
                        ops.append(("+", f"Enable service '{unit}'{tag_sfx}"))

        if self.ssh_port != self.orig_ssh_port:
            ops.append(("~", f"host.toml ssh_port: {self.orig_ssh_port} -> {self.ssh_port}"))
        if self.open_tcp != self.orig_open_tcp:
            ops.append(("~", f"host.toml open_tcp_ports: {', '.join(self.open_tcp) or '(none)'}"))
        if self.open_udp != self.orig_open_udp:
            ops.append(("~", f"host.toml open_udp_ports: {', '.join(self.open_udp) or '(none)'}"))
        if self.fwd_policy != self.orig_fwd_policy:
            ops.append(("~", f"host.toml forward_policy: {self.orig_fwd_policy} -> {self.fwd_policy}"))

        for ov in sorted(set(self.overlays) - set(self.orig_overlays)):
            ops.append(("+", f"Declare overlay '{ov}' ({self.overlays[ov][1]})"))
        for ov in sorted(set(self.orig_overlays) - set(self.overlays)):
            ops.append(("-", f"Remove overlay '{ov}'"))
        return ops

    def commit(self, ctx: Context, spec: HostSpec, *, with_overlays: bool = False) -> dict[str, object]:
        """Persist only the changed operations onto disk via public `mix_ops` primitives."""
        changed_portage = False
        changed_services = False
        changed_etc = False
        did_add_or_use = False
        did_remove = False
        new_overlays: list[str] = []

        orig_m = set(self.orig_mixins)
        cur_m = set(self.mixins)
        for m in self.mixins:
            if m not in orig_m:
                new_overlays.extend(mix_ops.add_mixin(ctx, spec, self.host_arch, m, with_overlays=with_overlays))
                spec = system.resolve_host(ctx, spec.host)
                changed_portage = True
                changed_etc = True
                did_add_or_use = True
        for m in self.orig_mixins:
            if m not in cur_m:
                mix_ops.rm_mixin(ctx, spec, m)
                spec = system.resolve_host(ctx, spec.host)
                changed_portage = True
                changed_etc = True
                did_remove = True

        for ov in sorted(set(self.overlays) - set(self.orig_overlays)):
            stype, suri = self.overlays[ov]
            mix_ops.add_overlay(ctx, spec, ov, uri=suri, sync_type=stype, all_keywords=False)
            new_overlays.append(ov)
            changed_portage = True
        for ov in sorted(set(self.orig_overlays) - set(self.overlays)):
            mix_ops.rm_overlay(ctx, spec, ov)
            changed_portage = True

        for a in sorted(self.added - self.orig_added):
            if a in self.picked_from:
                new_overlays.extend(mix_ops.pick_from_mixin(ctx, spec, self.picked_from[a], [a], with_overlays=with_overlays))
            elif a in self.overlay_pkg_kw:
                mix_ops.add_package(ctx, spec, self.host_arch, f"{a}::{self.overlay_pkg_kw[a]}")
            else:
                mix_ops.add_package(ctx, spec, self.host_arch, a)
            changed_portage = True
            did_add_or_use = True
        for a in sorted(self.orig_added - self.added):
            mix_ops.rm_package(ctx, spec, a)
            changed_portage = True
            did_remove = True
        for a in sorted(self.excluded - self.orig_excluded):
            mix_ops.rm_package(ctx, spec, a)
            changed_portage = True
            did_remove = True
        for a in sorted(self.orig_excluded - self.excluded):
            mix_ops.add_package(ctx, spec, self.host_arch, a)
            changed_portage = True
            did_add_or_use = True

        for atom in sorted(set(self.use_rules) | set(self.orig_use)):
            if self.use_rules.get(atom) != self.orig_use.get(atom):
                if atom not in self.use_rules:
                    mix_ops.set_use_flags(ctx, spec, atom, [], remove=True)
                else:
                    mix_ops.set_use_flags(ctx, spec, atom, self.use_rules[atom], replace=True)
                    did_add_or_use = True
                changed_portage = True

        for cur_map, orig_map, is_user in (
            (self.services, self.orig_services, False),
            (self.user_services, self.orig_user_services, True),
        ):
            for unit in sorted(set(cur_map) | set(orig_map)):
                if cur_map.get(unit) != orig_map.get(unit):
                    if unit not in cur_map:
                        mix_ops.set_service(ctx, spec, "rm", [unit], user=is_user)
                    elif cur_map[unit]:
                        mix_ops.set_service(ctx, spec, "disable", [unit], user=is_user)
                    else:
                        mix_ops.set_service(ctx, spec, "enable", [unit], user=is_user)
                    changed_services = True

        if self.network_changed():
            mix_ops.write_host_network_config(
                ctx,
                spec,
                ssh_port=self.ssh_port,
                open_tcp_ports=self.open_tcp,
                open_udp_ports=self.open_udp,
                forward_policy=self.fwd_policy,
            )
            changed_etc = True

        return {
            "changed_portage": changed_portage,
            "changed_services": changed_services,
            "changed_etc": changed_etc,
            "did_add_or_use": did_add_or_use,
            "did_remove": did_remove,
            "new_overlays": new_overlays,
        }
