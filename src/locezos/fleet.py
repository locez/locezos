"""Garden updates (`locezos garden update`), clone/link & parallel multi-host fleet orchestration."""

from __future__ import annotations

import argparse
from dataclasses import asdict, make_dataclass
import json
import os
from pathlib import Path
import shlex
import shutil
import sys

from . import config, deploy, doctor, layers, system, ui
from .context import Context

FleetHost = make_dataclass("FleetHost", [("name", str), ("ssh", str | None, None), ("port", int, 22), ("alias", str, "locezos"), ("local", bool, False)], frozen=True)
_err_row = lambda fh, msg, loc=False: {"host": fh.name, "reachable": False, "local": loc, "error": msg}

def load_fleet_hosts(ctx: Context, filter_names: list[str] | None = None) -> list[FleetHost]:
    hn, cfg = os.uname().nodename, {}
    if isinstance((tbl := system.load_toml(ctx.garden_root / "garden.toml").get("hosts")), dict):
        for n, c in tbl.items():
            if isinstance(c, dict):
                loc = bool(c.get("local", n == hn))
                port = system.parse_port(c.get("port", 22), f"port for host '{n}' in garden.toml")
                cfg[n] = FleetHost(n, str(c["ssh"]) if "ssh" in c else (None if loc else n), port, str(c.get("alias", ctx.prog)), loc)
    for n in config.list_hosts(ctx.garden_root):
        cfg.setdefault(n, FleetHost(n, None if n == hn else n, 22, ctx.prog, n == hn))
    if filter_names and (miss := sorted(set(filter_names) - set(cfg))):
        ui.die(f"unknown fleet host(s): {', '.join(miss)} (available: {', '.join(sorted(cfg))})")
    return [cfg[k] for k in sorted(cfg) if not filter_names or k in set(filter_names)]

def _pull_git_repo(label: str, repo_dir: Path, *, dry_run: bool) -> bool:
    if not (repo_dir / ".git").exists() or not shutil.which("git"):
        ui.info(f"Skipped {label} ({repo_dir} is not a git repo)")
        return False
    if (st := system.git_out(repo_dir, "status", "--porcelain")) is None or st.strip():
        ui.warn(f"Skipped pulling {label} ({repo_dir} has uncommitted local changes)")
        return False
    before = (system.git_out(repo_dir, "rev-parse", "--short", "HEAD") or "").strip()
    if dry_run:
        system.run(["git", "-C", str(repo_dir), "fetch", "--quiet"], check=False, capture=True)
        cnt = (system.git_out(repo_dir, "rev-list", "--count", "HEAD..@{u}") or "").strip()
        has_new = cnt.isdigit() and int(cnt) > 0
        ui.warn(f"[PULL] {label}: {cnt} new commit(s) (HEAD={before})") if has_new else ui.ok(f"{label}: already up to date ({before})")
        return has_new
    if (cp := system.run(["git", "-C", str(repo_dir), "pull", "--ff-only"], check=False, capture=True)).returncode != 0:
        ui.warn(f"git pull failed for {label}: {' | '.join((cp.stderr or cp.stdout).strip().splitlines()[:2])}")
        return False
    after = (system.git_out(repo_dir, "rev-parse", "--short", "HEAD") or "").strip()
    ui.ok(f"Updated {label}: {before} -> {after}" if before != after else f"{label}: already up to date ({after})")
    return before != after

def _pull_all_repos(ctx: Context, *, dry_run: bool) -> None:
    ui.heading("Syncing LocezOS & garden git repositories")
    for label, root, _ in ctx.repo_roots:
        _pull_git_repo(label, root, dry_run=dry_run)

