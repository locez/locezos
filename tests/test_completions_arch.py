"""Unit tests for multi-shell `__complete`, Fish/Zsh/Bash adapters, CLI schema, lint & AST DAG guard."""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

from locezos import cli, completions, config, mixins, portage
from locezos.context import Context

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)
from helpers import make_host_ctx, make_temp_repo


class TestMultiShellCompletions(unittest.TestCase):
    def test_fish_zsh_bash_adapters_and_shell_syntax(self) -> None:
        fish_script = completions.render_completions("fish", "locezos")
        zsh_script = completions.render_completions("zsh", "locezos")
        bash_script = completions.render_completions("bash", "locezos")

        self.assertIn("__complete fish", fish_script)
        self.assertIn("#compdef locezos", zsh_script)
        self.assertIn("__complete zsh", zsh_script)
        self.assertIn("__complete bash", bash_script)

        # Checked-in Fish completion matches generator output
        actual_fish = (config.REPO_ROOT / "hosts" / "common" / "etc" / "fish" / "completions" / "locezos.fish").read_text(encoding="utf-8")
        self.assertEqual(actual_fish, fish_script, "Fish completions out of sync — run 'make completions'")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for shell_bin, name, content in (
                ("fish", "locezos.fish", fish_script),
                ("bash", "locezos.bash", bash_script),
                ("zsh", "_locezos", zsh_script),
            ):
                if shutil.which(shell_bin):
                    p = base / name
                    p.write_text(content, encoding="utf-8")
                    subprocess.run([shell_bin, "-n", str(p)], check=True)

    def test_complete_engine_dynamic_context_all_shells(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx = make_host_ctx(base, "mybox", arch="amd64", split=True)
            plug = ctx.garden_root / "plugins" / "backup"
            plug.parent.mkdir(parents=True, exist_ok=True)
            plug.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
            plug.chmod(0o755)
            (ctx.garden_root / "hosts" / "mybox" / "repos.conf").mkdir(parents=True, exist_ok=True)
            (ctx.garden_root / "hosts" / "mybox" / "repos.conf" / "guru.conf").write_text("[guru]\n", encoding="utf-8")

            def _vals(prev: list[str], cur: str = "") -> list[str]:
                return [v for v, _ in completions.compute_completions(prev, cur, framework_root=ctx.framework_root, garden_root=ctx.garden_root)]

            # Top-level subcommands: exact 13 visible commands + garden plugins (never hidden completions or retired cmds)
            top = _vals([], "")
            expected_13 = [
                "seed", "wish", "mix", "bloom", "weave", "prune", "gather",
                "card", "status", "doctor", "rings", "veil", "garden",
            ]
            self.assertEqual(top, [*expected_13, "backup"])
            self.assertNotIn("completions", top)
            for retired in (
                "awaken", "bouquet", "amber", "distill", "rewind", "init", "lint", "verify",
                "diff", "deploy", "update", "mixins", "probe", "context", "check", "seal", "crossdev",
            ):
                self.assertNotIn(retired, top)
            self.assertEqual(_vals([], "comp"), [])

            # Flags & option values on 13-command surface
            self.assertIn("--portable", _vals(["seed", "host"], "--p"))
            self.assertIn("--probe", _vals(["seed", "host"], "--p"))
            self.assertIn("--unified", _vals(["seed", "host"], "--u"))
            self.assertIn("--classic", _vals(["seed", "host"], "--c"))
            self.assertIn("--classic", _vals(["wish"], "--c"))
            self.assertIn("--single-file", _vals(["garden", "export"], "--s"))
            self.assertEqual(_vals(["garden", "export"], ""), [completions.FILE_DIRECTIVE])
            for dflag in ("--dry-run", "--show-compiled", "--prune-legacy", "--out", "--json"):
                self.assertIn(dflag, _vals(["garden", "migrate"], "--"))
            self.assertEqual(_vals(["garden", "migrate", "--out"], ""), [completions.FILE_DIRECTIVE])

            # Pure unified host discovery (no profiles/hosts/<h>/) & junk dir exclusion
            uni_dir = ctx.garden_root / "hosts" / "unibox"
            uni_dir.mkdir(parents=True, exist_ok=True)
            (uni_dir / "host.toml").write_text(
                '[host]\narch = "amd64"\nmixins = ["base"]\n\n'
                '[portage]\npackages = ["app-editors/neovim"]\n'
                '[portage.overlays]\nguru = "https://github.com/gentoo-mirror/guru.git"\n',
                encoding="utf-8",
            )
            (ctx.garden_root / "hosts" / "emptyjunk").mkdir(parents=True, exist_ok=True)
            self.assertEqual(_vals(["--host"], ""), ["mybox", "unibox"])
            self.assertEqual(_vals(["seed", "host", "--from"], ""), ["mybox", "unibox"])
            self.assertNotIn("base", _vals(["--host", "unibox", "mix", "add"], ""))
            self.assertIn("app-editors/neovim", _vals(["--host", "unibox", "mix", "rm"], ""))
            self.assertEqual(_vals(["--host", "unibox", "mix", "overlay", "rm"], ""), ["guru"])
            self.assertEqual(_vals(["--garden"], ""), [completions.FILE_DIRECTIVE])
            self.assertEqual(_vals(["seed"], ""), ["garden", "host", completions.FILE_DIRECTIVE])
            self.assertEqual(_vals(["seed", "garden"], ""), [completions.FILE_DIRECTIVE])
            self.assertIn("binpkg,base", _vals(["seed", "host", "--mixins"], "binpkg,b"))
            self.assertIn("server", _vals(["seed", "host", "--preset"], ""))
            self.assertIn("server", _vals(["wish", "--preset"], ""))
            self.assertIn("tuna", _vals(["wish", "--mirror"], ""))
            self.assertIn("wheel", _vals(["wish", "--sudo"], ""))
            self.assertEqual(_vals(["wish", "--ssh-key"], ""), [])
            self.assertEqual(_vals(["seed", "host", "--ssh-key"], ""), [])
            self.assertEqual(_vals(["garden", "deploy", "--ssh-key"], ""), [completions.FILE_DIRECTIVE])
            self.assertIn("mybox", _vals(["seed", "host", "--from"], ""))
            for gsub in ("status", "doctor", "bloom", "update", "clone", "link", "deploy", "lock", "export", "migrate"):
                self.assertIn(gsub, _vals(["garden"], ""))
            self.assertEqual(_vals(["garden", "link"], ""), [completions.FILE_DIRECTIVE])
            self.assertIn("list", _vals(["mix"], ""))
            self.assertIn("core", _vals(["mix", "list", "--tier"], ""))
            self.assertIn("probe", _vals(["status"], ""))
            self.assertIn("context", _vals(["status"], ""))
            self.assertIn("lint", _vals(["doctor"], ""))
            self.assertIn("verify", _vals(["doctor"], ""))
            self.assertIn("crossdev", _vals(["weave"], ""))
            self.assertIn("--bloom", _vals(["weave"], "--"))
            self.assertIn("--diff", _vals(["bloom"], "--d"))
            self.assertIn("--no-ring", _vals(["bloom"], "--n"))
            self.assertIn("--weave", _vals(["bloom"], "--w"))
            self.assertIn("realm", _vals(["bloom"], ""))
            self.assertIn("veil", _vals(["bloom"], ""))
            self.assertIn("zsh", _vals(["completions"], ""))
            self.assertIn("bash", _vals(["completions"], ""))

            # Dynamic completions: rings rollback/diff, veil secrets, garden lock
            rings_dir = base / "rings"
            rings_dir.mkdir()
            for rname in ("ring-0001.json", "ring-0002.json", "ring-0010.json", "notes.json"):
                (rings_dir / rname).write_text("{}\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"LOCEZOS_RINGS_DIR": str(rings_dir)}):
                self.assertIn("rollback", _vals(["rings"], ""))
                self.assertEqual(_vals(["rings", "rollback"], ""), ["10", "2", "1"])
                self.assertEqual(_vals(["rings", "rollback", "2"], ""), [])
                self.assertEqual(_vals(["rings", "diff"], ""), ["10", "2", "1"])
                self.assertEqual(_vals(["rings", "diff", "10"], ""), ["2", "1"])
                self.assertEqual(_vals(["rings", "diff", "10", "2"], ""), [])
            sdir = ctx.garden_root / "hosts" / "mybox" / "secrets"
            sdir.mkdir(parents=True, exist_ok=True)
            (sdir / "api_token.age").write_text("age-encryption.org/v1\nbody\n", encoding="utf-8")
            (sdir / "wg0.key.age").write_text("age-encryption.org/v1\nbody\n", encoding="utf-8")
            (sdir / "ignored.txt").write_text("nope\n", encoding="utf-8")
            self.assertEqual(_vals(["--host", "mybox", "veil", "reveal"], ""), ["api_token", "wg0.key"])
            self.assertEqual(_vals(["--host", "mybox", "veil", "seal"], ""), ["api_token", "wg0.key"])
            self.assertEqual(_vals(["--host", "mybox", "veil", "seal", "api_token"], ""), [completions.FILE_DIRECTIVE])
            self.assertEqual(_vals(["veil", "init", "--ssh"], ""), [completions.FILE_DIRECTIVE])
            self.assertEqual(_vals(["garden", "lock", "check", "--file"], ""), [completions.FILE_DIRECTIVE])
            for lsub in ("lock", "check", "sync"):
                self.assertIn(lsub, _vals(["garden", "lock"], ""))

            # mix context-aware completions (add skips active mixins; rm includes active + inherited pkgs)
            add_vals = _vals(["--host", "mybox", "mix", "add"], "")
            self.assertIn("gaming", add_vals)
            self.assertNotIn("base", add_vals)
            rm_vals = _vals(["--host", "mybox", "mix", "rm"], "")
            self.assertIn("tools", rm_vals)
            self.assertIn("app-misc/mc", rm_vals)
            self.assertIn("gui-wm/gamescope", _vals(["--host", "mybox", "mix", "pick", "gaming"], ""))
            self.assertIn("network", _vals(["--host", "mybox", "mix", "ui"], ""))
            self.assertEqual(_vals(["--host", "mybox", "mix", "overlay", "rm"], ""), ["guru"])

            # mix use <atom> completes real supported USE flags (both positive and -negated!) + cat/pkg prefix!
            with mock.patch.object(
                portage,
                "query_package_use_flags",
                return_value=[("dvd", True, "DVD playback"), ("vaapi", False, "VA-API decode")],
            ):
                self.assertEqual(_vals(["mix", "use", "media-video/mpv"], "va"), ["vaapi"])
                self.assertIn("-dvd", _vals(["mix", "use", "media-video/mpv"], "-dv"))
            with mock.patch.object(completions, "_pkg_prefix", return_value=[("media-video/mpv", "MPV")]) as mp_mock:
                self.assertEqual(_vals(["mix", "use"], "media-video/mp"), ["media-video/mpv"])
                mp_mock.assert_called_once_with("mp", cat="media-video", limit=0)

            # Formatter: bash strips descriptions, fish/zsh preserve tab-separated descriptions
            sample = [("bloom", "Transform layers"), ("card", "Show card")]
            self.assertEqual(completions.format_completions("bash", sample), "bloom\ncard\n")
            self.assertIn("bloom\tTransform layers\n", completions.format_completions("fish", sample))
            self.assertIn("card\tShow card\n", completions.format_completions("zsh", sample))


class TestCliSchemaLintAndArchitecture(unittest.TestCase):
    def test_parser_all_subcommands_and_lazy_handlers(self) -> None:
        parser = cli.build_parser(prog="locezos", brand="LocezOS")

        # Root --help shows exact 4 semantic groups & 13 visible commands, never hidden completions or retired commands
        help_txt = parser.format_help()
        for grp in ("Create & Compose:", "Apply & Maintain:", "Inspect & Diagnose:", "History, Secrets & Fleet:"):
            self.assertIn(grp, help_txt)
        for cmd in ("seed", "wish", "mix", "bloom", "weave", "prune", "gather", "card", "status", "doctor", "rings", "veil", "garden"):
            self.assertRegex(help_txt, rf"(?m)^  {cmd}\s+")
        self.assertNotRegex(help_txt, r"(?m)^  completions\s+")
        retired_cmds = (
            "awaken", "bouquet", "amber", "distill", "rewind", "init", "lint", "verify",
            "diff", "deploy", "update", "mixins", "probe", "context", "check", "seal", "crossdev",
        )
        for retired in retired_cmds:
            self.assertNotRegex(help_txt, rf"(?m)^  {retired}\s+")
            self.assertNotIn(retired, completions.CLI_SCHEMA["subs"])

        # All 17 retired top-level commands return exit code 2 (both main() and parse_cli_args())
        for retired in retired_cmds:
            with mock.patch("sys.stderr", new_callable=lambda: __import__("io").StringIO()), self.assertRaises(SystemExit) as cm_p:
                cli.parse_cli_args(parser, [retired])
            self.assertEqual(cm_p.exception.code, 2, f"retired command {retired!r} did not exit 2 in parser")
            with (
                mock.patch.object(cli, "_try_dispatch_plugin", return_value=None),
                mock.patch("sys.stderr", new_callable=lambda: __import__("io").StringIO()),
                self.assertRaises(SystemExit) as cm_m,
            ):
                cli.main([retired])
            self.assertEqual(cm_m.exception.code, 2, f"retired command {retired!r} did not exit 2 in cli.main")

        cases = [
            (["seed"], "seed"),
            (["seed", "/tmp/my-blooms", "--name", "my-blooms", "--no-link"], "seed"),
            (["seed", "--no-link", "/tmp/my-blooms"], "seed"),
            (["seed", "garden", "/tmp/my-blooms", "--force"], "seed"),
            (["seed", "host", "myvps", "--portable", "--preset", "custom-preset", "--from", "basebox", "--with-overlays", "--no-binpkg", "--unified"], "seed"),
            (["seed", "host", "--host", "livehost", "--probe", "--preset", "desktop", "--classic"], "seed"),
            (["seed", "host", "newhost", "--timezone", "Asia/Tokyo", "--username", "alice", "--sudo", "wheel", "--ssh-key", "github:octocat", "--non-interactive"], "seed"),
            (["wish"], "wish"),
            (["wish", "newhost", "--preset", "workstation", "--arch", "amd64", "--portable", "--mirror", "tuna", "--with-overlays", "--timezone", "Asia/Tokyo", "--locale", "en_US.UTF-8", "--keymap", "us", "--username", "alice", "--shell", "/usr/bin/fish", "--sudo", "wheel", "--ssh-key", "github:octocat", "--ssh-port", "2222", "--classic", "--non-interactive", "--force"], "wish"),
            (["wish", "--host", "newhost", "--binhost", "ustc", "--non-interactive"], "wish"),
            (["mix"], "mix"),
            (["mix", "show"], "mix"),
            (["mix", "list", "--tier", "core", "--arch", "amd64", "--pure"], "mix"),
            (["mix", "add", "tools", "app-misc/mc", "--with-overlays", "-a", "-y"], "mix"),
            (["mix", "rm", "tools", "net-misc/telnet-bsd", "-a"], "mix"),
            (["mix", "pick", "gaming", "gamescope", "--with-overlays", "-a"], "mix"),
            (["mix", "use", "media-video/mpv", "vaapi", "-dvd", "-a"], "mix"),
            (["mix", "service", "enable", "docker", "-a"], "mix"),
            (["mix", "service", "disable", "sshd", "--user"], "mix"),
            (["mix", "adopt", "--all", "-a"], "mix"),
            (["mix", "inspect", "gaming"], "mix"),
            (["mix", "ui", "network"], "mix"),
            (["mix", "search", "fastfetch", "--pick", "-a"], "mix"),
            (["mix", "overlay", "add", "guru", "-a"], "mix"),
            (["mix", "overlay", "rm", "guru", "-a"], "mix"),
            (["bloom"], "bloom"),
            (["bloom", "kernel", "--dry-run", "--diff"], "bloom"),
            (["bloom", "realm", "--dry-run"], "bloom"),
            (["bloom", "veil", "--dry-run"], "bloom"),
            (["bloom", "--no-ring", "--note", "first light", "--weave", "-y"], "bloom"),
            (["weave"], "weave"),
            (["weave", "world", "--sync", "--bloom", "--yes"], "weave"),
            (["weave", "crossdev", "--dry-run"], "weave"),
            (["prune", "--dry-run"], "prune"),
            (["gather", "kernel", "--running"], "gather"),
            (["card", "--json"], "card"),
            (["status", "--json"], "status"),
            (["status", "drift", "--json"], "status"),
            (["status", "probe", "--json"], "status"),
            (["status", "context", "--json", "--no-doctor", "--no-probe"], "status"),
            (["doctor", "--json", "--strict"], "doctor"),
            (["doctor", "check", "--json", "--strict"], "doctor"),
            (["doctor", "lint", "--strict"], "doctor"),
            (["doctor", "verify", "--weave", "--no-strict", "--json"], "doctor"),
            (["rings"], "rings"),
            (["rings", "--json"], "rings"),
            (["rings", "list", "--json"], "rings"),
            (["rings", "diff"], "rings"),
            (["rings", "diff", "1", "2", "--json"], "rings"),
            (["rings", "--json", "diff", "1", "2"], "rings"),
            (["rings", "rollback"], "rings"),
            (["rings", "rollback", "2", "--dry-run", "-y", "--json"], "rings"),
            (["rings", "--json", "rollback", "2"], "rings"),
            (["rings", "prune", "--keep", "5", "--dry-run", "--json"], "rings"),
            (["veil"], "veil"),
            (["veil", "--json"], "veil"),
            (["veil", "init", "--ssh", "/tmp/id.pub", "--key", "/tmp/veil.key", "--force"], "veil"),
            (["veil", "seal", "db_pass", "/tmp/plain", "--recipient", "age1testrecipient"], "veil"),
            (["veil", "reveal", "db_pass", "--out-dir", "/tmp/sec", "--key", "/tmp/veil.key", "--dry-run"], "veil"),
            (["veil", "status", "--json"], "veil"),
            (["garden"], "garden"),
            (["garden", "status", "--hosts", "gentoo,mortis", "--json"], "garden"),
            (["garden", "doctor", "--strict", "--json"], "garden"),
            (["garden", "bloom", "--dry-run"], "garden"),
            (["garden", "update", "--no-bloom", "--local", "--dry-run"], "garden"),
            (["garden", "clone", "https://example.com/my-blooms.git", "/tmp/my-blooms", "--no-link"], "garden"),
            (["garden", "link", "/tmp/my-blooms"], "garden"),
            (["garden", "deploy", "root@example.com", "--host", "edge", "--reinstall", "--no-pull-back", "--dry-run"], "garden"),
            (["garden", "lock"], "garden"),
            (["garden", "lock", "--json"], "garden"),
            (["garden", "lock", "lock", "--file", "/tmp/a.lock", "--json"], "garden"),
            (["garden", "lock", "--file", "/tmp/a.lock", "check", "--strict", "--json"], "garden"),
            (["garden", "lock", "sync", "--dry-run", "--force", "--file", "/tmp/a.lock", "--json"], "garden"),
            (["garden", "export", "/tmp/box.tar.gz", "--no-lock", "--single-file", "--json"], "garden"),
            (["garden", "migrate"], "garden"),
            (["garden", "migrate", "--dry-run", "--show-compiled", "--prune-legacy", "--out", "/tmp/h.toml", "--json"], "garden"),
            (["completions", "zsh", "--name", "myos"], "completions"),
            (["completions", "bash", "--name", "myos"], "completions"),
        ]
        for argv, expected_cmd in cases:
            ns = cli.parse_cli_args(parser, argv)
            self.assertEqual(ns.command, expected_cmd)
            self.assertTrue(callable(cli.resolve_handler(ns.handler)))

        # Verify exact attribute contracts for 13-command CLI handlers
        ns_bl = cli.parse_cli_args(parser, ["bloom", "--no-ring", "--note", "v1", "--weave", "-y"])
        self.assertEqual((ns_bl.target, ns_bl.no_ring, ns_bl.note, ns_bl.weave, ns_bl.yes), ("all", True, "v1", True, True))
        ns_wv = cli.parse_cli_args(parser, ["weave", "crossdev", "--bloom", "--dry-run"])
        self.assertEqual((ns_wv.scope, ns_wv.bloom, ns_wv.dry_run), ("crossdev", True, True))
        ns_rg = cli.parse_cli_args(parser, ["rings", "--json", "diff", "1", "2"])
        self.assertEqual((ns_rg.rings_action, ns_rg.a, ns_rg.b, ns_rg.json), ("diff", 1, 2, True))
        ns_rb = cli.parse_cli_args(parser, ["rings", "rollback", "3", "--dry-run", "-y", "--json"])
        self.assertEqual((ns_rb.rings_action, ns_rb.target_id, ns_rb.dry_run, ns_rb.yes, ns_rb.json), ("rollback", 3, True, True, True))
        ns_vl = cli.parse_cli_args(parser, ["veil", "seal", "tok", "/tmp/in", "--recipient", "age1abc"])
        self.assertEqual((ns_vl.veil_action, ns_vl.name, ns_vl.src_file, ns_vl.recipient), ("seal", "tok", "/tmp/in", "age1abc"))
        ns_lk = cli.parse_cli_args(parser, ["garden", "lock", "--file", "/tmp/x.lock", "check", "--strict", "--json"])
        self.assertEqual((ns_lk.garden_action, ns_lk.amber_action, ns_lk.file, ns_lk.strict, ns_lk.json), ("lock", "check", "/tmp/x.lock", True, True))
        ns_ex = cli.parse_cli_args(parser, ["garden", "export", "/tmp/out.tar.gz", "--no-lock", "--single-file", "--json"])
        self.assertEqual((ns_ex.garden_action, ns_ex.dest, ns_ex.no_lock, ns_ex.single_file, ns_ex.json), ("export", "/tmp/out.tar.gz", True, True, True))
        self.assertFalse(cli.parse_cli_args(parser, ["garden", "export", "/tmp/out"]).single_file)
        ns_mg = cli.parse_cli_args(parser, ["garden", "migrate", "--dry-run", "--show-compiled", "--prune-legacy", "--out", "/tmp/x.toml", "--json"])
        self.assertEqual((ns_mg.garden_action, ns_mg.dry_run, ns_mg.show_compiled, ns_mg.prune_legacy, ns_mg.out, ns_mg.json), ("migrate", True, True, True, "/tmp/x.toml", True))
        ns_sd = cli.parse_cli_args(parser, ["seed", "/tmp/my-blooms", "--no-link"])
        self.assertEqual((ns_sd.seed_action, ns_sd.path, ns_sd.no_link), ("garden", "/tmp/my-blooms", True))
        ns_sh = cli.parse_cli_args(parser, ["seed", "host", "box1", "--classic", "--preset", "server"])
        self.assertEqual((ns_sh.seed_action, ns_sh.wish_host, ns_sh.classic, ns_sh.preset), ("host", "box1", True, "server"))
        self.assertFalse(cli.parse_cli_args(parser, ["seed", "host", "box1"]).classic)
        self.assertTrue(cli.parse_cli_args(parser, ["wish", "--classic"]).classic)
        self.assertFalse(cli.parse_cli_args(parser, ["wish"]).classic)
        ns_ws = cli.parse_cli_args(parser, ["wish", "box1", "--preset", "server", "--mirror", "tuna", "--sudo", "wheel", "--ssh-port", "2222", "--non-interactive"])
        self.assertEqual((ns_ws.wish_host, ns_ws.preset, ns_ws.binhost, ns_ws.sudo, ns_ws.ssh_port, ns_ws.non_interactive), ("box1", "server", "tuna", "wheel", 2222, True))
        ns_ws2 = cli.parse_cli_args(parser, ["wish", "--host", "box2", "--non-interactive"])
        self.assertEqual((ns_ws2.host, ns_ws2.wish_host), ("box2", None))

    def test_lint_catches_profile_syntax_and_real_repo_is_spotless(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_temp_repo(Path(tmp))
            ctx = Context(repo, repo)
            self.assertEqual(mixins.lint_repo(ctx, repo, is_upstream=True), [])

            bad = repo / "profiles" / "mixins" / "base"
            (bad / "package.use").write_text("*/* foo\napp-misc/foo VIDEO_CARDS: amdgpu\n", encoding="utf-8")
            (bad / "package.accept_keywords").write_text("app-misc/foo ~amd64\n", encoding="utf-8")
            (bad / "packages").write_text("sys-apps/z\napp-misc/a\napp-misc/a\n", encoding="utf-8")
            (bad / "make.defaults").write_text('*/* CPU_FLAGS_X86="aes"\n', encoding="utf-8")
            (bad / "parent").write_text("../../mixins/nonexistent\n", encoding="utf-8")
            (repo / "hosts" / "badbox").mkdir(parents=True, exist_ok=True)
            (repo / "hosts" / "badbox" / "host.toml").write_text(
                '[network]\nssh_port = 99999\nopen_ports = [80]\nforward_policy = "allow"\n',
                encoding="utf-8",
            )
            (repo / "garden.toml").write_text('[hosts.badbox]\nunknown_key = true\nport = 0\n', encoding="utf-8")
            (repo / "profiles" / "hardware.toml").write_text(
                '[bad_rule]\nwhen = ["unknown_pred"]\nunknown_field = 1\n',
                encoding="utf-8",
            )
            (repo / "profiles" / "presets.toml").write_text(
                '[broken]\nmixins = ["base", "no-such-mixin"]\nextra = 1\n',
                encoding="utf-8",
            )

            msgs = "\n".join(f"{sev}:{msg}" for sev, _, msg in mixins.lint_repo(ctx, repo, is_upstream=True))
            self.assertIn("ERROR:Portage profiles forbid '*/*' wildcards", msgs)
            self.assertIn("ERROR:Portage profile package.use forbids 'USE_EXPAND:'", msgs)
            self.assertIn("ERROR:duplicate package atom: app-misc/a", msgs)
            self.assertIn("WARN:package list is not alphabetically sorted", msgs)
            self.assertIn("ERROR:unknown key 'open_ports'", msgs)
            self.assertIn("ERROR:invalid ssh_port 99999", msgs)
            self.assertIn("ERROR:invalid forward_policy 'allow'", msgs)
            self.assertIn("ERROR:unknown key 'unknown_key'", msgs)
            self.assertIn("ERROR:unknown hardware predicate 'unknown_pred'", msgs)
            self.assertIn("ERROR:unknown key 'unknown_field'", msgs)
            self.assertIn("ERROR:preset references unknown mixin 'no-such-mixin'", msgs)
            self.assertIn("ERROR:unknown key 'extra'", msgs)

        real_ctx = Context(config.REPO_ROOT, config.REPO_ROOT)
        self.assertEqual(mixins.lint_repo(real_ctx, config.REPO_ROOT, is_upstream=True), [])
        for skill_name in ("locezos", "locezos-garden"):
            sp = config.REPO_ROOT / "skills" / skill_name / "SKILL.md"
            self.assertTrue(sp.is_file(), f"Missing skill {sp}")
            txt = sp.read_text(encoding="utf-8")
            self.assertTrue(txt.startswith("---\n"), f"Skill {skill_name} missing YAML frontmatter")
            self.assertIn(f"name: {skill_name}\n", txt)
            self.assertIn("description:", txt)
        tomllib.loads((config.REPO_ROOT / "hosts" / "common" / "etc" / "locezos" / "starship.toml").read_text(encoding="utf-8"))
        json.loads((config.REPO_ROOT / "hosts" / "common" / "etc" / "locezos" / "fastfetch.jsonc").read_text(encoding="utf-8"))
        ET.fromstring((config.REPO_ROOT / "profiles" / "mixins" / "desktop-plasma" / "etc" / "fonts" / "local.conf").read_text(encoding="utf-8"))
        if shutil.which("fish"):
            subprocess.run(
                ["fish", "-n", str(config.REPO_ROOT / "hosts" / "common" / "etc" / "fish" / "conf.d" / "60-locezos-shell.fish")],
                check=True,
            )

    def test_lint_host_realm_and_veil_secrets_integration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = make_host_ctx(Path(tmp), "box", split=True)
            hdir = ctx.garden_root / "hosts" / "box"
            (hdir / "host.toml").write_text(
                '[network]\nssh_port = 2222\n\n'
                '[system]\nhostname = "box"\ntimezone = "Asia/Tokyo"\nlocale = "en_US.UTF-8"\nkeymap = "us"\nkernel = "uki"\n\n'
                '[users.alice]\ngroups = ["wheel"]\nshell = "/usr/bin/fish"\nssh_keys = ["github:octocat"]\nsudo = "wheel"\n\n'
                '[storage]\ntrim = true\nbtrfs_snapshots = "snapper"\n',
                encoding="utf-8",
            )
            (hdir / "veil.pub").write_text("age1ql3z7hjy54pw3hyww5ayyfg7zqgvc7w3j2elw8zmrj2kg5sfn9aqmcac8p\n", encoding="utf-8")
            sdir = hdir / "secrets"
            sdir.mkdir()
            (sdir / "armored.age").write_bytes(b"-----BEGIN AGE ENCRYPTED FILE-----\nYWJj\n-----END AGE ENCRYPTED FILE-----\n")
            (sdir / "binary.age").write_bytes(b"age-encryption.org/v1\n-> X25519 abc\n--- mac\n192.168.1.99\n")
            # Valid realm + valid .age ciphertext (even with bytes matching IP text) must be spotless!
            self.assertEqual(mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False), [])

            # Invalid realm + plaintext leaks in secrets/ + secret key in veil.pub must fail lint!
            (hdir / "host.toml").write_text(
                '[system]\nkernel = "invalid"\n[users.root]\nsudo = "nopasswd"\n[storage]\ntrim = "yes"\n',
                encoding="utf-8",
            )
            (sdir / "leak.txt").write_text("LAN=192.168.1.50\n", encoding="utf-8")
            (sdir / "fake.age").write_text("NOT_AGE 10.0.0.1\n", encoding="utf-8")
            (hdir / "veil.pub").write_text("AGE-SECRET-KEY-1QQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQTESTKEY\n", encoding="utf-8")
            issues = mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False)
            joined = "\n".join(f"{sev}:{loc}:{msg}" for sev, loc, msg in issues)
            self.assertIn("ERROR:hosts/box/host.toml:[system] invalid kernel", joined)
            self.assertIn("ERROR:hosts/box/host.toml:[users.root]", joined)
            self.assertIn("ERROR:hosts/box/host.toml:[storage] invalid trim", joined)
            self.assertIn("ERROR:hosts/box/secrets/leak.txt:secret file must end in '.age'", joined)
            self.assertIn("ERROR:hosts/box/secrets/fake.age:not valid age ciphertext", joined)
            self.assertIn("ERROR:hosts/box/veil.pub:1:contains private key material", joined)
            self.assertIn("WARN:hosts/box/secrets/leak.txt:possible RFC1918 LAN IP", joined)
            self.assertIn("WARN:hosts/box/secrets/fake.age:possible RFC1918 LAN IP", joined)

    def test_lint_pure_unified_host_schema_arch_and_source_privacy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fw = make_temp_repo(base / "locezos")
            garden = make_temp_repo(base / "my-blooms", repo_name="my-blooms", with_mixins=False)
            ctx = Context(fw, garden)
            hdir = garden / "hosts" / "starlight"
            (hdir / "files").mkdir(parents=True)
            (hdir / "files" / "custom.conf").write_text("mode = public\n", encoding="utf-8")
            (hdir / "host.toml").write_text(
                '[host]\narch = "amd64"\nmixins = ["binpkg", "base", "tools"]\n\n'
                '[hardware]\ncpu_flags = ["aes", "avx2"]\nmake_jobs = 8\nemerge_jobs = 4\nv3 = true\nbinhost = "ustc"\n\n'
                '[portage]\npackages = ["app-editors/neovim"]\nexclude = ["net-misc/telnet-bsd"]\n'
                '[portage.use]\n"media-video/mpv" = ["vaapi", "-dvd"]\n\n'
                '[services]\nenable = ["sshd"]\n[services.eselect]\npinentry = "pinentry-qt6"\n\n'
                '[system]\nhostname = "starlight"\ntimezone = "UTC"\n\n'
                '[users.alice]\ngroups = ["wheel"]\nshell = "/usr/bin/fish"\nsudo = "wheel"\n\n'
                '[network]\nssh_port = 2222\nopen_tcp_ports = [443]\n\n'
                '[storage]\ntrim = true\n\n'
                '[etc."sysctl.d/99-uni.conf"]\ncontent = "vm.swappiness = 10\\n"\nmode = "0644"\n\n'
                '[etc."custom.conf"]\nsource = "files/custom.conf"\n',
                encoding="utf-8",
            )
            self.assertFalse((garden / "profiles" / "hosts" / "starlight").exists())
            self.assertEqual(mixins.lint_repo(ctx, garden, is_upstream=False), [])

            # Arch mismatch, unknown mixin, forbidden Portage syntax & [etc] source privacy leak caught!
            (hdir / "files" / "custom.conf").write_text("peer = 192.168.1.77\n", encoding="utf-8")
            (hdir / "host.toml").write_text(
                '[host]\narch = "arm64"\nmixins = ["base", "gaming", "no-such-mixin"]\n\n'
                '[portage]\npackages = ["-bad/pkg"]\n'
                '[portage.use]\n"*/*" = ["foo"]\n"app-misc/x" = ["VIDEO_CARDS:amdgpu"]\n\n'
                '[etc."custom.conf"]\nsource = "files/custom.conf"\n'
                '[etc."inline.conf"]\ncontent = "token = ghp_123456789012345678901234567890\\n"\n',
                encoding="utf-8",
            )
            issues = mixins.lint_repo(ctx, garden, is_upstream=False)
            joined = "\n".join(f"{sev}:{loc}:{msg}" for sev, loc, msg in issues)
            self.assertIn("ERROR:hosts/starlight/host.toml:[host] unknown mixin 'no-such-mixin'", joined)
            self.assertIn("ERROR:hosts/starlight/host.toml:[host] mixin 'gaming' does not support arch 'arm64'", joined)
            self.assertIn("ERROR:hosts/starlight/host.toml:[portage] invalid package atom '-bad/pkg'", joined)
            self.assertIn("ERROR:hosts/starlight/host.toml:[portage.use] invalid atom '*/*'", joined)
            self.assertIn("ERROR:hosts/starlight/host.toml:[portage.use.app-misc/x] invalid USE flags", joined)
            self.assertIn("WARN:hosts/starlight/files/custom.conf:possible RFC1918 LAN IP", joined)
            self.assertIn("WARN:hosts/starlight/host.toml:possible secret token", joined)

    def test_architecture_acyclic_imports_and_no_cross_module_privates(self) -> None:
        pkg_dir = config.PACKAGE_ROOT
        graph: dict[str, set[str]] = {}
        local_imports: list[str] = []
        private_calls: list[str] = []

        for py_file in sorted(pkg_dir.glob("*.py")):
            mod = py_file.stem
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            deps: set[str] = set()
            aliases: set[str] = set()

            for node in tree.body:
                if isinstance(node, ast.ImportFrom) and node.level == 1:
                    if node.module:
                        deps.add(node.module)
                    else:
                        for alias in node.names:
                            deps.add(alias.name)
                            aliases.add(alias.asname or alias.name)

            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    for inner in ast.walk(node):
                        if isinstance(inner, ast.ImportFrom) and inner.level == 1:
                            local_imports.append(f"{mod}.{node.name}: line {inner.lineno}")
                elif (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id in aliases
                    and node.attr.startswith("_")
                ):
                    private_calls.append(f"{mod}:{node.lineno} -> {node.value.id}.{node.attr}")
            graph[mod] = deps

        self.assertEqual(local_imports, [], f"Function-local relative imports (cycle smell): {local_imports}")
        self.assertEqual(private_calls, [], f"Cross-module private calls detected: {private_calls}")

        state: dict[str, int] = {}

        def _visit(m: str, trail: list[str]) -> None:
            state[m] = 1
            for dep in sorted(graph.get(m, ())):
                if dep not in graph:
                    continue
                if state.get(dep) == 1:
                    self.fail(f"Import cycle detected: {' -> '.join([*trail, dep])}")
                if state.get(dep, 0) == 0:
                    _visit(dep, [*trail, dep])
            state[m] = 2

        for m in sorted(graph):
            if state.get(m, 0) == 0:
                _visit(m, [m])


if __name__ == "__main__":
    unittest.main()
