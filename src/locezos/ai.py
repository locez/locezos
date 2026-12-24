"""AI-native interfaces: `locezos status context` (single-shot snapshot) & `locezos doctor verify` (pre-approval gate)."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import shutil

from . import config, doctor, grimoire, hardware, kernel, layers, mix_ops, mixins as mixin_lib, pacman, portage, system, ui
from .context import Context, HostSpec

PLACEMENT_CONSTRAINTS: dict[str, str] = {
    "upstream_mixin": "profiles/mixins/<domain>/ in locezos: reusable across users; core/desktop pure ::gentoo & binpkg-friendly.",
    "garden_mixin_override": "<garden>/profiles/mixins/<name>/ (parent 'locezos:mixins/<name>'): personal override across your fleet.",
    "garden_custom_mixin": "<garden>/profiles/mixins/<custom>/: personal stack shared by 2+ hosts in your garden.",
    "host_profile": "<garden>/profiles/hosts/<host>/{parent,make.defaults,packages,package.use,package.mask}: single-host overrides (no '*/*' or 'USE_EXPAND:').",
    "host_portage": "All Portage semantics (base_profile, binhost, mirror, emerge_jobs, v3, l10n, packages, exclude, overlays incl. 'local', use, keywords, mask, make_conf, make_defaults, crossdev, eselect) belong in [portage]; raw non-colliding Portage files (env/, package.env/, sets.conf, bashrc, patches/, postsync.d/) belong in [etc.\"portage/...\"] or [files.\"/etc/portage/...\"] (classic hosts use hosts/<host>/).",
    "host_toml": "<garden>/hosts/<host>/host.toml: single-file unified host manifest ([host], [hardware], [portage] semantic intent, [services], [system], [users.<name>], [network], [storage], [etc.\"<rel>\"] incl. [etc.\"portage/...\"], and [files.\"/<abs>\"] under /etc, /boot/loader, /usr/local with inline content or host-relative source); hosts without [host] remain classic multi-file.",
    "hardware_toml": "profiles/hardware.toml (upstream or garden override): declarative hardware init tuning rules.",
    "managed_etc": "Unified FHS projection across /etc (4-layer common -> mixin -> garden common -> host + [etc]/[files]), /boot/loader, and /usr/local; tracked in managed-etc.json and unified reversible /var/lib/locezos/effects.json ledger (KEEP_MODIFIED safety, empty-dir pruning); never overwrite /etc/gitconfig or zz-autounmask.",
    "cordis_3_rules": "Rule 1: declare semantic Portage intent in [portage]. Rule 2: project raw FHS files via [etc.\"...\"] (incl. [etc.\"portage/...\"]) or [files.\"/...\"] under /etc, /boot/loader, /usr/local tracked in effects.json. Rule 3: validate every edit via 'locezos doctor verify' before 'locezos bloom'.",
    "privacy_rule": "Public repos must NEVER contain secrets, private keys, tokens, LAN IPs, MAC addresses, or disk UUIDs.",
}

def _git_summary(repo_dir: Path, v2: str | None) -> dict[str, object]:
    if not (repo_dir / ".git").exists() or v2 is None:
        return {"is_git": False, "dirty_files": [], "diff_stat": ""}
    dirty = [f"{p[0] if p[0] == '?' else p[1]} {p[-1]}" if len(p := ln.split()) > 1 else ln for ln in v2.splitlines() if ln and not ln.startswith("#")]
    return {"is_git": True, "dirty_files": dirty, "diff_stat": (system.git_out(repo_dir, "diff", "--stat") or "").strip() if dirty else ""}
_git_block = lambda ctx, v2: {"garden": _git_summary(ctx.garden_root, v2.get(ctx.garden_root)), **({"framework": _git_summary(ctx.framework_root, v2.get(ctx.framework_root))} if ctx.is_split_garden else {})}
_drift_dict = lambda ctx, st, *, hooks=False: {"portage": st["portage"], "etc": layers.etc_change_dicts(ctx, st["etc"]), **({"etc_hooks": [h.label for h in st["etc_hooks"]]} if hooks else {}), "services_pending": [asdict(r) for r in st["services"] if not r.is_ok], "eselect_pending": [asdict(r) for r in st["eselect"] if not r.is_ok], "kernel_state": st["kernel"].state}
def collect_context_snapshot(ctx: Context, spec: HostSpec, *, include_doctor: bool = True, probe_local: bool = True) -> dict[str, object]:
    gprocs, fproc = doctor.spawn_probes(ctx, want_git=True, want_failed=include_doctor)
    hcfg = system.load_host_config(spec)
    is_uni = grimoire.is_unified_data(hcfg)
    host_arch = str(hcfg["host"]["arch"]) if (is_uni and hcfg["host"].get("arch") in config.VALID_ARCHES) else mix_ops.detect_host_arch(ctx, spec)
    is_local = spec.host == os.uname().nodename
    hw_data: dict[str, object] | None = None
    if probe_local and is_local and system.detect_arch("auto") == (host_arch, True):
        hw = hardware.probe_hardware(host_arch)
        mj, ej = hardware.recommend_portage_jobs(hw.cpu_threads, hw.ram_gib)
        hw_data = {**asdict(hw), "form_factor": hw.form_factor, "recommended_make_jobs": mj, "recommended_emerge_jobs": ej}
    if spec.provider == "pacman":
        pm = hcfg.get("pacman") if isinstance(hcfg.get("pacman"), dict) else {}
        host_added = {str(p) for p in (pm.get("packages") or ()) if isinstance(p, str)} | {str(p) for p in (pm.get("aur") or ()) if isinstance(p, str)}
        host_excluded = {str(e) for e in (pm.get("exclude") or ()) if isinstance(e, str)}
        use_rules: dict[str, list[str]] = {}
        prof, world, missing, adhoc = pacman.load_declared_and_installed(spec)
    elif is_uni:
        pt = hcfg.get("portage") if isinstance(hcfg.get("portage"), dict) else {}
        host_added = {p.partition("::")[0] for p in (pt.get("packages") or ()) if isinstance(p, str)}
        host_excluded = {e for e in (pt.get("exclude") or ()) if isinstance(e, str)}
        use_rules = {str(a): [str(f) for f in fs] for a, fs in sorted((pt.get("use") or {}).items()) if isinstance(fs, list)}
        prof, world, missing = portage.load_profile_and_world(ctx)
        adhoc = portage.world_breakdown(prof, world)[2]
    else:
        host_added, host_excluded = mix_ops.host_package_state(spec)
        use_rules = system.read_use_rules(spec.prof_dir / "package.use")
        prof, world, missing = portage.load_profile_and_world(ctx)
        adhoc = portage.world_breakdown(prof, world)[2]
    etc_vars, st = system.build_etc_template_vars(ctx, spec), layers.inspect_host_state(ctx, spec)
    git_v2, failed = doctor.drain_probes(gprocs, fproc)
    doc_checks = [asdict(c) for c in doctor.run_doctor_checks(ctx, spec, git_outputs=git_v2, failed_units=failed)] if include_doctor else []
    overlays = {n: {"sync_type": stp, "sync_uri": uri, "source": ctx.rel_display(cf)} for n, (stp, uri, cf) in sorted(mix_ops.declared_overlays(spec).items()) if n not in ctx.reserved_repos}
    if is_uni and isinstance(pt := hcfg.get("portage"), dict) and isinstance(u_ovs := pt.get("overlays"), dict):
        ht_src = ctx.rel_display(spec.host_dir / "host.toml")
        for n, uri in sorted(u_ovs.items()):
            if isinstance(n, str) and n not in ctx.reserved_repos and isinstance(uri, str):
                st_type = uri if uri in ("auto", "local") else ("rsync" if uri.startswith("rsync://") else "git")
                overlays[n] = {"sync_type": st_type, "sync_uri": uri, "source": ht_src}
    crossdev = (grimoire.extract_crossdev_entries(hcfg) if is_uni else []) or system.read_entries(spec.host_dir / "crossdev.targets")
    extra_files = sorted(k for k in hcfg["files"] if isinstance(k, str)) if (is_uni and isinstance(hcfg.get("files"), dict)) else []
    active_fibers: list[str] = []
    fiber_collision: str | None = None
    try:
        active_fibers = list(layers.build_host_fibers(ctx, spec).active_fibers())
    except kernel.EffectCollisionError as exc:
        fiber_collision = str(exc)
    except ValueError:
        pass
    return {
        "schema_version": 1, "locezos_version": config.locezos_version(ctx.framework_root), "host": spec.host, "arch": host_arch, "provider": spec.provider, **({"portage_frontend": portage.resolve_frontend(spec, strict=False)} if spec.provider == "portage" else {}), "is_local_host": is_local, "is_split_garden": ctx.is_split_garden,
        "paths": {"framework_root": str(ctx.framework_root), "garden_root": str(ctx.garden_root), "host_dir": str(spec.host_dir), "profile_dir": str(spec.prof_dir), "host_toml": str(spec.host_dir / "host.toml"), "etc_manifest": str(ctx.etc_manifest_path)},
        "hardware": hw_data, "active_mixins": system.active_mixin_names(spec), "active_fibers": active_fibers,
        **({"fiber_collision": fiber_collision} if fiber_collision is not None else {}),
        "available_mixins": {n: {"tier": i.tier, "source": i.source, "arches": list(i.arches), "providers": list(i.providers), "overlays": list(i.overlays), "binpkg_friendly": i.binpkg_friendly, "overrides_upstream": i.overrides_upstream, "summary": i.summary} for n, i in sorted(mixin_lib.discover_mixins(ctx).items())},
        "packages": {"host_added": sorted(host_added), "host_excluded": sorted(host_excluded), "inherited_count": len(mix_ops.inherited_mixin_packages(spec)), "profile_count": len(prof) if prof is not None else None, "world_count": len(world), "missing": missing, "adhoc_world": adhoc},
        "crossdev": crossdev, "extra_files": extra_files,
        "host_use_rules": use_rules,
        "services": {k: [{"unit": u, "disabled": d} for u, d in system.collect_service_entries(spec, fn)] for k, fn in (("system", "services"), ("user", "user-services"))},
        "network": {"host_toml": hcfg.get("network", {}), "effective_ssh_port": int(etc_vars["ssh_port"]), "effective_tcp_ports": [p.strip() for p in etc_vars["tcp_ports"].split(",") if p.strip()], "effective_forward_policy": etc_vars["fwd_policy"]},
        "overlays": dict(sorted(overlays.items())),
        "drift": _drift_dict(ctx, st), "doctor": doc_checks, "git": _git_block(ctx, git_v2), "placement_rules": PLACEMENT_CONSTRAINTS,
    }

def run_verify(ctx: Context, spec: HostSpec, *, check_weave: bool = False, strict_lint: bool = True) -> dict[str, object]:
    gprocs, _ = doctor.spawn_probes(ctx, want_git=True, want_failed=False)
    issues = [{"repo": lbl, "severity": s, "location": loc, "message": m} for lbl, r, up in ctx.repo_roots for s, loc, m in mixin_lib.lint_repo(ctx, r, is_upstream=up)]
    le, lw = sum(1 for i in issues if i["severity"] == "ERROR"), sum(1 for i in issues if i["severity"] == "WARN")
    lint_ok, st, weave_res, weave_ok = (le == 0 and (not strict_lint or lw == 0)), layers.inspect_host_state(ctx, spec), None, True
    if check_weave:
        if spec.provider == "pacman":
            if not shutil.which("pacman"):
                weave_res, weave_ok = {"ran": False, "ok": False, "error": "pacman not found on PATH"}, False
            else:
                _, _, miss_p, _ = pacman.load_declared_and_installed(spec)
                weave_res, weave_ok = {"ran": True, "ok": True, "returncode": 0, "command": "pacman -Qq", "missing": miss_p}, True
        elif spec.provider == "portage":
            env_fe = os.environ.get("LOCEZOS_PORTAGE_FRONTEND", "").strip().lower()
            pref = env_fe if env_fe in ("auto", "mortis", "emerge") else grimoire.configured_portage_frontend(spec.host_dir)
            if pref == "mortis" and not shutil.which("mortis"):
                weave_res, weave_ok = {"ran": False, "ok": False, "frontend": "mortis", "error": "mortis not found on PATH"}, False
            else:
                fe = "mortis" if (pref in ("auto", "mortis") and shutil.which("mortis")) else "emerge"
                if not shutil.which(fe):
                    weave_res, weave_ok = {"ran": False, "ok": False, "frontend": fe, "error": f"{fe} not found on PATH"}, False
                else:
                    cmd = portage.build_verify_cmd(fe)
                    cp = system.run(cmd, check=False, capture=True)
                    weave_ok = cp.returncode == 0
                    weave_res = {"ran": True, "ok": weave_ok, "frontend": fe, "returncode": cp.returncode, "command": " ".join(cmd), "output_tail": [l for l in (cp.stdout + "\n" + cp.stderr).splitlines() if l.strip()][-25:], "note": "Reflects currently synced /etc/portage; run 'bloom portage' first if profile changed" if st["portage"] else None}
    git_v2, _ = doctor.drain_probes(gprocs, None)
    return {"ok": lint_ok and weave_ok, "host": spec.host, "lint": {"ok": lint_ok, "strict": strict_lint, "errors": le, "warnings": lw, "issues": issues}, "bloom_plan": _drift_dict(ctx, st, hooks=True), "weave_check": weave_res, "git": _git_block(ctx, git_v2)}
def cmd_context(ctx: Context, args: argparse.Namespace) -> None:
    snap = collect_context_snapshot(ctx, spec := system.resolve_host(ctx, args.host), include_doctor=not args.no_doctor, probe_local=not args.no_probe)
    if args.json:
        print(json.dumps(snap, indent=2, ensure_ascii=False))
        return
    ui.banner(f"✿ {ctx.brand} · Context ✦ host: {spec.host} ({snap['arch']})")
    paths, pkgs, net = snap["paths"], snap["packages"], snap["network"]  # type: ignore[index]
    ui.ok(f"Framework  {paths['framework_root']}\n  Garden     {paths['garden_root']} ({'split' if snap['is_split_garden'] else 'single-repo'})")
    ui.ok(f"Mixins     {', '.join(snap['active_mixins']) or '(none)'}\n  Packages   +{len(pkgs['host_added'])} host · -{len(pkgs['host_excluded'])} excl · @profile {pkgs['profile_count']} · world {pkgs['world_count']}")  # type: ignore[arg-type]
    ui.ok(f"Network    ssh={net['effective_ssh_port']} · tcp={','.join(net['effective_tcp_ports'])} · fwd={net['effective_forward_policy']}")
    ui.info("Tip: pass '--json' to emit the complete structured snapshot for AI agents.")
def cmd_verify(ctx: Context, args: argparse.Namespace) -> None:
    rep = run_verify(ctx, spec := system.resolve_host(ctx, args.host), check_weave=args.weave, strict_lint=not args.no_strict)
    if args.json:
        print(json.dumps(rep, indent=2, ensure_ascii=False))
    else:
        ui.banner(f"✿ {ctx.brand} · Verify ✦ host: {spec.host}{' [+weave]' if args.weave else ''}")
        li, bp = rep["lint"], rep["bloom_plan"]  # type: ignore[index]
        ui.heading("1. Strict Schema & Profile Lint")
        if li["ok"]:
            ui.ok("All profiles & manifests passed strict lint")
        else:
            for i in li["issues"]:
                (ui.fail if i["severity"] == "ERROR" else ui.warn)(f"[{i['repo']}] {i['location']}: {i['message']}")
        ui.heading("2. Dry-Run Bloom Impact")
        rows = [
            *((ui.warn, f"portage  {c}") for c in bp["portage"][:12]),
            *((ui.warn, f"etc      [{c['action']}] {c['dst']}" + (f" <- {c['src']}" if c["src"] else "")) for c in bp["etc"][:15]),
            *((ui.info, f"hook     {h}") for h in bp["etc_hooks"]),
            *((ui.warn, f"service  [{'DISABLE' if s['want_disable'] else 'ENABLE'}] ({'user' if s['is_user'] else 'system'}) {s['unit']} ({s['state']})") for s in bp["services_pending"]),
        ]
        if not rows and not bp["eselect_pending"] and bp["kernel_state"] != "SEED":
            ui.ok("No pending config changes (already in full bloom)")
        else:
            for fn, msg in rows:
                fn(msg)
        if (wc := rep["weave_check"]) is not None:
            wcmd = wc.get("command") or "emerge -p @profile"
            ui.heading(f"3. Package Dependency Check ({wc.get('frontend', spec.provider)})")
            if wc["ok"]:
                ui.ok(f"{wcmd} resolved cleanly")
            else:
                ui.fail(f"{wcmd} failed (rc={wc.get('returncode')})")
                print("\n".join(f"    {l}" for l in wc.get("output_tail", [])[-10:]))
        if dirty := rep["git"]["garden"]["dirty_files"]:  # type: ignore[index]
            ui.heading(f"Git Review Summary ({ctx.garden_repo_name})")
            print("\n".join(f"  {l}" for l in dirty[:20]))
        print("\n" + (ui.paint("mint", f"🌸 ✦ VERIFY PASSED — ready for human review & '{ctx.prog} bloom' ✦") if rep["ok"] else ui.paint("coral", "✖ VERIFY FAILED — fix issues above before applying.")))
    if not rep["ok"]:
        raise SystemExit(1)
