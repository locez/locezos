"""Declarative host realm ([system], [users.<name>], [storage]) in host.toml."""

from __future__ import annotations

import grp
import os
from pathlib import Path
import pwd
import re
import shutil
import tempfile
from typing import Callable

from . import config, system, ui
from .context import Context, HostSpec

TIMEZONE_RE = re.compile(r"^[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)*\Z")
LOCALE_RE = re.compile(r"^[A-Za-z0-9_.@-]+\Z")
KEYMAP_RE = re.compile(r"^[A-Za-z0-9_.-]+\Z")
USERNAME_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}\Z")
SHELL_RE = re.compile(r"^/[A-Za-z0-9_./+-]+\Z")
SSH_PUBKEY_RE = re.compile(r"^(?:ssh-(?:ed25519|rsa)|ecdsa-sha2-nistp(?:256|384|521)|sk-ssh-ed25519@openssh\.com) [A-Za-z0-9+/=]+(?:[ \t]+[^\r\n\x00]*)?\Z")
GITHUB_HANDLE_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?\Z")
VALID_KERNELS, VALID_SUDO, VALID_SNAPSHOTS = frozenset({"bin", "uki", "custom"}), frozenset({"none", "wheel", "nopasswd"}), frozenset({"none", "auto", "btrfs", "snapper"})
_KEYS = {k: frozenset(v.split()) for k, v in (("system", "hostname timezone locale keymap kernel"), ("user", "groups shell ssh_keys sudo"), ("storage", "trim btrfs_snapshots"))}
AUTH_KEYS_BEGIN, AUTH_KEYS_END, ZONEINFO_ROOT = "# >>> locezos-realm managed keys (do not edit inside) >>>", "# <<< locezos-realm managed keys <<<", Path("/usr/share/zoneinfo")

def is_valid_ssh_pubkey(line: object) -> bool:
    return isinstance(line, str) and not any(c in line for c in "\n\r\x00") and bool(SSH_PUBKEY_RE.match(line))
def is_valid_ssh_key_spec(spec: object) -> bool:
    return isinstance(spec, str) and not any(c in spec for c in "\n\r\x00") and (bool(GITHUB_HANDLE_RE.match(spec.removeprefix("github:"))) if spec.startswith("github:") else is_valid_ssh_pubkey(spec))
def _is_valid_shell(val: object) -> bool:
    return isinstance(val, str) and bool(SHELL_RE.match(val)) and not val.endswith("/") and ".." not in val.split("/")
def _lint_table(tbl: object, allowed: frozenset[str], label: str, checks: tuple[tuple[str, Callable[[object], bool], str], ...], issues: list[tuple[str, str]]) -> None:
    if not isinstance(tbl, dict):
        return issues.append(("ERROR", f"{label} must be a TOML table"))
    issues.extend(("ERROR", f"{label} unknown key {k!r} (allowed: {', '.join(sorted(allowed))})") for k in sorted(set(tbl) - allowed))
    issues.extend(("ERROR", f"{label} invalid {k} {tbl[k]!r} (expected {desc})") for k, pred, desc in checks if k in tbl and not pred(tbl[k]))
def _require_valid_realm(host_cfg: dict) -> None:
    if errs := [msg for sev, msg in lint_host_realm(host_cfg) if sev == "ERROR"]:
        raise ValueError("invalid host.toml realm config: " + "; ".join(errs))

def lint_host_realm(host_toml_data: object) -> list[tuple[str, str]]:
    """Validate optional [system], [users.<name>], and [storage] sections in host.toml."""
    if not isinstance(host_toml_data, dict):
        return [("ERROR", "host.toml root must be a TOML table")]
    issues: list[tuple[str, str]] = []
    if "system" in host_toml_data:
        _lint_table(host_toml_data["system"], _KEYS["system"], "[system]", (
            ("hostname", lambda v: isinstance(v, str) and bool(config.HOST_NAME_RE.match(v)), "valid hostname"),
            ("timezone", lambda v: isinstance(v, str) and bool(TIMEZONE_RE.match(v)) and ".." not in v, "IANA timezone"),
            ("locale", lambda v: isinstance(v, str) and bool(LOCALE_RE.match(v)), "valid locale"),
            ("keymap", lambda v: isinstance(v, str) and bool(KEYMAP_RE.match(v)), "valid keymap"),
            ("kernel", lambda v: isinstance(v, str) and v in VALID_KERNELS, "bin, custom, or uki"),
        ), issues)
    if "users" in host_toml_data:
        if not isinstance(users := host_toml_data["users"], dict):
            issues.append(("ERROR", "[users] must be a TOML table"))
        else:
            uchecks = (
                ("groups", lambda v: isinstance(v, list) and all(isinstance(g, str) and USERNAME_RE.match(g) for g in v), "list of POSIX group names"),
                ("shell", _is_valid_shell, "clean absolute path"),
                ("ssh_keys", lambda v: isinstance(v, list) and all(is_valid_ssh_key_spec(k) for k in v), "SSH pubkeys or 'github:<handle>'"),
                ("sudo", lambda v: isinstance(v, str) and v in VALID_SUDO, "none, nopasswd, or wheel"),
            )
            for uname, ucfg in users.items():
                if uname == "root":
                    issues.append(("ERROR", "[users.root] managing 'root' in [users] is forbidden"))
                elif not isinstance(uname, str) or not USERNAME_RE.match(uname):
                    issues.append(("ERROR", f"[users.{uname}] invalid POSIX username {uname!r}"))
                _lint_table(ucfg, _KEYS["user"], f"[users.{uname}]", uchecks, issues)
    if "storage" in host_toml_data:
        _lint_table(host_toml_data["storage"], _KEYS["storage"], "[storage]", (
            ("trim", lambda v: isinstance(v, bool), "boolean"),
            ("btrfs_snapshots", lambda v: isinstance(v, str) and v in VALID_SNAPSHOTS, "auto, btrfs, none, or snapper"),
        ), issues)
    return issues

