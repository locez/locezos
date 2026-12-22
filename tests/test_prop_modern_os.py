"""Property-based & stateful model tests for Phase 4 modern OS & Phase 5 Grimoire pillars.

Covers:
1. `chrono.py`   — `RingsStateMachine` (`RuleBasedStateMachine`) + adversarial rewind security
2. `realm.py`    — `[system]`/`[users]`/`[storage]` lint, `0440` sudoers, `authorized_keys` markers & injection defense
3. `veil.py`     — secret name & ciphertext validation, `lint_secrets_dir`, `reveal_secrets` `0700`/`0400` & containment
4. `amber.py`    — lockfile TOML round-trip/determinism, single-byte tamper detection, `export_bouquet` privacy guard
5. `wish.py`     — `WishDraft` -> `render_host_toml` TOML validity & `realm.lint_host_realm` compliance
6. `grimoire.py` — `dump_host_toml` round-trip, adversarial `[etc]` validation, `make_conf`/`hardware` injection & jobs, unified `HostDraft` CRUD
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import random
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unicodedata
import unittest
from unittest import mock

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from locezos import amber, chrono, draft, grimoire, layers, mix_ops, mixins, portage, realm, system, veil, wish
from locezos.context import Context

from helpers import make_host_ctx
from prop_engine import (
    RuleBasedStateMachine,
    Strategy,
    booleans,
    dicts,
    fixed_dicts,
    integers,
    invariant,
    just,
    lists,
    one_of,
    optional,
    property_test,
    rule,
    run_state_machine,
    sampled_from,
    text,
    tuples,
)
from prop_strategies import (
    ALNUM,
    LOWER,
    st_host_name,
    st_ident,
    st_portage_atom,
    st_repo_name,
    st_systemd_unit,
    st_unicode_tui_text,
    st_valid_port,
)

_FAKE_AGE_PUB = "age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p"
_FAKE_AGE_SEC = "AGE-SECRET-KEY-1QQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQTESTKEY"
_B64_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
_HEX_CHARS = "0123456789abcdef"


def _examples(default: int) -> int:
    raw = os.environ.get("LOCEZOS_PROP_EXAMPLES", "").strip()
    return max(1, int(raw)) if raw.isdigit() and int(raw) > 0 else default


@contextlib.contextmanager
def _with_umask(mask: int):
    old = os.umask(mask)
    try:
        yield
    finally:
        os.umask(old)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_mode_file(path: Path, data: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    path.write_bytes(data)
    os.chmod(path, mode)


def _make_light_host_ctx(base: Path, host: str = "box", *, arch: str = "amd64", split: bool = True) -> Context:
    """Fast hermetic Context with minimal upstream/garden structure for high-iteration property loops."""
    fw = base / "locezos"
    for m in ("base", "tools"):
        (fw / "profiles" / "mixins" / m).mkdir(parents=True, exist_ok=True)
    (fw / "profiles" / "mixins" / "tools" / "packages").write_text("app-misc/mc\n", encoding="utf-8")
    (fw / "profiles" / "mixins.toml").write_text(
        '[base]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "Base"\n\n'
        '[tools]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "Tools"\n',
        encoding="utf-8",
    )
    (fw / "profiles" / "repo_name").write_text("locezos\n", encoding="utf-8")
    (fw / "profiles" / "profiles.desc").write_text("# arch profile status\n", encoding="utf-8")
    (fw / "hosts" / "common" / "etc").mkdir(parents=True, exist_ok=True)

    if split:
        garden = base / "my-blooms"
        (garden / "profiles").mkdir(parents=True, exist_ok=True)
        (garden / "profiles" / "repo_name").write_text("my-blooms\n", encoding="utf-8")
        (garden / "hosts" / "common" / "etc").mkdir(parents=True, exist_ok=True)
    else:
        garden = fw

    prof_dir = garden / "profiles" / "hosts" / host
    host_dir = garden / "hosts" / host
    prof_dir.mkdir(parents=True, exist_ok=True)
    host_dir.mkdir(parents=True, exist_ok=True)
    prefix = "locezos:mixins/" if split else "../../mixins/"
    (prof_dir / "parent").write_text(
        f"gentoo:default/linux/{arch}/23.0/systemd\n{prefix}base\n{prefix}tools\n",
        encoding="utf-8",
    )
    (garden / "profiles" / "profiles.desc").write_text(f"{arch} hosts/{host} stable\n", encoding="utf-8")
    return Context(
        fw,
        garden,
        portage_dst=base / "etc_portage",
        world_file=base / "state" / "world",
        kernel_link=base / "usr_src_linux",
        kernel_dotconfig=base / "usr_src_linux" / ".config",
        proc_config_gz=base / "proc_config.gz",
        etc_manifest_path=base / "state" / "managed-etc.json",
    )


def _fake_age_subprocess(cmd: list[str], *, input: bytes | None = None, **_kw) -> subprocess.CompletedProcess[bytes]:
    """Hermetic in-process age encryption/decryption matching real armored age structure."""
    args = cmd[1:]
    if "-d" in args:
        ident = Path(args[args.index("-i") + 1]).read_text(encoding="utf-8")
        src = Path(args[-1]).read_bytes()
        lines = src.decode("utf-8").splitlines()
        if len(lines) < 3 or lines[0] != "-----BEGIN AGE ENCRYPTED FILE-----" or lines[-1] != "-----END AGE ENCRYPTED FILE-----":
            return subprocess.CompletedProcess(cmd, 1, b"", b"invalid armor\n")
        blob = base64.b64decode("".join(lines[1:-1]))
        hdr, payload = blob.split(b"\n--DATA--\n", 1)
        recs = hdr.decode("utf-8").split(",")
        if not any(r in ident for r in recs):
            return subprocess.CompletedProcess(cmd, 1, b"", b"no matching identity\n")
        return subprocess.CompletedProcess(cmd, 0, payload, b"")
    recs = [args[i + 1] for i, a in enumerate(args) if a == "-r"]
    if not recs:
        return subprocess.CompletedProcess(cmd, 1, b"", b"missing recipient\n")
    raw = input or b""
    b64 = base64.b64encode((",".join(recs)).encode("utf-8") + b"\n--DATA--\n" + raw).decode("ascii")
    armored = f"-----BEGIN AGE ENCRYPTED FILE-----\n{b64}\n-----END AGE ENCRYPTED FILE-----\n".encode("ascii")
    return subprocess.CompletedProcess(cmd, 0, armored, b"")


# ---------------------------------------------------------------------------
# Local Domain Strategies for Phase 4 Pillars
# ---------------------------------------------------------------------------

def st_bytes(*, min_size: int = 0, max_size: int = 48) -> Strategy[bytes]:
    return lists(integers(0, 255), min_size=min_size, max_size=max_size).map(bytes)


def st_posix_username(*, valid: bool = True) -> Strategy[str]:
    if valid:
        return tuples(
            sampled_from(LOWER + "_"),
            text(LOWER + "0123456789_-", min_size=0, max_size=12),
        ).map(lambda p: p[0] + p[1]).filter(lambda u: u != "root").with_edges("alice", "_svc", "dev-01")
    return one_of(
        just("root"),
        just(""),
        just("."),
        just(".."),
        just("../escape"),
        just("bad/user"),
        just("has space"),
        just("Alice"),
        just("-flag"),
        just("1digit"),
        just("a" * 33),
        st_ident().map(lambda s: f"{s}\n"),
        st_ident().map(lambda s: f"{s}\x00x"),
    )


def st_timezone(*, valid: bool = True) -> Strategy[str]:
    seg = tuples(
        sampled_from("ABCDEFGHIJKLMNOPQRSTUVWXYZ" + LOWER),
        text("ABCDEFGHIJKLMNOPQRSTUVWXYZ" + LOWER + "0123456789_+-", min_size=1, max_size=8),
    ).map(lambda p: p[0] + p[1])
    if valid:
        return one_of(
            sampled_from(("UTC", "Asia/Tokyo", "Asia/Shanghai", "America/New_York", "Etc/GMT+8")),
            lists(seg, min_size=1, max_size=3).map("/".join),
        )
    return one_of(
        just(""),
        just("../etc/passwd"),
        just("Asia/../UTC"),
        just("/Asia/Tokyo"),
        just("Asia/Tokyo/"),
        just("UTC\n"),
        just("UTC;id"),
        just("Asia/Tok yo"),
        just("UTC\x00"),
    )


def st_locale(*, valid: bool = True) -> Strategy[str]:
    if valid:
        return one_of(
            sampled_from(("en_US.UTF-8", "zh_CN.UTF-8", "ja_JP.UTF-8", "C.UTF-8", "de_DE.UTF-8@euro")),
            text("ABCDEFGHIJKLMNOPQRSTUVWXYZ" + LOWER + "0123456789_.@-", min_size=1, max_size=14),
        )
    return one_of(just(""), just("en_US.UTF-8;id"), just("en US"), just("en_US\n"), just("en/US"))


def st_keymap(*, valid: bool = True) -> Strategy[str]:
    if valid:
        return one_of(
            sampled_from(("us", "jp106", "uk", "de-latin1", "dvorak")),
            text(ALNUM + "_.-", min_size=1, max_size=10),
        )
    return one_of(just(""), just("us;rm -rf /"), just("us key"), just("../us"), just("us\n"))


def st_shell(*, valid: bool = True) -> Strategy[str]:
    if valid:
        seg = tuples(sampled_from(LOWER), text(ALNUM + "_+-", min_size=1, max_size=8)).map(lambda p: p[0] + p[1])
        return one_of(
            sampled_from(("/usr/bin/fish", "/bin/bash", "/bin/zsh", "/usr/local/bin/nu")),
            lists(seg, min_size=1, max_size=3).map(lambda xs: "/" + "/".join(xs)),
        )
    return one_of(
        just(""),
        just("usr/bin/fish"),
        just("/usr/bin/"),
        just("/"),
        just("/usr/../bin/sh"),
        just("/.."),
        just("/bin/sh;id"),
        just("/bin/sh -c x"),
        just("/bin/bash\n"),
    )


def st_ssh_pubkey(*, valid: bool = True) -> Strategy[str]:
    key_type = sampled_from((
        "ssh-ed25519",
        "ssh-rsa",
        "ecdsa-sha2-nistp256",
        "ecdsa-sha2-nistp384",
        "ecdsa-sha2-nistp521",
        "sk-ssh-ed25519@openssh.com",
    ))
    body = text(_B64_CHARS, min_size=16, max_size=40).map(lambda s: s + "==")
    comment = optional(text(ALNUM + "@._- ", min_size=1, max_size=16))
    if valid:
        return tuples(key_type, body, comment).map(
            lambda t: f"{t[0]} {t[1]} {t[2]}" if t[2] is not None else f"{t[0]} {t[1]}"
        )
    return one_of(
        just(""),
        just("ssh-dss AAAAB3NzaC1kc3M="),
        just('command="/bin/sh" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITest'),
        just("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITest\nssh-ed25519 AAAAC3Other"),
        just("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITest\n"),
        just("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITest\rcomment"),
        just("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITest bad\x00comment"),
        just("ssh-ed25519 AAAA;evil"),
        just("not-a-key"),
    )


def st_github_key(*, valid: bool = True) -> Strategy[str]:
    if valid:
        mid = text(ALNUM + "-", min_size=0, max_size=10)
        handle = one_of(
            sampled_from(ALNUM),
            tuples(sampled_from(ALNUM), mid, sampled_from(ALNUM)).map(lambda t: t[0] + t[1] + t[2]),
        )
        return handle.map(lambda h: f"github:{h}")
    return one_of(
        just("github:"),
        just("github:-bad"),
        just("github:bad-"),
        just("github:a/b"),
        just("github:ok\n"),
        just("github:" + "a" * 40),
        just("github:bad space"),
    )


def st_ssh_key_spec(*, valid: bool = True) -> Strategy[str]:
    return one_of(st_ssh_pubkey(valid=valid), st_github_key(valid=valid))


def st_valid_realm_cfg() -> Strategy[dict]:
    user_cfg = fixed_dicts({
        "include_groups": booleans(),
        "groups": lists(st_posix_username(valid=True), min_size=0, max_size=4, unique_by=lambda g: g),
        "include_shell": booleans(),
        "shell": st_shell(valid=True),
        "include_keys": booleans(),
        "ssh_keys": lists(st_ssh_key_spec(valid=True), min_size=0, max_size=3),
        "include_sudo": booleans(),
        "sudo": sampled_from(("none", "wheel", "nopasswd")),
    }).map(
        lambda d: {
            **({"groups": d["groups"]} if d["include_groups"] else {}),
            **({"shell": d["shell"]} if d["include_shell"] else {}),
            **({"ssh_keys": d["ssh_keys"]} if d["include_keys"] else {}),
            **({"sudo": d["sudo"]} if d["include_sudo"] else {}),
        }
    )

    sys_cfg = fixed_dicts({
        "has_hostname": booleans(),
        "hostname": st_host_name(valid=True),
        "has_tz": booleans(),
        "timezone": st_timezone(valid=True),
        "has_locale": booleans(),
        "locale": st_locale(valid=True),
        "has_keymap": booleans(),
        "keymap": st_keymap(valid=True),
        "has_kernel": booleans(),
        "kernel": sampled_from(("bin", "uki", "custom")),
    }).map(
        lambda d: {
            **({"hostname": d["hostname"]} if d["has_hostname"] else {}),
            **({"timezone": d["timezone"]} if d["has_tz"] else {}),
            **({"locale": d["locale"]} if d["has_locale"] else {}),
            **({"keymap": d["keymap"]} if d["has_keymap"] else {}),
            **({"kernel": d["kernel"]} if d["has_kernel"] else {}),
        }
    )

    stor_cfg = fixed_dicts({
        "has_trim": booleans(),
        "trim": booleans(),
        "has_snap": booleans(),
        "btrfs_snapshots": sampled_from(("none", "auto", "btrfs", "snapper")),
    }).map(
        lambda d: {
            **({"trim": d["trim"]} if d["has_trim"] else {}),
            **({"btrfs_snapshots": d["btrfs_snapshots"]} if d["has_snap"] else {}),
        }
    )

    return fixed_dicts({
        "has_sys": booleans(),
        "system": sys_cfg,
        "has_users": booleans(),
        "users": dicts(st_posix_username(valid=True), user_cfg, min_size=0, max_size=3),
        "has_storage": booleans(),
        "storage": stor_cfg,
    }).map(
        lambda d: {
            **({"system": d["system"]} if d["has_sys"] else {}),
            **({"users": d["users"]} if d["has_users"] else {}),
            **({"storage": d["storage"]} if d["has_storage"] else {}),
        }
    )


def st_adversarial_realm_cfg() -> Strategy[dict]:
    return one_of(
        st_posix_username(valid=False).map(lambda u: {"users": {u: {"sudo": "wheel"}}}),
        st_timezone(valid=False).map(lambda tz: {"system": {"timezone": tz}}),
        st_locale(valid=False).map(lambda loc: {"system": {"locale": loc}}),
        st_keymap(valid=False).map(lambda km: {"system": {"keymap": km}}),
        st_shell(valid=False).map(lambda sh: {"users": {"alice": {"shell": sh}}}),
        st_ssh_key_spec(valid=False).map(lambda k: {"users": {"alice": {"ssh_keys": [k]}}}),
        sampled_from(("gentoo", "invalid", "", True)).map(lambda k: {"system": {"kernel": k}}),
        sampled_from(("root", "all", "", True)).map(lambda s: {"users": {"alice": {"sudo": s}}}),
        sampled_from((1, 0, "true", "yes")).map(lambda t: {"storage": {"trim": t}}),
        sampled_from(("zfs", "lvm", "", True)).map(lambda b: {"storage": {"btrfs_snapshots": b}}),
        sampled_from(("-wheel", "BadGroup", "a/b", "grp\n")).map(lambda g: {"users": {"alice": {"groups": [g]}}}),
        just({"system": {"unknown_key": "x"}}),
        just({"users": {"alice": {"unknown_key": "x"}}}),
        just({"storage": {"unknown_key": True}}),
        just({"system": "not-a-table"}),
        just({"users": ["alice"]}),
        just({"storage": []}),
    )


def st_secret_name(*, valid: bool = True) -> Strategy[str]:
    if valid:
        return tuples(
            sampled_from(ALNUM + "ABCDEFGHIJKLMNOPQRSTUVWXYZ"),
            text(ALNUM + "ABCDEFGHIJKLMNOPQRSTUVWXYZ._-", min_size=0, max_size=24),
        ).map(lambda p: p[0] + p[1]).filter(lambda s: ".." not in s).with_edges("db", "wg.key", "api_token-1")
    return one_of(
        just(""),
        just("."),
        just(".."),
        just("../escape"),
        just("a..b"),
        just("sub/secret"),
        just("-flag"),
        just(".hidden"),
        just("has space"),
        just("a" * 201),
        just("秘密"),
        st_ident().map(lambda s: f"{s}\n"),
        st_ident().map(lambda s: f"{s}\x00x"),
    )


def st_valid_age_ciphertext() -> Strategy[bytes]:
    armored = tuples(
        sampled_from((b"\n", b"\r\n")),
        text(_B64_CHARS, min_size=4, max_size=64),
    ).map(
        lambda p: veil.AGE_ARMOR_BEGIN + p[0] + p[1].encode("ascii") + p[0] + veil.AGE_ARMOR_END + p[0]
    )
    binary = st_bytes(min_size=1, max_size=40).filter(lambda b: bool(b.strip())).map(
        lambda body: veil.AGE_BINARY_HEADER + body
    )
    return one_of(armored, binary)


def st_invalid_age_ciphertext() -> Strategy[bytes]:
    return one_of(
        just(b""),
        just(veil.AGE_BINARY_HEADER),
        just(veil.AGE_BINARY_HEADER + b"   \n\t "),
        just(veil.AGE_ARMOR_BEGIN + b"\n   \n" + veil.AGE_ARMOR_END + b"\n"),
        just(veil.AGE_ARMOR_BEGIN + b"\nYWJj\n"),
        text(ALNUM + " =:\n!@#", min_size=1, max_size=40).map(lambda s: s.encode("utf-8")),
        st_bytes(min_size=1, max_size=32).filter(
            lambda b: not b.startswith(veil.AGE_BINARY_HEADER) and not b.startswith(veil.AGE_ARMOR_BEGIN)
        ),
    )


def st_amber_lock_dict() -> Strategy[dict]:
    hex_rev = one_of(just(""), text(_HEX_CHARS, min_size=40, max_size=40))
    url_str = one_of(
        just(""),
        st_ident().map(lambda s: f"https://github.com/example/{s}.git"),
        just('https://example.org/repo "quoted"\\path'),
    )
    ts_str = one_of(
        just(""),
        sampled_from((
            "Tue, 22 Dec 2026 12:00:00 +0000",
            "Wed, 23 Dec 2026 00:00:00 +0000",
        )),
        text(ALNUM + " ,:+-\t\"\\", min_size=1, max_size=24),
    )
    overlay_entry = fixed_dicts({"rev": hex_rev, "uri": url_str})
    host_entry = fixed_dicts({
        "arch": sampled_from(("amd64", "arm64")),
        "digest": text(_HEX_CHARS, min_size=64, max_size=64),
        "mixins": lists(sampled_from(("base", "tools", "dev", "hardening", "boot-uki")), min_size=0, max_size=4, unique_by=lambda x: x),
    })
    return fixed_dicts({
        "schema_version": just(amber.LOCK_SCHEMA_VERSION),
        "locezos": fixed_dicts({"rev": hex_rev, "url": url_str}),
        "has_garden": booleans(),
        "garden": fixed_dicts({"name": st_repo_name(valid=True), "rev": hex_rev, "url": url_str}),
        "gentoo": fixed_dicts({"timestamp": ts_str}),
        "overlays": dicts(st_repo_name(valid=True), overlay_entry, min_size=0, max_size=3),
        "hosts": dicts(st_host_name(valid=True), host_entry, min_size=0, max_size=3),
    }).map(
        lambda d: {
            "schema_version": d["schema_version"],
            "locezos": d["locezos"],
            **({"garden": d["garden"]} if d["has_garden"] else {}),
            "gentoo": d["gentoo"],
            "overlays": d["overlays"],
            "hosts": d["hosts"],
        }
    )


def st_privacy_leak_payload() -> Strategy[tuple[str, str]]:
    pem = sampled_from(("PRIVATE KEY", "RSA PRIVATE KEY", "OPENSSH PRIVATE KEY", "EC PRIVATE KEY")).map(
        lambda kind: ("private key", f"-----BEGIN {kind}-----\nMIIFAKEKEYDATA\n-----END {kind}-----\n")
    )
    token = one_of(
        text(ALNUM + "ABCDEFGHIJKLMNOPQRSTUVWXYZ", min_size=22, max_size=28).map(lambda s: ("secret token", f"TOKEN=ghp_{s}\n")),
        text(ALNUM + "ABCDEFGHIJKLMNOPQRSTUVWXYZ", min_size=22, max_size=28).map(lambda s: ("secret token", f"OPENAI=sk-{s}\n")),
        text("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ", min_size=16, max_size=16).map(lambda s: ("secret token", f"AWS=AKIA{s}\n")),
    )
    rfc1918 = one_of(
        tuples(integers(0, 255), integers(0, 255), integers(1, 254)).map(
            lambda t: ("RFC1918 LAN IP", f"gateway = 10.{t[0]}.{t[1]}.{t[2]}\n")
        ),
        tuples(integers(0, 255), integers(1, 254)).map(
            lambda t: ("RFC1918 LAN IP", f"lan = 192.168.{t[0]}.{t[1]}\n")
        ),
        tuples(integers(16, 31), integers(0, 255), integers(1, 254)).map(
            lambda t: ("RFC1918 LAN IP", f"net = 172.{t[0]}.{t[1]}.{t[2]}\n")
        ),
    )
    uuid_s = tuples(
        text(_HEX_CHARS, min_size=8, max_size=8),
        text(_HEX_CHARS, min_size=4, max_size=4),
        text(_HEX_CHARS, min_size=4, max_size=4),
        text(_HEX_CHARS, min_size=4, max_size=4),
        text(_HEX_CHARS, min_size=12, max_size=12),
    ).map(lambda t: ("UUID", f"UUID={'-'.join(t)}\n"))
    return one_of(pem, token, rfc1918, uuid_s)


# ---------------------------------------------------------------------------
# 1. Pillar 1: Chrono Rings Stateful Model & Rewind Security
# ---------------------------------------------------------------------------

class RingsStateMachine(RuleBasedStateMachine):
    """Stateful model verifying record_ring, diff_rings, prune_rings & rewind_to_ring invariants."""

    MANAGED_POOL = (
        "app.conf",
        "sub/service.conf",
        "sudoers.d/90-admin",
        "profile.d/hook.sh",
        "extra.conf",
    )
    UNMANAGED_POOL = (
        "fstab",
        "hosts",
        "custom/local.conf",
    )

    def setup(self, rng: random.Random) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="locezos-prop-rings-")
        base = Path(self._tmp.name)
        self.ctx = _make_light_host_ctx(base, "mybox", arch="amd64", split=True)
        self.spec = system.resolve_host(self.ctx, "mybox")
        self.etc_root = base / "live_etc"
        self.etc_root.mkdir(parents=True, exist_ok=True)
        self.rings_dir = base / "state" / "rings"
        self._patch_pw = mock.patch.object(portage, "load_profile_and_world", return_value=(None, set(), []))
        self._patch_pw.start()

        # Model state
        self.unmanaged: dict[str, tuple[bytes, int]] = {}
        self.declared: dict[str, tuple[bytes, int]] = {}
        self.rings: dict[int, dict[str, tuple[bytes, int]]] = {}
        self.current_ring: int | None = None
        self.hand_edited: dict[str, bytes] = {}

        # Always seed at least one unmanaged file from the start
        init_unm = b"# unmanaged fstab\nUUID=kept-safe\n"
        _write_mode_file(self.etc_root / "fstab", init_unm, 0o644)
        self.unmanaged["fstab"] = (init_unm, 0o644)

    def teardown(self) -> None:
        self._patch_pw.stop()
        self._tmp.cleanup()

    def _sync_manifest_with_declared(self) -> None:
        manifest = {rel: _sha256(data) for rel, (data, _) in self.declared.items()}
        layers.save_etc_manifest(self.ctx.etc_manifest_path, manifest, sudo=False)

    @rule(
        rel=sampled_from(MANAGED_POOL),
        payload=one_of(
            text(ALNUM + " =\n#_", min_size=1, max_size=24).map(lambda s: s.encode("utf-8")),
            st_bytes(min_size=1, max_size=24),
        ),
        mode=sampled_from((0o644, 0o755, 0o600, 0o440, 0o664, 0o775)),
    )
    def mutate_managed_etc(self, rel: str, payload: bytes, mode: int) -> None:
        """Update a declared repo etc/ file + live /etc file + managed-etc manifest (simulating bloom)."""
        _write_mode_file(self.spec.host_dir / "etc" / rel, payload, mode)
        _write_mode_file(self.etc_root / rel, payload, mode)
        self.declared[rel] = (payload, mode & 0o755)
        self.hand_edited.pop(rel, None)
        self._sync_manifest_with_declared()

    @rule(rel=sampled_from(MANAGED_POOL))
    def drop_managed_etc(self, rel: str) -> None:
        """Remove a declared file from repo & live /etc if not hand-edited."""
        if rel not in self.declared:
            return
        (self.spec.host_dir / "etc" / rel).unlink(missing_ok=True)
        self.declared.pop(rel, None)
        if rel not in self.hand_edited:
            (self.etc_root / rel).unlink(missing_ok=True)
        self._sync_manifest_with_declared()

    @rule(
        rel=sampled_from(UNMANAGED_POOL),
        payload=text(ALNUM + " =\n#", min_size=1, max_size=24).map(lambda s: s.encode("utf-8")),
        mode=sampled_from((0o644, 0o600, 0o755)),
    )
    def mutate_unmanaged_etc(self, rel: str, payload: bytes, mode: int) -> None:
        """Create or edit an unmanaged file in live /etc (must NEVER be captured or clobbered)."""
        _write_mode_file(self.etc_root / rel, payload, mode)
        self.unmanaged[rel] = (payload, mode)

    @rule(
        precond=lambda m: m.current_ring is not None and bool(m.rings.get(m.current_ring)),
        rel=lambda m: sampled_from(sorted(m.rings[m.current_ring])),  # type: ignore[index]
        suffix=text(ALNUM, min_size=1, max_size=10).map(lambda s: f"\n#hand-edit-{s}\n".encode("utf-8")),
    )
    def hand_edit_live_file(self, rel: str, suffix: bytes) -> None:
        """Hand-edit a live managed file on disk (outside the repo) after the current ring."""
        assert self.current_ring is not None
        orig_data, orig_mode = self.rings[self.current_ring][rel]
        edited = orig_data + suffix
        assert _sha256(edited) != _sha256(orig_data)
        _write_mode_file(self.etc_root / rel, edited, orig_mode)
        self.hand_edited[rel] = edited

    @rule(
        ssh_port=st_valid_port(),
        svc=st_systemd_unit(allow_disable=True),
    )
    def mutate_host_meta(self, ssh_port: int, svc: str) -> None:
        (self.spec.host_dir / "host.toml").write_text(f"[network]\nssh_port = {ssh_port}\n", encoding="utf-8")
        (self.spec.host_dir / "services").write_text(f"{svc}\n", encoding="utf-8")

    @rule(note=optional(text(ALNUM + " -_", min_size=1, max_size=16)))
    def record_ring(self, note: str | None) -> None:
        prev_ids = set(self.rings.keys())
        ring = chrono.record_ring(
            self.ctx,
            self.spec,
            rings_dir=self.rings_dir,
            etc_root=self.etc_root,
            note=note,
            sudo=False,
        )
        rid = int(ring["id"])  # type: ignore[arg-type]
        assert rid not in prev_ids, f"record_ring reused existing ring id {rid}"
        assert rid > max(prev_ids, default=0), f"record_ring id {rid} not strictly monotonic over {prev_ids}"
        assert chrono.current_ring_id(self.rings_dir) == rid

        snap_model: dict[str, tuple[bytes, int]] = {}
        raw_snap = ring["etc_snapshot"]
        assert isinstance(raw_snap, dict)
        for rel, meta in raw_snap.items():
            assert rel not in self.unmanaged, f"unmanaged file {rel!r} leaked into ring #{rid}"
            blob_data = (self.rings_dir / "blobs" / meta["sha256"]).read_bytes()
            snap_model[rel] = (blob_data, int(meta["mode"]))
        self.rings[rid] = snap_model
        self.current_ring = rid
        # Files freshly captured in this ring are no longer diverged from the active ring
        for rel in snap_model:
            self.hand_edited.pop(rel, None)

    @rule(
        precond=lambda m: bool(m.rings),
        id_a=lambda m: sampled_from(sorted(m.rings)),
        id_b=lambda m: sampled_from(sorted(m.rings)),
    )
    def diff_rings_algebra(self, id_a: int, id_b: int) -> None:
        dab = chrono.diff_rings(id_a, id_b, rings_dir=self.rings_dir)
        dba = chrono.diff_rings(id_b, id_a, rings_dir=self.rings_dir)
        if id_a == id_b:
            assert not dab["has_changes"], f"diff_rings({id_a}, {id_a}) reported changes: {dab}"
            assert dab["etc"] == {"added": [], "removed": [], "modified": []}
        assert dab["has_changes"] == dba["has_changes"]
        assert dab["host_toml_changed"] == dba["host_toml_changed"]
        assert dab["etc"]["added"] == dba["etc"]["removed"]  # type: ignore[index]
        assert dab["etc"]["removed"] == dba["etc"]["added"]  # type: ignore[index]
        assert dab["etc"]["modified"] == dba["etc"]["modified"]  # type: ignore[index]
        assert dab["services"]["system"]["added"] == dba["services"]["system"]["removed"]  # type: ignore[index]
        assert dab["services"]["system"]["removed"] == dba["services"]["system"]["added"]  # type: ignore[index]

    @rule(
        precond=lambda m: bool(m.rings),
        keep=integers(1, 5),
    )
    def prune_rings(self, keep: int) -> None:
        before_ids = sorted(self.rings)
        dry = chrono.prune_rings(self.rings_dir, keep=keep, dry_run=True, sudo=False)
        assert [int(r["id"]) for r in chrono.list_rings(self.rings_dir)] == before_ids, "dry_run prune mutated rings"

        res = chrono.prune_rings(self.rings_dir, keep=keep, dry_run=False, sudo=False)
        assert res["kept_rings"] == dry["kept_rings"]
        assert res["removed_rings"] == dry["removed_rings"]
        assert res["removed_blobs"] == dry["removed_blobs"]
        kept = set(res["kept_rings"])  # type: ignore[arg-type]
        if self.current_ring is not None:
            assert self.current_ring in kept, f"prune(keep={keep}) deleted active ring #{self.current_ring}!"
        assert len(kept) == min(keep, len(before_ids))
        for rid in list(self.rings):
            if rid not in kept:
                self.rings.pop(rid)

    @rule(
        precond=lambda m: bool(m.rings),
        target_id=lambda m: sampled_from(sorted(m.rings)),
    )
    def rewind_to_ring(self, target_id: int) -> None:
        assert self.current_ring is not None
        cur_snap = self.rings[self.current_ring]
        tgt_snap = self.rings[target_id]

        # Capture hand-edited files present in current ring but NOT in target ring (must NEVER be clobbered/removed!)
        must_preserve_edited: dict[str, bytes] = {}
        for rel, (orig_data, _) in cur_snap.items():
            if rel not in tgt_snap:
                dst = self.etc_root / rel
                if dst.is_file() and not dst.is_symlink() and _sha256(dst.read_bytes()) != _sha256(orig_data):
                    must_preserve_edited[rel] = dst.read_bytes()

        # Dry-run check: zero mutations on disk or current pointer
        pre_disk = {p.relative_to(self.etc_root).as_posix(): p.read_bytes() for p in self.etc_root.rglob("*") if p.is_file()}
        dry = chrono.rewind_to_ring(self.ctx, target_id, rings_dir=self.rings_dir, etc_root=self.etc_root, dry_run=True, run_hooks=False, sudo=False)
        post_dry_disk = {p.relative_to(self.etc_root).as_posix(): p.read_bytes() for p in self.etc_root.rglob("*") if p.is_file()}
        assert post_dry_disk == pre_disk, "rewind dry_run mutated /etc!"
        assert chrono.current_ring_id(self.rings_dir) == self.current_ring, "rewind dry_run mutated current pointer!"

        # Apply rewind
        res = chrono.rewind_to_ring(self.ctx, target_id, rings_dir=self.rings_dir, etc_root=self.etc_root, dry_run=False, run_hooks=False, sudo=False)
        assert res["restored"] == dry["restored"]
        assert res["removed"] == dry["removed"]
        assert res["kept_modified"] == dry["kept_modified"]
        self.current_ring = target_id
        assert chrono.current_ring_id(self.rings_dir) == target_id

        # 1. Exact managed state & mode (& 0o755) restored for every file in target ring
        for rel, (exp_data, exp_mode) in tgt_snap.items():
            dst = self.etc_root / rel
            assert dst.is_file() and not dst.is_symlink(), f"target ring file missing after rewind: {rel}"
            assert dst.read_bytes() == exp_data, f"content mismatch on {rel} after rewind to #{target_id}"
            assert stat.S_IMODE(dst.stat().st_mode) == (exp_mode & 0o755), (
                f"mode mismatch on {rel}: got {stat.S_IMODE(dst.stat().st_mode):o}, expected {exp_mode & 0o755:o}"
            )
            self.hand_edited.pop(rel, None)

        # 2. Hand-edited files absent from target ring are NEVER deleted or clobbered
        for rel, edited_bytes in must_preserve_edited.items():
            dst = self.etc_root / rel
            assert rel in res["kept_modified"], f"hand-edited {rel} not reported in kept_modified"  # type: ignore[operator]
            assert dst.is_file() and dst.read_bytes() == edited_bytes, f"hand-edited {rel} was clobbered by rewind!"

        # 3. Untouched files present only in prior active ring were cleanly removed
        for rel in cur_snap:
            if rel not in tgt_snap and rel not in must_preserve_edited:
                assert not (self.etc_root / rel).exists(), f"untouched orphan {rel} remained after rewind"

        # 4. Managed manifest updated to match target ring exactly
        man = layers.load_etc_manifest(self.ctx.etc_manifest_path)
        assert man == {rel: _sha256(data) for rel, (data, _) in tgt_snap.items()}

        # 5. Rewind idempotence
        res2 = chrono.rewind_to_ring(self.ctx, target_id, rings_dir=self.rings_dir, etc_root=self.etc_root, dry_run=False, run_hooks=False, sudo=False)
        assert res2["restored"] == [] and res2["removed"] == []

    @invariant()
    def active_ring_blobs_and_unmanaged_integrity(self) -> None:
        listed = chrono.list_rings(self.rings_dir)
        listed_ids = [int(r["id"]) for r in listed]
        assert listed_ids == sorted(self.rings), f"ring store diverged from model: {listed_ids} vs {sorted(self.rings)}"

        if self.current_ring is not None:
            assert chrono.current_ring_id(self.rings_dir) == self.current_ring
            assert self.current_ring in self.rings, f"active ring #{self.current_ring} disappeared!"

        # Every surviving ring's blobs MUST exist and match SHA-256, and normalized modes <= 0o755
        blobs_dir = self.rings_dir / "blobs"
        for ring in listed:
            rid = int(ring["id"])  # type: ignore[arg-type]
            loaded = chrono.load_ring(rid, rings_dir=self.rings_dir)
            assert loaded["id"] == rid
            snap = loaded.get("etc_snapshot", {})
            assert isinstance(snap, dict)
            for rel, meta in snap.items():
                assert rel not in self.unmanaged, f"unmanaged {rel} found in ring #{rid}"
                sha = meta["sha256"]
                mode = meta["mode"]
                assert mode == (mode & 0o755), f"unnormalized mode {mode:o} in ring #{rid}:{rel}"
                blob = blobs_dir / sha
                assert blob.is_file() and not blob.is_symlink(), f"missing blob {sha} for surviving ring #{rid}:{rel}"
                assert _sha256(blob.read_bytes()) == sha, f"SHA-256 mismatch for blob {sha}"

        # Unmanaged files are NEVER touched, modified, or deleted
        for rel, (exp_data, exp_mode) in self.unmanaged.items():
            dst = self.etc_root / rel
            assert dst.is_file() and not dst.is_symlink(), f"unmanaged file {rel} disappeared!"
            assert dst.read_bytes() == exp_data, f"unmanaged file {rel} was modified!"
            assert stat.S_IMODE(dst.stat().st_mode) == exp_mode, f"unmanaged file {rel} mode changed!"


class TestPropChronoRings(unittest.TestCase):
    """P6.1–P6.2: Stateful RingsStateMachine & adversarial rewind containment."""

    def test_p6_1_rings_state_machine(self) -> None:
        run_state_machine(RingsStateMachine, examples=_examples(25), max_steps=18)

    @property_test(
        examples=_examples(40),
        bad_rel=one_of(
            just(""),
            just("../outside/victim"),
            just("/tmp/abs-evil"),
            just("sub/../../outside/victim"),
            just("escape_link/victim"),
            st_ident().map(lambda s: f"{s}\x00evil"),
        ),
        bad_sha=one_of(
            just("../../etc/passwd"),
            just(""),
            just("zzzz" * 16),
            text(_HEX_CHARS, min_size=1, max_size=63),
        ),
        bad_keep=one_of(just(0), integers(-50, -1), booleans()),
    )
    def test_p6_2_chrono_rejects_traversal_bad_sha_and_invalid_keep(
        self,
        bad_rel: str,
        bad_sha: str,
        bad_keep: int | bool,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="locezos-prop-chrono-sec-") as tmp:
            base = Path(tmp)
            ctx = _make_light_host_ctx(base, "mybox")
            spec = system.resolve_host(ctx, "mybox")
            etc_root, rings_dir = base / "etc", base / "rings"
            etc_root.mkdir()
            outside = base / "outside"
            outside.mkdir()
            (outside / "victim").write_bytes(b"sacred\n")
            os.symlink(outside, etc_root / "escape_link")

            _write_mode_file(spec.host_dir / "etc" / "ok.conf", b"ok\n", 0o644)
            _write_mode_file(etc_root / "ok.conf", b"ok\n", 0o644)
            layers.save_etc_manifest(ctx.etc_manifest_path, {"ok.conf": _sha256(b"ok\n")}, sudo=False)
            with mock.patch.object(portage, "load_profile_and_world", return_value=(None, set(), [])):
                r1 = chrono.record_ring(ctx, spec, rings_dir=rings_dir, etc_root=etc_root, sudo=False)
            good_sha = r1["etc_snapshot"]["ok.conf"]["sha256"]  # type: ignore[index]

            # Malicious relative path rejected pre-flight
            (rings_dir / "ring-0002.json").write_text(
                json.dumps({**r1, "id": 2, "etc_snapshot": {bad_rel: {"sha256": good_sha, "mode": 0o644}}}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                chrono.rewind_to_ring(ctx, 2, rings_dir=rings_dir, etc_root=etc_root, sudo=False)
            self.assertEqual((outside / "victim").read_bytes(), b"sacred\n")

            # Malicious sha256 rejected pre-flight
            (rings_dir / "ring-0003.json").write_text(
                json.dumps({**r1, "id": 3, "etc_snapshot": {"ok.conf": {"sha256": bad_sha, "mode": 0o644}}}),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                chrono.rewind_to_ring(ctx, 3, rings_dir=rings_dir, etc_root=etc_root, sudo=False)

            # Invalid keep rejected (including bool True/False!)
            with self.assertRaises(ValueError):
                chrono.prune_rings(rings_dir, keep=bad_keep, sudo=False)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 2. Pillar 2: Declarative Host Realm Property Tests
# ---------------------------------------------------------------------------

class TestPropRealm(unittest.TestCase):
    """P6.3–P6.5: Realm schema validation, 0440 sudoers, authorized_keys markers & injection defense."""

    @property_test(
        examples=_examples(50),
        cfg=st_valid_realm_cfg(),
    )
    def test_p6_3_valid_realm_configs_lint_render_0440_sudoers_and_plan(self, cfg: dict) -> None:
        self.assertEqual(realm.lint_host_realm(cfg), [])
        rendered = realm.render_realm_etc(cfg)

        sc = cfg.get("system") or {}
        if "hostname" in sc:
            self.assertEqual(rendered["hostname"], (f"{sc['hostname']}\n".encode("utf-8"), 0o644))
        if "keymap" in sc:
            self.assertEqual(rendered["vconsole.conf"], (f"KEYMAP={sc['keymap']}\n".encode("utf-8"), 0o644))
        if "locale" in sc:
            self.assertEqual(rendered["locale.conf"], (f"LANG={sc['locale']}\n".encode("utf-8"), 0o644))

        users = cfg.get("users") or {}
        for uname, ucfg in users.items():
            sudo_rel = f"sudoers.d/90-locezos-{uname}"
            mode = ucfg.get("sudo", "none")
            if mode in ("wheel", "nopasswd"):
                self.assertIn(sudo_rel, rendered)
                data, perm = rendered[sudo_rel]
                self.assertEqual(perm, 0o440, f"sudoers file {sudo_rel} must be 0440")
                expected_rule = "NOPASSWD: ALL" if mode == "nopasswd" else "ALL"
                self.assertIn(f"{uname} ALL=(ALL:ALL) {expected_rule}\n".encode("utf-8"), data)
            else:
                self.assertNotIn(sudo_rel, rendered)

        # Storage service derivation oracle
        st = cfg.get("storage") or {}
        expected_svcs: list[tuple[str, bool]] = []
        if "trim" in st:
            expected_svcs.append(("fstrim.timer", not st["trim"]))
        if st.get("btrfs_snapshots") == "snapper":
            expected_svcs.extend([("snapper-timeline.timer", False), ("snapper-cleanup.timer", False)])
        self.assertEqual(realm.realm_services(cfg), expected_svcs)

        # plan_realm verifies 0440 + validate_sudoers and 0700/0600 ssh_keys with marker preservation
        with tempfile.TemporaryDirectory(prefix="locezos-prop-realm-") as tmp:
            base = Path(tmp)
            ctx = _make_light_host_ctx(base, "realmbox")
            spec = system.resolve_host(ctx, "realmbox")
            etc_root, home_root = base / "etc", base / "home"
            etc_root.mkdir()
            manual_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIManualPreserved manual@host"
            for uname in users:
                ak = home_root / uname / ".ssh" / "authorized_keys"
                ak.parent.mkdir(parents=True, exist_ok=True)
                ak.write_text(f"{manual_key}\n", encoding="utf-8")

            gh_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGitHubFetchedKey gh@octocat"
            with mock.patch.object(system, "load_host_config", return_value=cfg):
                actions = realm.plan_realm(
                    ctx,
                    spec,
                    etc_root=etc_root,
                    passwd_entries={},
                    home_root=home_root,
                    fetch_github=lambda _h: f"{gh_key}\n",
                )

            for act in actions:
                if act["kind"] == "etc" and str(act["rel"]).startswith("sudoers.d/"):
                    self.assertEqual(act["mode"], 0o440)
                    self.assertTrue(act["validate_sudoers"])
                elif act["kind"] == "ssh_keys":
                    self.assertEqual(act["dir_mode"], 0o700)
                    self.assertEqual(act["file_mode"], 0o600)
                    txt = bytes(act["content"]).decode("utf-8")  # type: ignore[arg-type]
                    self.assertIn(manual_key, txt)

    @property_test(
        examples=_examples(50),
        manual_before=lists(st_ssh_pubkey(valid=True), min_size=0, max_size=3),
        manual_after=lists(st_ssh_pubkey(valid=True), min_size=0, max_size=3),
        stale_managed=lists(st_ssh_pubkey(valid=True), min_size=0, max_size=2),
        keys_1=lists(st_ssh_pubkey(valid=True), min_size=0, max_size=4, unique_by=lambda k: k),
        keys_2=lists(st_ssh_pubkey(valid=True), min_size=0, max_size=4, unique_by=lambda k: k),
    )
    def test_p6_4_authorized_keys_marker_preservation_and_idempotence(
        self,
        manual_before: list[str],
        manual_after: list[str],
        stale_managed: list[str],
        keys_1: list[str],
        keys_2: list[str],
    ) -> None:
        existing_lines = [
            *manual_before,
            *([realm.AUTH_KEYS_BEGIN, *stale_managed, realm.AUTH_KEYS_END] if stale_managed else []),
            *manual_after,
        ]
        existing = ("\n".join(existing_lines) + "\n") if existing_lines else ""

        out1 = realm.merge_authorized_keys(existing, keys_1)
        # Idempotence
        self.assertEqual(realm.merge_authorized_keys(out1, keys_1), out1)

        # Manual lines preserved in exact relative order
        expected_manual = [*manual_before, *manual_after]
        if expected_manual:
            out_lines = out1.splitlines()
            self.assertEqual(out_lines[: len(expected_manual)], expected_manual)

        # Managed markers match keys_1
        if keys_1:
            self.assertIn(realm.AUTH_KEYS_BEGIN, out1)
            self.assertIn(realm.AUTH_KEYS_END, out1)
            for k in keys_1:
                self.assertIn(k, out1)
        else:
            self.assertNotIn(realm.AUTH_KEYS_BEGIN, out1)
            self.assertNotIn(realm.AUTH_KEYS_END, out1)

        # Replacing with keys_2 preserves manual lines and swaps managed block cleanly
        out2 = realm.merge_authorized_keys(out1, keys_2)
        self.assertEqual(realm.merge_authorized_keys(out2, keys_2), out2)
        if expected_manual:
            self.assertEqual(out2.splitlines()[: len(expected_manual)], expected_manual)
        for k in keys_1:
            if k not in keys_2 and k not in expected_manual:
                self.assertNotIn(k, out2)

    @property_test(
        examples=_examples(60),
        bad_cfg=st_adversarial_realm_cfg(),
        evil_gh_key=one_of(
            st_ssh_pubkey(valid=False).filter(lambda s: bool(s.strip()) and "\n" not in s and "\r" not in s),
            just("<html>404 Not Found</html>"),
            just("github:nested"),
        ),
    )
    def test_p6_5_adversarial_realm_configs_and_injected_keys_always_rejected(
        self,
        bad_cfg: dict,
        evil_gh_key: str,
    ) -> None:
        issues = realm.lint_host_realm(bad_cfg)
        self.assertTrue(
            any(sev == "ERROR" for sev, _ in issues),
            f"lint_host_realm accepted adversarial config: {bad_cfg!r} -> {issues!r}",
        )
        with self.assertRaises(ValueError):
            realm.render_realm_etc(bad_cfg)
        with self.assertRaises(ValueError):
            realm.realm_services(bad_cfg)

        # Injected SSH keys returned by github:<handle> are ALWAYS rejected
        with self.assertRaises(ValueError):
            realm.resolve_ssh_keys(["github:octocat"], fetch_github=lambda _h: f"{evil_gh_key}\n")


# ---------------------------------------------------------------------------
# 3. Pillar 3: Veil Encrypted Secrets Property Tests
# ---------------------------------------------------------------------------

class TestPropVeil(unittest.TestCase):
    """P6.6–P6.7: Veil secret names, ciphertext/plaintext lint, 0400 reveal & containment."""

    @property_test(
        examples=_examples(50),
        good_name=st_secret_name(valid=True),
        bad_name=st_secret_name(valid=False),
        good_ct=st_valid_age_ciphertext(),
        bad_ct=st_invalid_age_ciphertext(),
        bad_ext=sampled_from(("", ".txt", ".key", ".plain", ".age.bak")),
    )
    def test_p6_6_veil_names_ciphertexts_and_lint_secrets_dir(
        self,
        good_name: str,
        bad_name: str,
        good_ct: bytes,
        bad_ct: bytes,
        bad_ext: str,
    ) -> None:
        self.assertTrue(veil.is_valid_secret_name(good_name))
        self.assertEqual(veil.validate_secret_name(good_name), good_name)
        self.assertFalse(veil.is_valid_secret_name(bad_name))
        with self.assertRaises(ValueError):
            veil.validate_secret_name(bad_name)

        self.assertTrue(veil.is_valid_age_ciphertext(good_ct))
        self.assertFalse(veil.is_valid_age_ciphertext(bad_ct))

        with tempfile.TemporaryDirectory(prefix="locezos-prop-veil-lint-") as tmp:
            hdir = Path(tmp) / "host"
            sdir = hdir / "secrets"
            sdir.mkdir(parents=True)
            (hdir / "veil.pub").write_text(f"{_FAKE_AGE_PUB}\n", encoding="utf-8")

            # Valid armored/binary .age file passes with 0 issues
            good_fp = sdir / f"{good_name}.age"
            good_fp.write_bytes(good_ct)
            self.assertEqual(veil.lint_secrets_dir(hdir), [])

            # Plaintext / corrupt payload inside .age ALWAYS caught
            good_fp.write_bytes(bad_ct)
            issues_ct = veil.lint_secrets_dir(hdir)
            self.assertTrue(any(sev == "ERROR" for sev, _ in issues_ct), f"missed bad ciphertext: {bad_ct!r}")
            good_fp.write_bytes(good_ct)

            # Non-.age file ALWAYS caught
            leak_fp = sdir / f"{good_name}{bad_ext}"
            leak_fp.write_bytes(b"plaintext-secret\n")
            issues_ext = veil.lint_secrets_dir(hdir)
            self.assertTrue(any(sev == "ERROR" and ".age" in msg for sev, msg in issues_ext))
            leak_fp.unlink()

            # Private key material in veil.pub ALWAYS caught
            (hdir / "veil.pub").write_text(f"{_FAKE_AGE_SEC}\n", encoding="utf-8")
            issues_pub = veil.lint_secrets_dir(hdir)
            self.assertTrue(any(sev == "ERROR" and "private key" in msg for sev, msg in issues_pub))

    @property_test(
        examples=_examples(40),
        secrets_map=dicts(
            st_secret_name(valid=True),
            one_of(
                st_bytes(min_size=0, max_size=40),
                text(ALNUM + " \n\t!@#$%^&*()", min_size=0, max_size=40).map(lambda s: s.encode("utf-8")),
            ),
            min_size=1,
            max_size=4,
        ),
        orphans=lists(st_ident(min_len=3, max_len=8), min_size=0, max_size=2, unique_by=lambda x: x),
        bad_name=st_secret_name(valid=False),
    )
    def test_p6_7_veil_seal_reveal_roundtrip_0400_and_containment(
        self,
        secrets_map: dict[str, bytes],
        orphans: list[str],
        bad_name: str,
    ) -> None:
        with _with_umask(0o000), tempfile.TemporaryDirectory(prefix="locezos-prop-veil-rt-") as tmp:
            base = Path(tmp)
            ctx = _make_light_host_ctx(base, "veilbox")
            spec = system.resolve_host(ctx, "veilbox")
            (spec.host_dir / "veil.pub").write_text(f"{_FAKE_AGE_PUB}\n", encoding="utf-8")
            key_file = base / "veil.key"
            _write_mode_file(key_file, f"# public key: {_FAKE_AGE_PUB}\n{_FAKE_AGE_SEC}\n".encode("utf-8"), 0o600)
            out_dir = base / "run_secrets"
            outside = base / "outside_victim"
            outside.write_bytes(b"must-not-be-touched")

            with (
                mock.patch("shutil.which", return_value="/usr/bin/fake-age"),
                mock.patch.object(subprocess, "run", side_effect=_fake_age_subprocess),
            ):
                # Adversarial secret names are ALWAYS rejected before creating files
                with self.assertRaises(ValueError):
                    veil.seal_secret(ctx, spec, bad_name, plaintext=b"nope")

                # Seal every random secret (arbitrary binary or text payload)
                for name, payload in secrets_map.items():
                    dst = veil.seal_secret(ctx, spec, name, plaintext=payload)
                    self.assertTrue(dst.is_file())
                    self.assertEqual(stat.S_IMODE(dst.stat().st_mode), 0o644)
                self.assertEqual(veil.lint_secrets_dir(spec.host_dir), [])

                # Pre-populate orphan files & an orphan symlink pointing outside out_dir
                out_dir.mkdir(mode=0o755)
                clean_orphans = [f"orphan_{o}" for o in orphans if f"orphan_{o}" not in secrets_map]
                for o in clean_orphans:
                    (out_dir / o).write_bytes(b"stale")
                orph_link = out_dir / "orphan_symlink_escape"
                if orph_link.name not in secrets_map:
                    os.symlink(outside, orph_link)

                # Reveal enforces 0700 out_dir, 0400 files, exact bytes & orphan pruning
                changed = veil.reveal_secrets(ctx, spec, out_dir=out_dir, key_path=key_file)
                self.assertTrue(changed)
                self.assertEqual(stat.S_IMODE(out_dir.stat().st_mode), 0o700)
                for name, payload in secrets_map.items():
                    fp = out_dir / name
                    self.assertTrue(fp.is_file() and not fp.is_symlink())
                    self.assertEqual(stat.S_IMODE(fp.stat().st_mode), 0o400)
                    self.assertEqual(fp.read_bytes(), payload)
                for o in clean_orphans:
                    self.assertFalse((out_dir / o).exists())
                # Orphan symlink unlinked, outside target untouched!
                self.assertFalse(orph_link.exists() or orph_link.is_symlink())
                self.assertEqual(outside.read_bytes(), b"must-not-be-touched")

                # Second reveal is strictly idempotent
                self.assertFalse(veil.reveal_secrets(ctx, spec, out_dir=out_dir, key_path=key_file))

                # Containment 1: symlinked out_dir ALWAYS refused
                sym_out = base / "sym_out"
                os.symlink(base, sym_out)
                with self.assertRaises(ValueError):
                    veil.reveal_secrets(ctx, spec, out_dir=sym_out, key_path=key_file)

                # Containment 2: pre-existing symlink at secret target ALWAYS refused without clobbering target
                first_name = next(iter(secrets_map))
                (out_dir / first_name).unlink()
                os.symlink(outside, out_dir / first_name)
                with self.assertRaises(ValueError):
                    veil.reveal_secrets(ctx, spec, out_dir=out_dir, key_path=key_file)
                self.assertEqual(outside.read_bytes(), b"must-not-be-touched")


# ---------------------------------------------------------------------------
# 4. Pillar 4: Amber Lockfiles & Bouquet Export Property Tests
# ---------------------------------------------------------------------------

def _reverse_dict_order(obj: object) -> object:
    if isinstance(obj, dict):
        return {k: _reverse_dict_order(obj[k]) for k in reversed(list(obj.keys()))}
    return obj


class TestPropAmberAndBouquet(unittest.TestCase):
    """P6.8–P6.10: Amber TOML round-trip/determinism, single-byte tamper detection & bouquet privacy guard."""

    @property_test(
        examples=_examples(60),
        lock=st_amber_lock_dict(),
    )
    def test_p6_8_amber_lock_toml_roundtrip_and_determinism(self, lock: dict) -> None:
        toml_1 = amber.serialize_amber_lock(lock)
        parsed = tomllib.loads(toml_1)
        self.assertEqual(parsed, lock)

        # Key-order independence & canonical idempotence
        reversed_lock = _reverse_dict_order(lock)
        assert isinstance(reversed_lock, dict)
        self.assertEqual(amber.serialize_amber_lock(reversed_lock), toml_1)
        self.assertEqual(amber.serialize_amber_lock(parsed), toml_1)

    @property_test(
        examples=_examples(40),
        host=st_host_name(valid=True),
        pkgs=lists(st_portage_atom(), min_size=1, max_size=4, unique_by=lambda a: a),
        ssh_port=st_valid_port(),
        svc=st_systemd_unit(allow_disable=True),
        etc_content=text(ALNUM + " =\n#", min_size=2, max_size=32),
        use_dir=booleans(),
        target_slot=sampled_from(("parent", "packages", "make.defaults", "package.use", "host.toml", "services", "etc")),
        mut_kind=sampled_from(("flip", "append", "delete")),
        pos_seed=integers(0, 1000),
    )
    def test_p6_9_amber_single_byte_mutation_changes_digest_and_triggers_drift(
        self,
        host: str,
        pkgs: list[str],
        ssh_port: int,
        svc: str,
        etc_content: str,
        use_dir: bool,
        target_slot: str,
        mut_kind: str,
        pos_seed: int,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="locezos-prop-amber-") as tmp:
            base = Path(tmp)
            ctx = _make_light_host_ctx(base, host, arch="amd64", split=True)
            spec = system.resolve_host(ctx, host)
            (spec.prof_dir / "packages").write_text("\n".join(sorted(pkgs)) + "\n", encoding="utf-8")
            (spec.prof_dir / "make.defaults").write_text('L10N="en"\n', encoding="utf-8")
            if use_dir:
                (spec.prof_dir / "package.use").mkdir()
                use_fp = spec.prof_dir / "package.use" / "00-host"
            else:
                use_fp = spec.prof_dir / "package.use"
            use_fp.write_text(f"{pkgs[0]} ssl\n", encoding="utf-8")
            (spec.host_dir / "host.toml").write_text(f"[network]\nssh_port = {ssh_port}\n", encoding="utf-8")
            (spec.host_dir / "services").write_text(f"{svc}\n", encoding="utf-8")
            etc_fp = spec.host_dir / "etc" / "demo.conf"
            etc_fp.parent.mkdir(parents=True, exist_ok=True)
            etc_fp.write_text(etc_content, encoding="utf-8")

            repos_root = base / "repos"
            (repos_root / "gentoo" / "metadata").mkdir(parents=True)
            (repos_root / "gentoo" / "metadata" / "timestamp.chk").write_text("Tue, 22 Dec 2026 12:00:00 +0000\n", encoding="utf-8")

            lock = amber.build_amber_lock(ctx, portage_repos_root=repos_root)
            lock_path = base / "locezos.lock"
            lock_path.write_text(amber.serialize_amber_lock(lock), encoding="utf-8")
            self.assertEqual(amber.check_amber_lock(ctx, lock_path, portage_repos_root=repos_root), [])

            digest_before = amber.host_recipe_digest(spec)
            # Determinism across mtime touch
            os.utime(etc_fp, (1700000000, 1700000000))
            self.assertEqual(amber.host_recipe_digest(spec), digest_before)

            target_map = {
                "parent": spec.prof_dir / "parent",
                "packages": spec.prof_dir / "packages",
                "make.defaults": spec.prof_dir / "make.defaults",
                "package.use": use_fp,
                "host.toml": spec.host_dir / "host.toml",
                "services": spec.host_dir / "services",
                "etc": etc_fp,
            }
            target = target_map[target_slot]
            orig = target.read_bytes()
            assert len(orig) >= 1
            idx = pos_seed % len(orig)
            if mut_kind == "flip":
                mutated = orig[:idx] + bytes([orig[idx] ^ 0x01]) + orig[idx + 1 :]
            elif mut_kind == "append":
                mutated = orig + b"X"
            else:
                mutated = orig[:idx] + orig[idx + 1 :]
            assert mutated != orig

            target.write_bytes(mutated)
            digest_after = amber.host_recipe_digest(spec)
            self.assertNotEqual(digest_after, digest_before, f"single-byte {mut_kind} on {target_slot} kept identical digest")

            drifts = amber.check_amber_lock(ctx, lock_path, portage_repos_root=repos_root)
            self.assertTrue(
                any(d["scope"] == "hosts" and d["key"] == f"{host}.digest" for d in drifts),
                f"check_amber_lock missed single-byte {mut_kind} on {target_slot}: {drifts!r}",
            )

            # Restoring the byte restores zero drift
            target.write_bytes(orig)
            self.assertEqual(amber.host_recipe_digest(spec), digest_before)
            self.assertEqual(amber.check_amber_lock(ctx, lock_path, portage_repos_root=repos_root), [])

    @property_test(
        examples=_examples(40),
        leak=st_privacy_leak_payload(),
        leak_loc=sampled_from(("etc/motd", "etc/demo.conf", "make.conf", "prof_packages")),
        as_tar=booleans(),
        gh_handle=st_github_key(valid=True),
        raw_ssh=st_ssh_pubkey(valid=True),
    )
    def test_p6_10_bouquet_refuses_privacy_leaks_with_zero_leftover_and_strips_secrets(
        self,
        leak: tuple[str, str],
        leak_loc: str,
        as_tar: bool,
        gh_handle: str,
        raw_ssh: str,
    ) -> None:
        leak_label, leak_text = leak
        with tempfile.TemporaryDirectory(prefix="locezos-prop-bouquet-") as tmp:
            base = Path(tmp)
            ctx = _make_light_host_ctx(base, "petalbox", arch="amd64", split=True)
            spec = system.resolve_host(ctx, "petalbox")
            repos_root = base / "no-repos"

            # Add sensitive files & raw SSH key that MUST be sanitized cleanly when no leak exists
            (spec.host_dir / "secrets").mkdir()
            (spec.host_dir / "secrets" / "db.age").write_bytes(veil.AGE_ARMOR_BEGIN + b"\nYWJj\n" + veil.AGE_ARMOR_END + b"\n")
            (spec.host_dir / "id_ed25519").write_text("-----BEGIN OPENSSH PRIVATE KEY-----\nSECRET\n", encoding="utf-8")
            (spec.host_dir / "tls.key").write_text("-----BEGIN PRIVATE KEY-----\nSECRET\n", encoding="utf-8")
            (spec.host_dir / "host.toml").write_text(
                f'[system]\nhostname = "petalbox"\n\n'
                f'[users.alice]\ngroups = ["wheel"]\nshell = "/usr/bin/fish"\nsudo = "wheel"\n'
                f'ssh_keys = ["{raw_ssh}", "{gh_handle}"]\n\n'
                f'[network]\nssh_port = 2222\n',
                encoding="utf-8",
            )

            # 1. Clean export succeeds, strips sensitive files & raw SSH pubkey, preserves github:<handle>
            out_clean_dir = base / "clean_out"
            out_clean_dir.mkdir()
            clean_dest = out_clean_dir / ("petalbox.tar.gz" if as_tar else "petalbox-dir")
            res = amber.export_bouquet(ctx, spec, clean_dest, include_lock=True, portage_repos_root=repos_root)
            self.assertTrue(clean_dest.exists())
            self.assertTrue(all("secrets/" not in f and not f.endswith((".age", ".key")) and "id_ed25519" not in f for f in res["files"]))
            if as_tar:
                with tarfile.open(clean_dest, "r:gz") as tf:
                    ht_member = tf.extractfile("petalbox-bouquet/hosts/petalbox/host.toml")
                    assert ht_member is not None
                    sanitized_toml = tomllib.loads(ht_member.read().decode("utf-8"))
            else:
                sanitized_toml = tomllib.loads((clean_dest / "hosts/petalbox/host.toml").read_text(encoding="utf-8"))
            self.assertEqual(sanitized_toml["users"]["alice"]["ssh_keys"], [gh_handle])

            # 2. Injecting ANY PEM key / secret token / RFC1918 IP / UUID into a tracked file MUST fail with ZERO leftover output!
            if leak_loc == "prof_packages":
                (spec.prof_dir / "packages").write_text(f"# {leak_text}app-misc/mc\n", encoding="utf-8")
            else:
                fp = spec.host_dir / leak_loc
                fp.parent.mkdir(parents=True, exist_ok=True)
                fp.write_text(f"# header\n{leak_text}", encoding="utf-8")

            out_leak_dir = base / "leak_out"
            out_leak_dir.mkdir()
            leak_dest = out_leak_dir / ("leaked.tar.gz" if as_tar else "leaked-dir")
            with self.assertRaisesRegex(ValueError, "privacy guard refused bouquet export"):
                amber.export_bouquet(ctx, spec, leak_dest, include_lock=True, portage_repos_root=repos_root)
            self.assertFalse(leak_dest.exists(), f"partial bouquet output left after {leak_label} refusal")
            self.assertEqual(list(out_leak_dir.iterdir()), [], f"leftover temp files after {leak_label} refusal")


# ---------------------------------------------------------------------------
# 5. Pillar 5: Wish Wizard Draft & Realm Compliance Property Tests
# ---------------------------------------------------------------------------

def _disp_width(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in s)


class TestPropWish(unittest.TestCase):
    """P6.11–P6.13: WishDraft TOML round-trip, realm lint compliance & clip/pad Unicode bounds."""

    _tmp: tempfile.TemporaryDirectory[str]
    _ctx: Context

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="locezos-prop-wish-")
        cls._ctx = make_host_ctx(Path(cls._tmp.name), "seedbox", arch="amd64", split=True)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    @property_test(
        examples=_examples(60),
        host_name=st_host_name(valid=True),
        arch=sampled_from(("amd64", "arm64")),
        mirror=sampled_from(wish.MIRRORS),
        preset=sampled_from(("server", "desktop", "workstation", "minimal")),
        with_uki=booleans(),
        tz=st_timezone(valid=True),
        loc=st_locale(valid=True),
        km=st_keymap(valid=True),
        username=one_of(just(""), st_posix_username(valid=True)),
        user_shell=st_shell(valid=True),
        sudo_mode=sampled_from(wish.SUDO_MODES),
        ssh_key=one_of(just(""), st_ssh_key_spec(valid=True)),
        ssh_port=st_valid_port(),
    )
    def test_p6_11_valid_wish_draft_renders_valid_toml_and_passes_realm_lint(
        self,
        host_name: str,
        arch: str,
        mirror: str,
        preset: str,
        with_uki: bool,
        tz: str,
        loc: str,
        km: str,
        username: str,
        user_shell: str,
        sudo_mode: str,
        ssh_key: str,
        ssh_port: int,
    ) -> None:
        draft = wish.WishDraft.create(
            self._ctx,
            host_name=host_name,
            preset=preset,
            arch=arch,
            portable=True,
            mirror=mirror,
            probe=False,
            detect_env=False,
        )
        if with_uki and "boot-uki" not in draft.mixins:
            draft.toggle_mixin("boot-uki")
        elif not with_uki and "boot-uki" in draft.mixins:
            draft.toggle_mixin("boot-uki")

        for field_name, val in (
            ("timezone", tz),
            ("locale", loc),
            ("keymap", km),
            ("username", username),
            ("user_shell", user_shell),
            ("sudo_mode", sudo_mode),
            ("ssh_pubkey", ssh_key),
            ("ssh_port", ssh_port),
        ):
            ok, msg = draft.set_field(field_name, val)
            self.assertTrue(ok, f"set_field({field_name!r}, {val!r}) failed: {msg}")

        self.assertEqual(draft.validate(), [])
        rendered = wish.render_host_toml(draft)
        parsed = tomllib.loads(rendered)

        # Must ALWAYS pass realm.lint_host_realm with 0 errors
        self.assertEqual(realm.lint_host_realm(parsed), [], f"realm lint failed on rendered TOML:\n{rendered}")

        # Exact field round-trip verification
        self.assertEqual(parsed["system"]["hostname"], host_name)
        self.assertEqual(parsed["system"]["timezone"], tz)
        self.assertEqual(parsed["system"]["locale"], loc)
        self.assertEqual(parsed["system"]["keymap"], km)
        if "boot-uki" in draft.selected_mixins():
            self.assertEqual(parsed["system"].get("kernel"), "uki")
        else:
            self.assertNotIn("kernel", parsed["system"])
        self.assertEqual(parsed["network"]["ssh_port"], ssh_port)

        if username:
            ucfg = parsed["users"][username]
            self.assertEqual(ucfg["shell"], user_shell)
            self.assertEqual(ucfg["sudo"], sudo_mode)
            if sudo_mode != "none":
                self.assertEqual(ucfg.get("groups"), ["wheel"])
            else:
                self.assertNotIn("groups", ucfg)
            if ssh_key:
                self.assertEqual(ucfg.get("ssh_keys"), [ssh_key])
            else:
                self.assertNotIn("ssh_keys", ucfg)
        else:
            self.assertNotIn("users", parsed)

        # build_preview agrees with validate() and render_host_toml()
        preview = wish.build_preview(self._ctx, draft)
        self.assertEqual(preview["errors"], [])
        self.assertEqual(preview["host_toml"], rendered)

    @property_test(
        examples=_examples(60),
        user_shell=one_of(st_shell(valid=True), st_shell(valid=False)),
        ssh_key=one_of(just(""), st_ssh_key_spec(valid=True), st_ssh_key_spec(valid=False)),
        username=one_of(st_posix_username(valid=True), st_posix_username(valid=False)),
        tz=one_of(st_timezone(valid=True), st_timezone(valid=False)),
        loc=one_of(st_locale(valid=True), st_locale(valid=False)),
        km=one_of(st_keymap(valid=True), st_keymap(valid=False)),
    )
    def test_p6_12_wish_accepted_draft_never_fails_realm_lint(
        self,
        user_shell: str,
        ssh_key: str,
        username: str,
        tz: str,
        loc: str,
        km: str,
    ) -> None:
        """Any input accepted by WishDraft.set_field + validate() MUST pass realm.lint_host_realm."""
        draft = wish.WishDraft.create(
            self._ctx,
            host_name="starlight",
            preset="server",
            arch="amd64",
            portable=True,
            probe=False,
            detect_env=False,
        )
        draft.set_field("username", "alice")
        draft.set_field("username", username)
        draft.set_field("user_shell", user_shell)
        draft.set_field("ssh_pubkey", ssh_key)
        draft.set_field("timezone", tz)
        draft.set_field("locale", loc)
        draft.set_field("keymap", km)

        if not draft.validate():
            rendered = wish.render_host_toml(draft)
            parsed = tomllib.loads(rendered)
            self.assertEqual(
                realm.lint_host_realm(parsed),
                [],
                f"WishDraft validated cleanly but realm.lint_host_realm rejected rendered TOML:\n{rendered}",
            )

    @property_test(
        examples=_examples(50),
        raw=st_unicode_tui_text(),
        cols=integers(0, 48),
    )
    def test_p6_13_wish_cjk_clip_and_pad_display_width_bounds(self, raw: str, cols: int) -> None:
        clipped = wish.clip(raw, cols)
        self.assertLessEqual(_disp_width(clipped), cols)
        for ctrl in ("\n", "\r", "\t"):
            self.assertNotIn(ctrl, clipped)
        padded = wish.pad(raw, cols)
        self.assertEqual(_disp_width(padded), cols)


# ---------------------------------------------------------------------------
# 6. Pillar 6: Grimoire Single-File host.toml Property Tests (P7.1–P7.4)
# ---------------------------------------------------------------------------

_TOML_TEXT_CHARS = ALNUM + ' \t\n\r"\\\'._-/:=[]{}#✿中'


def _st_grimoire_str() -> Strategy[str]:
    return one_of(
        text(_TOML_TEXT_CHARS, min_size=0, max_size=36),
        sampled_from((
            "",
            '"',
            '""',
            '"""',
            'a\n"',
            'a\n""',
            'a\n"""',
            'a\n""""',
            'a\n""""""',
            'a\n\\"""',
            'def f():\n    """doc"""',
            "a\r\nb\x00c\x1fd\x7fe",
            "line1\n\tline2\n",
            "✿ 中文\nemoji 🚀\n",
        )),
    )


