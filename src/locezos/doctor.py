"""Holistic Gentoo & LocezOS system health check (`locezos doctor`)."""

from __future__ import annotations

import argparse
from dataclasses import asdict, make_dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess

from . import config, grimoire, mixins as mixin_lib, pacman, portage, system, ui
from .context import Context, HostSpec

DoctorCheck = make_dataclass("DoctorCheck", [("name", str), ("status", str), ("summary", str), ("fix", str | None, None)], frozen=True)

def _parse_git_porcelain_v2(output: str) -> tuple[int, int, int]:
    dirty = ahead = behind = 0
    for ln in output.splitlines():
        if ln.startswith("# branch.ab ") and len(p := ln.split()) >= 4:
            ahead, behind = abs(int(p[2])), abs(int(p[3]))
        elif ln and not ln.startswith("#"):
            dirty += 1
    return dirty, ahead, behind
def spawn_probes(ctx: Context, *, want_git: bool = True, want_failed: bool = True) -> tuple[dict[Path, subprocess.Popen], subprocess.Popen | None]:
    gp = {r: subprocess.Popen(["git", "-C", str(r), "status", "--porcelain=v2", "--branch"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _, r, _ in ctx.repo_roots if (r / ".git").exists()} if want_git and shutil.which("git") else {}
    fp = subprocess.Popen(["systemctl", "--failed", "--no-legend", "--plain"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) if want_failed and shutil.which("systemctl") else None
    return gp, fp
def drain_probes(gprocs: dict[Path, subprocess.Popen], fproc: subprocess.Popen | None) -> tuple[dict[Path, str | None], list[str] | None]:
    gmap = {r: (out if p.returncode == 0 else None) for r, p in gprocs.items() for out, _ in [p.communicate()]}
    failed = [l.split()[0] for l in fproc.communicate()[0].splitlines() if l.strip()] if fproc is not None else None
    return gmap, (failed if (fproc is not None and fproc.returncode == 0) else None)
def _check_git(label: str, repo_dir: Path, prog: str, raw: str | None, precomputed: bool) -> DoctorCheck:
    if not (repo_dir / ".git").exists() or not shutil.which("git"):
        return DoctorCheck(f"git:{label}", "ok", f"{label} ({repo_dir}) — not a git checkout")
    if (out := raw if precomputed else system.git_out(repo_dir, "status", "--porcelain=v2", "--branch")) is None:
        return DoctorCheck(f"git:{label}", "warn", f"git status failed in {repo_dir}")
    dirty, ahead, behind = _parse_git_porcelain_v2(out)
    notes = [s for n, s in ((dirty, f"{dirty} uncommitted change(s)"), (ahead, f"{ahead} commit(s) ahead"), (behind, f"{behind} commit(s) behind origin")) if n]
    return DoctorCheck(f"git:{label}", "warn", f"{label}: {', '.join(notes)}", f"{prog} garden update" if behind and not dirty else f"git -C {repo_dir} status") if notes else DoctorCheck(f"git:{label}", "ok", f"{label} is clean and up to date")
def _unread_news_count(portage_dst: Path) -> int | None:
    if not (nd := Path("/var/lib/gentoo/news")).is_dir():
        return None
    rc = portage_dst / "repos.conf"
    files = [rc] if rc.is_file() else (sorted(rc.glob("*.conf")) if rc.is_dir() else [])
    repos = {s[1:-1].strip() for f in files for s in config.read_entries(f) if s.startswith("[") and s.endswith("]") and s[1:-1].strip() != "DEFAULT"}
    if not repos:
        try:
            repos = {e.name[5:-7] for e in os.scandir(nd) if e.name.startswith("news-") and e.name.endswith(".unread")}
        except OSError:
            return None
    total = 0
    try:
        for r in repos:
            if (p := nd / f"news-{r}.unread").is_file():
                total += len(p.read_text(encoding="utf-8", errors="replace").split())
    except OSError:
        return None
    return total

def run_doctor_checks(ctx: Context, spec: HostSpec, *, etc_root: Path = Path("/etc"), git_outputs: dict[Path, str | None] | None = None, failed_units: list[str] | None = None) -> list[DoctorCheck]:
    gprocs, fproc = spawn_probes(ctx, want_git=git_outputs is None, want_failed=failed_units is None)
    if spec.provider == "pacman":
        checks = [DoctorCheck(*row) for row in pacman.doctor_checks(ctx, spec, etc_root=etc_root)]
    else:
        cfgs = [f"/etc/{r.as_posix()}" for r in system.scan_cfg_protect(etc_root, limit=20)]
        checks = [DoctorCheck("config-protect", "warn", f"{len(cfgs)} pending config merge(s): {', '.join(cfgs[:4])}{f' (+{len(cfgs) - 4} more)' if len(cfgs) > 4 else ''}", "sudo dispatch-conf") if cfgs else DoctorCheck("config-protect", "ok", "No pending ._cfg0000_* merges in /etc")]
        if shutil.which("eselect"):
            if (cnt := _unread_news_count(ctx.portage_dst)) is None:
                cp = system.run(["eselect", "news", "count", "new"], check=False, capture=True)
                cnt = int(cp.stdout.strip()) if cp.returncode == 0 and cp.stdout.strip().isdigit() else None
            if cnt is not None:
                checks.append(DoctorCheck("eselect-news", "warn", f"{cnt} unread Gentoo news item(s)", "eselect news read") if cnt > 0 else DoctorCheck("eselect-news", "ok", "No unread Gentoo news"))
        pr = portage.preserved_rebuild_atoms()
        checks.append(DoctorCheck("preserved-rebuild", "warn", f"{len(pr)} package(s) need rebuild: {', '.join(pr[:5])}{' ...' if len(pr) > 5 else ''}", "sudo emerge -av @preserved-rebuild") if pr else DoctorCheck("preserved-rebuild", "ok", "@preserved-rebuild is clean"))
        if (spec.host_dir / "binrepos.conf").is_dir() or (spec.host_dir / "binrepos.conf").is_file() or grimoire.unified_binhost_enabled(spec.host_dir):
            checks.append(DoctorCheck("binpkg-gpg", "ok", "Signed binpkg keyring (/etc/portage/gnupg) present") if (ctx.portage_dst / "gnupg").is_dir() else DoctorCheck("binpkg-gpg", "fail", "binrepos.conf enabled but /etc/portage/gnupg is missing", "sudo getuto"))
        dr = portage.autounmask_drift(ctx, spec)
        checks.append(DoctorCheck("autounmask", "warn", f"Unfolded zz-autounmask updates: {', '.join(dr)}", f"{ctx.prog} gather portage") if dr else DoctorCheck("autounmask", "ok", "zz-autounmask fragments are in sync"))
    gmap, failed = drain_probes(gprocs, fproc)
    if (fu := failed_units if failed_units is not None else failed) is not None:
        checks.append(DoctorCheck("systemd-failed", "fail", f"{len(fu)} failed unit(s): {', '.join(fu[:5])}", f"systemctl status {fu[0]}") if fu else DoctorCheck("systemd-failed", "ok", "Zero failed systemd units"))
    issues = [i for _, root, up in ctx.repo_roots for i in mixin_lib.lint_repo(ctx, root, is_upstream=up)]
    e, w = sum(1 for s, _, _ in issues if s == "ERROR"), sum(1 for s, _, _ in issues if s == "WARN")
    checks.append(DoctorCheck("profile-lint", "fail", f"{e} lint error(s), {w} warning(s)", f"{ctx.prog} doctor lint --strict") if e else (DoctorCheck("profile-lint", "warn", f"{w} lint warning(s)", f"{ctx.prog} doctor lint --strict") if w else DoctorCheck("profile-lint", "ok", "Profiles & mixins.toml passed strict lint")))
    gm = git_outputs if git_outputs is not None else gmap
    return [*checks, *(_check_git(lbl, root, ctx.prog, gm.get(root), root in gm) for lbl, root, _ in ctx.repo_roots)]

def cmd_doctor(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    checks = run_doctor_checks(ctx, spec)
    nf, nw = sum(1 for c in checks if c.status == "fail"), sum(1 for c in checks if c.status == "warn")
    ok = (nf == 0 and nw == 0)
    if args.json:
        print(json.dumps({"host": spec.host, "ok": ok, "checks": [asdict(c) for c in checks]}, indent=2, ensure_ascii=False))
    else:
        ui.banner(f"✿ {ctx.brand} · Doctor ✦ host: {spec.host}")
        for c in checks:
            {"ok": ui.ok, "warn": ui.warn, "fail": ui.fail}[c.status](f"{c.name:<18} {c.summary}")
        print()
        if ok:
            print(ui.paint("mint", f"🌸 ✦ {spec.host} is sparkling healthy! Zero issues found. ✦"))
        else:
            if fixes := [c for c in checks if c.fix]:
                ui.heading("Recommended fixes")
                print("\n".join(f"  {ui.paint('sakura', f'{c.name:<18}')} {c.fix}" for c in fixes) + "\n")
            print(ui.paint("coral" if nf else "gold", f"✧ Doctor found {nf} error(s) and {nw} warning(s). ✧"))
    if args.strict and not ok:
        raise SystemExit(1)