def render_realm_etc(host_cfg: dict) -> dict[str, tuple[bytes, int]]:
    """Render pure-data virtual /etc files declared by [system] and [users]."""
    _require_valid_realm(host_cfg)
    sc, out = host_cfg.get("system") or {}, {}
    for key, rel, fmt in (("hostname", "hostname", "{}\n"), ("keymap", "vconsole.conf", "KEYMAP={}\n"), ("locale", "locale.conf", "LANG={}\n")):
        if key in sc:
            out[rel] = (fmt.format(sc[key]).encode("utf-8"), 0o644)
    for uname, ucfg in sorted((host_cfg.get("users") or {}).items()):
        if (sudo_mode := ucfg.get("sudo", "none")) in ("wheel", "nopasswd"):
            rule = "NOPASSWD: ALL" if sudo_mode == "nopasswd" else "ALL"
            out[f"sudoers.d/90-locezos-{uname}"] = (f"# Managed by LocezOS realm\n{uname} ALL=(ALL:ALL) {rule}\n".encode("utf-8"), 0o440)
    return out

def realm_services(host_cfg: dict) -> list[tuple[str, bool]]:
    """Derive declarative systemd timer/service toggles from [storage]."""
    _require_valid_realm(host_cfg)
    st = host_cfg.get("storage") or {}
    return ([("fstrim.timer", not st["trim"])] if "trim" in st else []) + ([("snapper-timeline.timer", False), ("snapper-cleanup.timer", False)] if st.get("btrfs_snapshots") == "snapper" else [])

def _default_fetch_github(handle: str) -> str:
    import urllib.request
    try:
        with urllib.request.urlopen(urllib.request.Request(f"https://github.com/{handle}.keys", headers={"User-Agent": "LocezOS-realm"}), timeout=10) as resp:
            return resp.read(65536).decode("utf-8", errors="strict")
    except OSError as exc:
        raise RuntimeError(f"failed to fetch GitHub SSH keys for {handle!r}: {exc}") from exc

def resolve_ssh_keys(specs: list[str], *, fetch_github: Callable[[str], str] | None = None) -> list[str]:
    """Expand and strictly validate SSH public keys and github:<handle> references."""
    if not isinstance(specs, (list, tuple)):
        raise ValueError("ssh_keys must be a list of strings")
    fetcher, resolved, seen = fetch_github or _default_fetch_github, [], set()
    for item in specs:
        if not is_valid_ssh_key_spec(item):
            raise ValueError(f"invalid SSH key specification: {item!r}")
        if item.startswith("github:"):
            handle = item.removeprefix("github:")
            if not isinstance(raw := fetcher(handle), str):
                raise ValueError(f"invalid response from github:{handle}")
            cands = [r.strip() for r in raw.splitlines() if r.strip()]
            if bad := next((c for c in cands if not is_valid_ssh_pubkey(c)), None):
                raise ValueError(f"invalid SSH public key from github:{handle}: {bad!r}")
        else:
            cands = [item]
        for key in cands:
            if key not in seen:
                seen.add(key)
                resolved.append(key)
    return resolved

