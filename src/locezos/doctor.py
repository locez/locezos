"""Holistic Gentoo & LocezOS system health check (`locezos doctor`)."""

from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import shutil

from . import mixins as mixin_lib, packages, portage, system, ui
from .context import Context, HostSpec

CFG_PROTECT_RE = re.compile(r"^\._cfg\d{4}_")


@dataclass(frozen=True)
class DoctorCheck:
    name: str
    status: str  # "ok" | "warn" | "fail"
    summary: str
    fix: str | None = None


def scan_etc_cfg_protect(etc_root: Path = Path("/etc"), *, limit: int = 20) -> list[str]:
    """Safely scan /etc for pending ._cfg0000_* config-protect merges without crashing on root-only dirs."""
    found: list[str] = []
    if not etc_root.is_dir():
        return found
    for dirpath, _dirnames, filenames in os.walk(etc_root, onerror=lambda _err: None):
        for fn in filenames:
            if CFG_PROTECT_RE.match(fn):
                rel = Path(dirpath, fn).relative_to(etc_root).as_posix()
                found.append(f"/etc/{rel}")
                if len(found) >= limit:
                    return sorted(found)
    return sorted(found)


def _parse_git_porcelain_v2(output: str) -> tuple[int, int, int]:
    """Return (dirty_count, ahead, behind) from `git status --porcelain=v2 --branch`."""
    dirty = 0
    ahead = 0
    behind = 0
    for line in output.splitlines():
        if line.startswith("# branch.ab "):
            parts = line.split()
            if len(parts) >= 4:
                ahead = abs(int(parts[2]))
                behind = abs(int(parts[3]))
        elif line and not line.startswith("#"):
            dirty += 1
    return dirty, ahead, behind


def check_git_repo(label: str, repo_dir: Path, prog: str) -> DoctorCheck:
    if not (repo_dir / ".git").exists() or not shutil.which("git"):
        return DoctorCheck(f"git:{label}", "ok", f"{label} ({repo_dir}) — not a git checkout")
    cp = system.run(
        ["git", "-C", str(repo_dir), "status", "--porcelain=v2", "--branch"],
        check=False,
        capture=True,
    )
    if cp.returncode != 0:
        return DoctorCheck(f"git:{label}", "warn", f"git status failed in {repo_dir}")
    dirty, ahead, behind = _parse_git_porcelain_v2(cp.stdout)
    notes: list[str] = []
    if dirty:
        notes.append(f"{dirty} uncommitted change(s)")
    if ahead:
        notes.append(f"{ahead} commit(s) ahead")
    if behind:
        notes.append(f"{behind} commit(s) behind origin")
    if not notes:
        return DoctorCheck(f"git:{label}", "ok", f"{label} is clean and up to date")
    fix = f"{prog} update" if behind and not dirty else f"git -C {repo_dir} status"
    return DoctorCheck(f"git:{label}", "warn", f"{label}: {', '.join(notes)}", fix=fix)


