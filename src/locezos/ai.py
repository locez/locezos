"""AI-native interfaces for LocezOS: `locezos context` (single-shot host snapshot) & `locezos verify` (pre-approval gate)."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import shutil
import socket

from . import config, doctor, hardware, layers, mix_ops, mixins as mixin_lib, portage, system, ui
from .context import Context, HostSpec

PLACEMENT_CONSTRAINTS: dict[str, str] = {
    "upstream_mixin": "profiles/mixins/<domain>/ in locezos: reusable across any user; core/desktop must stay pure ::gentoo and binpkg-friendly (no global USE flags).",
    "garden_mixin_override": "<garden>/profiles/mixins/<name>/ with parent 'locezos:mixins/<name>': personal preference shared across your hosts without forking upstream.",
    "garden_custom_mixin": "<garden>/profiles/mixins/<custom>/: personal stack shared by 2+ hosts in your garden.",
    "host_profile": "<garden>/profiles/hosts/<host>/{parent,make.defaults,packages,package.use,package.mask}: single-host hardware & overrides (no '*/*' or 'USE_EXPAND:' in package.use/keywords; packages sorted).",
    "host_portage": "<garden>/hosts/<host>/{make.conf,repos.conf/,binrepos.conf/,package.accept_keywords/00-overlays}: host Portage config & overlay keywords (fold zz-autounmask cleanly).",
    "host_toml": "<garden>/hosts/<host>/host.toml: declarative [network] parameters (ssh_port, open_tcp_ports, open_udp_ports, forward_policy) rendered into hardening etc/*.tmpl.",
    "hardware_toml": "profiles/hardware.toml (upstream or garden override): hardware-conditional init tuning rules; never hardcode hardware rules in Python.",
    "managed_etc": "hosts/common/etc/ -> mixin/etc/ -> garden common/etc/ -> host/etc/: 4-layer merge; tracked in /var/lib/locezos/managed-etc.json; never overwrite /etc/gitconfig.",
    "privacy_rule": "Public repos must NEVER contain secrets, private keys, tokens, LAN IPs, MAC addresses, or disk UUIDs.",
}


def _git_summary(repo_dir: Path) -> dict[str, object]:
    if not (repo_dir / ".git").exists() or not shutil.which("git"):
        return {"is_git": False, "dirty_files": [], "diff_stat": ""}
    st = system.run(["git", "-C", str(repo_dir), "status", "--short"], check=False, capture=True)
    diff = system.run(["git", "-C", str(repo_dir), "diff", "--stat"], check=False, capture=True)
    return {
        "is_git": True,
        "dirty_files": [line for line in st.stdout.splitlines() if line.strip()],
        "diff_stat": diff.stdout.strip(),
    }


def collect_context_snapshot(
    ctx: Context,
    spec: HostSpec,
    *,
    include_doctor: bool = True,
    probe_local: bool = True,
) -> dict[str, object]:
    """Assemble a single deterministic, machine-readable host + garden context snapshot."""
    host_arch = mix_ops.detect_host_arch(ctx, spec)
    is_local_host = spec.host == socket.gethostname()

    hw_data: dict[str, object] | None = None
    if probe_local and is_local_host:
        native_arch, is_native = system.detect_arch("auto")
        if is_native and native_arch == host_arch:
            hw = hardware.probe_hardware(host_arch)
            m_jobs, e_jobs = hardware.recommend_portage_jobs(hw.cpu_threads, hw.ram_gib)
            hw_data = {
                **asdict(hw),
                "form_factor": hw.form_factor,
                "recommended_make_jobs": m_jobs,
                "recommended_emerge_jobs": e_jobs,
            }

    available = mixin_lib.discover_mixins(ctx)
    active_names = system.active_mixin_names(spec)
    host_added, host_excluded = mix_ops.host_package_state(spec)
    inherited = mix_ops.inherited_mixin_packages(spec)
    prof, world, missing = portage.load_profile_and_world(ctx)

    use_rules: dict[str, list[str]] = {}
    use_path = spec.prof_dir / "package.use"
    if use_path.is_dir():
        use_path = use_path / "90-host-mix"
    if use_path.is_file():
        for line in system.read_entries(use_path):
            parts = line.split()
            if len(parts) >= 2:
                use_rules[parts[0]] = parts[1:]

    sys_svcs = [{"unit": u, "disabled": d} for u, d in system.collect_service_entries(spec, "services")]
    usr_svcs = [{"unit": u, "disabled": d} for u, d in system.collect_service_entries(spec, "user-services")]

    declared_ov = {
        name: {"sync_type": stype, "sync_uri": suri, "source": ctx.rel_display(conf)}
        for name, (stype, suri, conf) in sorted(mix_ops.declared_overlays(spec).items())
        if name not in ctx.reserved_repos
    }

    host_cfg = system.load_host_config(spec)
    etc_vars = system.build_etc_template_vars(ctx, spec)

    p_changes = portage.plan_portage(ctx, spec)
    e_changes = layers.plan_etc(ctx, spec)
    svc_rows = layers.inspect_services(spec)
    es_rows = layers.inspect_eselect(spec)
    ks = layers.inspect_kernel(ctx, spec)

    doc_checks = [asdict(c) for c in doctor.run_doctor_checks(ctx, spec)] if include_doctor else []

    return {
        "schema_version": 1,
        "locezos_version": config.locezos_version(ctx.framework_root),
        "host": spec.host,
        "arch": host_arch,
        "is_local_host": is_local_host,
        "is_split_garden": ctx.is_split_garden,
        "paths": {
            "framework_root": str(ctx.framework_root),
            "garden_root": str(ctx.garden_root),
            "host_dir": str(spec.host_dir),
            "profile_dir": str(spec.prof_dir),
            "host_toml": str(spec.host_dir / "host.toml"),
            "etc_manifest": str(ctx.etc_manifest_path),
        },
        "hardware": hw_data,
        "active_mixins": active_names,
        "available_mixins": {
            name: {
                "tier": info.tier,
                "source": info.source,
                "arches": list(info.arches),
                "overlays": list(info.overlays),
                "binpkg_friendly": info.binpkg_friendly,
                "overrides_upstream": info.overrides_upstream,
                "summary": info.summary,
            }
            for name, info in sorted(available.items())
        },
        "packages": {
            "host_added": sorted(host_added),
            "host_excluded": sorted(host_excluded),
            "inherited_count": len(inherited),
            "profile_count": len(prof) if prof is not None else None,
            "world_count": len(world),
            "missing": missing,
            "adhoc_world": sorted(p for p in (world - prof) if not p.startswith("cross-")) if prof is not None else [],
        },
        "host_use_rules": use_rules,
        "services": {"system": sys_svcs, "user": usr_svcs},
        "network": {
            "host_toml": host_cfg.get("network", {}),
            "effective_ssh_port": int(etc_vars["ssh_port"]),
            "effective_tcp_ports": [p.strip() for p in etc_vars["tcp_ports"].split(",") if p.strip()],
            "effective_forward_policy": etc_vars["fwd_policy"],
        },
        "overlays": declared_ov,
        "drift": {
            "portage": p_changes,
            "etc": [
                {"action": ch.action, "dst": str(ch.dst), "src": ctx.rel_display(ch.src) if ch.src else None}
                for ch in e_changes
            ],
            "services_pending": [asdict(r) for r in svc_rows if not r.is_ok],
            "eselect_pending": [asdict(r) for r in es_rows if not r.is_ok],
            "kernel_state": ks.state,
        },
        "doctor": doc_checks,
        "git": {
            "garden": _git_summary(ctx.garden_root),
            **(
                {"framework": _git_summary(ctx.framework_root)}
                if ctx.is_split_garden
                else {}
            ),
        },
        "placement_rules": PLACEMENT_CONSTRAINTS,
    }


def run_verify(
    ctx: Context,
    spec: HostSpec,
    *,
    check_weave: bool = False,
    strict_lint: bool = True,
) -> dict[str, object]:
    """Run the unified non-destructive verification gate (lint + bloom plan + git diff + optional emerge -p)."""
    up_issues = mixin_lib.lint_repo(ctx, ctx.framework_root, is_upstream=True)
    garden_issues = mixin_lib.lint_repo(ctx, ctx.garden_root, is_upstream=False) if ctx.is_split_garden else []
    all_issues = [
        {"repo": ctx.repo_dst.name, "severity": sev, "location": loc, "message": msg}
        for sev, loc, msg in up_issues
    ] + [
        {"repo": ctx.garden_repo_name, "severity": sev, "location": loc, "message": msg}
        for sev, loc, msg in garden_issues
    ]
    lint_errors = sum(1 for i in all_issues if i["severity"] == "ERROR")
    lint_warns = sum(1 for i in all_issues if i["severity"] == "WARN")
    lint_ok = lint_errors == 0 and (not strict_lint or lint_warns == 0)

    portage_changes = portage.plan_portage(ctx, spec)
    etc_changes = layers.plan_etc(ctx, spec)
    changed_rels = [
        ch.dst.relative_to(Path("/etc"))
        for ch in etc_changes
        if ch.action in ("NEW", "UPDATE") or (ch.action == "PRUNE" and ch.dst.name != "nftables.conf")
    ]
    etc_hooks = [h.label for h in layers.plan_etc_hooks(changed_rels)]
    svc_pending = [r for r in layers.inspect_services(spec) if not r.is_ok]
    es_pending = [r for r in layers.inspect_eselect(spec) if not r.is_ok]
    ks = layers.inspect_kernel(ctx, spec)

    weave_res: dict[str, object] | None = None
    weave_ok = True
    if check_weave:
        if not shutil.which("emerge"):
            weave_res = {"ran": False, "ok": False, "error": "emerge not found on PATH"}
            weave_ok = False
        else:
            cmd = ["emerge", "-pv", "--ask=n", "--changed-use", "--noreplace", "@profile"]
            cp = system.run(cmd, check=False, capture=True)
            weave_ok = cp.returncode == 0
            tail_lines = [l for l in (cp.stdout + "\n" + cp.stderr).splitlines() if l.strip()][-25:]
            weave_res = {
                "ran": True,
                "ok": weave_ok,
                "returncode": cp.returncode,
                "command": " ".join(cmd),
                "output_tail": tail_lines,
                "note": "Reflects currently synced /etc/portage; run 'bloom portage' first if profile changed" if portage_changes else None,
            }

    git_info = {
        "garden": _git_summary(ctx.garden_root),
        **({"framework": _git_summary(ctx.framework_root)} if ctx.is_split_garden else {}),
    }

    overall_ok = lint_ok and weave_ok
    return {
        "ok": overall_ok,
        "host": spec.host,
        "lint": {
            "ok": lint_ok,
            "strict": strict_lint,
            "errors": lint_errors,
            "warnings": lint_warns,
            "issues": all_issues,
        },
        "bloom_plan": {
            "portage": portage_changes,
            "etc": [
                {"action": ch.action, "dst": str(ch.dst), "src": ctx.rel_display(ch.src) if ch.src else None}
                for ch in etc_changes
            ],
            "etc_hooks": etc_hooks,
            "services_pending": [asdict(r) for r in svc_pending],
            "eselect_pending": [asdict(r) for r in es_pending],
            "kernel_state": ks.state,
        },
        "weave_check": weave_res,
        "git": git_info,
    }


def cmd_context(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    snap = collect_context_snapshot(
        ctx,
        spec,
        include_doctor=not args.no_doctor,
        probe_local=not args.no_probe,
    )
    if args.json:
        print(json.dumps(snap, indent=2, ensure_ascii=False))
        return

    ui.banner(f"✿ {ctx.brand} · Context ✦ host: {spec.host} ({snap['arch']})")
    paths = snap["paths"]  # type: ignore[index]
    ui.ok(f"Framework  {paths['framework_root']}")
    ui.ok(f"Garden     {paths['garden_root']} ({'split' if snap['is_split_garden'] else 'single-repo'})")
    ui.ok(f"Mixins     {', '.join(snap['active_mixins']) or '(none)'}")  # type: ignore[arg-type]
    pkgs = snap["packages"]  # type: ignore[index]
    ui.ok(f"Packages   +{len(pkgs['host_added'])} host · -{len(pkgs['host_excluded'])} excl · @profile {pkgs['profile_count']} · world {pkgs['world_count']}")
    net = snap["network"]  # type: ignore[index]
    ui.ok(f"Network    ssh={net['effective_ssh_port']} · tcp={','.join(net['effective_tcp_ports'])} · fwd={net['effective_forward_policy']}")
    ui.info(f"Tip: pass '--json' to emit the complete structured snapshot for AI agents.")


def cmd_verify(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    report = run_verify(ctx, spec, check_weave=args.weave, strict_lint=not args.no_strict)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
        if not report["ok"]:
            raise SystemExit(1)
        return

    ui.banner(f"✿ {ctx.brand} · Verify ✦ host: {spec.host}{' [+weave]' if args.weave else ''}")

    lint_info = report["lint"]  # type: ignore[index]
    ui.heading("1. Strict Schema & Profile Lint")
    if lint_info["ok"]:
        ui.ok("All profiles, mixins.toml, hardware.toml, host.toml & garden.toml passed strict lint")
    else:
        for iss in lint_info["issues"]:
            msg = f"[{iss['repo']}] {iss['location']}: {iss['message']}"
            if iss["severity"] == "ERROR":
                ui.fail(msg)
            else:
                ui.warn(msg)

    bp = report["bloom_plan"]  # type: ignore[index]
    ui.heading("2. Dry-Run Bloom Impact")
    if not (bp["portage"] or bp["etc"] or bp["services_pending"] or bp["eselect_pending"] or bp["kernel_state"] == "SEED"):
        ui.ok("No pending config changes (already in full bloom)")
    else:
        for ch in bp["portage"][:12]:
            ui.warn(f"portage  {ch}")
        for ch in bp["etc"][:15]:
            ui.warn(f"etc      [{ch['action']}] {ch['dst']}" + (f" <- {ch['src']}" if ch["src"] else ""))
        for h in bp["etc_hooks"]:
            ui.info(f"hook     {h}")
        for s in bp["services_pending"]:
            scope = "user" if s["is_user"] else "system"
            act = "DISABLE" if s["want_disable"] else "ENABLE"
            ui.warn(f"service  [{act}] ({scope}) {s['unit']} ({s['state']})")

    if report["weave_check"] is not None:
        wc = report["weave_check"]  # type: ignore[index]
        ui.heading("3. Portage @profile Dependency Check (emerge -p)")
        if wc["ok"]:
            ui.ok("emerge -p @profile resolved cleanly")
        else:
            ui.fail(f"emerge -p @profile failed (rc={wc.get('returncode')})")
            for line in wc.get("output_tail", [])[-10:]:
                print(f"    {line}")

    git_g = report["git"]["garden"]  # type: ignore[index]
    if git_g["dirty_files"]:
        ui.heading(f"Git Review Summary ({ctx.garden_repo_name})")
        for line in git_g["dirty_files"][:20]:
            print(f"  {line}")

    print()
    if report["ok"]:
        print(ui.paint("mint", f"🌸 ✦ VERIFY PASSED — ready for human review & '{ctx.prog} bloom' ✦"))
    else:
        print(ui.paint("coral", "✖ VERIFY FAILED — fix issues above before applying."))
        raise SystemExit(1)