def merge_authorized_keys(existing: str, keys: list[str]) -> str:
    """Update the managed # locezos-realm block while preserving manual keys outside it."""
    manual, in_block = [], False
    for raw in existing.splitlines():
        if (st := raw.strip()) in (AUTH_KEYS_BEGIN, AUTH_KEYS_END):
            in_block = (st == AUTH_KEYS_BEGIN)
        elif not in_block:
            manual.append(raw)
    while manual and not manual[-1].strip():
        manual.pop()
    lines = [*manual, *([AUTH_KEYS_BEGIN, *keys, AUTH_KEYS_END] if keys else [])]
    return ("\n".join(lines) + "\n") if lines else ""

def _lookup_user(uname: str, passwd_entries: dict[str, object] | None) -> dict[str, object] | None:
    if passwd_entries is not None:
        e = passwd_entries.get(uname)
        return e if (e is None or isinstance(e, dict)) else {"shell": getattr(e, "pw_shell", ""), "home": getattr(e, "pw_dir", ""), "groups": ()}
    try:
        pw = pwd.getpwnam(uname)
    except KeyError:
        return None
    all_grps = grp.getgrall()
    return {"shell": pw.pw_shell, "home": pw.pw_dir, "groups": [g.gr_name for g in all_grps if uname in g.gr_mem or g.gr_gid == pw.pw_gid], "gid": pw.pw_gid}

def plan_realm(ctx: Context, spec: HostSpec, *, etc_root: Path = Path("/etc"), passwd_entries: dict[str, object] | None = None, home_root: Path | None = None, fetch_github: Callable[[str], str] | None = None) -> list[dict[str, object]]:
    """Plan timezone symlink, generated /etc files, users/groups/shells, and authorized_keys."""
    del ctx
    host_cfg = system.load_host_config(spec)
    _require_valid_realm(host_cfg)
    actions, er, base_home = [], etc_root.resolve(), home_root or Path("/home")
    if tz := (host_cfg.get("system") or {}).get("timezone"):
        tz_target, tz_link = ZONEINFO_ROOT / tz, etc_root / "localtime"
        if not (tz_link.is_symlink() and os.readlink(tz_link) == str(tz_target)):
            actions.append({"kind": "symlink", "dst": tz_link, "target": tz_target, "summary": f"timezone -> {tz}"})
    for rel, (data, mode) in sorted(render_realm_etc(host_cfg).items()):
        rel_p = Path(rel)
        if rel_p.is_absolute() or ".." in rel_p.parts or not (etc_root / rel_p.parent).resolve().is_relative_to(er):
            raise ValueError(f"realm /etc path escapes etc_root: {rel!r}")
        dst = etc_root / rel_p
        if dst.is_dir() and not dst.is_symlink():
            actions.append({"kind": "etc", "action": "CONFLICT_DIR", "rel": rel, "dst": dst, "content": data, "mode": mode, "validate_sudoers": rel.startswith("sudoers.d/")})
        elif not (dst.is_file() and not dst.is_symlink() and dst.read_bytes() == data and system.current_mode(dst) == mode):
            actions.append({"kind": "etc", "action": "UPDATE" if (dst.exists() or dst.is_symlink()) else "NEW", "rel": rel, "dst": dst, "content": data, "mode": mode, "validate_sudoers": rel.startswith("sudoers.d/")})
    for uname, ucfg in sorted((host_cfg.get("users") or {}).items()):
        want_groups, want_shell = list(dict.fromkeys(str(g) for g in ucfg.get("groups", ()))), ucfg.get("shell")
        if (info := _lookup_user(uname, passwd_entries)) is None:
            actions.append({"kind": "user_add", "user": uname, "groups": want_groups, "shell": want_shell})
            user_home = base_home / uname
        else:
            missing = [g for g in want_groups if g not in {str(g) for g in (info.get("groups") or ())}]  # type: ignore[union-attr]
            sh_chg = want_shell if (want_shell and want_shell != info.get("shell")) else None
            if missing or sh_chg:
                actions.append({"kind": "user_mod", "user": uname, "groups": missing, "shell": sh_chg})
            user_home = Path(str(info["home"])) if info.get("home") else (base_home / uname)
        if "ssh_keys" in ucfg:
            ssh_dir, ak_path = user_home / ".ssh", user_home / ".ssh" / "authorized_keys"
            existing = ak_path.read_text(encoding="utf-8", errors="replace") if (ak_path.is_file() and not ak_path.is_symlink()) else ""
            desired = merge_authorized_keys(existing, resolve_ssh_keys(list(ucfg["ssh_keys"]), fetch_github=fetch_github)).encode("utf-8")
            dir_ok = ssh_dir.is_dir() and not ssh_dir.is_symlink() and system.current_mode(ssh_dir) == 0o700
            file_ok = ak_path.is_file() and not ak_path.is_symlink() and ak_path.read_bytes() == desired and system.current_mode(ak_path) == 0o600
            if not (dir_ok and file_ok):
                actions.append({"kind": "ssh_keys", "user": uname, "ssh_dir": ssh_dir, "dst": ak_path, "content": desired, "dir_mode": 0o700, "file_mode": 0o600})
    return actions