def _st_clean_etc_rel() -> Strategy[str]:
    seg = tuples(sampled_from(ALNUM), text(ALNUM + "._-", min_size=0, max_size=8)).map(lambda p: p[0] + p[1])
    return lists(seg, min_size=1, max_size=3).map("/".join).filter(
        lambda r: not r.endswith(".tmpl") and all(p not in (".", "..") for p in r.split("/"))
    )


def _st_bad_etc_rel() -> Strategy[str]:
    return one_of(
        just(""),
        just("../escape.conf"),
        just("/etc/passwd"),
        just("sub/../escape.conf"),
        just("sub/./a.conf"),
        just("a\\b.conf"),
        just("dir/"),
        just(".tmpl"),
        st_ident().map(lambda s: f"{s}\x00x"),
        st_ident().map(lambda s: f"{s}\nx"),
    )


def _st_grimoire_toml_dict() -> Strategy[dict]:
    etc_key = one_of(
        _st_clean_etc_rel(),
        just("sysctl.d/99-bbr.conf"),
        just('quoted "key"\\a.conf'),
    )
    etc_entry = one_of(
        fixed_dicts({"content": _st_grimoire_str(), "mode": sampled_from(("0644", "0600", "0440", "0755"))}),
        fixed_dicts({"content": _st_grimoire_str()}),
        fixed_dicts({"source": _st_clean_etc_rel().map(lambda r: f"etc/{r}")}),
    )
    return fixed_dicts({
        "host": fixed_dicts({
            "arch": sampled_from(("amd64", "arm64")),
            "mixins": lists(sampled_from(("base", "tools", "hardening", "binpkg")), min_size=0, max_size=3, unique_by=lambda x: x),
        }),
        "hardware": fixed_dicts({
            "make_jobs": integers(1, 16),
            "emerge_jobs": integers(1, 4),
            "v3": booleans(),
        }),
        "portage": fixed_dicts({
            "packages": lists(st_portage_atom(), min_size=0, max_size=3, unique_by=lambda x: x),
            "use": dicts(st_portage_atom(), lists(sampled_from(("vaapi", "-dvd", "vulkan", "ssl")), min_size=1, max_size=3, unique_by=lambda x: x.lstrip("-")), min_size=0, max_size=2),
        }),
        "network": fixed_dicts({
            "ssh_port": st_valid_port(),
            "open_tcp_ports": lists(st_valid_port(), min_size=0, max_size=3, unique_by=lambda x: x),
            "forward_policy": sampled_from(("drop", "accept")),
        }),
        "etc": dicts(etc_key, etc_entry, min_size=1, max_size=3),
        "nested": fixed_dicts({"empty": just({}), "note": _st_grimoire_str()}),
    })