def cmd_update(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    dry, no_bloom = bool(getattr(args, "dry_run", False)), bool(getattr(args, "no_bloom", False))
    ui.banner(f"✿ {ctx.brand} · Update ✦ host: {spec.host}{' [preview]' if dry else ''}")
    _pull_all_repos(ctx, dry_run=dry)
    if not no_bloom:
        spec = system.resolve_host(ctx, args.host)
        for layer in layers.LAYERS:
            layer.reconcile(ctx, spec, dry_run=dry, explicit=False)
    if not dry:
        layers.cmd_card(ctx, argparse.Namespace(host=args.host, json=False))

def _ssh_cmd(fh: FleetHost, argv: list[str]) -> list[str]:
    if not config.CMD_NAME_RE.match(fh.alias) or not config.HOST_NAME_RE.match(fh.name):
        raise ValueError(f"invalid fleet alias/host ({fh.alias!r}, {fh.name!r})")
    if not (target := fh.ssh or fh.name) or target.startswith("-"):
        raise ValueError(f"invalid SSH target {target!r}")
    return ["ssh", *deploy.ssh_opts(fh.port), "--", target, " ".join(shlex.quote(a) for a in (fh.alias, "--host", fh.name, *argv))]
def _ssh_json_probe(fh: FleetHost, subcmd_args: str) -> dict:
    cmd = _ssh_cmd(fh, subcmd_args.split())
    try:
        cp = system.run(cmd, check=False, capture=True)
        if cp.returncode != 0:
            err = (cp.stderr or cp.stdout).strip().splitlines()[:1]
            return _err_row(fh, err[0] if err else f"ssh exit {cp.returncode}")
        return {"reachable": True, "local": False, **json.loads(cp.stdout)}
    except json.JSONDecodeError:
        return _err_row(fh, "invalid JSON (upgrade remote locezos)")
    except Exception as exc:
        return _err_row(fh, str(exc))
def _probe_fleet_host(ctx: Context, fh: FleetHost, *, kind: str = "card") -> dict:
    if not fh.local:
        return _ssh_json_probe(fh, f"{kind} --json")
    try:
        if kind == "doctor":
            chks = doctor.run_doctor_checks(ctx, system.resolve_host(ctx, fh.name))
            return {"host": fh.name, "reachable": True, "local": True, "ok": all(c.status == "ok" for c in chks), "checks": [asdict(c) for c in chks]}
        return {"reachable": True, "local": True, **layers.collect_card_data(ctx, fh.name)}
    except (SystemExit, Exception) as exc:
        return _err_row(fh, str(exc) or "host config not found", True)
def _run_fleet_action(ctx: Context, fh: FleetHost, subcmd: str, *, dry_run: bool, interactive: bool = False, no_bloom: bool = False) -> tuple[str, int, str]:
    extra = [*([ "--no-bloom" ] if (subcmd == "update" and no_bloom) else []), *(["--dry-run"] if dry_run else [])]
    argv = ["garden", "update", "--local", *extra] if subcmd == "update" else [subcmd, *extra]
    try:
        cmd = [sys.executable, "-m", "locezos", "--garden", str(ctx.garden_root), "--host", fh.name, *argv] if fh.local else _ssh_cmd(fh, argv)
        cp = system.run(cmd, check=False, capture=not (fh.local and interactive))
        return fh.name, cp.returncode, "" if (fh.local and interactive) else (cp.stdout + cp.stderr).strip()
    except Exception as exc:
        return fh.name, 1, str(exc)
def _pmap(fn, items: list, max_w: int) -> list:
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(max_w, max(1, len(items)))) as pool:
        return list(pool.map(fn, items))
def _link_garden(dest: Path) -> None:
    if not config.is_garden_dir(dest):
        ui.die(f"{dest} is not a LocezOS garden directory (missing hosts/ or profiles/repo_name)")
    (cfg := config.GARDEN_CONFIG_PATHS[0]).parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(f"{dest}\n", encoding="utf-8")
    ui.ok(f"Linked default garden ({cfg}) -> {dest}")
def _print_fleet_table(ctx: Context, rows: list[dict], *, is_doc: bool) -> None:
    ui.banner(f"✿ {ctx.brand} · Garden {'Doctor' if is_doc else 'Fleet'} ✦ {ctx.garden_repo_name} ({len(rows)} host(s))")
    print(ui.paint("mist", f"  {'HOST':<14} {'HEALTH':<20} {'ISSUES':<18} TOP FIX" if is_doc else f"  {'HOST':<14} {'ARCH / KERNEL':<28} {'PACKAGES':<22} {'SERVICES':<14} STATUS"))
    for r in rows:
        hcol = ui.paint("sakura", f"{r.get('host', '?') + ('*' if r.get('local') else ' '):<14}")
        if not r.get("reachable"):
            print(f"  {hcol} {ui.paint('coral', f'✖ offline ({r.get('error', 'unreachable')})')}")
        elif is_doc:
            chks = r.get("checks", [])
            nf, nw = sum(1 for c in chks if c.get("status") == "fail"), sum(1 for c in chks if c.get("status") == "warn")
            hlth = ui.paint("coral", f"{'✖ ' + str(nf) + ' fail':<20}") if nf else (ui.paint("gold", f"{'✿ ' + str(nw) + ' warn':<20}") if nw else ui.paint("mint", f"{'✦ healthy':<20}"))
            print(f"  {hcol} {hlth} {f'{nf} err · {nw} warn' if (nf or nw) else '0 issues':<18} {next((c.get('fix') for c in chks if c.get('fix')), '—')}")
        else:
            k = (kv := f"{r['arch']} · {r['kernel']}")[:26] + "…" if len(kv) > 27 else kv
            st_s = {"in_full_bloom": ui.paint("mint", "✦ In full bloom"), "service_failed": ui.paint("coral", f"✖ {r['services_failed']} failed svc"), "drift": ui.paint("gold", f"✿ {r['drift_total']} drift"), "weave_pending": ui.paint("gold", f"✿ {r['missing_packages']} to weave")}.get(r["status"], ui.paint("gold", f"✿ {r['status']}"))
            print(f"  {hcol} {ui.paint('mist', f'{k:<28}')} {f'@prof {r['profile_count']} · w {r['world_count']}':<22} {f'{r['services_ok']}/{r['services_total']} ready':<14} {st_s}")
    if not is_doc and not (ctx.garden_root / "garden.toml").is_file():
        ui.info(f"Tip: add optional {ctx.rel_display(ctx.garden_root / 'garden.toml')} to map SSH targets & ports")