def _install_file(dst: Path, data: bytes, mode: int, *, owner: str = "root", group: str = "root", validate_sudoers: bool = False) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{dst.name}.tmp.")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if validate_sudoers:
            if not (visudo := shutil.which("visudo") or next((p for p in ("/usr/sbin/visudo", "/sbin/visudo") if Path(p).is_file()), None)):
                raise RuntimeError(f"visudo not found; refusing to install unvalidated sudoers file {dst}")
            if (cp := system.run([visudo, "-cf", tmp], check=False, capture=True)).returncode != 0:
                raise ValueError(f"visudo validation failed for {dst}: {' | '.join((cp.stderr or cp.stdout).strip().splitlines()[:2])}")
        system.run(["install", "-D", "-m", f"{mode:o}", "-o", owner, "-g", group, tmp, str(dst)], sudo=True)
    finally:
        Path(tmp).unlink(missing_ok=True)

def reconcile_realm(ctx: Context, spec: HostSpec, dry_run: bool = False, *, explicit: bool = False, etc_root: Path = Path("/etc"), passwd_entries: dict[str, object] | None = None, home_root: Path | None = None, fetch_github: Callable[[str], str] | None = None) -> bool:
    """Reconcile host.toml [system], [users], and [storage] onto the live machine."""
    del explicit
    ui.heading(f"Host realm ({'preview, ' if dry_run else ''}host={spec.host})")
    if not (actions := plan_realm(ctx, spec, etc_root=etc_root, passwd_entries=passwd_entries, home_root=home_root, fetch_github=fetch_github)):
        ui.ok("Host realm is already in bloom")
        return False
    if dry_run:
        for a in actions:
            (ui.fail if a.get("action") == "CONFLICT_DIR" else ui.warn)({"symlink": f"[SYMLINK] {a.get('dst')} -> {a.get('target')}", "etc": f"[{a.get('action')}] {a.get('dst')} ({int(a.get('mode', 0)):o})", "user_add": f"[USERADD] {a.get('user')} (groups={','.join(a.get('groups') or ()) or '-'}, shell={a.get('shell') or 'default'})", "user_mod": f"[USERMOD] {a.get('user')} (+groups={','.join(a.get('groups') or ()) or '-'}, shell={a.get('shell') or 'keep'})", "ssh_keys": f"[SSH-KEYS] {a.get('dst')} ({int(a.get('file_mode', 0)):o})"}[str(a["kind"])])  # type: ignore[arg-type]
        return False
    applied = 0
    for a in actions:
        k = a["kind"]
        if k == "symlink":
            if (dst := Path(str(a["dst"]))).is_dir() and not dst.is_symlink():
                raise ValueError(f"refusing to symlink over directory: {dst}")
            system.run(["ln", "-sfn", "--", str(a["target"]), str(dst)], sudo=True)
            applied += 1
        elif k == "etc":
            if a.get("action") == "CONFLICT_DIR":
                ui.fail(f"[CONFLICT] refusing to overwrite existing directory {a['dst']}")
                continue
            _install_file(a["dst"], a["content"], int(a["mode"]), validate_sudoers=bool(a["validate_sudoers"]))  # type: ignore[arg-type]
            applied += 1
        elif k in ("user_add", "user_mod"):
            cmd = (["useradd", "-m"] if k == "user_add" else ["usermod"]) + (["-s", str(a["shell"])] if a["shell"] else []) + (["-G" if k == "user_add" else "-aG", ",".join(a["groups"])] if a["groups"] else [])  # type: ignore[arg-type]
            system.run([*cmd, "--", str(a["user"])], sudo=True)
            applied += 1
        elif k == "ssh_keys":
            uname, ssh_dir = str(a["user"]), a["ssh_dir"]
            if isinstance(ssh_dir, Path) and ssh_dir.is_symlink():
                raise ValueError(f"refusing to manage symlinked SSH directory: {ssh_dir}")
            try:
                grp_arg = str(pwd.getpwnam(uname).pw_gid)
            except KeyError:
                grp_arg = uname
            system.run(["install", "-d", "-m", f"{int(a['dir_mode']):o}", "-o", uname, "-g", grp_arg, str(ssh_dir)], sudo=True)  # type: ignore[arg-type]
            _install_file(a["dst"], a["content"], int(a["file_mode"]), owner=uname, group=grp_arg)  # type: ignore[arg-type]
            applied += 1
    if applied:
        ui.ok(f"Reconciled {applied} realm action(s)")
    return bool(applied)
