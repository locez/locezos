"""Hermetic unit & security tests for declarative host realm (`realm.py`) and Veil secrets (`veil.py`)."""

from __future__ import annotations

import ast
from contextlib import contextmanager, redirect_stdout
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from locezos import config, layers, realm, system, veil
from locezos.context import Context

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
from helpers import make_host_ctx

_ED25519_A = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKeyAlpha1234567890 alice@workstation"
_ED25519_B = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKeyBravo9876543210 alice@laptop"
_SK_KEY = "sk-ssh-ed25519@openssh.com AAAAGnNrLXNzaC1lZDI1NTE5AAAAITestSkKey123456 alice@yubikey"
_ECDSA_KEY = "ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAITestEcdsaKey alice@hw"
_FAKE_AGE_PUB = "age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p"
_FAKE_AGE_SEC = "AGE-SECRET-KEY-1QQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQTESTKEY"


@contextmanager
def _with_umask(mask: int):
    old = os.umask(mask)
    try:
        yield
    finally:
        os.umask(old)


def _quiet(fn, *args, **kwargs):
    buf = io.StringIO()
    with redirect_stdout(buf):
        res = fn(*args, **kwargs)
    return res, buf.getvalue()


def _install_fake_age_tools(bin_dir: Path) -> tuple[str, str]:
    """Create executable Python shims for age-keygen and age (hermetic round-trip encryption)."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    keygen = bin_dir / "age-keygen"
    keygen.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        f"pub = {_FAKE_AGE_PUB!r}\n"
        f"sec = {_FAKE_AGE_SEC!r}\n"
        "sys.stdout.write(f'# created: 2026-01-01T00:00:00Z\\n# public key: {pub}\\n{sec}\\n')\n"
        "sys.stderr.write(f'Public key: {pub}\\n')\n",
        encoding="utf-8",
    )
    keygen.chmod(0o755)

    age_shim = bin_dir / "age"
    age_shim.write_text(
        f"#!{sys.executable}\n"
        "import base64, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "if '-d' in args:\n"
        "    idx = args.index('-i')\n"
        "    ident = pathlib.Path(args[idx + 1]).read_text(encoding='utf-8')\n"
        "    src = pathlib.Path(args[-1]).read_bytes()\n"
        "    lines = src.decode('utf-8').splitlines()\n"
        "    if lines[0] != '-----BEGIN AGE ENCRYPTED FILE-----' or lines[-1] != '-----END AGE ENCRYPTED FILE-----':\n"
        "        sys.stderr.write('invalid armor\\n'); sys.exit(1)\n"
        "    blob = base64.b64decode(''.join(lines[1:-1]))\n"
        "    hdr, payload = blob.split(b'\\n--DATA--\\n', 1)\n"
        "    recs = hdr.decode('utf-8').split(',')\n"
        "    if not any(r in ident for r in recs):\n"
        "        sys.stderr.write('no matching identity\\n'); sys.exit(1)\n"
        "    sys.stdout.buffer.write(payload)\n"
        "else:\n"
        "    recs = [args[i + 1] for i, a in enumerate(args) if a == '-r']\n"
        "    if not recs:\n"
        "        sys.stderr.write('missing recipient\\n'); sys.exit(1)\n"
        "    data = sys.stdin.buffer.read()\n"
        "    b64 = base64.b64encode((','.join(recs)).encode('utf-8') + b'\\n--DATA--\\n' + data).decode('ascii')\n"
        "    out = '-----BEGIN AGE ENCRYPTED FILE-----\\n' + b64 + '\\n-----END AGE ENCRYPTED FILE-----\\n'\n"
        "    sys.stdout.write(out)\n",
        encoding="utf-8",
    )
    age_shim.chmod(0o755)
    return str(age_shim), str(keygen)


class TestHostRealm(unittest.TestCase):
    def test_lint_host_realm_valid_and_empty(self) -> None:
        self.assertEqual(realm.lint_host_realm({}), [])
        self.assertEqual(realm.lint_host_realm({"network": {"ssh_port": 2222}}), [])
        valid = {
            "system": {"hostname": "sakura-01", "timezone": "Asia/Shanghai", "locale": "en_US.UTF-8", "keymap": "us", "kernel": "uki"},
            "users": {
                "alice": {"groups": ["wheel", "video", "plugdev"], "shell": "/usr/bin/fish", "ssh_keys": [_ED25519_A, _SK_KEY, _ECDSA_KEY, "github:octocat"], "sudo": "wheel"},
                "deploy_bot": {"groups": ["docker"], "shell": "/bin/bash", "ssh_keys": ["github:a"], "sudo": "nopasswd"},
                "guest": {"sudo": "none"},
            },
            "storage": {"trim": True},
        }
        self.assertEqual(realm.lint_host_realm(valid), [])

    def test_lint_host_realm_rejects_invalid_keys_types_and_injections(self) -> None:
        self.assertTrue(realm.lint_host_realm("not-a-dict"))
        bad_cases = [
            {"system": "bad"},
            {"system": {"unknown": "x"}},
            {"system": {"hostname": True}},
            {"system": {"hostname": "bad\n"}},
            {"system": {"hostname": "../evil"}},
            {"system": {"timezone": "../etc/passwd"}},
            {"system": {"timezone": "/Asia/Shanghai"}},
            {"system": {"timezone": "UTC\n"}},
            {"system": {"locale": "en_US.UTF-8;id"}},
            {"system": {"keymap": "us;rm -rf /"}},
            {"system": {"kernel": "gentoo-sources"}},
            {"users": []},
            {"users": {"root": {"sudo": "nopasswd"}}},
            {"users": {"Alice": {}}},
            {"users": {"-evil": {}}},
            {"users": {"alice": "not-a-table"}},
            {"users": {"alice": {"extra_field": 1}}},
            {"users": {"alice": {"groups": "wheel"}}},
            {"users": {"alice": {"groups": ["-wheel"]}}},
            {"users": {"alice": {"groups": [True]}}},
            {"users": {"alice": {"shell": "usr/bin/fish"}}},
            {"users": {"alice": {"shell": "/usr/bin/fish;id"}}},
            {"users": {"alice": {"shell": "/usr/../bin/sh"}}},
            {"users": {"alice": {"shell": "/bin/bash\n"}}},
            {"users": {"alice": {"ssh_keys": _ED25519_A}}},
            {"users": {"alice": {"ssh_keys": [_ED25519_A + "\n" + _ED25519_B]}}},
            {"users": {"alice": {"ssh_keys": [_ED25519_A + "\n"]}}},
            {"users": {"alice": {"ssh_keys": ['command="/bin/sh" ' + _ED25519_A]}}},
            {"users": {"alice": {"ssh_keys": ["ssh-dss AAAAB3NzaC1kc3M="]}}},
            {"users": {"alice": {"ssh_keys": ["github:-bad"]}}},
            {"users": {"alice": {"ssh_keys": ["github:bad/path"]}}},
            {"users": {"alice": {"ssh_keys": ["github:good\n"]}}},
            {"users": {"alice": {"sudo": "root"}}},
            {"users": {"alice": {"sudo": True}}},
            {"storage": "bad"},
            {"storage": {"extra": True}},
            {"storage": {"trim": 1}},
            {"storage": {"trim": "true"}},
            {"storage": {"btrfs_snapshots": "snapper"}},
            {"storage": {"btrfs_snapshots": "auto"}},
            {"storage": {"btrfs_snapshots": "zfs"}},
        ]
        for cfg in bad_cases:
            issues = realm.lint_host_realm(cfg)
            self.assertTrue(any(sev == "ERROR" for sev, _ in issues), f"Expected ERROR for {cfg!r}, got {issues}")

    def test_render_realm_etc_and_realm_services(self) -> None:
        cfg = {
            "system": {"hostname": "garden-node", "locale": "zh_CN.UTF-8", "keymap": "us"},
            "users": {
                "alice": {"sudo": "wheel"},
                "ops": {"sudo": "nopasswd"},
                "viewer": {"sudo": "none"},
            },
            "storage": {"trim": True},
        }
        rendered = realm.render_realm_etc(cfg)
        self.assertEqual(rendered["hostname"], (b"garden-node\n", 0o644))
        self.assertEqual(rendered["locale.conf"], (b"LANG=zh_CN.UTF-8\n", 0o644))
        self.assertEqual(rendered["vconsole.conf"], (b"KEYMAP=us\n", 0o644))
        self.assertEqual(rendered["sudoers.d/90-locezos-alice"][1], 0o440)
        self.assertIn(b"alice ALL=(ALL:ALL) ALL\n", rendered["sudoers.d/90-locezos-alice"][0])
        self.assertEqual(rendered["sudoers.d/90-locezos-ops"][1], 0o440)
        self.assertIn(b"ops ALL=(ALL:ALL) NOPASSWD: ALL\n", rendered["sudoers.d/90-locezos-ops"][0])
        self.assertNotIn("sudoers.d/90-locezos-viewer", rendered)
        self.assertEqual(realm.realm_services(cfg), [("fstrim.timer", False)])
        self.assertEqual(realm.realm_services({"storage": {"trim": False}}), [("fstrim.timer", True)])
        with self.assertRaises(ValueError):
            realm.render_realm_etc({"users": {"root": {"sudo": "nopasswd"}}})

    def test_resolve_ssh_keys_and_injection_defense(self) -> None:
        fetched = realm.resolve_ssh_keys(
            [_ED25519_A, "github:octocat"],
            fetch_github=lambda h: f"{_ED25519_A}\n\n{_ED25519_B}\n",
        )
        self.assertEqual(fetched, [_ED25519_A, _ED25519_B])

        for evil in (
            'command="/bin/sh" ' + _ED25519_A,
            "<html>404 Not Found</html>",
            "github:nested",
            "ssh-ed25519 AAAA;evil",
        ):
            with self.assertRaises(ValueError):
                realm.resolve_ssh_keys(["github:octocat"], fetch_github=lambda _h, e=evil: e + "\n")

        with self.assertRaises(ValueError):
            realm.resolve_ssh_keys("not-a-list")  # type: ignore[arg-type]

    def test_merge_authorized_keys_preserves_manual_and_is_idempotent(self) -> None:
        initial = f"ssh-ed25519 AAAAC3ManualTop top@host\n{realm.AUTH_KEYS_BEGIN}\n{_ED25519_A}\n{realm.AUTH_KEYS_END}\nssh-ed25519 AAAAC3ManualBottom bottom@host\n"
        out1 = realm.merge_authorized_keys(initial, [_ED25519_B])
        self.assertIn("AAAAC3ManualTop", out1)
        self.assertIn("AAAAC3ManualBottom", out1)
        self.assertNotIn(_ED25519_A, out1)
        self.assertIn(_ED25519_B, out1)
        self.assertEqual(realm.merge_authorized_keys(out1, [_ED25519_B]), out1)
        cleared = realm.merge_authorized_keys(out1, [])
        self.assertNotIn(realm.AUTH_KEYS_BEGIN, cleared)
        self.assertIn("AAAAC3ManualTop", cleared)
        self.assertIn("AAAAC3ManualBottom", cleared)

    def test_plan_and_reconcile_realm_dry_run_apply_idempotence_and_visudo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            raw_ctx = make_host_ctx(base, "mybox", split=True)
            ctx = Context(raw_ctx.framework_root, raw_ctx.garden_root, etc_manifest_path=base / "managed-etc.json")
            (ctx.garden_root / "hosts/mybox/host.toml").write_text(
                '[system]\nhostname = "mybox"\ntimezone = "Asia/Tokyo"\nlocale = "en_US.UTF-8"\nkeymap = "us"\n\n'
                '[users.alice]\ngroups = ["wheel", "docker"]\nshell = "/usr/bin/fish"\n'
                f'ssh_keys = ["{_ED25519_A}", "github:alice"]\nsudo = "wheel"\n\n'
                '[users.bob]\ngroups = ["wheel"]\nshell = "/bin/bash"\nsudo = "nopasswd"\n',
                encoding="utf-8",
            )
            spec = system.resolve_host(ctx, "mybox")
            etc_root, home_root = base / "etc", base / "home"
            etc_root.mkdir()
            (home_root / "alice" / ".ssh").mkdir(parents=True)
            (home_root / "alice" / ".ssh").chmod(0o755)
            (home_root / "alice" / ".ssh" / "authorized_keys").write_text("ssh-ed25519 AAAAC3ManualKeep keep@box\n", encoding="utf-8")
            (home_root / "alice" / ".ssh" / "authorized_keys").chmod(0o644)

            passwd = {"alice": {"shell": "/bin/bash", "home": str(home_root / "alice"), "groups": ["wheel"]}}
            fetcher = lambda _h: f"{_ED25519_B}\n"
            actions = realm.plan_realm(ctx, spec, etc_root=etc_root, passwd_entries=passwd, home_root=home_root, fetch_github=fetcher)
            kinds = [a["kind"] for a in actions]
            self.assertIn("symlink", kinds)
            self.assertNotIn("etc", kinds)  # realm /etc files are unified under managed-etc.json (no out-of-band double-writes)
            self.assertIn("user_mod", kinds)
            self.assertIn("user_add", kinds)
            self.assertIn("ssh_keys", kinds)

            # Dry run returns False and runs zero subprocesses
            with mock.patch.object(system, "run") as mrun:
                changed, _ = _quiet(realm.reconcile_realm, ctx, spec, dry_run=True, etc_root=etc_root, passwd_entries=passwd, home_root=home_root, fetch_github=fetcher)
                self.assertFalse(changed)
                mrun.assert_not_called()

            # Realm /etc files (including 0440 sudoers.d/90-locezos-*) reconcile through layers._reconcile_etc with visudo -cf
            visudo_calls: list[list[str]] = []

            def _run_visudo(cmd: list[str], **kwargs):
                visudo_calls.append(list(cmd))
                if cmd and Path(cmd[0]).name == "visudo" and Path(cmd[0]).is_file():
                    return subprocess.run(cmd, check=False, text=True, capture_output=True)
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with _with_umask(0o000), mock.patch.object(system, "run", side_effect=_run_visudo):
                etc_changed, _ = _quiet(layers._reconcile_etc, ctx, spec, dry_run=False, etc_root=etc_root, run_hooks=False)
            self.assertTrue(etc_changed)
            self.assertEqual(len([c for c in visudo_calls if Path(c[0]).name == "visudo" and c[1] == "-cf"]), 2)
            for uname in ("alice", "bob"):
                sf = etc_root / "sudoers.d" / f"90-locezos-{uname}"
                self.assertTrue(sf.is_file())
                self.assertEqual(stat.S_IMODE(sf.stat().st_mode), 0o440)
            self.assertEqual((etc_root / "hostname").read_text(encoding="utf-8"), "mybox\n")

            # If visudo rejects a sudoers file, layers._reconcile_etc MUST NOT install it!
            (etc_root / "sudoers.d" / "90-locezos-alice").unlink()
            with mock.patch.object(system, "run", return_value=subprocess.CompletedProcess(["visudo"], 1, "", "syntax error")):
                with self.assertRaises(ValueError):
                    _quiet(layers._reconcile_etc, ctx, spec, dry_run=False, etc_root=etc_root, run_hooks=False)
            self.assertFalse((etc_root / "sudoers.d" / "90-locezos-alice").exists())

            # Apply realm accounts, symlink & authorized_keys
            calls: list[list[str]] = []
            with mock.patch.object(system, "run", side_effect=lambda cmd, **kw: calls.append(list(cmd)) or subprocess.CompletedProcess(cmd, 0, "", "")):
                changed, _ = _quiet(realm.reconcile_realm, ctx, spec, dry_run=False, etc_root=etc_root, passwd_entries=passwd, home_root=home_root, fetch_github=fetcher)
            self.assertTrue(changed)
            self.assertTrue(any(c[:3] == ["ln", "-sfn", "--"] for c in calls))
            self.assertTrue(any(c[0] == "usermod" and "-aG" in c and "docker" in c and c[-1] == "alice" for c in calls))
            self.assertTrue(any(c[0] == "useradd" and "-m" in c and c[-1] == "bob" for c in calls))

            # Materialize exact desired realm state and verify plan_realm == [] & reconcile_realm == False
            (etc_root / "localtime").symlink_to("/usr/share/zoneinfo/Asia/Tokyo")
            (home_root / "alice" / ".ssh").chmod(0o700)
            ak = home_root / "alice" / ".ssh" / "authorized_keys"
            ak.write_text(realm.merge_authorized_keys(ak.read_text(encoding="utf-8"), [_ED25519_A, _ED25519_B]), encoding="utf-8")
            ak.chmod(0o600)
            synced_passwd = {
                "alice": {"shell": "/usr/bin/fish", "home": str(home_root / "alice"), "groups": ["wheel", "docker"]},
                "bob": {"shell": "/bin/bash", "home": str(home_root / "bob"), "groups": ["wheel"]},
            }
            self.assertEqual(realm.plan_realm(ctx, spec, etc_root=etc_root, passwd_entries=synced_passwd, home_root=home_root, fetch_github=fetcher), [])
            changed_again, _ = _quiet(realm.reconcile_realm, ctx, spec, dry_run=False, etc_root=etc_root, passwd_entries=synced_passwd, home_root=home_root, fetch_github=fetcher)
            self.assertFalse(changed_again)

    def test_realm_security_guards_symlink_escape_missing_visudo_and_dir_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            raw_ctx = make_host_ctx(base, "mybox", split=True)
            ctx = Context(raw_ctx.framework_root, raw_ctx.garden_root, etc_manifest_path=base / "managed-etc.json")
            (ctx.garden_root / "hosts/mybox/host.toml").write_text(
                f'[system]\ntimezone = "UTC"\n\n[users.alice]\nsudo = "wheel"\nssh_keys = ["{_ED25519_A}"]\n',
                encoding="utf-8",
            )
            spec = system.resolve_host(ctx, "mybox")
            etc_root, home_root = base / "etc", base / "home"
            etc_root.mkdir()
            passwd = {"alice": {"shell": "/bin/bash", "home": str(home_root / "alice"), "groups": []}}

            # Escaping sudoers.d symlink skipped safely by layers.plan_etc (never writes outside etc_root)
            outside = base / "outside"
            outside.mkdir()
            (etc_root / "sudoers.d").symlink_to(outside)
            etc_diffs = layers.plan_etc(ctx, spec, etc_root=etc_root)
            self.assertFalse(any("sudoers.d" in str(c.dst) for c in etc_diffs))
            (etc_root / "sudoers.d").unlink()

            # Directory at /etc/localtime refused
            (etc_root / "localtime").mkdir()
            with mock.patch.object(system, "run") as mrun:
                with self.assertRaises(ValueError):
                    _quiet(realm.reconcile_realm, ctx, spec, dry_run=False, etc_root=etc_root, passwd_entries=passwd, home_root=home_root)
                mrun.assert_not_called()
            (etc_root / "localtime").rmdir()
            (etc_root / "localtime").symlink_to("/usr/share/zoneinfo/UTC")

            # Missing visudo refuses to install sudoers.d file via layers._reconcile_etc
            with (
                mock.patch.object(layers.shutil, "which", return_value=None),
                mock.patch.object(Path, "is_file", autospec=True, side_effect=lambda p: False if str(p).endswith("/visudo") else os.path.isfile(p)),
                mock.patch.object(system, "run") as mrun,
            ):
                with self.assertRaises(RuntimeError):
                    _quiet(layers._reconcile_etc, ctx, spec, dry_run=False, etc_root=etc_root, run_hooks=False)
                mrun.assert_not_called()
            self.assertFalse((etc_root / "sudoers.d" / "90-locezos-alice").exists())

            # Symlinked ~/.ssh directory refused
            (home_root / "alice").mkdir(parents=True)
            (home_root / "alice" / ".ssh").symlink_to(outside)
            with mock.patch.object(system, "run") as mrun:
                with self.assertRaises(ValueError):
                    _quiet(realm.reconcile_realm, ctx, spec, dry_run=False, etc_root=etc_root, passwd_entries=passwd, home_root=home_root)
                mrun.assert_not_called()


class TestVeilSecrets(unittest.TestCase):
    def test_secret_name_and_age_ciphertext_validation(self) -> None:
        for ok_name in ("db_password", "wg0.key", "api-token-1", "A1"):
            self.assertTrue(veil.is_valid_secret_name(ok_name))
            self.assertEqual(veil.validate_secret_name(ok_name), ok_name)
        for bad_name in ("", "..", "a..b", "../escape", "a/b", "-flag", ".hidden", "ok\n", "a b"):
            self.assertFalse(veil.is_valid_secret_name(bad_name), f"should reject {bad_name!r}")
            with self.assertRaises(ValueError):
                veil.validate_secret_name(bad_name)

        self.assertTrue(veil.is_valid_age_ciphertext(b"-----BEGIN AGE ENCRYPTED FILE-----\nYWJj\n-----END AGE ENCRYPTED FILE-----\n"))
        self.assertTrue(veil.is_valid_age_ciphertext(b"-----BEGIN AGE ENCRYPTED FILE-----\r\nYWJj\r\n-----END AGE ENCRYPTED FILE-----\r\n"))
        self.assertTrue(veil.is_valid_age_ciphertext(b"age-encryption.org/v1\n-> X25519 abc\n--- mac\npayload"))
        for bad_ct in (
            b"",
            b"PLAINTEXT_PASSWORD=hunter2\n",
            b"-----BEGIN AGE ENCRYPTED FILE-----\n",
            b"-----BEGIN AGE ENCRYPTED FILE-----\n-----END AGE ENCRYPTED FILE-----\n",
            b"leak\n-----BEGIN AGE ENCRYPTED FILE-----\nYWJj\n-----END AGE ENCRYPTED FILE-----\n",
            b"-----BEGIN AGE ENCRYPTED FILE-----\nYWJj\n-----END AGE ENCRYPTED FILE-----\nleak\n",
            b"age-encryption.org/v1\n",
            _FAKE_AGE_SEC.encode("utf-8"),
        ):
            self.assertFalse(veil.is_valid_age_ciphertext(bad_ct), f"should reject {bad_ct!r}")

    def test_lint_secrets_dir_catches_plaintext_and_structure_violations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hdir = Path(tmp) / "mybox"
            sdir = hdir / "secrets"
            sdir.mkdir(parents=True)
            (hdir / "veil.pub").write_text(f"# host key\n{_FAKE_AGE_PUB}\n", encoding="utf-8")
            (sdir / "armored.age").write_bytes(b"-----BEGIN AGE ENCRYPTED FILE-----\nYWJj\n-----END AGE ENCRYPTED FILE-----\n")
            (sdir / "binary.age").write_bytes(b"age-encryption.org/v1\n-> X25519 abc\n--- mac\nbytes")
            self.assertEqual(veil.lint_secrets_dir(hdir), [])

            # Introduce leaks & bad entries
            (sdir / "leak.txt").write_text("SECRET=123\n", encoding="utf-8")
            (sdir / "plain.age").write_text("NOT_ENCRYPTED\n", encoding="utf-8")
            (sdir / "-bad.age").write_bytes(b"age-encryption.org/v1\n-> X25519 x\n")
            (sdir / "sub").mkdir()
            (sdir / "link.age").symlink_to(sdir / "armored.age")
            (hdir / "veil.pub").write_text(f"{_FAKE_AGE_SEC}\n", encoding="utf-8")

            issues = veil.lint_secrets_dir(hdir)
            joined = "\n".join(f"{sev}:{msg}" for sev, msg in issues)
            self.assertIn("ERROR:veil.pub:1: contains private key material", joined)
            self.assertIn("ERROR:secrets/leak.txt: secret file must end in '.age'", joined)
            self.assertIn("ERROR:secrets/plain.age: not valid age ciphertext", joined)
            self.assertIn("ERROR:secrets/-bad.age: invalid secret name '-bad'", joined)
            self.assertIn("ERROR:secrets/sub: subdirectories are forbidden", joined)
            self.assertIn("ERROR:secrets/link.age: symlinks are forbidden", joined)

    def test_init_seal_reveal_prune_umask_independent_and_zero_repo_plaintext(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx = make_host_ctx(base, "mybox", split=True)
            spec = system.resolve_host(ctx, "mybox")
            age_bin, keygen_bin = _install_fake_age_tools(base / "bin")
            key_path = base / "etc-locezos" / "veil.key"
            out_dir = base / "run-secrets"

            # Refuse storing private key inside garden or framework repo!
            with self.assertRaises(ValueError):
                veil.init_veil(ctx, spec, key_path=spec.host_dir / "veil.key", keygen_bin=keygen_bin)
            with self.assertRaises(ValueError):
                veil.init_veil(ctx, spec, key_path=ctx.framework_root / "veil.key", keygen_bin=keygen_bin)

            # Initialize age keypair under permissive umask 0o000 -> key MUST still be strict 0o600!
            with _with_umask(0o000):
                rec, kp = veil.init_veil(ctx, spec, key_path=key_path, keygen_bin=keygen_bin)
            self.assertEqual(rec, _FAKE_AGE_PUB)
            self.assertEqual(kp, key_path)
            self.assertEqual(stat.S_IMODE(key_path.stat().st_mode), 0o600)
            self.assertEqual((spec.host_dir / "veil.pub").read_text(encoding="utf-8").strip(), _FAKE_AGE_PUB)

            # Duplicate init without --force refused
            with self.assertRaises(ValueError):
                veil.init_veil(ctx, spec, key_path=key_path, keygen_bin=keygen_bin)

            # SSH pubkey init works (with --force), rejects private keys
            ssh_pub = base / "id_ed25519.pub"
            ssh_pub.write_text(_ED25519_A + "\n", encoding="utf-8")
            rec_ssh, kp_ssh = veil.init_veil(ctx, spec, ssh_pub=ssh_pub, force=True)
            self.assertEqual(rec_ssh, _ED25519_A)
            self.assertIsNone(kp_ssh)
            bad_ssh = base / "bad.pub"
            bad_ssh.write_text("-----BEGIN " "OPENSSH PRIVATE KEY-----\nabc\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                veil.init_veil(ctx, spec, ssh_pub=bad_ssh, force=True)

            # Restore age recipient and seal two secrets (file + stdin)
            veil.init_veil(ctx, spec, key_path=key_path, force=True, keygen_bin=keygen_bin)
            plain_token = b"super-secret-api-token-998877\n"
            src_plain = base / "input.secret"
            src_plain.write_bytes(plain_token)
            dst1 = veil.seal_secret(ctx, spec, "api_token", src_plain, age_bin=age_bin)
            self.assertTrue(dst1.is_file())
            self.assertTrue(veil.is_valid_age_ciphertext(dst1.read_bytes()))
            # Plaintext MUST NEVER appear anywhere in garden repo!
            for p in ctx.garden_root.rglob("*"):
                if p.is_file():
                    self.assertNotIn(plain_token, p.read_bytes())

            fake_stdin = SimpleNamespace(buffer=io.BytesIO(b"wg-private-bytes"))
            with mock.patch.object(sys, "stdin", fake_stdin):
                dst2 = veil.seal_secret(ctx, spec, "wg0.key", age_bin=age_bin)
            self.assertTrue(veil.is_valid_age_ciphertext(dst2.read_bytes()))
            self.assertEqual(veil.lint_secrets_dir(spec.host_dir), [])

            # Dry-run reveal does NOT create out_dir and returns False
            changed_dry, _ = _quiet(veil.reveal_secrets, ctx, spec, out_dir=out_dir, dry_run=True, age_bin=age_bin, key_path=key_path)
            self.assertFalse(changed_dry)
            self.assertFalse(out_dir.exists())

            # Live reveal under umask 0o000 -> out_dir=0o700, secrets=0o400!
            with _with_umask(0o000):
                changed = veil.reveal_secrets(ctx, spec, out_dir=out_dir, age_bin=age_bin, key_path=key_path)
            self.assertTrue(changed)
            self.assertEqual(stat.S_IMODE(out_dir.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((out_dir / "api_token").stat().st_mode), 0o400)
            self.assertEqual((out_dir / "api_token").read_bytes(), plain_token)
            self.assertEqual(stat.S_IMODE((out_dir / "wg0.key").stat().st_mode), 0o400)
            self.assertEqual((out_dir / "wg0.key").read_bytes(), b"wg-private-bytes")

            # Idempotent on second reveal (even under restrictive umask 0o077!)
            with _with_umask(0o077):
                self.assertFalse(veil.reveal_secrets(ctx, spec, out_dir=out_dir, age_bin=age_bin, key_path=key_path))

            # Drift file mode -> reveal repairs mode back to 0o400
            (out_dir / "api_token").chmod(0o644)
            self.assertTrue(veil.reveal_secrets(ctx, spec, out_dir=out_dir, age_bin=age_bin, key_path=key_path))
            self.assertEqual(stat.S_IMODE((out_dir / "api_token").stat().st_mode), 0o400)

            # Atomic update of an existing 0o400 secret
            veil.seal_secret(ctx, spec, "api_token", plaintext=b"rotated-secret-v2", age_bin=age_bin)
            self.assertTrue(veil.reveal_secrets(ctx, spec, out_dir=out_dir, age_bin=age_bin, key_path=key_path))
            self.assertEqual((out_dir / "api_token").read_bytes(), b"rotated-secret-v2")
            self.assertEqual(stat.S_IMODE((out_dir / "api_token").stat().st_mode), 0o400)

            # Single-secret reveal does NOT prune other secrets; full reveal prunes orphans!
            (spec.host_dir / "secrets" / "wg0.key.age").unlink()
            (out_dir / "stale_orphan").write_bytes(b"old")
            self.assertFalse(veil.reveal_secrets(ctx, spec, out_dir=out_dir, age_bin=age_bin, key_path=key_path, only_name="api_token"))
            self.assertTrue((out_dir / "wg0.key").exists())
            self.assertTrue((out_dir / "stale_orphan").exists())

            self.assertTrue(veil.reveal_secrets(ctx, spec, out_dir=out_dir, age_bin=age_bin, key_path=key_path))
            self.assertFalse((out_dir / "wg0.key").exists())
            self.assertFalse((out_dir / "stale_orphan").exists())
            self.assertTrue((out_dir / "api_token").is_file())

    def test_veil_security_symlinks_and_bad_age_output_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx = make_host_ctx(base, "mybox", split=True)
            spec = system.resolve_host(ctx, "mybox")
            age_bin, keygen_bin = _install_fake_age_tools(base / "bin")
            key_path = base / "keys" / "veil.key"
            veil.init_veil(ctx, spec, key_path=key_path, keygen_bin=keygen_bin)
            veil.seal_secret(ctx, spec, "token", plaintext=b"abc", age_bin=age_bin)

            # Symlink out_dir refused
            real_dir = base / "real_out"
            real_dir.mkdir()
            sym_dir = base / "sym_out"
            sym_dir.symlink_to(real_dir)
            with self.assertRaises(ValueError):
                veil.reveal_secrets(ctx, spec, out_dir=sym_dir, age_bin=age_bin, key_path=key_path)

            # Symlink secret target refused
            outside = base / "outside.txt"
            outside.write_text("untouched", encoding="utf-8")
            (real_dir / "token").symlink_to(outside)
            with self.assertRaises(ValueError):
                veil.reveal_secrets(ctx, spec, out_dir=real_dir, age_bin=age_bin, key_path=key_path)
            self.assertEqual(outside.read_text(encoding="utf-8"), "untouched")

            # Broken age binary returning plaintext MUST NOT write plaintext into repo!
            bad_age = base / "bin" / "bad-age"
            bad_age.write_text(f"#!{sys.executable}\nimport sys; sys.stdout.buffer.write(sys.stdin.buffer.read())\n", encoding="utf-8")
            bad_age.chmod(0o755)
            with self.assertRaises(ValueError):
                veil.seal_secret(ctx, spec, "leaked", plaintext=b"raw-plaintext", age_bin=str(bad_age))
            self.assertFalse((spec.host_dir / "secrets" / "leaked.age").exists())

            # Zero-secrets host returns False without needing age binary or identity key
            ctx_empty = make_host_ctx(base / "empty", "emptybox", split=True)
            spec_empty = system.resolve_host(ctx_empty, "emptybox")
            self.assertFalse(veil.reveal_secrets(ctx_empty, spec_empty, out_dir=base / "empty-out", age_bin="/no/such/age"))

            # Explicit recipient override and LOCEZOS_VEIL_KEY env resolution
            dst_r = veil.seal_secret(ctx_empty, spec_empty, "override", plaintext=b"hi", recipient=_FAKE_AGE_PUB, age_bin=age_bin)
            self.assertTrue(dst_r.is_file())
            with mock.patch.dict(os.environ, {"LOCEZOS_VEIL_KEY": str(key_path)}):
                self.assertEqual(veil.resolve_identity_key(spec_empty.host_dir), key_path)
                self.assertTrue(veil.reveal_secrets(ctx_empty, spec_empty, out_dir=base / "empty-out", age_bin=age_bin))
                self.assertEqual((base / "empty-out" / "override").read_bytes(), b"hi")

            # Plaintext .age or symlink in secrets/ refused by reveal_secrets
            (spec_empty.host_dir / "secrets" / "plain.age").write_bytes(b"NOT_CIPHERTEXT")
            with self.assertRaises(ValueError):
                veil.reveal_secrets(ctx_empty, spec_empty, out_dir=base / "empty-out", age_bin=age_bin, key_path=key_path)
            (spec_empty.host_dir / "secrets" / "plain.age").unlink()
            (spec_empty.host_dir / "secrets" / "sym.age").symlink_to(dst_r)
            with self.assertRaises(ValueError):
                veil.reveal_secrets(ctx_empty, spec_empty, out_dir=base / "empty-out", age_bin=age_bin, key_path=key_path)

    def test_cmd_veil_cli_and_json_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx = make_host_ctx(base, "mybox", split=True)
            age_bin, keygen_bin = _install_fake_age_tools(base / "bin")
            key_path, out_dir = base / "etc-k" / "veil.key", base / "run-s"
            src = base / "secret.in"
            src.write_bytes(b"garden-pass")

            _quiet(veil.cmd_veil, ctx, SimpleNamespace(host="mybox", veil_action="init", ssh=None, key=str(key_path), force=False, keygen_bin=keygen_bin))
            _quiet(veil.cmd_veil, ctx, SimpleNamespace(host="mybox", veil_action="seal", name="db_pass", src_file=str(src), recipient=None, age_bin=age_bin))
            _quiet(veil.cmd_veil, ctx, SimpleNamespace(host="mybox", veil_action="reveal", name=None, out_dir=str(out_dir), key=str(key_path), dry_run=False, age_bin=age_bin))
            _, out_json = _quiet(veil.cmd_veil, ctx, SimpleNamespace(host="mybox", veil_action="status", out_dir=str(out_dir), key=str(key_path), json=True))
            data = json.loads(out_json)
            self.assertEqual(data["host"], "mybox")
            self.assertEqual(data["recipients"], [_FAKE_AGE_PUB])
            self.assertTrue(data["key_available"])
            self.assertEqual(len(data["secrets"]), 1)
            self.assertEqual(data["secrets"][0]["name"], "db_pass")
            self.assertTrue(data["secrets"][0]["revealed"])
            self.assertEqual(data["secrets"][0]["mode"], "400")
            self.assertEqual(data["orphans"], [])

            _, out_text = _quiet(veil.cmd_veil, ctx, SimpleNamespace(host="mybox", veil_action="status", out_dir=str(out_dir), key=str(key_path), json=False))
            self.assertIn("db_pass", out_text)
            self.assertIn("revealed (400)", out_text)

    def test_import_layer_l3_rule_and_deferred_urllib(self) -> None:
        allowed_rel = {"config", "context", "system", "ui"}
        for mod_name in ("realm", "veil"):
            path = config.PACKAGE_ROOT / f"{mod_name}.py"
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            rel_deps: set[str] = set()
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(alias.name.startswith("urllib"), f"{mod_name}.py must defer urllib import inside functions")
                elif isinstance(node, ast.ImportFrom):
                    if node.level == 1:
                        if node.module:
                            rel_deps.add(node.module)
                        else:
                            rel_deps.update(a.name for a in node.names)
                    elif node.module and node.module.startswith("urllib"):
                        self.fail(f"{mod_name}.py must defer urllib import inside functions")
            self.assertTrue(rel_deps <= allowed_rel, f"{mod_name}.py imports disallowed layers: {rel_deps - allowed_rel}")


if __name__ == "__main__":
    unittest.main()