def run_doctor_checks(ctx: Context, spec: HostSpec, *, etc_root: Path = Path("/etc")) -> list[DoctorCheck]:
    checks: list[DoctorCheck] = []

    # 1. Pending /etc ._cfg0000_* merges
    cfgs = scan_etc_cfg_protect(etc_root)
    if cfgs:
        sample = ", ".join(cfgs[:4]) + (f" (+{len(cfgs) - 4} more)" if len(cfgs) > 4 else "")
        checks.append(DoctorCheck(
            "config-protect", "warn",
            f"{len(cfgs)} pending config merge(s): {sample}",
            fix="sudo dispatch-conf",
        ))
    else:
        checks.append(DoctorCheck("config-protect", "ok", "No pending ._cfg0000_* merges in /etc"))

    # 2. Unread Gentoo news
    if shutil.which("eselect"):
        cp = system.run(["eselect", "news", "count", "new"], check=False, capture=True)
        raw = cp.stdout.strip()
        if cp.returncode == 0 and raw.isdigit() and int(raw) > 0:
            checks.append(DoctorCheck(
                "eselect-news", "warn",
                f"{raw} unread Gentoo news item(s)",
                fix="eselect news read",
            ))
        elif cp.returncode == 0:
            checks.append(DoctorCheck("eselect-news", "ok", "No unread Gentoo news"))

    # 3. @preserved-rebuild
    preserved = packages.preserved_rebuild_atoms()
    if preserved:
        sample = ", ".join(preserved[:5]) + (" ..." if len(preserved) > 5 else "")
        checks.append(DoctorCheck(
            "preserved-rebuild", "warn",
            f"{len(preserved)} package(s) need rebuild: {sample}",
            fix="sudo emerge -av @preserved-rebuild",
        ))
    else:
        checks.append(DoctorCheck("preserved-rebuild", "ok", "@preserved-rebuild is clean"))

    # 4. Signed binpkg GPG trust
    if (spec.host_dir / "binrepos.conf").is_dir():
        if (ctx.portage_dst / "gnupg").is_dir():
            checks.append(DoctorCheck("binpkg-gpg", "ok", "Signed binpkg keyring (/etc/portage/gnupg) present"))
        else:
            checks.append(DoctorCheck(
                "binpkg-gpg", "fail",
                "binrepos.conf enabled but /etc/portage/gnupg is missing",
                fix="sudo getuto",
            ))

    # 5. Unfolded zz-autounmask drift
    drifted = portage.autounmask_drift(ctx, spec)
    if drifted:
        checks.append(DoctorCheck(
            "autounmask", "warn",
            f"Unfolded zz-autounmask updates: {', '.join(drifted)}",
            fix=f"{ctx.prog} gather portage",
        ))
    else:
        checks.append(DoctorCheck("autounmask", "ok", "zz-autounmask fragments are in sync"))

    # 6. Failed systemd units
    if shutil.which("systemctl"):
        cp = system.run(["systemctl", "--failed", "--no-legend", "--plain"], check=False, capture=True)
        if cp.returncode == 0:
            failed = [l.split()[0] for l in cp.stdout.splitlines() if l.strip()]
            if failed:
                checks.append(DoctorCheck(
                    "systemd-failed", "fail",
                    f"{len(failed)} failed unit(s): {', '.join(failed[:5])}",
                    fix=f"systemctl status {failed[0]}",
                ))
            else:
                checks.append(DoctorCheck("systemd-failed", "ok", "Zero failed systemd units"))

    # 7. Profile & manifest lint
    issues = mixin_lib.lint_repo(ctx, ctx.framework_root, is_upstream=True)
    if ctx.is_split_garden:
        issues.extend(mixin_lib.lint_repo(ctx, ctx.garden_root, is_upstream=False))
    errs = sum(1 for sev, _, _ in issues if sev == "ERROR")
    warns = sum(1 for sev, _, _ in issues if sev == "WARN")
    if errs:
        checks.append(DoctorCheck("profile-lint", "fail", f"{errs} lint error(s), {warns} warning(s)", fix=f"{ctx.prog} lint --strict"))
    elif warns:
        checks.append(DoctorCheck("profile-lint", "warn", f"{warns} lint warning(s)", fix=f"{ctx.prog} lint --strict"))
    else:
        checks.append(DoctorCheck("profile-lint", "ok", "Profiles & mixins.toml passed strict lint"))

    # 8. Git repo hygiene
    checks.append(check_git_repo(ctx.repo_dst.name, ctx.framework_root, ctx.prog))
    if ctx.is_split_garden:
        checks.append(check_git_repo(ctx.garden_repo_name, ctx.garden_root, ctx.prog))

    return checks


def cmd_doctor(ctx: Context, args: argparse.Namespace) -> None:
    spec = system.resolve_host(ctx, args.host)
    checks = run_doctor_checks(ctx, spec)

    if args.json:
        payload = {
            "host": spec.host,
            "ok": all(c.status == "ok" for c in checks),
            "checks": [asdict(c) for c in checks],
        }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        if args.strict and not payload["ok"]:
            raise SystemExit(1)
        return

    ui.banner(f"✿ {ctx.brand} · Doctor ✦ host: {spec.host}")
    for c in checks:
        label = f"{c.name:<18} {c.summary}"
        if c.status == "ok":
            ui.ok(label)
        elif c.status == "warn":
            ui.warn(label)
        else:
            ui.fail(label)

    fixes = [c for c in checks if c.fix]
    print()
    if not fixes:
        print(ui.paint("mint", f"🌸 ✦ {spec.host} is sparkling healthy! Zero issues found. ✦"))
    else:
        ui.heading("Recommended fixes")
        for c in fixes:
            print(f"  {ui.paint('sakura', f'{c.name:<18}')} {c.fix}")
        n_fail = sum(1 for c in checks if c.status == "fail")
        n_warn = sum(1 for c in checks if c.status == "warn")
        print()
        color = "coral" if n_fail else "gold"
        print(ui.paint(color, f"✧ Doctor found {n_fail} error(s) and {n_warn} warning(s). ✧"))
        if args.strict:
            raise SystemExit(1)