def _st_make_injection() -> Strategy[str]:
    return one_of(
        just("$(id)"),
        just("`id`"),
        just('foo"; id #'),
        just("foo\nid"),
        just("foo\rid"),
        just("foo\x00bar"),
        just("foo\\"),
        st_ident().map(lambda s: f"{s}\\"),
        st_ident().map(lambda s: f"{s}$(touch /tmp/pwn)"),
        st_ident().map(lambda s: f'{s}" ; echo pwn #'),
    )


def _st_hw_injection() -> Strategy[str]:
    return one_of(
        just("$(id)"),
        just("`id`"),
        just("amdgpu;id"),
        just('aes" ; id'),
        just("aes\nid"),
        just("aes|id"),
        just("aes&id"),
        just("aes\\"),
    )


def _st_unified_draft_ops() -> Strategy[list[tuple]]:
    op = one_of(
        sampled_from(("base", "tools", "hardening")).map(lambda m: ("mixin", m)),
        sampled_from(("app-misc/ripgrep", "app-misc/fd", "app-misc/bat", "app-misc/foo::guru")).map(lambda p: ("add_pkg", p)),
        sampled_from(("app-misc/jq", "app-misc/ripgrep")).map(lambda p: ("rm_pkg", p)),
        sampled_from(("app-misc/mc",)).map(lambda p: ("toggle_mc", p)),
        tuples(sampled_from(("media-video/mpv", "app-misc/jq")), sampled_from(("vaapi -dvd", "vulkan", "-ssl"))).map(lambda t: ("set_use", t[0], t[1])),
        sampled_from(("media-video/mpv", "app-misc/jq")).map(lambda a: ("rm_use", a)),
        tuples(sampled_from(("sshd.service", "cronie.service", "bluetooth.service")), booleans()).map(lambda t: ("toggle_svc", t[0], t[1])),
        tuples(sampled_from(("bluetooth.service", "cronie.service")), booleans()).map(lambda t: ("dis_svc", t[0], t[1])),
        st_valid_port().map(lambda p: ("ssh_port", str(p))),
        sampled_from(("", "80", "80, 443", "443, 8443")).map(lambda s: ("tcp", s)),
        sampled_from(("", "51820", "61001-61999")).map(lambda s: ("udp", s)),
        just(("fwd",)),
        sampled_from(("https://example.invalid/guru1.git", "https://example.invalid/guru2.git")).map(lambda u: ("add_ov", "guru", u)),
        just(("rm_ov", "guru")),
    )
    return lists(op, min_size=1, max_size=12)


