"""Property-based tests for LocezOS realm, veil, bouquet export, wish, grimoire & deletion convergence.

Covers:
1. `realm.py`    — `[system]`/`[users]`/`[storage]` lint, `0440` sudoers via managed-etc, `authorized_keys` markers & injection defense
2. `veil.py`     — secret name & ciphertext validation, `lint_secrets_dir`, `reveal_secrets` `0700`/`0400` & containment
3. `amber.py`    — `host_recipe_digest` single-byte tamper detection & `export_bouquet` privacy guard
4. `wish.py`     — `WishDraft` -> `render_host_toml` TOML validity & `realm.lint_host_realm` compliance
5. `grimoire.py` — `dump_host_toml` round-trip, adversarial `[etc]` validation, `make_conf`/`hardware` injection & jobs, unified `HostDraft` CRUD
6. Path-Independence — shrinking property verifying `bloom(bloom(S, C1), C2) == bloom(S, C2)` across Portage, `/etc`+`realm` & systemd services
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import os
from pathlib import Path
import re
import shutil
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

from locezos import amber, draft, grimoire, kernel, layers, mixins, portage, realm, system, veil, wish
from locezos.context import Context

from helpers import make_host_ctx, make_temp_repo
from prop_engine import (
    Strategy,
    booleans,
    dicts,
    fixed_dicts,
    integers,
    just,
    lists,
    one_of,
    optional,
    property_test,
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
    }).map(
        lambda d: {
            **({"trim": d["trim"]} if d["has_trim"] else {}),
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
        sampled_from(("none", "auto", "btrfs", "snapper", "zfs", "lvm", "", True)).map(lambda b: {"storage": {"btrfs_snapshots": b}}),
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


# ---------------------------------------------------------------------------
# 1. Declarative Host Realm Property Tests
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
        expected_svcs: list[tuple[str, bool]] = [("fstrim.timer", not st["trim"])] if "trim" in st else []
        self.assertEqual(realm.realm_services(cfg), expected_svcs)

        # plan_etc unifies realm /etc (with 0440 sudoers) & plan_realm verifies 0700/0600 ssh_keys with marker preservation
        with tempfile.TemporaryDirectory(prefix="locezos-prop-realm-") as tmp:
            base = Path(tmp)
            ctx = _make_light_host_ctx(base, "realmbox")
            spec = system.resolve_host(ctx, "realmbox")
            (spec.host_dir / "host.toml").write_text(grimoire.dump_host_toml(cfg) if cfg else "", encoding="utf-8")
            etc_root, home_root = base / "etc", base / "home"
            etc_root.mkdir()
            manual_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIManualPreserved manual@host"
            for uname in users:
                ak = home_root / uname / ".ssh" / "authorized_keys"
                ak.parent.mkdir(parents=True, exist_ok=True)
                ak.write_text(f"{manual_key}\n", encoding="utf-8")

            gh_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGitHubFetchedKey gh@octocat"
            with mock.patch.object(system, "load_host_config", return_value=cfg):
                etc_diffs = layers.plan_etc(ctx, spec, etc_root=etc_root)
                actions = realm.plan_realm(
                    ctx,
                    spec,
                    etc_root=etc_root,
                    passwd_entries={},
                    home_root=home_root,
                    fetch_github=lambda _h: f"{gh_key}\n",
                )

            etc_by_rel = {c.dst.relative_to(etc_root).as_posix(): c for c in etc_diffs}
            for rel_s, (exp_data, exp_mode) in rendered.items():
                self.assertIn(rel_s, etc_by_rel)
                self.assertEqual(etc_by_rel[rel_s].mode, exp_mode)
                self.assertEqual(etc_by_rel[rel_s].content, exp_data)
            for act in actions:
                self.assertNotEqual(act["kind"], "etc")
                if act["kind"] == "ssh_keys":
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
# 3. Bouquet Export & Recipe Digest Property Tests
# ---------------------------------------------------------------------------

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


class TestPropAmberAndBouquet(unittest.TestCase):
    """P6.9–P6.10: Recipe digest single-byte tamper sensitivity & bouquet privacy guard."""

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
    def test_p6_9_recipe_digest_single_byte_mutation_changes_digest(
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

            # Restoring the byte restores exact digest
            target.write_bytes(orig)
            self.assertEqual(amber.host_recipe_digest(spec), digest_before)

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
            res = amber.export_bouquet(ctx, spec, clean_dest)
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
                amber.export_bouquet(ctx, spec, leak_dest)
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
        }),
        "portage": fixed_dicts({
            "emerge_jobs": integers(1, 4),
            "v3": booleans(),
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
                amber.export_bouquet(ctx, system.resolve_host(ctx, "uni"), base / "bq_in")
            self.assertFalse((base / "bq_in").exists())

            _write_mode_file(src_fp, leak_text.encode("utf-8"), src_mode)
            d_src = {"host": {"arch": "amd64", "mixins": ["base"]}, "etc": {good_rel: {"source": "assets/src.conf"}}}
            (hdir / "host.toml").write_text(grimoire.dump_host_toml(d_src), encoding="utf-8")
            self.assertTrue(any(s == "WARN" and "assets/src.conf" in loc for s, loc, _ in mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False)))
            with self.assertRaises(ValueError):
                amber.export_bouquet(ctx, system.resolve_host(ctx, "uni"), base / "bq_src")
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

            # 2. Shell injection in [hardware] and [portage].l10n MUST be rejected
            for sec_name, key_name in (
                ("hardware", "cpu_flags"),
                ("hardware", "video_cards"),
                ("hardware", "input_devices"),
                ("portage", "l10n"),
            ):
                dm_hw = {"host": {"arch": "amd64"}, sec_name: {key_name: [hw_inj]}}
                self.assertTrue(any(s == "ERROR" for s, _ in grimoire.lint_unified_manifest(dm_hw)))
                with self.assertRaises(ValueError):
                    grimoire.compile_host_manifest(ctx, "uni", dm_hw)

            # 3. Strict 1 <= [portage].emerge_jobs <= [hardware].make_jobs (rejecting bool & omitted make_jobs with emerge_jobs > 2)
            hw_tbl: dict[str, object] = {}
            pt_tbl: dict[str, object] = {}
            if mj is not None:
                hw_tbl["make_jobs"] = mj
            if ej is not None:
                pt_tbl["emerge_jobs"] = ej
            dm_jobs: dict[str, object] = {"host": {"arch": "amd64", "mixins": ["base"]}}
            if hw_tbl:
                dm_jobs["hardware"] = hw_tbl
            if pt_tbl:
                dm_jobs["portage"] = pt_tbl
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
                "hardware": {"cpu_flags": ["aes"], "make_jobs": 4},
                "portage": {"emerge_jobs": 2, "v3": True, "binhost": "official", "packages": ["app-misc/jq"], "use": {"media-video/mpv": ["vaapi"]}, "eselect": {"editor": "vi"}},
                "services": {"enable": ["sshd.service"]},
                "system": {"hostname": "uni", "timezone": "UTC", "locale": "en_US.UTF-8", "keymap": "us"},
                "users": {"alice": {"groups": ["wheel"], "shell": "/usr/bin/fish", "sudo": "wheel", "ssh_keys": ["github:alice"]}},
                "network": {"ssh_port": 2222, "open_tcp_ports": [443], "forward_policy": "drop"},
                "storage": {"trim": True},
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
            self.assertEqual(after["portage"]["eselect"], orig["portage"]["eselect"])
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


# ---------------------------------------------------------------------------
# 6. Shrinking Path-Independence Property: bloom(bloom(S, C1), C2) == bloom(S, C2)
# ---------------------------------------------------------------------------

def _st_convergence_config() -> Strategy[dict]:
    return fixed_dicts({
        "mixins": lists(sampled_from(("tools", "hardening", "tailscale")), min_size=0, max_size=3, unique_by=lambda x: x),
        "binhost": sampled_from(("none", "official", "ustc")),
        "overlays": dicts(
            sampled_from(("guru", "custom")),
            sampled_from(("https://example.invalid/ov1.git", "https://example.invalid/ov2.git")),
            min_size=0,
            max_size=2,
        ),
        "keywords": dicts(
            sampled_from(("*/*::locez", "app-misc/foo")),
            sampled_from(("~amd64", "**")),
            min_size=0,
            max_size=2,
        ),
        "use": dicts(
            sampled_from(("media-video/mpv", "app-misc/jq")),
            sampled_from((["vaapi"], ["-dvd", "vulkan"])),
            min_size=0,
            max_size=2,
        ),
        "mask": lists(sampled_from(("app-misc/broken", "app-misc/old")), min_size=0, max_size=2, unique_by=lambda x: x),
        "features": optional(sampled_from(("candy", "parallel-fetch"))),
        "env_files": dicts(
            sampled_from(("no-lto.conf", "o3.conf")),
            sampled_from(('CFLAGS="-O2"\n', 'CFLAGS="-O3"\n')),
            min_size=0,
            max_size=2,
        ),
        "keymap": optional(sampled_from(("us", "uk"))),
        "alice_sudo": sampled_from(("absent", "none", "wheel", "nopasswd")),
        "bob_sudo": sampled_from(("absent", "none", "wheel")),
        "inline_etc": dicts(
            sampled_from(("sysctl.d/99-a.conf", "motd")),
            sampled_from(("vm.swappiness = 10\n", "hello garden\n")),
            min_size=0,
            max_size=2,
        ),
        "source_etc": booleans(),
        "svc_enable": lists(sampled_from(("cronie.service", "sshd.service")), min_size=0, max_size=2, unique_by=lambda x: x),
        "svc_disable": lists(sampled_from(("bluetooth.service",)), min_size=0, max_size=1, unique_by=lambda x: x),
        "user_enable": lists(sampled_from(("pipewire.service",)), min_size=0, max_size=1, unique_by=lambda x: x),
        "storage_trim": optional(booleans()),
    })


def _materialize_convergence_config(hdir: Path, cfg: dict) -> None:
    data: dict = {
        "host": {"arch": "amd64", "mixins": ["base", *cfg["mixins"]]},
        "hardware": {"make_jobs": 4},
    }
    pt: dict = {"binhost": cfg["binhost"], "emerge_jobs": 2, "packages": ["app-editors/neovim"]}
    if cfg["overlays"]:
        pt["overlays"] = dict(cfg["overlays"])
    if cfg["keywords"]:
        pt["keywords"] = dict(cfg["keywords"])
    if cfg["use"]:
        pt["use"] = dict(cfg["use"])
    if cfg["mask"]:
        pt["mask"] = list(cfg["mask"])
    if cfg["features"] is not None:
        pt["make_conf"] = {"FEATURES": cfg["features"]}
    data["portage"] = pt

    sys_sec: dict = {"hostname": "convbox"}
    if cfg["keymap"] is not None:
        sys_sec["keymap"] = cfg["keymap"]
    data["system"] = sys_sec

    users: dict = {}
    for uname, key in (("alice", "alice_sudo"), ("bob", "bob_sudo")):
        if cfg[key] != "absent":
            users[uname] = {"sudo": cfg[key]}
    if users:
        data["users"] = users

    svcs: dict = {}
    if cfg["svc_enable"]:
        svcs["enable"] = list(cfg["svc_enable"])
    if cfg["svc_disable"]:
        svcs["disable"] = list(cfg["svc_disable"])
    if cfg["user_enable"]:
        svcs["user_enable"] = list(cfg["user_enable"])
    if svcs:
        data["services"] = svcs

    if cfg["storage_trim"] is not None:
        data["storage"] = {"trim": cfg["storage_trim"]}

    etc_sec: dict = {k: {"content": v, "mode": "0644"} for k, v in cfg["inline_etc"].items()}
    src_asset = hdir / "files" / "s.conf"
    if cfg["source_etc"]:
        src_asset.parent.mkdir(parents=True, exist_ok=True)
        src_asset.write_text("sourced = true\n", encoding="utf-8")
        etc_sec["custom/s.conf"] = {"source": "files/s.conf"}
    if etc_sec:
        data["etc"] = etc_sec

    (hdir / "host.toml").write_text(grimoire.dump_host_toml(data), encoding="utf-8")

    env_dir = hdir / "env"
    if env_dir.exists():
        shutil.rmtree(env_dir)
    if cfg["env_files"]:
        env_dir.mkdir(parents=True)
        for name, body in cfg["env_files"].items():
            (env_dir / name).write_text(body, encoding="utf-8")


def _build_convergence_world(base: Path) -> tuple[Context, Path, Path, dict[bool, dict[str, tuple[str, bool]]]]:
    repo = make_temp_repo(base / "locezos")
    (repo / "metadata").mkdir(parents=True, exist_ok=True)
    (repo / "metadata" / "layout.conf").write_text("masters = gentoo\nprofile-formats = portage-2 profile-set\n", encoding="utf-8")
    (repo / "profiles" / "mixins" / "tailscale" / "services").write_text("tailscaled.service\n", encoding="utf-8")
    (repo / "hosts" / "common" / "repos.conf").mkdir(parents=True, exist_ok=True)
    (repo / "hosts" / "common" / "repos.conf" / "locezos.conf").write_text(
        "[locezos]\nlocation = /var/db/repos/locezos\nauto-sync = no\n",
        encoding="utf-8",
    )
    hdir = repo / "hosts" / "convbox"
    hdir.mkdir(parents=True, exist_ok=True)
    etc_root = base / "etc_live"
    etc_root.mkdir(parents=True, exist_ok=True)
    ctx = Context(
        repo,
        repo,
        portage_dst=base / "etc" / "portage",
        repo_dst=base / "repos" / "locezos",
        etc_manifest_path=base / "state" / "managed-etc.json",
    )
    # Seed unmanaged Portage & /etc files + pre-initialized gnupg/
    for rel, body in (
        ("custom.conf", b"# unmanaged portage\n"),
        ("repos.conf/manual.conf", b"[manual]\nlocation = /var/db/repos/manual\n"),
        ("package.accept_keywords/zz-autounmask", b"app-misc/x ~amd64\n"),
        ("package.use/zz-autounmask", b"app-misc/x foo\n"),
        ("gnupg/trustdb.gpg", b"trustdb\n"),
    ):
        _write_mode_file(ctx.portage_dst / rel, body, 0o644)
    _write_mode_file(etc_root / "fstab", b"# unmanaged fstab\n", 0o644)
    _write_mode_file(etc_root / "hosts", b"127.0.0.1 localhost\n", 0o644)

    units: dict[bool, dict[str, tuple[str, bool]]] = {
        False: {
            "dbus.service": ("enabled", True),
            "systemd-journald.service": ("enabled", True),
            "cronie.service": ("disabled", False),
            "sshd.service": ("disabled", False),
            "tailscaled.service": ("disabled", False),
            "nftables-load.service": ("disabled", False),
            "fail2ban.service": ("disabled", False),
            "fstrim.timer": ("disabled", False),
            "bluetooth.service": ("disabled", False),
        },
        True: {"pipewire.service": ("disabled", False)},
    }
    return ctx, hdir, etc_root, units


def _run_convergence_bloom(
    ctx: Context,
    etc_root: Path,
    units: dict[bool, dict[str, tuple[str, bool]]],
) -> tuple[bool, bool, bool]:
    spec = system.resolve_host(ctx, "convbox")

    def _run_cmd(cmd: list[str], *, sudo: bool = False, check: bool = True, capture: bool = False, stdin_text: str | None = None):
        del sudo
        if cmd[0] == "systemctl":
            is_user = "--user" in cmd
            rest = [t for t in cmd[1:] if t != "--user"]
            action = rest[0]
            us = rest[rest.index("--") + 1 :] if "--" in rest else []
            if action == "show":
                blocks = [
                    f"LoadState=loaded\nUnitFileState={units[is_user].get(u, ('disabled', False))[0]}\nActiveState={'active' if units[is_user].get(u, ('disabled', False))[1] else 'inactive'}"
                    for u in us
                ]
                return subprocess.CompletedProcess(cmd, 0, "\n\n".join(blocks) + "\n", "")
            has_now = "--now" in rest
            for u in us:
                _, cur_a = units[is_user].get(u, ("disabled", False))
                if action == "enable":
                    units[is_user][u] = ("enabled", True if has_now else cur_a)
                elif action == "disable":
                    units[is_user][u] = ("disabled", False if has_now else cur_a)
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if Path(cmd[0]).name == "visudo":
            return subprocess.CompletedProcess(cmd, 0, "", "")
        clean = [a for a in cmd if not a.startswith("--chown=")]
        if clean[0] == "ln":
            Path(clean[-1]).parent.mkdir(parents=True, exist_ok=True)
        return subprocess.run(clean, check=check, text=True, capture_output=True, input=stdin_text)

    with (
        mock.patch.object(system, "run", side_effect=_run_cmd),
        mock.patch.object(layers.shutil, "which", return_value="/usr/sbin/visudo"),
        contextlib.redirect_stdout(io.StringIO()),
    ):
        p_chg = portage.apply_portage(ctx, spec, dry_run=False)
        e_chg = layers._reconcile_etc(ctx, spec, dry_run=False, etc_root=etc_root, run_hooks=False)
        s_chg = layers._reconcile_services(ctx, spec, dry_run=False)
    return p_chg, e_chg, s_chg


def _capture_world_state(
    ctx: Context,
    etc_root: Path,
    units: dict[bool, dict[str, tuple[str, bool]]],
) -> dict:
    def _tree(root: Path, *, with_mode: bool = False, skip: frozenset[str] = frozenset()) -> dict[str, tuple]:
        out: dict[str, tuple] = {}
        if not root.is_dir():
            return out
        for cur, dirs, files in os.walk(root, followlinks=False):
            dirs.sort()
            cur_p = Path(cur)
            for name in sorted(files):
                fp = cur_p / name
                rel = fp.relative_to(root).as_posix()
                if rel in skip:
                    continue
                if fp.is_symlink():
                    out[rel] = ("symlink", os.readlink(fp))
                else:
                    out[rel] = ("file", fp.read_bytes(), stat.S_IMODE(fp.stat().st_mode)) if with_mode else ("file", fp.read_bytes())
        return out

    def _dirs(root: Path) -> list[str]:
        return sorted(
            Path(cur).relative_to(root).as_posix()
            for cur, _, _ in os.walk(root, followlinks=False)
            if Path(cur) != root
        )

    return {
        "portage_files": _tree(ctx.portage_dst, skip=frozenset({"make.profile"})),
        "portage_dirs": _dirs(ctx.portage_dst),
        "profile_files": _tree(ctx.repo_dst / "profiles" / "hosts" / "convbox"),
        "portage_manifest": portage.load_portage_manifest(portage.resolve_portage_manifest_path(ctx)),
        "etc_files": _tree(etc_root, with_mode=True),
        "etc_manifest": layers.load_etc_manifest(ctx.etc_manifest_path),
        "service_unit_states": {
            scope: {u: ufs for u, (ufs, _) in sorted(umap.items())}
            for scope, umap in units.items()
        },
        "services_manifest": layers.load_services_manifest(layers.resolve_services_manifest_path(ctx)),
    }


class TestPropDeletionConvergence(unittest.TestCase):
    """P8.1: Shrinking path-independence property `bloom(bloom(S, C1), C2) == bloom(S, C2)`."""

    @property_test(
        examples=_examples(25),
        c1=_st_convergence_config(),
        c2=_st_convergence_config(),
    )
    def test_p8_1_bloom_path_independence_across_portage_etc_realm_and_services(
        self,
        c1: dict,
        c2: dict,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="locezos-prop-conv-") as tmp:
            base = Path(tmp)
            ctx_a, hdir_a, etc_a, units_a = _build_convergence_world(base / "path_a")
            ctx_b, hdir_b, etc_b, units_b = _build_convergence_world(base / "path_b")

            # Path A: bloom(bloom(S, C1), C2)
            _materialize_convergence_config(hdir_a, c1)
            _run_convergence_bloom(ctx_a, etc_a, units_a)
            _materialize_convergence_config(hdir_a, c2)
            _run_convergence_bloom(ctx_a, etc_a, units_a)

            # Path B: bloom(S, C2)
            _materialize_convergence_config(hdir_b, c2)
            _run_convergence_bloom(ctx_b, etc_b, units_b)

            state_a = _capture_world_state(ctx_a, etc_a, units_a)
            state_b = _capture_world_state(ctx_b, etc_b, units_b)
            self.assertEqual(state_a, state_b)

            # Unmanaged files, zz-autounmask & unmanaged OS units preserved untouched in both paths
            for ctx_x, etc_x, units_x in ((ctx_a, etc_a, units_a), (ctx_b, etc_b, units_b)):
                self.assertEqual((ctx_x.portage_dst / "custom.conf").read_bytes(), b"# unmanaged portage\n")
                self.assertEqual((ctx_x.portage_dst / "repos.conf" / "manual.conf").read_bytes(), b"[manual]\nlocation = /var/db/repos/manual\n")
                self.assertEqual((ctx_x.portage_dst / "package.accept_keywords" / "zz-autounmask").read_bytes(), b"app-misc/x ~amd64\n")
                self.assertEqual((ctx_x.portage_dst / "package.use" / "zz-autounmask").read_bytes(), b"app-misc/x foo\n")
                self.assertEqual((etc_x / "fstab").read_bytes(), b"# unmanaged fstab\n")
                self.assertEqual((etc_x / "hosts").read_bytes(), b"127.0.0.1 localhost\n")
                self.assertEqual(units_x[False]["dbus.service"], ("enabled", True))
                self.assertEqual(units_x[False]["systemd-journald.service"], ("enabled", True))

            # Idempotence: a follow-up bloom with C2 on Path A is a strict no-op
            self.assertEqual(_run_convergence_bloom(ctx_a, etc_a, units_a), (False, False, False))


# ---------------------------------------------------------------------------
# 7. Cordis Microkernel Shrinking Properties: Fiber Commutativity & Full FHS Path-Independence
# ---------------------------------------------------------------------------

def _st_cordis_fiber_dag() -> Strategy[dict]:
    node = fixed_dicts({
        "provides_svc": booleans(),
        "inject_mask": integers(0, 63),
        "inject_missing": booleans(),
        "optional_mask": integers(0, 63),
        "optional_absent": booleans(),
        "eff_kind": sampled_from(("file", "unit", "block", "secret")),
    })
    return fixed_dicts({
        "nodes": lists(node, min_size=3, max_size=7),
        "seed_a": integers(0, 100000),
        "seed_b": integers(0, 100000),
    })


def _st_full_fhs_config() -> Strategy[dict]:
    return fixed_dicts({
        "binhost": sampled_from(("none", "official")),
        "overlay": optional(sampled_from(("https://example.invalid/ov1.git", "local"))),
        "portage_env": optional(sampled_from(('CFLAGS="-O2 -pipe"\n', 'CFLAGS="-O3 -pipe"\n'))),
        "portage_pkg_env": optional(sampled_from(("net-misc/sunshine no-lto.conf\n", "app-misc/foo no-lto.conf\n"))),
        "portage_sets": booleans(),
        "portage_patch": optional(sampled_from(("--- a/x\n+++ b/x\n", "--- a/y\n+++ b/y\n"))),
        "portage_postsync": optional(sampled_from(("#!/bin/sh\necho $host:$ssh_port\n", "#!/bin/sh\necho $host\n"))),
        "ssh_port": sampled_from((22, 2222)),
        "keymap": optional(sampled_from(("us", "uk"))),
        "alice_sudo": sampled_from(("absent", "none", "wheel")),
        "etc_motd": optional(sampled_from(("welcome $host\n", "hello $host ($ssh_port)\n"))),
        "boot_loader": optional(sampled_from(("timeout 3\n", "default @saved\ntimeout 5\n"))),
        "boot_entry": optional(sampled_from(("title $host\n", "title $host-alt\n"))),
        "usr_local_tool": optional(sampled_from(("#!/bin/sh\necho $host\n", "#!/bin/sh\necho tool-$ssh_port\n"))),
        "usr_local_doc": optional(sampled_from(("doc v1\n", "doc v2\n"))),
    })


def _materialize_full_fhs_config(hdir: Path, cfg: dict) -> None:
    pt: dict = {"binhost": cfg["binhost"], "emerge_jobs": 2, "packages": ["app-editors/neovim"]}
    if cfg["overlay"] is not None:
        pt["overlays"] = {"crossdev" if cfg["overlay"] == "local" else "guru": cfg["overlay"]}
    etc_sec: dict = {}
    files_sec: dict = {}
    if cfg["portage_env"] is not None:
        etc_sec["portage/env/no-lto.conf"] = {"content": cfg["portage_env"]}
    if cfg["portage_pkg_env"] is not None:
        etc_sec["portage/package.env/sunshine"] = {"content": cfg["portage_pkg_env"]}
    if cfg["portage_sets"]:
        etc_sec["portage/sets.conf"] = {"content": "[locezos]\nclass = portage.sets.files.StaticFileSet\n"}
    if cfg["portage_patch"] is not None:
        etc_sec["portage/patches/sys-kernel/x.patch"] = {"content": cfg["portage_patch"]}
    if cfg["portage_postsync"] is not None:
        files_sec["/etc/portage/postsync.d/90-hook.tmpl"] = {"content": cfg["portage_postsync"], "mode": "0755"}
    if cfg["etc_motd"] is not None:
        etc_sec["motd.tmpl"] = {"content": cfg["etc_motd"]}
    if cfg["boot_loader"] is not None:
        files_sec["/boot/loader/loader.conf"] = {"content": cfg["boot_loader"]}
    if cfg["boot_entry"] is not None:
        files_sec["/boot/loader/entries/host.conf.tmpl"] = {"content": cfg["boot_entry"]}
    if cfg["usr_local_tool"] is not None:
        files_sec["/usr/local/bin/mytool.tmpl"] = {"content": cfg["usr_local_tool"], "mode": "0755"}
    if cfg["usr_local_doc"] is not None:
        files_sec["/usr/local/share/app/info.txt"] = {"content": cfg["usr_local_doc"]}

    sys_sec: dict = {"hostname": "fhsbox"}
    if cfg["keymap"] is not None:
        sys_sec["keymap"] = cfg["keymap"]
    data: dict = {
        "host": {"arch": "amd64", "mixins": ["base"]},
        "hardware": {"make_jobs": 4},
        "portage": pt,
        "system": sys_sec,
        "network": {"ssh_port": cfg["ssh_port"]},
    }
    if cfg["alice_sudo"] != "absent":
        data["users"] = {"alice": {"sudo": cfg["alice_sudo"]}}
    if etc_sec:
        data["etc"] = etc_sec
    if files_sec:
        data["files"] = files_sec
    (hdir / "host.toml").write_text(grimoire.dump_host_toml(data), encoding="utf-8")


def _build_full_fhs_world(base: Path) -> tuple[Context, Path, Path, dict[str, Path]]:
    ctx, hdir, etc_root, _ = _build_convergence_world(base)
    fhs_roots = {"/boot/loader": base / "boot_loader", "/usr/local": base / "usr_local"}
    for r in fhs_roots.values():
        r.mkdir(parents=True, exist_ok=True)
    _write_mode_file(fhs_roots["/boot/loader"] / "random-seed", b"seed-unmanaged", 0o600)
    _write_mode_file(fhs_roots["/usr/local"] / "unmanaged.txt", b"usr-local-unmanaged\n", 0o644)
    return ctx, hdir, etc_root, fhs_roots


def _run_full_fhs_bloom(ctx: Context, etc_root: Path, fhs_roots: dict[str, Path]) -> tuple[bool, bool]:
    spec = system.resolve_host(ctx, "convbox")

    def _run_cmd(cmd: list[str], *, sudo: bool = False, check: bool = True, capture: bool = False, stdin_text: str | None = None):
        del sudo
        if Path(cmd[0]).name == "visudo":
            return subprocess.CompletedProcess(cmd, 0, "", "")
        clean = [a for a in cmd if not a.startswith("--chown=")]
        if clean[0] == "ln":
            Path(clean[-1]).parent.mkdir(parents=True, exist_ok=True)
        return subprocess.run(clean, check=check, text=True, capture_output=True, input=stdin_text)

    with (
        mock.patch.object(system, "run", side_effect=_run_cmd),
        mock.patch.object(layers.shutil, "which", return_value="/usr/sbin/visudo"),
        contextlib.redirect_stdout(io.StringIO()),
    ):
        p_chg = portage.apply_portage(ctx, spec, dry_run=False)
        e_chg = layers._reconcile_etc(ctx, spec, dry_run=False, etc_root=etc_root, fhs_roots=fhs_roots, run_hooks=False)
    return p_chg, e_chg


def _capture_full_fhs_state(ctx: Context, etc_root: Path, fhs_roots: dict[str, Path]) -> dict:
    def _tree(root: Path, *, skip: frozenset[str] = frozenset()) -> dict[str, tuple]:
        out: dict[str, tuple] = {}
        if not root.is_dir():
            return out
        for cur, dirs, files in os.walk(root, followlinks=False):
            dirs.sort()
            cur_p = Path(cur)
            for name in sorted(files):
                fp = cur_p / name
                rel = fp.relative_to(root).as_posix()
                if rel in skip:
                    continue
                out[rel] = ("symlink", os.readlink(fp)) if fp.is_symlink() else ("file", fp.read_bytes(), stat.S_IMODE(fp.stat().st_mode))
        return out

    def _dirs(root: Path) -> list[str]:
        return sorted(
            Path(cur).relative_to(root).as_posix()
            for cur, _, _ in os.walk(root, followlinks=False)
            if Path(cur) != root
        )

    return {
        "portage_files": _tree(ctx.portage_dst, skip=frozenset({"make.profile"})),
        "portage_dirs": _dirs(ctx.portage_dst),
        "etc_files": _tree(etc_root),
        "etc_dirs": _dirs(etc_root),
        "boot_loader_files": _tree(fhs_roots["/boot/loader"]),
        "boot_loader_dirs": _dirs(fhs_roots["/boot/loader"]),
        "usr_local_files": _tree(fhs_roots["/usr/local"]),
        "usr_local_dirs": _dirs(fhs_roots["/usr/local"]),
        "portage_manifest": portage.load_portage_manifest(portage.resolve_portage_manifest_path(ctx)),
        "etc_manifest": layers.load_etc_manifest(ctx.etc_manifest_path),
        "effects_ledger": kernel.load_ledger(kernel.resolve_ledger_path(ctx)),
    }


class TestPropCordisMicrokernel(unittest.TestCase):
    """P9.1–P9.2: Cordis Fiber order-commutativity & full FHS add-then-delete path-independence."""

    @property_test(
        examples=_examples(60),
        dag=_st_cordis_fiber_dag(),
    )
    def test_p9_1_cordis_fiber_registration_order_commutativity(self, dag: dict) -> None:
        import random

        nodes = dag["nodes"]
        provided_by_idx = [f"svc_{i}" for i, n in enumerate(nodes) if n["provides_svc"]]

        def _make_specs() -> list[kernel.FiberSpec]:
            specs: list[kernel.FiberSpec] = []
            for i, n in enumerate(nodes):
                fname = f"fiber_{i}"
                provs = (f"svc_{i}",) if n["provides_svc"] else ()
                injs = [f"svc_{j}" for j in range(i) if nodes[j]["provides_svc"] and ((n["inject_mask"] >> j) & 1)]
                if n["inject_missing"]:
                    injs.append("missing_svc")
                opts = [f"svc_{j}" for j in range(i) if nodes[j]["provides_svc"] and f"svc_{j}" not in injs and ((n["optional_mask"] >> j) & 1)]
                if n["optional_absent"]:
                    opts.append("absent_opt")

                def _make_setup(idx: int, name: str, ps: tuple[str, ...], reqs: list[str], opt_l: list[str], kind: str):
                    def _setup(scope: kernel.FiberScope) -> None:
                        dep_vals = [f"{r}={scope.service(r)}" for r in reqs]
                        opt_vals = [f"{o}={scope.service(o)}" for o in opt_l]
                        tag = "|".join([*dep_vals, *opt_vals])
                        for p in ps:
                            scope.provide(p, f"{name}:{tag}")
                        if kind == "file":
                            scope.emit(kernel.FileEffect(Path(f"/etc/f/{name}.conf"), Path("/etc"), f"f/{name}.conf", tag.encode("utf-8"), 0o644, name))
                        elif kind == "unit":
                            scope.emit(kernel.UnitEffect(f"{name}.service", "system", "enable", name))
                        elif kind == "block":
                            scope.emit(kernel.BlockEffect(Path(f"/etc/blocks/{name}"), f"M_{idx}", (tag,), name))
                        else:
                            scope.emit(kernel.SecretEffect(Path(f"/run/secrets/{name}"), None, name))
                    return _setup

                specs.append(kernel.FiberSpec(
                    fname,
                    provides=provs,
                    inject=tuple(injs),
                    optional=tuple(opts),
                    setup=_make_setup(i, fname, provs, injs, opts, n["eff_kind"]),
                ))
            return specs

        order_a = list(range(len(nodes)))
        order_b = list(range(len(nodes)))
        random.Random(dag["seed_a"]).shuffle(order_a)
        random.Random(dag["seed_b"]).shuffle(order_b)

        specs_a, specs_b = _make_specs(), _make_specs()
        fc_a, fc_b = kernel.FiberContext(), kernel.FiberContext()
        for idx in order_a:
            fc_a.register(specs_a[idx])
        for idx in order_b:
            fc_b.register(specs_b[idx])

        act_a = fc_a.resolve()
        act_b = fc_b.resolve()
        self.assertEqual(act_a, act_b)
        self.assertEqual(fc_a.inactive_fibers(), fc_b.inactive_fibers())
        self.assertEqual(fc_a.effects(), fc_b.effects())

        # Verify topological order: every active provider precedes every active consumer
        pos = {name: i for i, name in enumerate(act_a)}
        prov_owner = {f"svc_{i}": f"fiber_{i}" for i, n in enumerate(nodes) if n["provides_svc"]}
        for sp in specs_a:
            if sp.name in pos:
                for dep in (*sp.inject, *sp.optional):
                    if dep in prov_owner and prov_owner[dep] in pos:
                        self.assertLess(pos[prov_owner[dep]], pos[sp.name])
            else:
                self.assertIn(sp.name, fc_a.inactive_fibers())
        del provided_by_idx

    @property_test(
        examples=_examples(25),
        c1=_st_full_fhs_config(),
        c2=_st_full_fhs_config(),
        mask=sampled_from((0o022, 0o000)),
    )
    def test_p9_2_full_fhs_add_delete_path_independence(self, c1: dict, c2: dict, mask: int) -> None:
        with _with_umask(mask), tempfile.TemporaryDirectory(prefix="locezos-prop-fhs-") as tmp:
            base = Path(tmp)
            ctx_a, hdir_a, etc_a, fhs_a = _build_full_fhs_world(base / "path_a")
            ctx_b, hdir_b, etc_b, fhs_b = _build_full_fhs_world(base / "path_b")

            # Path A: bloom(bloom(S, C1), C2)
            _materialize_full_fhs_config(hdir_a, c1)
            _run_full_fhs_bloom(ctx_a, etc_a, fhs_a)
            _materialize_full_fhs_config(hdir_a, c2)
            _run_full_fhs_bloom(ctx_a, etc_a, fhs_a)

            # Path B: bloom(S, C2)
            _materialize_full_fhs_config(hdir_b, c2)
            _run_full_fhs_bloom(ctx_b, etc_b, fhs_b)

            self.assertEqual(_capture_full_fhs_state(ctx_a, etc_a, fhs_a), _capture_full_fhs_state(ctx_b, etc_b, fhs_b))

            # Unmanaged files & zz-autounmask preserved untouched across ALL FHS roots
            for ctx_x, etc_x, fhs_x in ((ctx_a, etc_a, fhs_a), (ctx_b, etc_b, fhs_b)):
                self.assertEqual((ctx_x.portage_dst / "custom.conf").read_bytes(), b"# unmanaged portage\n")
                self.assertEqual((ctx_x.portage_dst / "package.accept_keywords" / "zz-autounmask").read_bytes(), b"app-misc/x ~amd64\n")
                self.assertEqual((ctx_x.portage_dst / "package.use" / "zz-autounmask").read_bytes(), b"app-misc/x foo\n")
                self.assertEqual((etc_x / "fstab").read_bytes(), b"# unmanaged fstab\n")
                self.assertEqual((fhs_x["/boot/loader"] / "random-seed").read_bytes(), b"seed-unmanaged")
                self.assertEqual((fhs_x["/usr/local"] / "unmanaged.txt").read_bytes(), b"usr-local-unmanaged\n")

            # Idempotence on Path A
            self.assertEqual(_run_full_fhs_bloom(ctx_a, etc_a, fhs_a), (False, False))


if __name__ == "__main__":
    unittest.main()
