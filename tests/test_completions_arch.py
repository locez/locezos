"""Unit tests for multi-shell `__complete`, Fish/Zsh/Bash adapters, CLI schema, lint & AST DAG guard."""

from __future__ import annotations

import ast
import json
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

            # Top-level subcommands + garden plugins
            top = _vals([], "")
            self.assertIn("bloom", top)
            self.assertIn("garden", top)
            self.assertIn("backup", top)

            # Flags & option values
            self.assertIn("--portable", _vals(["init"], "--p"))
            self.assertIn("--probe", _vals(["init"], "--p"))
            self.assertEqual(_vals(["--host"], ""), ["mybox"])
            self.assertEqual(_vals(["--garden"], ""), [completions.FILE_DIRECTIVE])
            self.assertEqual(_vals(["seed"], ""), [completions.FILE_DIRECTIVE])
            self.assertIn("binpkg,base", _vals(["init", "--mixins"], "binpkg,b"))
            self.assertIn("server", _vals(["init", "--preset"], ""))
            self.assertIn("mybox", _vals(["init", "--from"], ""))
            self.assertIn("doctor", _vals(["garden"], ""))
            self.assertIn("clone", _vals(["garden"], ""))
            self.assertIn("link", _vals(["garden"], ""))
            self.assertEqual(_vals(["garden", "link"], ""), [completions.FILE_DIRECTIVE])
            self.assertIn("--diff", _vals(["bloom"], "--d"))
            self.assertIn("zsh", _vals(["completions"], ""))
            self.assertIn("bash", _vals(["completions"], ""))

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
        cases = [
            (["bloom"], "bloom"),
            (["bloom", "kernel", "--dry-run", "--diff"], "bloom"),
            (["weave", "world", "--sync", "--yes"], "weave"),
            (["prune", "--dry-run"], "prune"),
            (["card", "--json"], "card"),
            (["status", "--json"], "status"),
            (["doctor", "--json", "--strict"], "doctor"),
            (["context", "--json", "--no-doctor", "--no-probe"], "context"),
            (["verify", "--weave", "--json"], "verify"),
            (["probe", "--json"], "probe"),
            (["update", "--no-bloom", "--dry-run"], "update"),
            (["garden", "status", "--hosts", "gentoo,mortis", "--json"], "garden"),
            (["garden", "doctor", "--strict", "--json"], "garden"),
            (["garden", "update", "--dry-run"], "garden"),
            (["garden", "clone", "https://example.com/my-blooms.git", "/tmp/my-blooms", "--no-link"], "garden"),
            (["garden", "link", "/tmp/my-blooms"], "garden"),
            (["diff", "etc"], "diff"),
            (["gather", "kernel", "--running"], "gather"),
            (["seal"], "seal"),
            (["crossdev", "--dry-run"], "crossdev"),
            (["seed", "/tmp/my-blooms", "--name", "my-blooms", "--no-link"], "seed"),
            (["init", "--host", "myvps", "--portable", "--preset", "custom-preset", "--from", "basebox", "--with-overlays", "--no-binpkg"], "init"),
            (["init", "--host", "livehost", "--probe", "--preset", "desktop"], "init"),
            (["deploy", "root@example.com", "--host", "edge", "--reinstall", "--no-pull-back", "--dry-run"], "deploy"),
            (["mix"], "mix"),
            (["mix", "show"], "mix"),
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
            (["mixins", "--tier", "core", "--pure"], "mixins"),
            (["lint", "--strict"], "lint"),
            (["completions", "zsh", "--name", "myos"], "completions"),
            (["completions", "bash", "--name", "myos"], "completions"),
            (["check"], "check"),
        ]
        for argv, expected_cmd in cases:
            ns = cli.parse_cli_args(parser, argv)
            self.assertEqual(ns.command, expected_cmd)
            self.assertTrue(callable(cli.resolve_handler(ns.handler)))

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