def cmd_garden(ctx: Context, args: argparse.Namespace) -> None:
    action = args.garden_action or "status"
    if action in ("link", "clone"):
        dest = Path(d).expanduser().resolve() if (d := getattr(args, "path" if action == "link" else "dest", None)) else (Path(".").resolve() if action == "link" else (Path.home() / Path(args.url.rstrip("/")).name.removesuffix(".git")).resolve())
        if action == "clone":
            if dest.exists():
                ui.die(f"destination already exists: {dest}")
            system.run(["git", "clone", "--", args.url, str(dest)])
            ui.ok(f"Cloned garden -> {dest}")
        if action == "link" or not getattr(args, "no_link", False):
            _link_garden(dest)
        return
    fnames = [h.strip() for h in args.hosts.split(",") if h.strip()] if getattr(args, "hosts", None) else None
    dry, no_bloom = bool(getattr(args, "dry_run", False)), bool(getattr(args, "no_bloom", False))
    if action == "update":
        if getattr(args, "local", False):
            cmd_update(ctx, argparse.Namespace(host=args.host, no_bloom=no_bloom, dry_run=dry))
            return
        fleet = load_fleet_hosts(ctx, fnames)
        if not fleet:
            ui.banner(f"✿ {ctx.brand} · Garden Update{' [preview]' if dry else ''}")
            _pull_all_repos(ctx, dry_run=dry)
            return
        if (len(fleet) == 1 and fleet[0].local) or (fnames is None and len(fleet) == 1 and not (ctx.garden_root / "garden.toml").is_file() and fleet[0].name == getattr(args, "host", None)):
            cmd_update(ctx, argparse.Namespace(host=fleet[0].name, no_bloom=no_bloom, dry_run=dry))
            return
    else:
        if not (fleet := load_fleet_hosts(ctx, fnames)):
            ui.die(f"no hosts found in {ctx.garden_root} (run '{ctx.prog} seed host' first)")
    if action in ("status", "doctor"):
        is_doc = action == "doctor"
        rows = _pmap(lambda fh: _probe_fleet_host(ctx, fh, kind="doctor" if is_doc else "card"), fleet, 8)
        all_ok = all(r.get("reachable") and r.get("ok") for r in rows) if is_doc else True
        print(json.dumps({"garden": ctx.garden_repo_name, **({"ok": all_ok} if is_doc else {}), "hosts": rows}, indent=2, ensure_ascii=False)) if getattr(args, "json", False) else _print_fleet_table(ctx, rows, is_doc=is_doc)
        if is_doc and getattr(args, "strict", False) and not all_ok:
            raise SystemExit(1)
        return
    failures = 0
    ui.banner(f"✿ {ctx.brand} · Garden {action.title()} ✦ {len(fleet)} host(s){' [preview]' if dry else ''}")
    fg = [fh for fh in fleet if fh.local and not dry and os.geteuid() != 0 and sys.stdin.isatty()]
    for fh in fg:
        ui.heading(f"{fh.name} (local interactive)")
        failures += int(_run_fleet_action(ctx, fh, action, dry_run=dry, interactive=True, no_bloom=no_bloom)[1] != 0)
    for name, rc, out in _pmap(lambda fh: _run_fleet_action(ctx, fh, action, dry_run=dry, no_bloom=no_bloom), [fh for fh in fleet if fh not in fg], 4):
        ui.heading(f"{name} ({'ok' if rc == 0 else f'exit {rc}'})")
        failures += int(rc != 0)
        if out:
            print("\n".join(f"  {l}" for l in out.splitlines()))
    if failures:
        ui.die(f"garden {action} failed on {failures}/{len(fleet)} host(s)")
