"""Pure-Python transactional host draft model used by Mix Studio (`locezos mix ui`)."""

from __future__ import annotations

import copy

from . import config, grimoire, mix_ops, mixins as mixin_lib, system
from .context import Context, HostSpec


class HostDraft:
    def __init__(self, ctx: Context, host: str, host_arch: str, orig: dict, meta: dict) -> None:
        self._ctx, self.host, self.host_arch, self.reserved_repos, self._orig, self.is_unified = ctx, host, host_arch, ctx.reserved_repos, orig, False
        self.__dict__.update(copy.deepcopy(orig), **meta, picked_from={}, overlay_pkg_kw={}, _unexcl_pick=set(), _dis_toggle={u: {k for k, d in orig["user_services" if u else "services"].items() if d} for u in (False, True)})
    def __getattr__(self, name: str):
        if (key := "use_rules" if name == "orig_use" else (name[5:] if name.startswith("orig_") else "")) in self._orig:
            return self._orig[key]
        raise AttributeError(f"{type(self).__name__!r} has no attribute {name!r}")

    @classmethod
    def load(cls, ctx: Context, spec: HostSpec, *, available: dict[str, mixin_lib.MixinInfo] | None = None, manifests: dict[str, dict] | None = None) -> HostDraft:
        is_unified = grimoire.is_unified_host(spec.host_dir)
        orig_add, orig_excl = mix_ops.read_host_packages(spec)
        net = cfg.get("network", {}) if isinstance((cfg := system.load_host_config(spec)).get("network"), dict) else {}
        orig_ov, common_ov, host_toml = {}, set(), spec.host_dir / "host.toml"
        for name, (st, uri, conf) in mix_ops.declared_overlays(spec).items():
            if name not in ctx.reserved_repos:
                is_host_ov = (conf == host_toml) if is_unified else (conf.parent == spec.host_dir / "repos.conf" and conf.stem == name)
                orig_ov.__setitem__(name, (st, uri)) if is_host_ov else common_ov.add(name)
        avail, m_net = (available if available is not None else mixin_lib.discover_mixins(ctx)), (manifests if manifests is not None else system.load_merged_toml(ctx, "profiles/mixins.toml"))
        m_pkgs, m_raw, m_chains, m_sys, m_usr = {}, {}, {}, {}, {}
        for m, info in avail.items():
            dirs = mix_ops.collect_mixin_chain_dirs(ctx, info.path)
            m_chains[m], eff = tuple(d.name for d in dirs), {}
            for d in dirs:
                if d.name not in m_raw:
                    m_raw[d.name], m_sys[d.name], m_usr[d.name] = config.read_entries(d / "packages"), system.read_service_map(d / "services"), system.read_service_map(d / "user-services")
                for ln in m_raw[d.name]:
                    eff.pop(ln[1:], None) if ln.startswith("-") else eff.__setitem__(ln, None)
            m_pkgs[m] = sorted(eff)
        orig = {
            "mixins": mix_ops.read_host_mixins(spec), "added": orig_add, "excluded": orig_excl,
            "use_rules": mix_ops.read_host_use_flags(spec),
            "services": mix_ops.read_host_services(spec, user=False), "user_services": mix_ops.read_host_services(spec, user=True),
            "overlays": orig_ov, "ssh_port": system.parse_port(net.get("ssh_port", 22), "ssh_port in host.toml"),
            "open_tcp": [str(p) for p in net.get("open_tcp_ports", ())], "open_udp": [str(p) for p in net.get("open_udp_ports", ())],
            "fwd_policy": str(net.get("forward_policy", "drop")), "explicit_fwd": "forward_policy" in net and net["forward_policy"] is not None,
        }
        return cls(ctx, spec.host, mix_ops.detect_host_arch(ctx, spec), orig, {"is_unified": is_unified, "mixin_pkgs": m_pkgs, "mixin_raw_pkgs": m_raw, "mixin_chains": m_chains, "mixin_services_map": m_sys, "mixin_user_services_map": m_usr, "mixin_net_meta": m_net, "common_overlays": common_ov})
    def _active_chain(self) -> list[str]:
        order: list[str] = []
        seen: set[str] = set()
        for m in self.mixins:
            for dn in (self.mixin_chains.get(m) or (m,))[:-1]:
                if dn not in seen:
                    seen.add(dn)
                    order.append(dn)
            if m in seen:
                order.remove(m)
            seen.add(m)
            order.append(m)
        return order
    def active_inherited_pkgs(self) -> dict[str, str]:
        inh: dict[str, str] = {}
        for dn in self._active_chain():
            for ln in self.mixin_raw_pkgs.get(dn, ()):
                inh.pop(ln[1:], None) if ln.startswith("-") else inh.__setitem__(ln, dn)
        return inh
    def effective_services(self, *, user: bool = False) -> dict[str, tuple[bool, str]]:
        mm, hm = (self.mixin_user_services_map, self.user_services) if user else (self.mixin_services_map, self.services)
        return {**{u: (d, f"mixin:{dn}") for dn in self._active_chain() for u, d in mm.get(dn, {}).items()}, **{u: (d, "host") for u, d in hm.items()}}
    def effective_network_summary(self) -> dict[str, object]:
        net = {"ssh_port": self.ssh_port, "open_tcp_ports": self.open_tcp, "open_udp_ports": self.open_udp, **({"forward_policy": self.fwd_policy} if self.explicit_fwd or self.fwd_policy != "drop" else {})}
        return system.resolve_network_policy(self._ctx, self._active_chain(), net, manifests=self.mixin_net_meta)
    def toggle_mixin(self, name: str) -> str:
        if name in self.mixins:
            self.mixins.remove(name)
            return f"Removed mixin '{name}' (draft)"
        if name in self._orig["mixins"]:
            idx = sum(1 for m in self._orig["mixins"][: self._orig["mixins"].index(name)] if m in self.mixins)
            self.mixins.insert(idx, name)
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
            if atom in self._unexcl_pick:
                self._unexcl_pick.remove(atom)
                self.excluded.add(atom)
            return f"Unpicked '{atom}' (draft)"
        self.added.add(atom)
        self.picked_from[atom] = mixin_name
        if atom in self.excluded:
            self.excluded.remove(atom)
            self._unexcl_pick.add(atom)
        return f"Cherry-picked '{atom}' from {mixin_name} (+USE/kw on save)"
    def add_host_package(self, raw: str) -> tuple[bool, str]:
        atom, _, ov = raw.strip().partition("::")
        if atom.startswith("-") or not config.ATOM_RE.match(atom):
            return False, f"Invalid atom '{raw}' (expected cat/pkg or cat/pkg::overlay)"
        if (ov := "" if ov == "gentoo" else ov) and not config.REPO_NAME_RE.match(ov):
            return False, f"Invalid overlay name '{ov}'"
        if ov:
            self.overlay_pkg_kw[atom] = ov
        if atom in self.excluded:
            self.excluded.remove(atom)
            return True, f"Restored excluded package '{atom}'{f'::{ov}' if ov else ''} (draft)"
        if atom in (inh := self.active_inherited_pkgs()):
            return True, (f"Unlocked '{atom}::{ov}' (single-pkg keyword on save)" if ov else f"'{atom}' is already inherited from mixin '{inh[atom]}'")
        self.added.add(atom)
        return True, (f"Added '{atom}::{ov}' (single-pkg keyword on save)" if ov else f"Added package '{atom}' (draft)")
    def remove_or_restore_host_override(self, atom: str, *, is_excluded: bool) -> str:
        if is_excluded:
            self.excluded.discard(atom)
            return f"Restored inherited package '{atom}' (draft)"
        self.added.discard(atom)
        self.picked_from.pop(atom, None)
        self.overlay_pkg_kw.pop(atom, None)
        return f"Removed host package '{atom}' (draft)"
    def set_use_flags(self, atom: str, raw_flags: str, *, replace: bool = False) -> tuple[bool, str]:
        if (atom := atom.strip()).startswith(("*/*", "-")) or not config.ATOM_RE.match(atom):
            return False, "Invalid atom (profile package.use expects 'cat/pkg', no '*/*')"
        if self.is_unified and ":" in atom:
            return False, "Invalid atom (unified [portage.use] forbids ':' syntax)"
        if not (flags := raw_flags.split()):
            if replace:
                self.use_rules.pop(atom, None)
                return True, f"Cleared USE overrides for '{atom}' (draft)"
            return False, "Specify at least one USE flag (e.g. 'vaapi -dvd')"
        if (bad := next((fl for fl in flags if ":" in fl or not config.USE_FLAG_RE.match(fl)), None)) is not None:
            return False, f"Invalid USE flag '{bad}' (no USE_EXPAND ':' syntax in profile)"
        self.use_rules[atom] = mix_ops.merge_use_flags(self.use_rules.get(atom, []), flags, replace=replace)
        return True, f"Set USE: {atom} {' '.join(self.use_rules[atom])} (draft)"
    def remove_use_rule(self, atom: str) -> str:
        self.use_rules.pop(atom, None)
        return f"Removed USE rule for '{atom}' (draft)"
    def toggle_service(self, unit: str, *, user: bool = False) -> str:
        mm, hm = (self.mixin_user_services_map, self.user_services) if user else (self.mixin_services_map, self.services)
        om, ds, sfx = self._orig["user_services" if user else "services"], self._dis_toggle[user], (" (user)" if user else "")
        if (md := next((mm[dn][unit] for dn in reversed(self._active_chain()) if unit in mm.get(dn, {})), None)) is not None:
            nd = not hm.get(unit, md)
            if nd == md and unit not in om:
                hm.pop(unit, None)
            else:
                hm[unit] = nd
            return f"{'Disabled' if nd else 'Enabled'} {unit}{sfx} (draft)"
        if hm.get(unit) is True:
            ds.add(unit)
            hm[unit] = False
            return f"Enabled {unit}{sfx} (draft)"
        if hm.get(unit) is False:
            if unit in ds:
                hm[unit] = True
                return f"Disabled {unit}{sfx} (draft)"
            hm.pop(unit)
            return f"Unchecked {unit}{sfx} (draft)"
        ds.discard(unit)
        hm[unit] = False
        return f"Enabled {unit}{sfx} (draft)"
    def disable_service(self, unit: str, *, user: bool = False) -> str:
        (self.user_services if user else self.services)[unit] = True
        self._dis_toggle[user].add(unit)
        return f"Force-disabled -{unit}{' (user)' if user else ''} (draft)"
    def clear_service_override(self, unit: str, *, user: bool = False) -> str:
        self._dis_toggle[user].discard(unit)
        return f"Cleared host override for {unit}{' (user)' if user else ''} (draft)" if (self.user_services if user else self.services).pop(unit, None) is not None else f"'{unit}' has no host override to clear"
    def set_ssh_port(self, raw: str) -> tuple[bool, str]:
        if not config.validate_port_spec(s := raw.strip()) or "-" in s:
            return False, f"Invalid SSH port '{raw}' (expected 1-65535)"
        self.ssh_port = int(s)
        return True, f"Set SSH port = {self.ssh_port} (draft)"
    def set_open_ports(self, proto: str, raw: str) -> tuple[bool, str]:
        toks = list(dict.fromkeys(t.strip() for t in raw.replace(",", " ").split() if t.strip()))
        if (bad := next((t for t in toks if not config.validate_port_spec(t)), None)) is not None:
            return False, f"Invalid {proto.upper()} port '{bad}' (expected e.g. '443' or '61001-61999')"
        setattr(self, f"open_{proto}", toks)
        return True, f"Set open_{proto}_ports = {', '.join(toks) or '(none)'} (draft)"
    def toggle_forward_policy(self) -> str:
        m_acc = any(self.mixin_net_meta.get(dn, {}).get("forward_policy") == "accept" for dn in self._active_chain())
        self.fwd_policy, self.explicit_fwd = ("drop", True) if (self.fwd_policy == "drop" and not self.explicit_fwd and m_acc) else (("accept", True) if self.fwd_policy == "drop" else ("drop", self._orig["explicit_fwd"] or m_acc))
        return f"Set forward_policy = {self.fwd_policy} (draft)"
    def reset_network_field(self, field_name: str) -> str:
        if not (rst := {"ssh_port": ("ssh_port", 22), "open_tcp": ("open_tcp", []), "open_udp": ("open_udp", []), "forward_policy": ("fwd_policy", "drop")}.get(field_name)):
            return ""
        setattr(self, rst[0], rst[1])
        self.explicit_fwd = False if field_name == "forward_policy" else self.explicit_fwd
        return f"Reset {field_name} (draft)"
    def network_changed(self) -> bool:
        return (self.ssh_port, self.open_tcp, self.open_udp, self.fwd_policy, self.explicit_fwd) != tuple(self._orig[k] for k in ("ssh_port", "open_tcp", "open_udp", "fwd_policy", "explicit_fwd"))
    def toggle_overlay(self, name: str, registry_map: dict[str, tuple[str, str, str, str]]) -> str:
        if name in self.overlays:
            self.overlays.pop(name)
            return f"Removed overlay '{name}' (draft)"
        if name in self._orig["overlays"]:
            self.overlays[name] = self._orig["overlays"][name]
            return f"Restored overlay '{name}' (draft)"
        if name in registry_map:
            self.overlays[name] = (registry_map[name][2], registry_map[name][3])
            return f"Declared overlay '{name}' (draft)"
        return f"'{name}' is declared in shared/common repos.conf"
    def add_overlay(self, name: str, sync_type: str, sync_uri: str) -> tuple[bool, str]:
        if not config.REPO_NAME_RE.match(name := name.strip()) or name in self.reserved_repos:
            return False, f"Invalid overlay name '{name}'"
        st, su = ("local", "local") if (sync_type.strip() == "local" or sync_uri.strip() == "local") else (sync_type, sync_uri)
        self.overlays[name] = (st, su)
        return True, f"Declared overlay '{name}' (draft)"
    def remove_overlay(self, name: str) -> str:
        return f"Removed overlay '{name}' (draft)" if self.overlays.pop(name, None) else f"'{name}' is managed outside host repos.conf"

    def _plan(self) -> list[tuple[str, str, str, object]]:
        o, om, cm, new_add = self._orig, set(self._orig["mixins"]), set(self.mixins), self.added - self._orig["added"]
        ops: list[tuple[str, str, str, object]] = [
            *[("+", f"Add mixin '{m}'", "mixin_add", m) for m in self.mixins if m not in om],
            *[("-", f"Remove mixin '{m}'", "mixin_rm", m) for m in o["mixins"] if m not in cm],
            *[("~" if ov in o["overlays"] else "+", f"{'Update' if ov in o['overlays'] else 'Declare'} overlay '{ov}' ({self.overlays[ov][1]})", "ov_set", ov) for ov in sorted(self.overlays) if self.overlays[ov] != o["overlays"].get(ov)],
            *[("-", f"Remove overlay '{ov}'", "ov_rm", ov) for ov in sorted(set(o["overlays"]) - set(self.overlays))],
            *(("+", f"Pick '{a}' from mixin '{self.picked_from[a]}' (+USE/keywords)", "pkg_pick", a) if a in self.picked_from else (("+", f"Add '{a}::{self.overlay_pkg_kw[a]}' (single-pkg keyword)", "pkg_add", f"{a}::{self.overlay_pkg_kw[a]}") if a in self.overlay_pkg_kw else ("+", f"Add host package '{a}'", "pkg_add", a)) for a in sorted(new_add)),
            *[("-", f"Remove host package '{a}'", "pkg_drop", a) for a in sorted(o["added"] - self.added)],
            *[("-", f"Exclude inherited package '-{a}'", "excl_add", a) for a in sorted((self.excluded - o["excluded"]) & set(self.active_inherited_pkgs()))],
            *[("+", f"Restore inherited package '{a}'", "excl_drop", a) for a in sorted(o["excluded"] - self.excluded)],
            *[("+", f"Unlock '{a}::{ov}' (single-pkg keyword)", "pkg_ov", (a, ov)) for a, ov in sorted(self.overlay_pkg_kw.items()) if a not in new_add],
            *(("-" if a not in self.use_rules else "~", f"Remove USE rule for '{a}'" if a not in self.use_rules else f"USE {a} {' '.join(self.use_rules[a])}", "use_rm" if a not in self.use_rules else "use_set", a) for a in sorted(set(self.use_rules) | set(o["use_rules"])) if self.use_rules.get(a) != o["use_rules"].get(a)),
        ]
        for cm_s, om_s, is_u in ((self.services, o["services"], False), (self.user_services, o["user_services"], True)):
            for u in sorted(set(cm_s) | set(om_s)):
                if cm_s.get(u) != om_s.get(u):
                    act = "rm" if u not in cm_s else ("disable" if cm_s[u] else "enable")
                    tag, verb = {"rm": ("~", "Clear service override"), "disable": ("-", "Disable service"), "enable": ("+", "Enable service")}[act]
                    ops.append((tag, f"{verb} '{'-' if act == 'disable' else ''}{u}'{' (user)' if is_u else ''}", "svc", (act, u, is_u)))
        return ops + [("~", f"host.toml {lbl}: {fmt}", "net", None) for lbl, cv, ov, fmt in (("ssh_port", self.ssh_port, o["ssh_port"], f"{o['ssh_port']} -> {self.ssh_port}"), ("open_tcp_ports", self.open_tcp, o["open_tcp"], ", ".join(self.open_tcp) or "(none)"), ("open_udp_ports", self.open_udp, o["open_udp"], ", ".join(self.open_udp) or "(none)"), ("forward_policy", (self.fwd_policy, self.explicit_fwd), (o["fwd_policy"], o["explicit_fwd"]), f"{o['fwd_policy']} -> {self.fwd_policy}")) if cv != ov]
    def diff_lines(self) -> list[tuple[str, str]]:
        return [(t, d) for t, d, _, _ in self._plan()]

    def commit(self, ctx: Context, spec: HostSpec, *, with_overlays: bool = False) -> dict[str, object]:
        ops, new_ov = self._plan(), []
        kinds = {k for _, _, k, _ in ops}
        for _, _, k, arg in ops:
            if k in ("mixin_add", "mixin_rm"):
                new_ov.extend(mix_ops.add_mixin(ctx, spec, self.host_arch, str(arg), with_overlays=with_overlays)) if k == "mixin_add" else mix_ops.rm_mixin(ctx, spec, str(arg))
                spec = system.resolve_host(ctx, spec.host)
            elif k in ("ov_set", "ov_rm"):
                if k == "ov_set":
                    ov_st, ov_uri = self.overlays[str(arg)]
                    mix_ops.add_overlay(ctx, spec, str(arg), uri=ov_uri, sync_type=ov_st, all_keywords=False)
                    if ov_st != "local" and ov_uri != "local":
                        new_ov.append(str(arg))
                else:
                    mix_ops.rm_overlay(ctx, spec, str(arg))
            elif k in ("pkg_pick", "pkg_add", "pkg_ov"):
                new_ov.extend(mix_ops.pick_from_mixin(ctx, spec, self.picked_from[str(arg)], [str(arg)], with_overlays=with_overlays)) if k == "pkg_pick" else (mix_ops.add_package(ctx, spec, self.host_arch, str(arg)) if k == "pkg_add" else mix_ops.unlock_overlay_keyword(ctx, spec, self.host_arch, str(arg[0]), str(arg[1])))  # type: ignore[index]
            elif k in ("use_rm", "use_set"):
                mix_ops.set_use_flags(ctx, spec, str(arg), [] if k == "use_rm" else self.use_rules[str(arg)], remove=(k == "use_rm"), replace=True)
            elif k == "svc":
                mix_ops.set_service(ctx, spec, str(arg[0]), [str(arg[1])], user=bool(arg[2]))  # type: ignore[index]
        if pkg_edits := [(op[2], str(op[3])) for op in ops if op[2] in ("pkg_drop", "excl_add", "excl_drop")]:
            mix_ops.apply_package_edits(ctx, spec, pkg_edits)
        if "net" in kinds:
            mix_ops.write_host_network_config(ctx, spec, ssh_port=self.ssh_port, open_tcp_ports=self.open_tcp, open_udp_ports=self.open_udp, forward_policy=self.fwd_policy, explicit_forward_policy=self.explicit_fwd)
        return {"changed_portage": bool(kinds & {"mixin_add", "mixin_rm", "ov_set", "ov_rm", "pkg_pick", "pkg_add", "pkg_ov", "pkg_drop", "excl_add", "excl_drop", "use_rm", "use_set"}), "changed_services": bool(kinds & {"mixin_add", "mixin_rm", "svc"}), "changed_etc": bool(kinds & {"mixin_add", "mixin_rm", "net"}), "did_add_or_use": bool(kinds & {"mixin_add", "pkg_pick", "pkg_add", "pkg_ov", "excl_drop", "use_set"}), "did_remove": bool(kinds & {"mixin_rm", "pkg_drop", "excl_add"}), "new_overlays": new_ov}
