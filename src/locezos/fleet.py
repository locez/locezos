"""Self-update (`locezos update`) and parallel multi-host fleet orchestration (`locezos garden`)."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
import json
import os
import shlex
import shutil
import socket
import sys
from pathlib import Path

from . import deploy, doctor, layers, system, ui
from .context import Context


@dataclass(frozen=True)
class FleetHost:
    name: str
    ssh: str | None = None
    port: int = 22
    alias: str = "locezos"
    local: bool = False


def load_fleet_hosts(ctx: Context, filter_names: list[str] | None = None) -> list[FleetHost]:
    """Load fleet hosts from optional `<garden>/garden.toml`, falling back to `<garden>/hosts/*`."""
    local_hn = socket.gethostname()
    toml_path = ctx.garden_root / "garden.toml"
    configured: dict[str, FleetHost] = {}

    if toml_path.is_file():
        data = system.load_toml(toml_path)
        hosts_tbl = data.get("hosts", {})
        if isinstance(hosts_tbl, dict):
            for name, cfg in hosts_tbl.items():
                if not isinstance(cfg, dict):
                    continue
                is_local = bool(cfg.get("local", name == local_hn))
                configured[name] = FleetHost(
                    name=name,
                    ssh=str(cfg["ssh"]) if "ssh" in cfg else (None if is_local else name),
                    port=int(cfg.get("port", 22)),
                    alias=str(cfg.get("alias", ctx.prog)),
                    local=is_local,
                )

    hosts_dir = ctx.garden_root / "hosts"
    discovered = (
        sorted(p.name for p in hosts_dir.iterdir() if p.is_dir() and p.name != "common")
        if hosts_dir.is_dir()
        else []
    )
    for name in discovered:
        if name not in configured:
            is_local = name == local_hn
            configured[name] = FleetHost(
                name=name,
                ssh=None if is_local else name,
                port=22,
                alias=ctx.prog,
                local=is_local,
            )

    hosts = [configured[k] for k in sorted(configured)]
    if filter_names:
        wanted = set(filter_names)
        missing = sorted(wanted - set(configured))
        if missing:
            ui.die(f"unknown fleet host(s): {', '.join(missing)} (available: {', '.join(sorted(configured))})")
        hosts = [h for h in hosts if h.name in wanted]
    return hosts


def _pull_git_repo(label: str, repo_dir: Path, *, dry_run: bool) -> bool:
    if not (repo_dir / ".git").exists() or not shutil.which("git"):
        ui.info(f"Skipped {label} ({repo_dir} is not a git repo)")
        return False

    st = system.run(["git", "-C", str(repo_dir), "status", "--porcelain"], check=False, capture=True)
    if st.stdout.strip():
        ui.warn(f"Skipped pulling {label} ({repo_dir} has uncommitted local changes)")
        return False

    before = system.run(["git", "-C", str(repo_dir), "rev-parse", "--short", "HEAD"], check=False, capture=True).stdout.strip()
    if dry_run:
        system.run(["git", "-C", str(repo_dir), "fetch", "--quiet"], check=False, capture=True)
        cnt = system.run(["git", "-C", str(repo_dir), "rev-list", "--count", "HEAD..@{u}"], check=False, capture=True)
        behind = int(cnt.stdout.strip()) if cnt.returncode == 0 and cnt.stdout.strip().isdigit() else 0
        if behind:
            ui.warn(f"[PULL] {label}: {behind} new commit(s) available (HEAD={before})")
            return True
        ui.ok(f"{label}: already up to date ({before})")
        return False

    cp = system.run(["git", "-C", str(repo_dir), "pull", "--ff-only"], check=False, capture=True)
    if cp.returncode != 0:
        detail = (cp.stderr or cp.stdout).strip().splitlines()[:2]
        ui.warn(f"git pull failed for {label}: {' | '.join(detail)}")
        return False
    after = system.run(["git", "-C", str(repo_dir), "rev-parse", "--short", "HEAD"], check=False, capture=True).stdout.strip()
    if before != after:
        ui.ok(f"Updated {label}: {before} -> {after}")
        return True
    ui.ok(f"{label}: already up to date ({after})")
    return False


def run_update(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    ui.banner(f"✿ {ctx.brand} · Update ✦ host: {spec.host}{' [preview]' if args.dry_run else ''}")

    ui.heading("Syncing LocezOS & garden git repositories")
    _pull_git_repo(ctx.repo_dst.name, ctx.framework_root, dry_run=args.dry_run)
    if ctx.is_split_garden:
        _pull_git_repo(ctx.garden_repo_name, ctx.garden_root, dry_run=args.dry_run)

    if not args.no_bloom:
        spec = system.resolve_host(ctx, args.host)
        for layer in layers.LAYERS:
            layer.reconcile(ctx, spec, dry_run=args.dry_run, explicit=False)


def _ssh_json_probe(fh: FleetHost, subcmd_args: str) -> dict:
    remote_cmd = f"sh -c {shlex.quote(f'{fh.alias} --host {fh.name} {subcmd_args}')}"
    try:
        cp = system.run(
            ["ssh", *deploy.ssh_opts(fh.port), fh.ssh or fh.name, remote_cmd],
            check=False,
            capture=True,
        )
    except Exception as exc:
        return {"host": fh.name, "reachable": False, "local": False, "error": str(exc)}
    if cp.returncode != 0:
        err = (cp.stderr or cp.stdout).strip().splitlines()[:1]
        return {"host": fh.name, "reachable": False, "local": False, "error": err[0] if err else f"ssh exit {cp.returncode}"}
    try:
        data = json.loads(cp.stdout)
        return {"reachable": True, "local": False, **data}
    except json.JSONDecodeError:
        return {"host": fh.name, "reachable": False, "local": False, "error": "invalid JSON (upgrade remote locezos)"}


def _probe_fleet_host(ctx: Context, fh: FleetHost) -> dict:
    if fh.local:
        try:
            return {"reachable": True, "local": True, **layers.collect_card_data(ctx, fh.name)}
        except (SystemExit, Exception) as exc:
            return {"host": fh.name, "reachable": False, "local": True, "error": str(exc) or "host config not found"}
    return _ssh_json_probe(fh, "card --json")


def _probe_fleet_doctor(ctx: Context, fh: FleetHost) -> dict:
    if fh.local:
        try:
            spec = system.resolve_host(ctx, fh.name)
            checks = doctor.run_doctor_checks(ctx, spec)
            return {
                "host": fh.name,
                "reachable": True,
                "local": True,
                "ok": all(c.status == "ok" for c in checks),
                "checks": [asdict(c) for c in checks],
            }
        except (SystemExit, Exception) as exc:
            return {"host": fh.name, "reachable": False, "local": True, "error": str(exc) or "host config not found"}
    return _ssh_json_probe(fh, "doctor --json")


def _run_fleet_action(ctx: Context, fh: FleetHost, subcmd: str, *, dry_run: bool, interactive: bool = False) -> tuple[str, int, str]:
    extra = " --dry-run" if dry_run else ""
    try:
        if fh.local:
            argv = [
                sys.executable, "-m", "locezos",
                "--garden", str(ctx.garden_root),
                "--host", fh.name,
                subcmd,
                *(["--dry-run"] if dry_run else []),
            ]
            cp = system.run(argv, check=False, capture=not interactive)
            out = "" if interactive else (cp.stdout + cp.stderr).strip()
            return fh.name, cp.returncode, out

        remote_cmd = f"sh -c {shlex.quote(f'{fh.alias} --host {fh.name} {subcmd}{extra}')}"
        cp = system.run(
            ["ssh", *deploy.ssh_opts(fh.port), fh.ssh or fh.name, remote_cmd],
            check=False,
            capture=True,
        )
        return fh.name, cp.returncode, (cp.stdout + cp.stderr).strip()
    except Exception as exc:
        return fh.name, 1, str(exc)


def _cmd_garden_doctor(ctx: Context, fleet: list[FleetHost], args: argparse.Namespace) -> None:
    with ThreadPoolExecutor(max_workers=min(8, len(fleet))) as pool:
        rows = list(pool.map(lambda fh: _probe_fleet_doctor(ctx, fh), fleet))

    all_ok = all(r.get("reachable") and r.get("ok") for r in rows)
    if args.json:
        print(json.dumps({"garden": ctx.garden_repo_name, "ok": all_ok, "hosts": rows}, indent=2, ensure_ascii=False))
        if getattr(args, "strict", False) and not all_ok:
            raise SystemExit(1)
        return

    ui.banner(f"✿ {ctx.brand} · Garden Doctor ✦ {ctx.garden_repo_name} ({len(rows)} host(s))")
    print(ui.paint("mist", f"  {'HOST':<14} {'HEALTH':<20} {'ISSUES':<18} TOP FIX"))
    for row in rows:
        hname = row.get("host", "?")
        loc_tag = "*" if row.get("local") else " "
        if not row.get("reachable"):
            err = row.get("error", "unreachable")
            print(f"  {ui.paint('sakura', f'{hname + loc_tag:<14}')} {ui.paint('coral', f'✖ offline ({err})')}")
            continue
        checks = row.get("checks", [])
        n_fail = sum(1 for c in checks if c.get("status") == "fail")
        n_warn = sum(1 for c in checks if c.get("status") == "warn")
        if n_fail:
            health = ui.paint("coral", f"{'✖ ' + str(n_fail) + ' fail':<20}")
        elif n_warn:
            health = ui.paint("gold", f"{'✿ ' + str(n_warn) + ' warn':<20}")
        else:
            health = ui.paint("mint", f"{'✦ healthy':<20}")
        issues_lbl = f"{n_fail} err · {n_warn} warn" if (n_fail or n_warn) else "0 issues"
        top_fix = next((c.get("fix") for c in checks if c.get("fix")), "—")
        print(f"  {ui.paint('sakura', f'{hname + loc_tag:<14}')} {health} {issues_lbl:<18} {top_fix}")

    if getattr(args, "strict", False) and not all_ok:
        raise SystemExit(1)


def cmd_garden(ctx: Context, args: argparse.Namespace) -> None:
    filter_hosts = [h.strip() for h in args.hosts.split(",") if h.strip()] if args.hosts else None
    fleet = load_fleet_hosts(ctx, filter_hosts)
    if not fleet:
        ui.die(f"no hosts found in {ctx.garden_root} (run '{ctx.prog} init' first)")

    action = args.garden_action or "status"

    if action == "doctor":
        _cmd_garden_doctor(ctx, fleet, args)
        return

    if action == "status":
        with ThreadPoolExecutor(max_workers=min(8, len(fleet))) as pool:
            rows = list(pool.map(lambda fh: _probe_fleet_host(ctx, fh), fleet))

        if args.json:
            print(json.dumps({"garden": ctx.garden_repo_name, "hosts": rows}, indent=2, ensure_ascii=False))
            return

        ui.banner(f"✿ {ctx.brand} · Garden Fleet ✦ {ctx.garden_repo_name} ({len(rows)} host(s))")
        print(ui.paint("mist", f"  {'HOST':<14} {'ARCH / KERNEL':<28} {'PACKAGES':<22} {'SERVICES':<14} STATUS"))
        for row in rows:
            hname = row.get("host", "?")
            loc_tag = "*" if row.get("local") else " "
            if not row.get("reachable"):
                err = row.get("error", "unreachable")
                print(f"  {ui.paint('sakura', f'{hname + loc_tag:<14}')} {ui.paint('coral', f'✖ offline ({err})')}")
                continue
            kern = f"{row['arch']} · {row['kernel']}"
            if len(kern) > 27:
                kern = kern[:26] + "…"
            pkgs = f"@prof {row['profile_count']} · w {row['world_count']}"
            svcs = f"{row['services_ok']}/{row['services_total']} ready"
            st = row["status"]
            if st == "in_full_bloom":
                st_str = ui.paint("mint", "✦ In full bloom")
            elif st == "service_failed":
                st_str = ui.paint("coral", f"✖ {row['services_failed']} failed svc")
            elif st == "drift":
                st_str = ui.paint("gold", f"✿ {row['drift_total']} drift")
            elif st == "weave_pending":
                st_str = ui.paint("gold", f"✿ {row['missing_packages']} to weave")
            else:
                st_str = ui.paint("gold", f"✿ {st}")
            print(f"  {ui.paint('sakura', f'{hname + loc_tag:<14}')} {ui.paint('mist', f'{kern:<28}')} {pkgs:<22} {svcs:<14} {st_str}")
        print()
        if not (ctx.garden_root / "garden.toml").is_file():
            ui.info(f"Tip: add optional {ctx.rel_display(ctx.garden_root / 'garden.toml')} to map SSH targets & ports cleanly")
        return

    ui.banner(f"✿ {ctx.brand} · Garden {action.title()} ✦ {len(fleet)} host(s){' [preview]' if args.dry_run else ''}")
    # Run local non-root mutating action on foreground TTY so sudo password prompts never hang in a pipe
    local_interactive = [fh for fh in fleet if fh.local and not args.dry_run and os.geteuid() != 0 and sys.stdin.isatty()]
    pooled = [fh for fh in fleet if fh not in local_interactive]

    failures = 0
    for fh in local_interactive:
        ui.heading(f"{fh.name} (local interactive)")
        _, rc, _ = _run_fleet_action(ctx, fh, action, dry_run=args.dry_run, interactive=True)
        if rc != 0:
            failures += 1

    if pooled:
        with ThreadPoolExecutor(max_workers=min(4, len(pooled))) as pool:
            results = list(pool.map(lambda fh: _run_fleet_action(ctx, fh, action, dry_run=args.dry_run), pooled))
        for name, rc, output in results:
            ui.heading(f"{name} ({'ok' if rc == 0 else f'exit {rc}'})")
            if rc != 0:
                failures += 1
            if output:
                for line in output.splitlines():
                    print(f"  {line}")

    if failures:
        ui.die(f"garden {action} failed on {failures}/{len(fleet)} host(s)")
