"""Public-repo friendly age-encrypted secrets ("Veil") for LocezOS."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys

from . import system, ui
from .context import Context, HostSpec

SECRET_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]*\Z")
AGE_RECIPIENT_RE = re.compile(r"^age1[0-9a-z]{6,120}\Z")
SSH_RECIPIENT_RE = re.compile(r"^ssh-(?:ed25519|rsa) [A-Za-z0-9+/=]+(?:[ \t]+[^\r\n\x00]*)?\Z")
AGE_ARMOR_BEGIN, AGE_ARMOR_END, AGE_BINARY_HEADER = b"-----BEGIN AGE ENCRYPTED FILE-----", b"-----END AGE ENCRYPTED FILE-----", b"age-encryption.org/v1\n"
DEFAULT_KEY_PATH, DEFAULT_SSH_HOST_KEY, DEFAULT_OUT_DIR = Path("/etc/locezos/veil.key"), Path("/etc/ssh/ssh_host_ed25519_key"), Path("/run/secrets")

def is_valid_secret_name(name: object) -> bool:
    return isinstance(name, str) and 1 <= len(name) <= 200 and bool(SECRET_NAME_RE.match(name)) and ".." not in name
def validate_secret_name(name: str) -> str:
    if not is_valid_secret_name(name):
        raise ValueError(f"invalid secret name {name!r} (allowed: [a-zA-Z0-9][a-zA-Z0-9._-]* without '..')")
    return name
def is_valid_recipient(line: object) -> bool:
    return isinstance(line, str) and not any(c in line for c in "\n\r\x00") and "AGE-SECRET-KEY-" not in line and "PRIVATE KEY" not in line and bool(AGE_RECIPIENT_RE.match(line) or SSH_RECIPIENT_RE.match(line))
def _pub_lines(path: Path) -> list[tuple[int, str]]:
    return [(i, s) for i, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1) if (s := raw.strip()) and not s.startswith("#")]
def _check_safe_child(path: Path, root: Path, label: str) -> Path:
    if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"unsafe {label} path: {path}")
    return path
def _list_orphans(out_path: Path, declared: set[str]) -> list[Path]:
    if not out_path.is_dir() or out_path.is_symlink():
        return []
    out_res = out_path.resolve()
    return [e for e in sorted(out_path.iterdir()) if not e.name.startswith(".") and e.name not in declared and e.parent.resolve() == out_res and (e.is_file() or e.is_symlink())]
def has_live_secrets(out_dir: Path | None = None) -> bool:
    """Return True if out_dir contains any live secret file/symlink (used to detect orphans)."""
    return bool(_list_orphans(DEFAULT_OUT_DIR if out_dir is None else Path(out_dir), set()))
def is_valid_age_ciphertext(raw: bytes) -> bool:
    """Verify age ASCII-armored or binary v1 header with non-empty ciphertext body."""
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        return False
    if raw.startswith(AGE_BINARY_HEADER):
        return len(raw) > len(AGE_BINARY_HEADER) and bool(raw[len(AGE_BINARY_HEADER):].strip())
    return raw.startswith((AGE_ARMOR_BEGIN + b"\n", AGE_ARMOR_BEGIN + b"\r\n")) and (st := raw.rstrip()).endswith(AGE_ARMOR_END) and bool(st[len(AGE_ARMOR_BEGIN):-len(AGE_ARMOR_END)].strip())

def lint_secrets_dir(host_dir: Path) -> list[tuple[str, str]]:
    """Audit host_dir/veil.pub and host_dir/secrets/ to block plaintext leaks and bad names."""
    issues, pub, sdir = [], host_dir / "veil.pub", host_dir / "secrets"
    if pub.is_symlink():
        issues.append(("ERROR", "veil.pub: symlinks are forbidden"))
    elif pub.is_file():
        issues.extend(("ERROR", f"veil.pub:{i}: contains private key material — only public recipients belong in veil.pub" if ("AGE-SECRET-KEY-" in ln or "PRIVATE KEY" in ln) else f"veil.pub:{i}: invalid age/SSH recipient {ln!r}") for i, ln in _pub_lines(pub) if not is_valid_recipient(ln))
    if not sdir.exists() and not sdir.is_symlink():
        return issues
    if sdir.is_symlink() or not sdir.is_dir():
        return [*issues, ("ERROR", "secrets: must be a regular directory")]
    for e in sorted(sdir.rglob("*")):
        rel = e.relative_to(sdir).as_posix()
        if e.is_symlink() or e.is_dir():
            issues.append(("ERROR", f"secrets/{rel}: {'symlinks' if e.is_symlink() else 'subdirectories'} are forbidden in secrets/"))
        elif not e.name.endswith(".age"):
            issues.append(("ERROR", f"secrets/{rel}: secret file must end in '.age' (possible plaintext leak)"))
        else:
            if e.parent != sdir:
                issues.append(("ERROR", f"secrets/{rel}: secret files must live directly under secrets/"))
            if not is_valid_secret_name(stem := e.name.removesuffix(".age")):
                issues.append(("ERROR", f"secrets/{rel}: invalid secret name {stem!r}"))
            try:
                if not is_valid_age_ciphertext(e.read_bytes()):
                    issues.append(("ERROR", f"secrets/{rel}: not valid age ciphertext (possible plaintext leak)"))
            except OSError as exc:
                issues.append(("ERROR", f"secrets/{rel}: unreadable secret file ({exc})"))
    return issues

def _atomic_write_strict(dst: Path, data: bytes, mode: int) -> None:
    tmp = dst.parent / f".{dst.name}.tmp.{os.getpid()}.{secrets.token_hex(6)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as fh:
            fd = -1
            fh.write(data)
        os.replace(tmp, dst)
    except BaseException:
        if fd >= 0:
            os.close(fd)
        tmp.unlink(missing_ok=True)
        raise

def _run_bin(binary: str, args: list[str], *, stdin: bytes | None = None, label: str) -> subprocess.CompletedProcess[bytes]:
    tool = (binary if Path(binary).is_file() else None) if os.sep in binary else shutil.which(binary)
    if not tool:
        raise RuntimeError(f"required tool '{binary}' not found (install app-crypt/age)")
    if (cp := subprocess.run([tool, *args], input=stdin, capture_output=True, check=False)).returncode != 0:
        raise RuntimeError(f"{label} failed: {cp.stderr.decode('utf-8', errors='replace').strip()}")
    return cp

def read_recipients(host_dir: Path) -> list[str]:
    if (pub := host_dir / "veil.pub").is_symlink():
        raise ValueError(f"refusing symlinked recipient file: {pub}")
    recs = [ln for _, ln in _pub_lines(pub)] if pub.is_file() else []
    if bad := next((r for r in recs if not is_valid_recipient(r)), None):
        raise ValueError(f"invalid recipient in {pub}: {bad!r}")
    return recs

def resolve_identity_key(host_dir: Path, key_path: Path | None = None) -> Path:
    if key_path is not None:
        return Path(key_path).expanduser()
    if env_key := os.environ.get("LOCEZOS_VEIL_KEY", "").strip():
        return Path(env_key).expanduser()
    if DEFAULT_KEY_PATH.is_file():
        return DEFAULT_KEY_PATH
    return DEFAULT_SSH_HOST_KEY if (any(r.startswith("ssh-") for r in read_recipients(host_dir)) and DEFAULT_SSH_HOST_KEY.is_file()) else DEFAULT_KEY_PATH

def init_veil(ctx: Context, spec: HostSpec, *, ssh_pub: Path | None = None, key_path: Path | None = None, force: bool = False, keygen_bin: str = "age-keygen") -> tuple[str, Path | None]:
    """Initialize Veil recipient (veil.pub) via existing SSH pubkey or new 0600 age identity key."""
    pub_dst = spec.host_dir / "veil.pub"
    if (pub_dst.exists() or pub_dst.is_symlink()) and not force:
        raise ValueError(f"{pub_dst} already exists (pass --force to overwrite)")
    if ssh_pub is not None:
        if not (src := Path(ssh_pub).expanduser()).is_file():
            raise ValueError(f"SSH public key not found: {src}")
        lines = [ln for _, ln in _pub_lines(src)]
        if not lines or not SSH_RECIPIENT_RE.match(lines[0]) or "PRIVATE KEY" in lines[0]:
            raise ValueError(f"{src} does not contain a valid ssh-ed25519/ssh-rsa public key")
        _atomic_write_strict(pub_dst, f"{lines[0]}\n".encode("utf-8"), 0o644)
        return lines[0], None
    target_key = Path(key_path).expanduser() if key_path is not None else DEFAULT_KEY_PATH
    if target_key.is_symlink() or any(target_key.resolve().is_relative_to(r.resolve()) for r in (ctx.garden_root, ctx.framework_root)):
        raise ValueError(f"refusing unsafe/in-repo identity key path: {target_key}")
    if target_key.exists() and not force:
        raise ValueError(f"identity key already exists: {target_key} (pass --force to overwrite)")
    cp = _run_bin(keygen_bin, [], label="age-keygen")
    key_text = cp.stdout.decode("utf-8", errors="strict")
    recipient = next((ln.split(":", 1)[1].strip() for ln in (*key_text.splitlines(), *cp.stderr.decode("utf-8", errors="replace").splitlines()) if "public key:" in ln.lower()), "")
    if not AGE_RECIPIENT_RE.match(recipient) or "AGE-SECRET-KEY-" not in key_text:
        raise RuntimeError("age-keygen produced unexpected output")
    target_key.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_strict(target_key, cp.stdout, 0o600)
    _atomic_write_strict(pub_dst, f"{recipient}\n".encode("utf-8"), 0o644)
    return recipient, target_key

def seal_secret(ctx: Context, spec: HostSpec, name: str, src_file: Path | None = None, *, recipient: str | None = None, plaintext: bytes | None = None, age_bin: str = "age") -> Path:
    """Encrypt plaintext from file/stdin into hosts/<host>/secrets/<name>.age atomically."""
    del ctx
    validate_secret_name(name)
    recipients = [recipient] if (recipient is not None and is_valid_recipient(recipient)) else (read_recipients(spec.host_dir) if recipient is None else [])
    if not recipients:
        raise ValueError(f"invalid recipient {recipient!r}" if recipient is not None else f"no recipients found in {spec.host_dir / 'veil.pub'} (run 'veil init' first)")
    if plaintext is None:
        if src_file is not None and not (p := Path(src_file).expanduser()).is_file():
            raise ValueError(f"source file not found: {p}")
        plaintext = Path(src_file).expanduser().read_bytes() if src_file is not None else sys.stdin.buffer.read()
    cp = _run_bin(age_bin, ["-a", *(arg for r in recipients for arg in ("-r", r))], stdin=plaintext, label="age encryption")
    if not is_valid_age_ciphertext(cp.stdout):
        raise ValueError("age output failed ciphertext validation; refusing to write to repository")
    if (sdir := spec.host_dir / "secrets").is_symlink():
        raise ValueError(f"refusing to write secrets through symlink directory: {sdir}")
    sdir.mkdir(parents=True, exist_ok=True)
    dst = _check_safe_child(sdir / f"{name}.age", sdir, "secret destination")
    _atomic_write_strict(dst, cp.stdout, 0o644)
    return dst

def _declared_secrets(host_dir: Path, only_name: str | None = None) -> list[tuple[str, Path]]:
    sdir = host_dir / "secrets"
    if only_name is not None:
        fp = sdir / f"{validate_secret_name(only_name)}.age"
        if not fp.is_file() or fp.is_symlink() or not is_valid_age_ciphertext(fp.read_bytes()):
            raise ValueError(f"declared secret missing or invalid ciphertext: {only_name!r}")
        return [(only_name, fp)]
    if not sdir.is_dir() or sdir.is_symlink():
        return []
    found: list[tuple[str, Path]] = []
    for e in sorted(sdir.iterdir()):
        if e.is_symlink():
            raise ValueError(f"symlinks are forbidden in secrets/: {e}")
        if e.is_file() and e.name.endswith(".age"):
            name = validate_secret_name(e.name.removesuffix(".age"))
            if not is_valid_age_ciphertext(e.read_bytes()):
                raise ValueError(f"{e}: invalid age ciphertext (refusing to decrypt)")
            found.append((name, e))
    return found

def reveal_secrets(ctx: Context, spec: HostSpec, *, out_dir: Path | None = None, dry_run: bool = False, age_bin: str = "age", key_path: Path | None = None, only_name: str | None = None, explicit: bool = False) -> bool:
    """Decrypt declared secrets/*.age into out_dir/<name> (0700 dir, 0400 file) and prune orphans."""
    del ctx, explicit
    declared, out_path = _declared_secrets(spec.host_dir, only_name=only_name), (DEFAULT_OUT_DIR if out_dir is None else Path(out_dir))
    if out_path.is_symlink() or (out_path.exists() and not out_path.is_dir()):
        raise ValueError(f"refusing to reveal secrets into non-directory/symlink path: {out_path}")
    for name, _ in declared:
        if (cand := out_path / validate_secret_name(name)).is_dir() and not cand.is_symlink():
            raise ValueError(f"refusing to overwrite directory target for secret '{name}': {cand}")
    orphans = _list_orphans(out_path, {n for n, _ in declared}) if only_name is None else []
    if not declared and not orphans:
        return False
    if dry_run:
        for name, src in declared:
            ui.warn(f"[REVEAL] {out_path / name} (0400) <- {src.name}")
        for orph in orphans:
            ui.warn(f"[PRUNE]  {orph}")
        return False
    changed = False
    if declared:
        if not (ident := resolve_identity_key(spec.host_dir, key_path)).is_file():
            raise ValueError(f"age identity key not found: {ident} (pass --key or set LOCEZOS_VEIL_KEY)")
        if not out_path.exists():
            out_path.mkdir(parents=True, exist_ok=True)
            changed = True
        if system.current_mode(out_path) != 0o700:
            os.chmod(out_path, 0o700)
            changed = True
        for name, src in declared:
            dst = _check_safe_child(out_path / validate_secret_name(name), out_path, "secret target")
            cp = _run_bin(age_bin, ["-d", "-i", str(ident), "--", str(src)], label=f"age decryption for '{name}'")
            if not (dst.is_file() and dst.read_bytes() == cp.stdout and system.current_mode(dst) == 0o400):
                _atomic_write_strict(dst, cp.stdout, 0o400)
                changed = True
    for orph in orphans:
        if orph.parent.resolve() != out_path.resolve() or (not orph.is_symlink() and not orph.resolve().is_relative_to(out_path.resolve())):
            raise ValueError(f"orphan path escapes out_dir: {orph}")
        orph.unlink()
        changed = True
    return changed

def _live_state(path: Path) -> tuple[bool, str | None]:
    try:
        ok = path.is_file() and not path.is_symlink()
        return ok, (f"{system.current_mode(path):o}" if ok else None)
    except OSError:
        return False, None

def collect_veil_status(ctx: Context, spec: HostSpec, *, out_dir: Path | None = None, key_path: Path | None = None) -> dict[str, object]:
    """Collect Veil recipient, identity key, encrypted secrets, and live presence status."""
    sdir, out_path, pub_path = spec.host_dir / "secrets", (DEFAULT_OUT_DIR if out_dir is None else Path(out_dir)), spec.host_dir / "veil.pub"
    pub_ok = pub_path.is_file() and not pub_path.is_symlink()
    recipients, ident = (read_recipients(spec.host_dir) if pub_ok else []), resolve_identity_key(spec.host_dir, key_path)
    entries = [e for e in sorted(sdir.iterdir()) if e.is_file() and not e.is_symlink() and e.name.endswith(".age")] if (sdir.is_dir() and not sdir.is_symlink()) else []
    items = [{"name": (n := e.name.removesuffix(".age")), "file": ctx.rel_display(e), "valid_ciphertext": is_valid_age_ciphertext(e.read_bytes()), "revealed": (st := _live_state(out_path / n))[0], "mode": st[1]} for e in entries]
    try:
        orphans = [e.name for e in _list_orphans(out_path, {str(i["name"]) for i in items})]
    except OSError:
        orphans = []
    return {"host": spec.host, "veil_pub": ctx.rel_display(pub_path) if pub_ok else None, "recipients": recipients, "key_path": str(ident), "key_available": ident.is_file(), "out_dir": str(out_path), "secrets": items, "orphans": orphans}

def cmd_veil(ctx: Context, args: argparse.Namespace) -> None:
    """CLI handler for `locezos veil [init|seal|reveal|status]`."""
    spec, action = system.resolve_host(ctx, args.host), (getattr(args, "veil_action", None) or "status")
    out_dir, key_p = Path(getattr(args, "out_dir", None) or DEFAULT_OUT_DIR), (Path(args.key) if getattr(args, "key", None) else None)
    if action == "init":
        rec, kp = init_veil(ctx, spec, ssh_pub=Path(args.ssh) if getattr(args, "ssh", None) else None, key_path=key_p, force=bool(getattr(args, "force", False)), keygen_bin=getattr(args, "keygen_bin", "age-keygen"))
        ui.ok(f"Wrote recipient to {ctx.rel_display(spec.host_dir / 'veil.pub')}: {rec}")
        if kp is not None:
            ui.ok(f"Generated 0600 age identity key at {kp}")
    elif action == "seal":
        dst = seal_secret(ctx, spec, args.name, Path(s) if (s := getattr(args, "src_file", None)) else None, recipient=getattr(args, "recipient", None), age_bin=getattr(args, "age_bin", "age"))
        ui.ok(f"Sealed secret '{args.name}' -> {ctx.rel_display(dst)}")
    elif action == "reveal":
        changed = reveal_secrets(ctx, spec, out_dir=out_dir, dry_run=bool(getattr(args, "dry_run", False)), age_bin=getattr(args, "age_bin", "age"), key_path=key_p, only_name=getattr(args, "name", None))
        if not getattr(args, "dry_run", False):
            ui.ok(f"Revealed secrets into {out_dir}" if changed else f"Secrets in {out_dir} are already up to date")
    elif action == "status":
        st = collect_veil_status(ctx, spec, out_dir=out_dir, key_path=key_p)
        if getattr(args, "json", False):
            return print(json.dumps(st, indent=2, ensure_ascii=False))
        ui.banner(f"✿ {ctx.brand} · Veil ✦ host: {spec.host}")
        ui.info(f"Recipient file: {st['veil_pub'] or '(missing — run veil init)'} ({len(st['recipients'])} recipient(s))")  # type: ignore[arg-type]
        (ui.ok if st["key_available"] else ui.warn)(f"Identity key:   {st['key_path']} ({'ready' if st['key_available'] else 'missing'})")
        for item in st["secrets"]:  # type: ignore[union-attr]
            state = f"revealed ({item['mode']})" if item["revealed"] else "sealed"
            (ui.ok if item["valid_ciphertext"] else ui.fail)(f"{item['name']:<24} {state:<18} {item['file']}")
        for orph in st["orphans"]:  # type: ignore[union-attr]
            ui.warn(f"[ORPHAN] {out_dir / orph}")
    else:
        ui.die(f"unknown veil action: {action!r}")