class TestPropGrimoire(unittest.TestCase):
    """P7.1–P7.4: Grimoire TOML round-trip, adversarial [etc], make_conf/hw injection & unified HostDraft CRUD."""

    @property_test(
        examples=_examples(60),
        data=_st_grimoire_toml_dict(),
    )
    def test_p7_1_dump_host_toml_lossless_roundtrip_totality(self, data: dict) -> None:
        dumped = grimoire.dump_host_toml(data)
        parsed = tomllib.loads(dumped)
        self.assertEqual(parsed, data)
        # Canonical idempotence
        self.assertEqual(grimoire.dump_host_toml(parsed), dumped)

    @property_test(
        examples=_examples(50),
        good_rel=_st_clean_etc_rel(),
        bad_rel=_st_bad_etc_rel(),
        raw_mode=sampled_from(("0644", "0600", "0440", "0755", "0777", "4755", "640")),
        bad_mode=one_of(just("0999"), just("75555"), just("rwx"), just(""), just(644), booleans()),
        src_mode=sampled_from((0o644, 0o600, 0o440, 0o755, 0o777, 0o640)),
        leak=st_privacy_leak_payload(),
    )
    def test_p7_2_adversarial_etc_mutex_traversal_modes_and_privacy(
        self,
        good_rel: str,
        bad_rel: str,
        raw_mode: str,
        bad_mode: object,
        src_mode: int,
        leak: tuple[str, str],
    ) -> None:
        _, leak_text = leak
        with _with_umask(0o000), tempfile.TemporaryDirectory(prefix="locezos-prop-grimoire-etc-") as tmp:
            base = Path(tmp)
            ctx = _make_light_host_ctx(base, "seed", split=True)
            hdir = ctx.garden_root / "hosts" / "uni"
            hdir.mkdir(parents=True)
            outside = base / "outside"
            outside.mkdir()
            (outside / "secret.conf").write_text("OUTSIDE\n", encoding="utf-8")
            (hdir / "assets").mkdir()
            src_fp = hdir / "assets" / "src.conf"
            _write_mode_file(src_fp, b"SAFE=1\n", src_mode)
            os.symlink(outside / "secret.conf", hdir / "assets" / "escape_link")
            os.symlink(outside, hdir / "escape_dir")

            # 1. Valid source mode inheritance & explicit mode override (& 0o755)
            d_inherit = {"host": {"arch": "amd64", "mixins": ["base"]}, "etc": {good_rel: {"source": "assets/src.conf"}}}
            c_inh = grimoire.compile_host_manifest(ctx, "uni", d_inherit)
            self.assertEqual(c_inh.inline_etc[good_rel][1], src_mode & 0o755)

            d_override = {"host": {"arch": "amd64", "mixins": ["base"]}, "etc": {good_rel: {"source": "assets/src.conf", "mode": raw_mode}}}
            c_ovr = grimoire.compile_host_manifest(ctx, "uni", d_override)
            self.assertEqual(c_ovr.inline_etc[good_rel][1], int(raw_mode, 8) & 0o755)

            # 2. Adversarial [etc] cases ALWAYS rejected
            for bad_etc in (
                {good_rel: {"content": "x", "source": "assets/src.conf"}},
                {good_rel: {}},
                {good_rel: {"content": "x", "mode": bad_mode}},
                {bad_rel: {"content": "x"}},
                {good_rel: {"source": bad_rel}},
                {good_rel: {"source": "assets/escape_link"}},
                {good_rel: {"source": "escape_dir/secret.conf"}},
            ):
                dm = {"host": {"arch": "amd64", "mixins": ["base"]}, "etc": bad_etc}
                self.assertTrue(any(s == "ERROR" for s, _ in grimoire.lint_unified_manifest(dm, host_dir=hdir)))
                with self.assertRaises(ValueError):
                    grimoire.compile_host_manifest(ctx, "uni", dm)

            # 3. Privacy scanning catches leaks in BOTH inline content AND external source files
            d_in = {"host": {"arch": "amd64", "mixins": ["base"]}, "etc": {good_rel: {"content": leak_text}}}
            (hdir / "host.toml").write_text(grimoire.dump_host_toml(d_in), encoding="utf-8")
            self.assertTrue(any(s == "WARN" and "host.toml" in loc for s, loc, _ in mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False)))
            with self.assertRaises(ValueError):
                amber.export_bouquet(ctx, system.resolve_host(ctx, "uni"), base / "bq_in", include_lock=False)
            self.assertFalse((base / "bq_in").exists())

            _write_mode_file(src_fp, leak_text.encode("utf-8"), src_mode)
            d_src = {"host": {"arch": "amd64", "mixins": ["base"]}, "etc": {good_rel: {"source": "assets/src.conf"}}}
            (hdir / "host.toml").write_text(grimoire.dump_host_toml(d_src), encoding="utf-8")
            self.assertTrue(any(s == "WARN" and "assets/src.conf" in loc for s, loc, _ in mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False)))
            with self.assertRaises(ValueError):
                amber.export_bouquet(ctx, system.resolve_host(ctx, "uni"), base / "bq_src", include_lock=False)
            self.assertFalse((base / "bq_src").exists())

    @property_test(
        examples=_examples(50),
        inj_val=_st_make_injection(),
        hw_inj=_st_hw_injection(),
        mj=one_of(just(None), booleans(), integers(-4, 16)),
        ej=one_of(just(None), booleans(), integers(-4, 16)),
        sec=sampled_from(("make_conf", "make_defaults")),
    )
    def test_p7_3_make_conf_and_hardware_shell_injection_and_jobs_bounds(
        self,
        inj_val: str,
        hw_inj: str,
        mj: int | bool | None,
        ej: int | bool | None,
        sec: str,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="locezos-prop-grimoire-inj-") as tmp:
            ctx = _make_light_host_ctx(Path(tmp), "seed", split=True)

            # 1. Shell injection in make_conf / make_defaults MUST be rejected
            dm_inj = {"host": {"arch": "amd64", "mixins": ["base"]}, "portage": {sec: {"AAA_X": inj_val, "BBB_Y": "; echo PWN #"}}}
            self.assertTrue(
                any(s == "ERROR" for s, _ in grimoire.lint_unified_manifest(dm_inj)),
                f"lint_unified_manifest accepted injection {inj_val!r} in [portage.{sec}]",
            )
            with self.assertRaises(ValueError):
                grimoire.compile_host_manifest(ctx, "uni", dm_inj)

            # 2. Shell injection in [hardware] MUST be rejected
            for hw_key in ("cpu_flags", "video_cards", "input_devices", "l10n"):
                dm_hw = {"host": {"arch": "amd64"}, "hardware": {hw_key: [hw_inj]}}
                self.assertTrue(any(s == "ERROR" for s, _ in grimoire.lint_unified_manifest(dm_hw)))
                with self.assertRaises(ValueError):
                    grimoire.compile_host_manifest(ctx, "uni", dm_hw)

            # 3. Strict 1 <= emerge_jobs <= make_jobs (rejecting bool & omitted make_jobs with emerge_jobs > 2)
            hw_tbl: dict[str, object] = {}
            if mj is not None:
                hw_tbl["make_jobs"] = mj
            if ej is not None:
                hw_tbl["emerge_jobs"] = ej
            dm_jobs = {"host": {"arch": "amd64", "mixins": ["base"]}, "hardware": hw_tbl}
            mj_valid = mj is None or (not isinstance(mj, bool) and isinstance(mj, int) and mj >= 1)
            ej_valid = ej is None or (not isinstance(ej, bool) and isinstance(ej, int) and ej >= 1)
            eff_mj = 2 if mj is None else mj
            eff_ej = min(2, eff_mj) if (ej is None and mj_valid and isinstance(eff_mj, int)) else ej
            should_accept = mj_valid and ej_valid and isinstance(eff_mj, int) and isinstance(eff_ej, int) and 1 <= eff_ej <= eff_mj

            issues = grimoire.lint_unified_manifest(dm_jobs)
            has_err = any(s == "ERROR" for s, _ in issues)
            self.assertEqual(
                not has_err,
                should_accept,
                f"jobs={hw_tbl!r}: expected accept={should_accept}, got issues={issues!r}",
            )
            if should_accept:
                c = grimoire.compile_host_manifest(ctx, "uni", dm_jobs)
                mc = c.portage_files["make.conf"].decode("utf-8")
                m_j = re.search(r'MAKEOPTS="-j(\d+)', mc)
                m_e = re.search(r'--jobs (\d+)', mc)
                assert m_j and m_e
                self.assertTrue(1 <= int(m_e.group(1)) <= int(m_j.group(1)))
                self.assertEqual(subprocess.run(["sh", "-n"], input=mc, text=True, capture_output=True).returncode, 0)
            else:
                with self.assertRaises(ValueError):
                    grimoire.compile_host_manifest(ctx, "uni", dm_jobs)

    @property_test(
        examples=_examples(40),
        ops=_st_unified_draft_ops(),
    )
    def test_p7_4_unified_host_draft_crud_roundtrip_and_zero_legacy_files(self, ops: list[tuple]) -> None:
        with tempfile.TemporaryDirectory(prefix="locezos-prop-grimoire-draft-") as tmp:
            base = Path(tmp)
            ctx = _make_light_host_ctx(base, "seed", split=True)
            (ctx.framework_root / "profiles/mixins/hardening").mkdir(parents=True, exist_ok=True)
            (ctx.framework_root / "profiles/mixins.toml").write_text(
                '[base]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "Base"\n\n'
                '[tools]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "Tools"\n\n'
                '[hardening]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "Hardening"\n',
                encoding="utf-8",
            )
            hdir = ctx.garden_root / "hosts" / "uni"
            hdir.mkdir(parents=True)
            (hdir / "assets").mkdir()
            (hdir / "assets/big.conf").write_text("line\n" * 20, encoding="utf-8")
            orig = {
                "host": {"arch": "amd64", "mixins": ["base", "tools"]},
                "hardware": {"cpu_flags": ["aes"], "make_jobs": 4, "emerge_jobs": 2, "v3": True, "binhost": "official"},
                "portage": {"packages": ["app-misc/jq"], "use": {"media-video/mpv": ["vaapi"]}},
                "services": {"enable": ["sshd.service"], "eselect": {"editor": "vi"}},
                "system": {"hostname": "uni", "timezone": "UTC", "locale": "en_US.UTF-8", "keymap": "us"},
                "users": {"alice": {"groups": ["wheel"], "shell": "/usr/bin/fish", "sudo": "wheel", "ssh_keys": ["github:alice"]}},
                "network": {"ssh_port": 2222, "open_tcp_ports": [443], "forward_policy": "drop"},
                "storage": {"trim": True, "btrfs_snapshots": "auto"},
                "etc": {"motd": {"content": "hi\n"}, "sub/big.conf": {"source": "assets/big.conf"}},
            }
            (hdir / "host.toml").write_text(grimoire.dump_host_toml(orig), encoding="utf-8")
            before_bytes = (hdir / "host.toml").read_bytes()

            spec = system.resolve_host(ctx, "uni")
            d = draft.HostDraft.load(ctx, spec)
            for op in ops:
                tag = op[0]
                if tag == "mixin":
                    d.toggle_mixin(op[1])
                elif tag == "add_pkg":
                    d.add_host_package(op[1])
                elif tag == "rm_pkg":
                    d.remove_or_restore_host_override(op[1], is_excluded=False)
                elif tag == "toggle_mc":
                    d.toggle_mixin_package("tools", op[1])
                elif tag == "set_use":
                    d.set_use_flags(op[1], op[2], replace=True)
                elif tag == "rm_use":
                    d.remove_use_rule(op[1])
                elif tag == "toggle_svc":
                    d.toggle_service(op[1], user=op[2])
                elif tag == "dis_svc":
                    d.disable_service(op[1], user=op[2])
                elif tag == "ssh_port":
                    d.set_ssh_port(op[1])
                elif tag == "tcp":
                    d.set_open_ports("tcp", op[1])
                elif tag == "udp":
                    d.set_open_ports("udp", op[1])
                elif tag == "fwd":
                    d.toggle_forward_policy()
                elif tag == "add_ov":
                    d.add_overlay(op[1], "git", op[2])
                elif tag == "rm_ov":
                    d.remove_overlay(op[1])

            # Discard purity before commit
            self.assertEqual((hdir / "host.toml").read_bytes(), before_bytes)
            with contextlib.redirect_stdout(io.StringIO()):
                d.commit(ctx, spec)

            # Zero legacy files created & non-mix sections preserved verbatim
            self.assertFalse((ctx.garden_root / "profiles/hosts/uni").exists())
            rel_files = sorted(p.relative_to(hdir).as_posix() for p in hdir.rglob("*") if p.is_file())
            self.assertEqual(rel_files, ["assets/big.conf", "host.toml"])
            after = grimoire.load_host_toml(hdir)
            for sec in ("system", "users", "storage", "hardware", "etc"):
                self.assertEqual(after[sec], orig[sec], f"section [{sec}] lost/mutated after HostDraft.commit")
            self.assertEqual(after["services"]["eselect"], orig["services"]["eselect"])
            self.assertEqual(grimoire.lint_unified_manifest(after, host_dir=hdir), [])
            grimoire.compile_host_manifest(ctx, "uni", after)

            # Reloaded HostDraft matches committed state with zero pending diffs
            reloaded = draft.HostDraft.load(ctx, system.resolve_host(ctx, "uni"))
            self.assertEqual(reloaded.diff_lines(), [])
            self.assertEqual(reloaded.mixins, d.mixins)
            self.assertEqual(reloaded.added, d.added)
            self.assertEqual(reloaded.excluded, d.excluded & set(d.active_inherited_pkgs()) | (d.excluded & d.orig_excluded))
            self.assertEqual(reloaded.use_rules, d.use_rules)
            self.assertEqual(reloaded.services, d.services)
            self.assertEqual(reloaded.user_services, d.user_services)
            self.assertEqual(reloaded.overlays, d.overlays)
            self.assertEqual(reloaded.ssh_port, d.ssh_port)
            self.assertEqual(reloaded.open_tcp, d.open_tcp)
            self.assertEqual(reloaded.open_udp, d.open_udp)


if __name__ == "__main__":
    unittest.main()
