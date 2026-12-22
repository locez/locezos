"""Hermetic unit, determinism, tamper-detection, privacy & POSIX sh tests for amber, bouquet & bootstrap.sh."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest
from unittest import mock

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from helpers import make_host_ctx
from locezos import amber, cli, config, grimoire, layers, portage, system, ui
from locezos.context import Context


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "LocezOS Test",
        "GIT_AUTHOR_EMAIL": "test@locezos.example",
        "GIT_COMMITTER_NAME": "LocezOS Test",
        "GIT_COMMITTER_EMAIL": "test@locezos.example",
    }
    cp = subprocess.run(["git", "-C", str(repo), "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True, env=env)
    return cp.stdout.strip()


def _init_git_repo(repo: Path, *, origin: str | None = None) -> str:
    _git(repo, "init", "-q")
    if origin:
        _git(repo, "remote", "add", "origin", origin)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "initial")
    return _git(repo, "rev-parse", "HEAD")


def _make_fake_repos(base: Path, *, timestamp: str = "Tue, 22 Dec 2026 12:00:00 +0000") -> tuple[Path, str]:
    repos = base / "repos"
    (repos / "gentoo" / "metadata").mkdir(parents=True, exist_ok=True)
    (repos / "gentoo" / "metadata" / "timestamp.chk").write_text(f"{timestamp}\n", encoding="utf-8")
    ov = repos / "locez"
    ov.mkdir(parents=True, exist_ok=True)
    (ov / "README.md").write_text("locez overlay\n", encoding="utf-8")
    ov_rev = _init_git_repo(ov, origin="https://github.com/locez/locez-overlay.git")
    return repos, ov_rev


def _add_host_overlay_conf(host_dir: Path, name: str = "locez", uri: str = "https://github.com/locez/locez-overlay.git") -> None:
    rc = host_dir / "repos.conf"
    rc.mkdir(parents=True, exist_ok=True)
    (rc / f"{name}.conf").write_text(f"[{name}]\nsync-type = git\nsync-uri = {uri}\n", encoding="utf-8")


class TestAmberLock(unittest.TestCase):
    def test_build_serialize_roundtrip_and_determinism(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx = make_host_ctx(base, "web.01", arch="amd64", split=True)
            host_dir = ctx.garden_root / "hosts" / "web.01"
            prof_dir = ctx.garden_root / "profiles" / "hosts" / "web.01"
            (prof_dir / "packages").write_text("app-misc/jq\n", encoding="utf-8")
            (prof_dir / "make.defaults").write_text('CPU_FLAGS_X86="aes"\n', encoding="utf-8")
            (prof_dir / "package.use").write_text("app-misc/jq oniguruma\n", encoding="utf-8")
            (host_dir / "host.toml").write_text('[network]\nssh_port = 2222\nopen_tcp_ports = [443]\n', encoding="utf-8")
            (host_dir / "services").write_text("sshd.service\n", encoding="utf-8")
            (host_dir / "etc" / "sysctl.d").mkdir(parents=True, exist_ok=True)
            (host_dir / "etc" / "sysctl.d" / "90-test.conf").write_text("net.ipv4.ip_forward = 0\n", encoding="utf-8")
            _add_host_overlay_conf(host_dir)

            fw_rev = _init_git_repo(ctx.framework_root, origin="https://user:secret@github.com/locez/locezos.git")
            g_rev = _init_git_repo(ctx.garden_root, origin="https://github.com/alice/my-blooms.git")
            repos_root, ov_rev = _make_fake_repos(base)

            lock1 = amber.build_amber_lock(ctx, portage_repos_root=repos_root)
            toml1 = amber.serialize_amber_lock(lock1)
            parsed = tomllib.loads(toml1)
            self.assertEqual(parsed, lock1)
            self.assertEqual(lock1["schema_version"], 1)
            self.assertEqual(lock1["locezos"], {"rev": fw_rev, "url": "https://github.com/locez/locezos.git"})
            self.assertEqual(lock1["garden"], {"name": "my-blooms", "rev": g_rev, "url": "https://github.com/alice/my-blooms.git"})
            self.assertEqual(lock1["gentoo"]["timestamp"], "Tue, 22 Dec 2026 12:00:00 +0000")
            self.assertEqual(lock1["overlays"]["locez"], {"rev": ov_rev, "uri": "https://github.com/locez/locez-overlay.git"})
            self.assertEqual(lock1["hosts"]["web.01"]["arch"], "amd64")
            self.assertEqual(lock1["hosts"]["web.01"]["mixins"], ["base", "tools"])
            self.assertEqual(len(lock1["hosts"]["web.01"]["digest"]), 64)

            # Touching mtimes must not change digest or serialized TOML
            os.utime(host_dir / "host.toml", (1700000000, 1700000000))
            lock2 = amber.build_amber_lock(ctx, portage_repos_root=repos_root)
            self.assertEqual(amber.serialize_amber_lock(lock2), toml1)

    def test_non_git_fallback_and_missing_timestamp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx = make_host_ctx(base, "plainbox", arch="arm64", split=False)
            lock = amber.build_amber_lock(ctx, portage_repos_root=base / "no-repos")
            self.assertEqual(lock["locezos"], {"rev": "", "url": ""})
            self.assertNotIn("garden", lock)
            self.assertEqual(lock["gentoo"]["timestamp"], "")
            self.assertEqual(lock["overlays"], {})
            self.assertEqual(tomllib.loads(amber.serialize_amber_lock(lock)), lock)

    def test_tamper_detection_across_recipe_inputs_and_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx = make_host_ctx(base, "mybox", arch="amd64", split=True)
            host_dir = ctx.garden_root / "hosts" / "mybox"
            prof_dir = ctx.garden_root / "profiles" / "hosts" / "mybox"
            (prof_dir / "packages").write_text("app-misc/jq\n", encoding="utf-8")
            (prof_dir / "make.defaults").write_text('L10N="en"\n', encoding="utf-8")
            (prof_dir / "package.use").mkdir()
            (prof_dir / "package.use" / "00-base").write_text("app-misc/jq oniguruma\n", encoding="utf-8")
            (host_dir / "host.toml").write_text("[network]\nssh_port = 22\n", encoding="utf-8")
            (host_dir / "services").write_text("sshd.service\n", encoding="utf-8")
            (host_dir / "user-services").write_text("pipewire.service\n", encoding="utf-8")
            (host_dir / "etc").mkdir()
            (host_dir / "etc" / "motd").write_text("hello garden\n", encoding="utf-8")
            _add_host_overlay_conf(host_dir)

            _init_git_repo(ctx.framework_root)
            _init_git_repo(ctx.garden_root)
            repos_root, _ = _make_fake_repos(base)
            lp = base / "external.lock"
            lp.write_text(amber.serialize_amber_lock(amber.build_amber_lock(ctx, portage_repos_root=repos_root)), encoding="utf-8")
            self.assertEqual(amber.check_amber_lock(ctx, lp, portage_repos_root=repos_root), [])

            # Tamper each recipe input individually and confirm exact digest drift
            targets = [
                prof_dir / "packages",
                prof_dir / "make.defaults",
                prof_dir / "package.use" / "00-base",
                host_dir / "host.toml",
                host_dir / "services",
                host_dir / "user-services",
                host_dir / "etc" / "motd",
            ]
            for fp in targets:
                orig = fp.read_text(encoding="utf-8")
                fp.write_text(orig + "# tamper\n", encoding="utf-8")
                drifts = amber.check_amber_lock(ctx, lp, portage_repos_root=repos_root)
                self.assertTrue(any(d["scope"] == "hosts" and d["key"] == "mybox.digest" for d in drifts), f"No drift for {fp}")
                fp.write_text(orig, encoding="utf-8")

            # Tamper gentoo timestamp and overlay git rev
            (repos_root / "gentoo" / "metadata" / "timestamp.chk").write_text("Wed, 23 Dec 2026 00:00:00 +0000\n", encoding="utf-8")
            (repos_root / "locez" / "README.md").write_text("updated\n", encoding="utf-8")
            _git(repos_root / "locez", "add", "-A")
            _git(repos_root / "locez", "commit", "-q", "-m", "bump overlay")
            drifts = amber.check_amber_lock(ctx, lp, portage_repos_root=repos_root)
            keys = {(d["scope"], d["key"]) for d in drifts}
            self.assertIn(("gentoo", "timestamp"), keys)
            self.assertIn(("overlays", "locez.rev"), keys)

            # Adding a new host triggers host drift; missing/invalid lockfile raises clearly
            (ctx.garden_root / "hosts" / "extra").mkdir(parents=True)
            (ctx.garden_root / "profiles" / "hosts" / "extra").mkdir(parents=True)
            (ctx.garden_root / "profiles" / "hosts" / "extra" / "parent").write_text("gentoo:default/linux/amd64/23.0/systemd\n", encoding="utf-8")
            drifts2 = amber.check_amber_lock(ctx, lp, portage_repos_root=repos_root)
            self.assertTrue(any(d["scope"] == "hosts" and d["key"] == "extra" and d["expected"] is None for d in drifts2))
            with self.assertRaises(FileNotFoundError):
                amber.check_amber_lock(ctx, base / "missing.lock", portage_repos_root=repos_root)
            bad_schema = base / "bad-schema.lock"
            bad_schema.write_text("schema_version = 99\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "schema_version"):
                amber.check_amber_lock(ctx, bad_schema, portage_repos_root=repos_root)

    def test_sync_amber_lock_clean_dry_run_dirty_refusal_and_force(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx = make_host_ctx(base, "mybox", arch="amd64", split=True)
            fw_rev1 = _init_git_repo(ctx.framework_root)
            g_rev1 = _init_git_repo(ctx.garden_root)
            lp = base / "frozen.lock"
            lp.write_text(amber.serialize_amber_lock(amber.build_amber_lock(ctx, portage_repos_root=base / "no-repos")), encoding="utf-8")

            # Advance both repos to rev2
            (ctx.framework_root / "README.tmp").write_text("v2\n", encoding="utf-8")
            _git(ctx.framework_root, "add", "-A")
            _git(ctx.framework_root, "commit", "-q", "-m", "fw v2")
            fw_rev2 = _git(ctx.framework_root, "rev-parse", "HEAD")

            (ctx.garden_root / "README.tmp").write_text("v2\n", encoding="utf-8")
            _git(ctx.garden_root, "add", "-A")
            _git(ctx.garden_root, "commit", "-q", "-m", "garden v2")
            g_rev2 = _git(ctx.garden_root, "rev-parse", "HEAD")

            # Dry-run previews checkout without changing HEAD
            dry_res = amber.sync_amber_lock(ctx, lp, dry_run=True)
            self.assertEqual([r["action"] for r in dry_res], ["would_checkout", "would_checkout"])
            self.assertEqual(_git(ctx.framework_root, "rev-parse", "HEAD"), fw_rev2)
            self.assertEqual(_git(ctx.garden_root, "rev-parse", "HEAD"), g_rev2)

            # Dirty garden tree refuses sync atomically (framework must NOT move either!)
            (ctx.garden_root / "README.tmp").write_text("dirty\n", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "dirty"):
                amber.sync_amber_lock(ctx, lp, dry_run=False, force=False)
            with self.assertRaisesRegex(RuntimeError, "dirty"):
                amber.sync_amber_lock(ctx, lp, dry_run=True, force=False)
            self.assertEqual(_git(ctx.framework_root, "rev-parse", "HEAD"), fw_rev2)
            self.assertEqual(_git(ctx.garden_root, "rev-parse", "HEAD"), g_rev2)

            # Force checks out locked rev even on dirty tree
            res_force = amber.sync_amber_lock(ctx, lp, dry_run=False, force=True)
            self.assertEqual([r["action"] for r in res_force], ["checked_out", "checked_out"])
            self.assertEqual(_git(ctx.framework_root, "rev-parse", "HEAD"), fw_rev1)
            self.assertEqual(_git(ctx.garden_root, "rev-parse", "HEAD"), g_rev1)

            # Re-running sync reports up_to_date
            res_again = amber.sync_amber_lock(ctx, lp)
            self.assertEqual([r["action"] for r in res_again], ["up_to_date", "up_to_date"])

            # Malicious rev in lockfile rejected safely
            bad_lp = base / "bad.lock"
            bad_lp.write_text('schema_version = 1\n[locezos]\nrev = "--branch"\nurl = ""\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "invalid locked git revision"):
                amber.sync_amber_lock(ctx, bad_lp)

    def test_cmd_amber_lock_check_strict_and_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx = make_host_ctx(base, "mybox", arch="amd64", split=True)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                amber.cmd_amber(ctx, argparse.Namespace(action="lock", file=None, json=True))
            out = json.loads(buf.getvalue())
            self.assertTrue(Path(out["path"]).is_file())

            # Check passes with zero drift
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                amber.cmd_amber(ctx, argparse.Namespace(action="check", file=None, strict=True, json=True))
            self.assertTrue(json.loads(buf.getvalue())["ok"])

            # Modify host recipe -> strict check exits 1 after printing JSON
            (ctx.garden_root / "profiles" / "hosts" / "mybox" / "packages").write_text("app-misc/mc\n", encoding="utf-8")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), self.assertRaises(SystemExit) as cm:
                amber.cmd_amber(ctx, argparse.Namespace(action="check", file=None, strict=True, json=True))
            self.assertEqual(cm.exception.code, 1)
            chk = json.loads(buf.getvalue())
            self.assertFalse(chk["ok"])
            self.assertTrue(chk["drifts"])


class TestBouquet(unittest.TestCase):
    def test_collect_bouquet_and_render_card(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx = make_host_ctx(base, "sakura", arch="amd64", split=True)
            # Add custom garden boot-uki mixin & veil.pub to exercise all 4 badges
            (ctx.garden_root / "profiles" / "mixins" / "boot-uki").mkdir(parents=True, exist_ok=True)
            prof_dir = ctx.garden_root / "profiles" / "hosts" / "sakura"
            host_dir = ctx.garden_root / "hosts" / "sakura"
            (prof_dir / "parent").write_text(
                "gentoo:default/linux/amd64/23.0/systemd\n"
                "locezos:mixins/binpkg\n"
                "locezos:mixins/base\n"
                "locezos:mixins/tools\n"
                "locezos:mixins/hardening\n"
                "locezos:mixins/tsshd\n"
                "../../mixins/boot-uki\n",
                encoding="utf-8",
            )
            (prof_dir / "packages").write_text("app-misc/jq\n-net-misc/telnet-bsd\n", encoding="utf-8")
            (host_dir / "host.toml").write_text("[network]\nssh_port = 2222\nopen_tcp_ports = [443]\n", encoding="utf-8")
            (host_dir / "veil.pub").write_text("age1examplepublicrecipientkey\n", encoding="utf-8")
            _init_git_repo(ctx.garden_root, origin="git@github.com:locez/my-blooms.git")

            spec = system.resolve_host(ctx, "sakura")
            data = amber.collect_bouquet(ctx, spec, portage_repos_root=base / "no-repos")
            self.assertEqual(data["host"], "sakura")
            self.assertEqual(data["arch"], "amd64")
            self.assertEqual(data["preset"], "server")
            self.assertEqual(data["badges"], ["binpkg", "hardening", "boot-uki", "veil"])
            self.assertEqual(data["packages"], {"declared": 2, "inherited": 2, "host_added": 1, "host_excluded": 1})
            self.assertEqual(data["network"]["ssh_port"], 2222)
            self.assertIn("443", data["network"]["tcp_ports"])
            self.assertEqual(data["amber"]["status"], "unlocked")
            self.assertIn("https://github.com/locez/my-blooms.git", data["share"]["clone_cmd"])

            card = ui.strip_ansi(amber.render_bouquet_card(data))
            self.assertIn("✿ LocezOS Bouquet · sakura", card)
            self.assertIn("✦binpkg", card)
            self.assertIn("✦veil", card)
            self.assertIn(data["digest"][:16], card)
            self.assertIn("garden clone https://github.com/locez/my-blooms.git", card)

            # Write lockfile -> bouquet detects locked status
            amber.default_lock_path(ctx).write_text(
                amber.serialize_amber_lock(amber.build_amber_lock(ctx, portage_repos_root=base / "no-repos")),
                encoding="utf-8",
            )
            locked_data = amber.collect_bouquet(ctx, spec, portage_repos_root=base / "no-repos")
            self.assertEqual(locked_data["amber"]["status"], "locked")

    def test_bouquet_card_and_banners_unbreakable_with_long_url_and_ansi(self) -> None:
        long_url = "https://github.com/locez/" + ("very-long-declarative-gentoo-garden-repository-" * 2) + "locezos-blooms.git"
        self.assertGreater(len(long_url), 120)
        clone_cmd = f"locezos garden clone {long_url} && locezos seed host --from gentoo"
        data = {
            "host": "gentoo",
            "brand": "LocezOS",
            "arch": "amd64",
            "preset": "desktop-niri",
            "mixins": [{"name": m} for m in ("binpkg", "base", "tools", "hardening", "network", "tsshd", "dev-core", "containers", "desktop-niri", "tailscale")],
            "packages": {"declared": 142, "inherited": 138, "host_added": 5, "host_excluded": 1},
            "badges": ["binpkg", "hardening", "boot-uki", "veil"],
            "digest": "3f9a7c2b1e4d8051deadbeefcafebabe00000000000000000000000000000000",
            "amber": {"present": True, "status": "locked", "drift_count": 0},
            "network": {"ssh_port": 2222, "tcp_ports": ["443"], "udp_ports": ["41641", "61001-61999"], "forward_policy": "accept"},
            "share": {"garden_url": long_url, "clone_cmd": clone_cmd},
        }
        closed_box_chars = set("╭╮╰╯├┤│")
        for ansi_on, term_cols in ((False, 80), (True, 80), (True, 56)):
            with (
                mock.patch.object(ui, "IS_TTY", ansi_on),
                mock.patch.object(ui, "IS_TRUECOLOR", ansi_on),
                mock.patch.dict(os.environ, {"COLUMNS": str(term_cols)}),
                mock.patch("os.get_terminal_size", return_value=os.terminal_size((term_cols, 24))),
            ):
                card = amber.render_bouquet_card(data)
                if ansi_on:
                    self.assertIn("\033[", card)
                else:
                    self.assertNotIn("\033[", card)
                plain = ui.strip_ansi(card)
                self.assertTrue(closed_box_chars.isdisjoint(plain), f"Fragile box wall found in bouquet card:\n{plain}")
                lines = plain.splitlines()
                self.assertEqual(lines[0], "  ✿ LocezOS Bouquet · gentoo")
                # Rule line is pure '─', strictly fits within terminal width, and never affected by ANSI length
                rule_line = lines[1]
                self.assertTrue(rule_line.startswith("  ─") and set(rule_line.strip()) == {"─"})
                self.assertLessEqual(len(rule_line), term_cols)
                # Copy-paste Share command lives intact on its own dedicated line with zero clipping/borders
                self.assertEqual(lines[-2], "  Share")
                self.assertEqual(lines[-1].strip(), clone_cmd)
                # ui.banner also uses unbreakable open-right rules with ANSI & wide/arrow glyphs
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    ui.banner("✿ Rewound · Ring #12 → #11 ✦ host: gentoo 🌸 " + "x" * 70)
                banner_plain = ui.strip_ansi(buf.getvalue())
                self.assertTrue(closed_box_chars.isdisjoint(banner_plain), f"Fragile box wall in ui.banner:\n{banner_plain}")
                blines = banner_plain.splitlines()
                self.assertEqual(len(blines), 2)
                self.assertEqual(set(blines[1]), {"─"})
                self.assertEqual(len(blines[1]), term_cols)
        # Direct visible_len sanity with ANSI and wide emoji
        self.assertEqual(ui.visible_len("\033[1;35m✿ abc\033[0m"), 5)
        self.assertEqual(ui.visible_len("🌸"), 2)

    def test_export_bouquet_dir_and_targz_sanitizes_sensitive_files_and_host_toml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx = make_host_ctx(base, "mybox", arch="amd64", split=True)
            host_dir = ctx.garden_root / "hosts" / "mybox"
            (host_dir / "secrets").mkdir(parents=True)
            (host_dir / "secrets" / "db.age").write_text("-----BEGIN AGE ENCRYPTED FILE-----\n", encoding="utf-8")
            (host_dir / "etc" / "tls").mkdir(parents=True)
            (host_dir / "etc" / "tls" / "server.key").write_text("-----BEGIN PRIVATE KEY-----\n", encoding="utf-8")
            (host_dir / "etc" / "tls" / "cert.pem").write_text("-----BEGIN PRIVATE KEY-----\n", encoding="utf-8")
            (host_dir / "etc" / "id_ed25519").write_text("-----BEGIN OPENSSH PRIVATE KEY-----\n", encoding="utf-8")
            (host_dir / "etc" / "id_rsa.bak").write_text("-----BEGIN RSA PRIVATE KEY-----\n", encoding="utf-8")
            (host_dir / "etc" / "shadow.bak").write_text("root:$6$hash\n", encoding="utf-8")
            (host_dir / "etc" / "api.secret").write_text("sk-012345678901234567890123\n", encoding="utf-8")
            (host_dir / "etc" / "safe.conf").write_text("# public safe config\nmode = fast\n", encoding="utf-8")
            outside = base / "outside.txt"
            outside.write_text("192.168.1.10\n", encoding="utf-8")
            (host_dir / "etc" / "escape_link").symlink_to(outside)
            (host_dir / "host.toml").write_text(
                '[network]\nssh_port = 2222\nopen_tcp_ports = [443]\nsecret_token = "ghp_123456789012345678901234567890"\n\n'
                '[system]\nhostname = "mybox"\ntimezone = "UTC"\n\n'
                '[users.alice]\ngroups = ["wheel"]\nshell = "/usr/bin/fish"\nsudo = "wheel"\n'
                'password = "super-secret"\n'
                'ssh_keys = ["github:alice", "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey alice@box"]\n\n'
                '[secrets]\napi_key = "sk-abcdef01234567890123456789"\n',
                encoding="utf-8",
            )

            spec = system.resolve_host(ctx, "mybox")
            out_dir = base / "exported-dir"
            res = amber.export_bouquet(ctx, spec, out_dir, include_lock=True, portage_repos_root=base / "no-repos")
            self.assertEqual(res["format"], "dir")
            self.assertTrue((out_dir / "BOUQUET.md").is_file())
            self.assertTrue((out_dir / "locezos.lock").is_file())
            self.assertTrue((out_dir / "hosts" / "mybox" / "etc" / "safe.conf").is_file())
            self.assertFalse((out_dir / "hosts" / "mybox" / "secrets").exists())
            for bad in ("tls/server.key", "tls/cert.pem", "id_ed25519", "id_rsa.bak", "shadow.bak", "api.secret", "escape_link"):
                self.assertFalse((out_dir / "hosts" / "mybox" / "etc" / bad).exists(), f"Sensitive file leaked: {bad}")

            exported_ht = tomllib.loads((out_dir / "hosts" / "mybox" / "host.toml").read_text(encoding="utf-8"))
            self.assertEqual(exported_ht["network"], {"open_tcp_ports": [443], "ssh_port": 2222})
            self.assertEqual(exported_ht["system"], {"hostname": "mybox", "timezone": "UTC"})
            self.assertEqual(exported_ht["users"]["alice"], {"groups": ["wheel"], "shell": "/usr/bin/fish", "ssh_keys": ["github:alice"], "sudo": "wheel"})
            self.assertNotIn("secrets", exported_ht)

            # Existing destination refused
            with self.assertRaises(FileExistsError):
                amber.export_bouquet(ctx, spec, out_dir, portage_repos_root=base / "no-repos")

            # Export to .tar.gz without lockfile
            out_tar = base / "mybox.tar.gz"
            res_tar = amber.export_bouquet(ctx, spec, out_tar, include_lock=False, portage_repos_root=base / "no-repos")
            self.assertEqual(res_tar["format"], "tar.gz")
            self.assertTrue(out_tar.is_file())
            with tarfile.open(out_tar, "r:gz") as tf:
                names = tf.getnames()
                self.assertIn("mybox-bouquet/BOUQUET.md", names)
                self.assertNotIn("mybox-bouquet/locezos.lock", names)
                self.assertIn("mybox-bouquet/hosts/mybox/etc/safe.conf", names)
                self.assertFalse(any("secrets" in n or n.endswith(".key") for n in names))
                for m in tf.getmembers():
                    self.assertEqual((m.uid, m.gid), (0, 0))

    def test_export_bouquet_privacy_guard_refuses_all_leak_classes_cleanly(self) -> None:
        leak_cases = [
            ("private key", "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----\n"),
            ("secret token", "token = ghp_123456789012345678901234567890\n"),
            ("RFC1918 LAN IP", "endpoint = 192.168.1.42\n"),
            ("RFC1918 LAN IP", "peer = 10.20.30.40\n"),
            ("RFC1918 LAN IP", "gw = 172.16.0.1\n"),
            ("UUID", "root=UUID=550e8400-e29b-41d4-a716-446655440000\n"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx = make_host_ctx(base, "mybox", arch="amd64", split=True)
            etc_dir = ctx.garden_root / "hosts" / "mybox" / "etc"
            etc_dir.mkdir(parents=True, exist_ok=True)
            spec = system.resolve_host(ctx, "mybox")
            for idx, (label, payload) in enumerate(leak_cases):
                (etc_dir / "leak.conf").write_text(payload, encoding="utf-8")
                for dest in (base / f"out-{idx}", base / f"out-{idx}.tar.gz"):
                    with self.assertRaisesRegex(ValueError, f"privacy guard.*{label}"):
                        amber.export_bouquet(ctx, spec, dest, portage_repos_root=base / "no-repos")
                    self.assertFalse(dest.exists(), f"Partial export left behind at {dest}")

    def test_cmd_export_garden_lock_and_upgraded_card_badges_lock_share(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            raw_ctx = make_host_ctx(base, "mybox", arch="amd64", split=True)
            ctx = Context(raw_ctx.framework_root, raw_ctx.garden_root, prog="locezos", brand="LocezOS")
            (ctx.garden_root / "profiles" / "mixins" / "boot-uki").mkdir(parents=True, exist_ok=True)
            prof_dir = ctx.garden_root / "profiles" / "hosts" / "mybox"
            host_dir = ctx.garden_root / "hosts" / "mybox"
            (prof_dir / "parent").write_text(
                "gentoo:default/linux/amd64/23.0/systemd\n"
                "locezos:mixins/binpkg\nlocezos:mixins/base\nlocezos:mixins/hardening\n../../mixins/boot-uki\n",
                encoding="utf-8",
            )
            (host_dir / "veil.pub").write_text("age1examplepublicrecipientkey\n", encoding="utf-8")
            _init_git_repo(ctx.garden_root, origin="git@github.com:locez/my-blooms.git")
            parser = cli.build_parser()

            # 1. garden lock via CLI parser creates locezos.lock
            lbuf = io.StringIO()
            with contextlib.redirect_stdout(lbuf):
                amber.cmd_amber(ctx, cli.parse_cli_args(parser, ["garden", "lock", "--json"]))
            self.assertTrue(Path(json.loads(lbuf.getvalue())["path"]).is_file())

            # 2. Upgraded `card --json` and text card surface Badges, Lock (locked/drifted/invalid) & Share
            with (
                mock.patch.object(portage, "load_profile_and_world", return_value=({"app-misc/mc"}, set(), [])),
                mock.patch.object(layers, "_spawn_host_probes", return_value=([], [])),
                mock.patch.object(layers, "_drain_host_probes", return_value=([], [])),
            ):
                cbuf_j = io.StringIO()
                with contextlib.redirect_stdout(cbuf_j):
                    layers.cmd_card(ctx, cli.parse_cli_args(parser, ["--host", "mybox", "card", "--json"]))
                cdata = json.loads(cbuf_j.getvalue())
                self.assertEqual(cdata["host"], "mybox")
                self.assertEqual(cdata["badges"], ["binpkg", "hardening", "boot-uki", "veil"])
                self.assertEqual(cdata["lock"], {"present": True, "status": "locked", "drift_count": 0})
                self.assertEqual(cdata["share"]["garden_url"], "https://github.com/locez/my-blooms.git")
                self.assertIn("garden clone https://github.com/locez/my-blooms.git && locezos seed host --from mybox", cdata["share"]["clone_cmd"])

                cbuf_t = io.StringIO()
                with contextlib.redirect_stdout(cbuf_t):
                    layers.cmd_card(ctx, cli.parse_cli_args(parser, ["--host", "mybox", "card"]))
                card_txt = ui.strip_ansi(cbuf_t.getvalue())
                for needle in ("Badges", "✦binpkg", "✦hardening", "✦boot-uki", "✦veil", "Lock", "locked", "Share", "seed host --from mybox"):
                    self.assertIn(needle, card_txt)

                # Mutate host recipe -> Lock reports drifted
                (prof_dir / "packages").write_text("app-misc/jq\n", encoding="utf-8")
                cbuf_d = io.StringIO()
                with contextlib.redirect_stdout(cbuf_d):
                    layers.cmd_card(ctx, cli.parse_cli_args(parser, ["--host", "mybox", "card", "--json"]))
                self.assertEqual(json.loads(cbuf_d.getvalue())["lock"]["status"], "drifted")

                # Corrupt lockfile -> Lock reports invalid
                amber.default_lock_path(ctx).write_text("schema_version = 999\n", encoding="utf-8")
                cbuf_i = io.StringIO()
                with contextlib.redirect_stdout(cbuf_i):
                    layers.cmd_card(ctx, cli.parse_cli_args(parser, ["--host", "mybox", "card", "--json"]))
                self.assertEqual(json.loads(cbuf_i.getvalue())["lock"]["status"], "invalid")

            # 3. `garden export <dest>` (JSON + text) replaces retired `cmd_bouquet`
            self.assertFalse(hasattr(amber, "cmd_bouquet"))
            dest = base / "bundle"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                amber.cmd_export(ctx, cli.parse_cli_args(parser, ["--host", "mybox", "garden", "export", str(dest), "--no-lock", "--json"]))
            out = json.loads(buf.getvalue())
            self.assertEqual(out["dest"], str(dest))
            self.assertTrue((dest / "BOUQUET.md").is_file())
            dest_txt = base / "bundle-txt"
            tbuf = io.StringIO()
            with contextlib.redirect_stdout(tbuf):
                amber.cmd_export(ctx, cli.parse_cli_args(parser, ["--host", "mybox", "garden", "export", str(dest_txt), "--no-lock"]))
            self.assertIn("Garden Export", tbuf.getvalue())
            self.assertTrue((dest_txt / "BOUQUET.md").is_file())

    def test_pure_unified_host_amber_digest_lock_and_bouquet_export_privacy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx = make_host_ctx(base, "classic", arch="amd64", split=True)
            # Create a pure unified arm64 host (NO profiles/hosts/unibox/ directory!)
            hdir = ctx.garden_root / "hosts" / "unibox"
            (hdir / "files").mkdir(parents=True)
            (hdir / "secrets").mkdir(parents=True)
            (hdir / "secrets" / "db.age").write_text("-----BEGIN AGE ENCRYPTED FILE-----\nYWJj\n-----END AGE ENCRYPTED FILE-----\n", encoding="utf-8")
            (hdir / "veil.pub").write_text("age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p\n", encoding="utf-8")
            asset = hdir / "files" / "asset.conf"
            asset.write_text("# public asset\nmode = clean\n", encoding="utf-8")
            (hdir / "files" / "private.key").write_text("-----BEGIN PRIVATE KEY-----\nsecret\n", encoding="utf-8")
            (hdir / "host.toml").write_text(
                '[host]\narch = "arm64"\nmixins = ["base", "tools", "hardening"]\n\n'
                '[hardware]\nmake_jobs = 4\nemerge_jobs = 2\nbinhost = "ustc"\n\n'
                '[portage]\npackages = ["app-editors/neovim", "gui-wm/niri::guru"]\nexclude = ["net-misc/telnet-bsd"]\n'
                '[portage.overlays]\nguru = "https://user:pass@github.com/gentoo-mirror/guru.git"\n\n'
                '[users.alice]\ngroups = ["wheel"]\nshell = "/usr/bin/fish"\nsudo = "wheel"\n'
                'ssh_keys = ["github:alice", "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey alice@box"]\n\n'
                '[network]\nssh_port = 2222\nopen_tcp_ports = [443]\n\n'
                '[etc."sysctl.d/99-u.conf"]\ncontent = "vm.swappiness = 10\\n"\nmode = "0644"\n\n'
                '[etc."asset.conf"]\nsource = "files/asset.conf"\n\n'
                '[etc."tls/private.key"]\nsource = "files/private.key"\n',
                encoding="utf-8",
            )
            self.assertFalse((ctx.garden_root / "profiles" / "hosts" / "unibox").exists())
            repos_root, _ = _make_fake_repos(base)

            # build_amber_lock discovers pure unified host, arch, mixins, overlay & deterministic digest
            lock = amber.build_amber_lock(ctx, portage_repos_root=repos_root)
            self.assertIn("unibox", lock["hosts"])
            self.assertEqual(lock["hosts"]["unibox"]["arch"], "arm64")
            self.assertEqual(lock["hosts"]["unibox"]["mixins"], ["base", "tools", "hardening"])
            self.assertEqual(len(lock["hosts"]["unibox"]["digest"]), 64)
            self.assertEqual(lock["overlays"]["guru"]["uri"], "https://github.com/gentoo-mirror/guru.git")
            lp = amber.default_lock_path(ctx)
            lp.write_text(amber.serialize_amber_lock(lock), encoding="utf-8")
            self.assertEqual(amber.check_amber_lock(ctx, lp, portage_repos_root=repos_root), [])

            # Tampering [etc] source file invalidates host_recipe_digest & amber check
            asset.write_text("# public asset\nmode = changed\n", encoding="utf-8")
            drifts = amber.check_amber_lock(ctx, lp, portage_repos_root=repos_root)
            self.assertTrue(any(d["scope"] == "hosts" and d["key"] == "unibox.digest" for d in drifts))
            asset.write_text("# public asset\nmode = clean\n", encoding="utf-8")

            # collect_bouquet reads arch, mixins, packages, binhost & badges cleanly
            spec = system.resolve_host(ctx, "unibox")
            bq = amber.collect_bouquet(ctx, spec, portage_repos_root=repos_root)
            self.assertEqual(bq["arch"], "arm64")
            self.assertEqual(bq["binhost"], "ustc")
            self.assertEqual(bq["badges"], ["binpkg", "hardening", "veil"])
            self.assertEqual(bq["packages"], {"declared": 3, "inherited": 2, "host_added": 2, "host_excluded": 1})
            self.assertEqual(bq["amber"]["status"], "locked")

            # export_bouquet copies host.toml + [etc] source + veil.pub, strips secrets/private keys/raw SSH keys/URL creds
            out_dir = base / "uni-bouquet"
            res = amber.export_bouquet(ctx, spec, out_dir, include_lock=True, portage_repos_root=repos_root)
            self.assertTrue(res["single_file"])
            self.assertFalse((out_dir / "profiles").exists())
            self.assertFalse((out_dir / "hosts" / "unibox" / "secrets").exists())
            self.assertFalse((out_dir / "hosts" / "unibox" / "files" / "private.key").exists())
            self.assertTrue((out_dir / "hosts" / "unibox" / "files" / "asset.conf").is_file())
            self.assertTrue((out_dir / "hosts" / "unibox" / "veil.pub").is_file())
            exp_ht = tomllib.loads((out_dir / "hosts" / "unibox" / "host.toml").read_text(encoding="utf-8"))
            self.assertEqual(exp_ht["host"], {"arch": "arm64", "mixins": ["base", "tools", "hardening"]})
            self.assertEqual(exp_ht["portage"]["overlays"]["guru"], "https://github.com/gentoo-mirror/guru.git")
            self.assertEqual(exp_ht["users"]["alice"]["ssh_keys"], ["github:alice"])
            self.assertIn("asset.conf", exp_ht["etc"])
            self.assertNotIn("tls/private.key", exp_ht["etc"])

            # Privacy leak in [etc] source file aborts export with ZERO partial output (dir & tar.gz)
            asset.write_text("endpoint = 192.168.1.42\n", encoding="utf-8")
            for bad_dest in (base / "leak-src-dir", base / "leak-src.tar.gz"):
                with self.assertRaisesRegex(ValueError, "privacy guard.*RFC1918 LAN IP"):
                    amber.export_bouquet(ctx, spec, bad_dest, portage_repos_root=repos_root)
                self.assertFalse(bad_dest.exists())
            asset.write_text("# public asset\nmode = clean\n", encoding="utf-8")

            # Privacy leak in inline [etc] inside host.toml aborts export with ZERO partial output
            orig_ht = (hdir / "host.toml").read_text(encoding="utf-8")
            (hdir / "host.toml").write_text(orig_ht + '\n[etc."leak.conf"]\ncontent = "token = ghp_123456789012345678901234567890\\n"\n', encoding="utf-8")
            bad_inline = base / "leak-inline.tar.gz"
            with self.assertRaisesRegex(ValueError, "privacy guard.*secret token"):
                amber.export_bouquet(ctx, spec, bad_inline, portage_repos_root=repos_root)
            self.assertFalse(bad_inline.exists())

    def test_bouquet_single_file_distills_classic_host_and_sanitizes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx = make_host_ctx(base, "mybox", arch="amd64", split=True)
            hdir = ctx.garden_root / "hosts" / "mybox"
            pdir = ctx.garden_root / "profiles" / "hosts" / "mybox"
            (pdir / "packages").write_text("app-misc/jq\n-net-misc/telnet-bsd\n", encoding="utf-8")
            (hdir / "services").write_text("sshd.service\n", encoding="utf-8")
            (hdir / "eselect").write_text("pinentry pinentry-qt6\n", encoding="utf-8")
            (hdir / "veil.pub").write_text("age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p\n", encoding="utf-8")
            (hdir / "secrets").mkdir()
            (hdir / "secrets" / "tok.age").write_text("-----BEGIN AGE ENCRYPTED FILE-----\n", encoding="utf-8")
            (hdir / "etc" / "tls").mkdir(parents=True)
            (hdir / "etc" / "tls" / "server.key").write_text("-----BEGIN PRIVATE KEY-----\n", encoding="utf-8")
            (hdir / "etc" / "small.conf").write_text("small = true\n", encoding="utf-8")
            (hdir / "etc" / "large.conf").write_text("".join(f"line_{i} = {i}\n" for i in range(25)), encoding="utf-8")
            (hdir / "host.toml").write_text(
                '[network]\nssh_port = 2222\n\n'
                '[users.alice]\ngroups = ["wheel"]\nshell = "/usr/bin/fish"\nsudo = "wheel"\n'
                'password = "secret"\n'
                'ssh_keys = ["github:alice", "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey alice@box"]\n\n'
                '[secrets]\nkey = "sk-abcdef01234567890123456789"\n',
                encoding="utf-8",
            )

            dest_dir = base / "single-dir"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                amber.cmd_export(ctx, argparse.Namespace(host="mybox", dest=str(dest_dir), no_lock=True, single_file=True, json=True))
            out = json.loads(buf.getvalue())
            self.assertTrue(out["single_file"])
            self.assertFalse((dest_dir / "profiles").exists())
            self.assertFalse((dest_dir / "hosts" / "mybox" / "secrets").exists())
            self.assertFalse((dest_dir / "hosts" / "mybox" / "etc" / "tls" / "server.key").exists())
            self.assertFalse((dest_dir / "hosts" / "mybox" / "etc" / "small.conf").exists())
            self.assertTrue((dest_dir / "hosts" / "mybox" / "etc" / "large.conf").is_file())
            self.assertTrue((dest_dir / "hosts" / "mybox" / "veil.pub").is_file())

            distilled_ht = tomllib.loads((dest_dir / "hosts" / "mybox" / "host.toml").read_text(encoding="utf-8"))
            self.assertTrue(grimoire.is_unified_data(distilled_ht))
            self.assertEqual(distilled_ht["host"]["mixins"], ["base", "tools"])
            self.assertEqual(distilled_ht["portage"]["packages"], ["app-misc/jq"])
            self.assertEqual(distilled_ht["portage"]["exclude"], ["net-misc/telnet-bsd"])
            self.assertEqual(distilled_ht["services"]["eselect"], {"pinentry": "pinentry-qt6"})
            self.assertEqual(distilled_ht["users"]["alice"], {"groups": ["wheel"], "shell": "/usr/bin/fish", "ssh_keys": ["github:alice"], "sudo": "wheel"})
            self.assertNotIn("secrets", distilled_ht)
            self.assertEqual(distilled_ht["etc"]["small.conf"]["content"], "small = true\n")
            self.assertEqual(distilled_ht["etc"]["large.conf"], {"source": "etc/large.conf"})
            self.assertNotIn("tls/server.key", distilled_ht["etc"])

            # Leak in source-referenced large.conf aborts single-file export with zero partial output
            (hdir / "etc" / "large.conf").write_text("".join(f"line_{i} = {i}\n" for i in range(25)) + "gw = 10.20.30.40\n", encoding="utf-8")
            bad_tar = base / "single-leak.tar.gz"
            with self.assertRaisesRegex(ValueError, "privacy guard.*RFC1918 LAN IP"):
                amber.export_bouquet(ctx, system.resolve_host(ctx, "mybox"), bad_tar, include_lock=False, single_file=True)
            self.assertFalse(bad_tar.exists())


class TestBootstrapScript(unittest.TestCase):
    SCRIPT = config.SCRIPTS_DIR / "bootstrap.sh"

    def test_all_scripts_pass_posix_sh_syntax_and_help(self) -> None:
        for script in sorted(config.SCRIPTS_DIR.glob("*.sh")):
            subprocess.run(["sh", "-n", str(script)], check=True)
        cp = subprocess.run(["sh", str(self.SCRIPT), "--help"], check=True, capture_output=True, text=True)
        for flag in ("--garden", "--host", "--preset", "--locezos-url", "--dir", "--dry-run", "--no-weave", "--help"):
            self.assertIn(flag, cp.stdout)

    def test_bootstrap_host_and_arg_validation(self) -> None:
        bad_invocations = [
            ["--host", "common", "--dry-run"],
            ["--host", "..", "--dry-run"],
            ["--host", "../evil", "--dry-run"],
            ["--host", "-bad", "--dry-run"],
            ["--host", "bad host", "--dry-run"],
            ["--host", "a;id", "--dry-run"],
            ["--host", "line1\nline2", "--dry-run"],
            ["--garden", "-evil", "--dry-run"],
            ["--locezos-url", "-evil", "--dry-run"],
            ["--preset", "../bad", "--dry-run"],
            ["--host"],
            ["--unknown-flag"],
        ]
        for argv in bad_invocations:
            cp = subprocess.run(["sh", str(self.SCRIPT), *argv], capture_output=True, text=True)
            self.assertNotEqual(cp.returncode, 0, f"Expected failure for {argv}, got stdout={cp.stdout!r}")

    def test_bootstrap_dry_run_chains_steps_without_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            env = {**os.environ, "HOME": str(home)}
            install_dir = home / "locezos"
            cp = subprocess.run(
                [
                    "sh", str(self.SCRIPT),
                    "--dry-run",
                    "--garden", "https://example.com/my-blooms.git",
                    "--host", "edge.01",
                    "--preset", "server",
                    "--locezos-url", "https://example.com/locezos.git",
                    "--dir", str(install_dir),
                ],
                check=True,
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertIn("git clone -- https://example.com/locezos.git", cp.stdout)
            self.assertIn("git clone -- https://example.com/my-blooms.git", cp.stdout)
            self.assertIn("garden link", cp.stdout)
            self.assertIn("seed host edge.01 --preset server --probe", cp.stdout)
            self.assertIn("--host edge.01 weave --bloom", cp.stdout)
            self.assertEqual(list(home.iterdir()), [], "dry-run must not mutate filesystem")

            # --no-weave skips weave; existing host skips seed host
            (home / "my-blooms" / "hosts" / "edge.01").mkdir(parents=True)
            cp2 = subprocess.run(
                [
                    "sh", str(self.SCRIPT),
                    "--dry-run",
                    "--no-weave",
                    "--garden", "https://example.com/my-blooms.git",
                    "--host", "edge.01",
                    "--dir", str(install_dir),
                ],
                check=True,
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertNotIn("seed host edge.01", cp2.stdout)
            self.assertNotIn("--host edge.01 weave --bloom", cp2.stdout)
            self.assertIn("Skipping weave", cp2.stdout)

    def test_bootstrap_deploy_legacy_positional_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home, fake_bin, log = base / "home", base / "bin", base / "calls.log"
            home.mkdir()
            fake_bin.mkdir()
            for cmd in ("git", "make", "tmux", "sudo"):
                stub = fake_bin / cmd
                stub.write_text(f'#!/bin/sh\nprintf "%s %s\\n" "{cmd}" "$*" >> "{log}"\n', encoding="utf-8")
                stub.chmod(0o755)
            # Provide stub id returning 0 so sudo/tee path uses direct execution cleanly without touching /etc
            # Wait: test with repo-only (no garden) so /etc/locezos is never touched!
            env = {**os.environ, "HOME": str(home), "PATH": f"{fake_bin}:/usr/bin:/bin"}
            subprocess.run(
                ["sh", str(self.SCRIPT), "https://example.com/locezos.git", "myos", "", ""],
                check=True,
                capture_output=True,
                text=True,
                env=env,
            )
            recorded = log.read_text(encoding="utf-8")
            self.assertIn("git clone -- https://example.com/locezos.git", recorded)
            self.assertIn("make -C", recorded)
            self.assertIn("NAME=myos", recorded)


if __name__ == "__main__":
    unittest.main()
