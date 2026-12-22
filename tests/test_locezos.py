"""Stdlib unit tests for the LocezOS package (src/locezos)."""

from __future__ import annotations

import contextlib
import gzip
import io
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from locezos import cli, completions, config, deploy, doctor, draft as draft_lib, fleet, hardware, init_host, layers, mix, mix_ops, mix_tui, mixins, packages, plugins, portage, system
from locezos.context import Context


def _make_temp_repo(root: Path, *, repo_name: str = "locezos", with_mixins: bool = True) -> Path:
    if with_mixins:
        for name in ("binpkg", "base", "zram", "tools", "hardening", "tsshd", "containers", "desktop-plasma", "dev", "media", "gaming"):
            (root / "profiles" / "mixins" / name).mkdir(parents=True, exist_ok=True)
        (root / "profiles" / "mixins" / "hardening" / "services").write_text(
            "nftables-load.service\nfail2ban.service\n",
            encoding="utf-8",
        )
        h_etc = root / "profiles" / "mixins" / "hardening" / "etc"
        (h_etc / "ssh" / "sshd_config.d").mkdir(parents=True, exist_ok=True)
        (h_etc / "ssh" / "sshd_config.d" / "90-locezos-hardening.conf.tmpl").write_text(
            "# Hardening$sshd_port_line\nPasswordAuthentication no\n",
            encoding="utf-8",
        )
        (h_etc / "fail2ban" / "jail.d").mkdir(parents=True, exist_ok=True)
        (h_etc / "fail2ban" / "jail.d" / "10-sshd.local.tmpl").write_text(
            "[sshd]\nport = $ssh_port\n",
            encoding="utf-8",
        )
        (h_etc / "nftables.conf.tmpl").write_text(
            "tcp dport { $tcp_ports } accept$udp_block\n"
            "hook forward priority filter; policy $fwd_policy;$fwd_note\n",
            encoding="utf-8",
        )
        (root / "profiles" / "mixins" / "desktop-plasma" / "services").write_text(
            "NetworkManager.service\nsddm.service\n",
            encoding="utf-8",
        )
        (root / "profiles" / "mixins.toml").write_text(
            '[binpkg]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "Binpkgs"\n\n'
            '[base]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "Base"\n\n'
            '[zram]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "ZRAM"\n\n'
            '[tools]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "Tools"\n\n'
            '[hardening]\ntier = "core"\narches = ["amd64", "arm64"]\nservices = ["nftables-load.service", "fail2ban.service"]\nsummary = "Hardening"\n\n'
            '[tsshd]\ntier = "extra"\narches = ["amd64", "arm64"]\noverlays = ["locez"]\nopen_udp = ["61001-61999"]\nsummary = "tsshd"\n\n'
            '[containers]\ntier = "core"\narches = ["amd64", "arm64"]\nforward_policy = "accept"\nsummary = "Containers"\n\n'
            '[dev]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "Dev"\n\n'
            '[desktop-plasma]\ntier = "desktop"\narches = ["amd64", "arm64"]\nservices = ["NetworkManager.service", "sddm.service"]\nsummary = "Plasma"\n\n'
            '[media]\ntier = "desktop"\narches = ["amd64", "arm64"]\nsummary = "Media"\n\n'
            '[gaming]\ntier = "extra"\narches = ["amd64"]\noverlays = ["steam-overlay", "locez"]\nsummary = "Gaming"\n',
            encoding="utf-8",
        )
        (root / "profiles" / "hardware.toml").write_text(
            (config.REPO_ROOT / "profiles" / "hardware.toml").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
    else:
        (root / "profiles").mkdir(parents=True, exist_ok=True)
    (root / "profiles" / "repo_name").write_text(f"{repo_name}\n", encoding="utf-8")
    (root / "profiles" / "profiles.desc").write_text("# arch profile status\n", encoding="utf-8")
    (root / "hosts" / "common" / "etc").mkdir(parents=True, exist_ok=True)
    return root


class TestRenderHelpers(unittest.TestCase):
    def test_render_motd_default_brand(self) -> None:
        ctx = Context(config.REPO_ROOT, config.REPO_ROOT, prog="locezos", brand="LocezOS")
        motd = init_host.render_motd(ctx, "gentoo", "x86_64", "desktop")
        lines = motd.splitlines()
        self.assertEqual(len(lines), 4)
        self.assertEqual(len({len(line) for line in lines}), 1)
        self.assertIn("LocezOS · gentoo (x86_64)", motd)
        self.assertIn("kernels boot clean", motd)
        self.assertNotIn("Powered by LocezOS", motd)

    def test_render_motd_custom_alias(self) -> None:
        ctx = Context(config.REPO_ROOT, config.REPO_ROOT, prog="myos", brand="myos")
        motd = init_host.render_motd(ctx, "vps01", "x86_64", "server")
        lines = motd.splitlines()
        self.assertEqual(len(lines), 4)
        self.assertEqual(len({len(line) for line in lines}), 1)
        self.assertIn("myos · vps01 (x86_64)", motd)
        self.assertIn("Powered by LocezOS", motd)
        self.assertIn("uptime stay long", motd)

    def test_cross_module_etc_templates_and_host_toml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _make_temp_repo(Path(tmp))
            ctx = Context(repo, repo)
            prof = repo / "profiles" / "hosts" / "edge"
            host = repo / "hosts" / "edge"
            prof.mkdir(parents=True)
            host.mkdir(parents=True)
            (prof / "parent").write_text(
                "gentoo:default/linux/amd64/23.0/systemd\n../../mixins/hardening\n../../mixins/tsshd\n../../mixins/containers\n",
                encoding="utf-8",
            )
            (host / "host.toml").write_text("[network]\nssh_port = 2222\nopen_tcp_ports = [80, 443]\n", encoding="utf-8")

            spec = system.resolve_host(ctx, "edge")
            etc_map = system.collect_etc_map(spec)
            nft = system.read_etc_content(ctx, spec, etc_map[Path("nftables.conf")]).decode("utf-8")
            self.assertIn("tcp dport { 2222, 80, 443 } accept", nft)
            self.assertIn("udp dport 61001-61999 accept", nft)
            self.assertIn("hook forward priority filter; policy accept;", nft)
            sshd = system.read_etc_content(ctx, spec, etc_map[Path("ssh/sshd_config.d/90-locezos-hardening.conf")]).decode("utf-8")
            self.assertIn("Port 2222", sshd)
            f2b = system.read_etc_content(ctx, spec, etc_map[Path("fail2ban/jail.d/10-sshd.local")]).decode("utf-8")
            self.assertIn("port = 2222", f2b)

            # Static host file cleanly overrides mixin .tmpl
            (host / "etc").mkdir(parents=True)
            (host / "etc" / "nftables.conf").write_text("# custom static\n", encoding="utf-8")
            etc_map2 = system.collect_etc_map(spec)
            self.assertEqual(system.read_etc_content(ctx, spec, etc_map2[Path("nftables.conf")]), b"# custom static\n")


class TestDeployAndScripts(unittest.TestCase):
    def test_ssh_target_parsing(self) -> None:
        self.assertEqual(deploy.ssh_target_user("root@oblivionis.locez.me"), "root")
        self.assertEqual(deploy.ssh_target_host("root@oblivionis.locez.me"), "oblivionis.locez.me")
        self.assertEqual(deploy.ssh_target_user("locez@mortis"), "locez")
        self.assertEqual(deploy.ssh_target_host("locez@mortis"), "mortis")
        self.assertEqual(deploy.ssh_target_user("bare.example.com"), "root")
        self.assertEqual(deploy.ssh_target_host("bare.example.com"), "bare.example.com")

    def test_ssh_opts_modes(self) -> None:
        base = deploy.ssh_opts(22)
        self.assertIn("BatchMode=yes", base)
        self.assertIn("ServerAliveInterval=30", base)
        self.assertIn("ServerAliveCountMax=6", base)
        self.assertNotIn("-t", base)
        self.assertNotIn("StrictHostKeyChecking=accept-new", base)

        acc = deploy.ssh_opts(2222, accept_new=True)
        self.assertIn("2222", acc)
        self.assertIn("StrictHostKeyChecking=accept-new", acc)

        eph = deploy.ssh_opts(22, accept_new=True, ephemeral=True)
        self.assertIn("UserKnownHostsFile=/dev/null", eph)
        self.assertIn("StrictHostKeyChecking=no", eph)
        self.assertNotIn("StrictHostKeyChecking=accept-new", eph)

        tty = deploy.ssh_opts(22, tty=True)
        self.assertIn("-t", tty)
        self.assertNotIn("BatchMode=yes", tty)

    def test_all_remote_scripts_pass_sh_syntax_check(self) -> None:
        scripts = sorted(config.SCRIPTS_DIR.glob("*.sh"))
        self.assertGreaterEqual(len(scripts), 5)
        for script in scripts:
            subprocess.run(["sh", "-n", str(script)], check=True)


class TestInitAndSeed(unittest.TestCase):
    def _run_init(self, ctx: Context, argv: list[str]) -> None:
        parser = cli.build_parser()
        args = parser.parse_args(["init", *argv])
        buf = io.StringIO()
        default_hw = hardware.HardwareProfile(
            arch="amd64",
            cpu_threads=4,
            cpu_vendor="AuthenticAMD",
            cpu_flags_line='CPU_FLAGS_X86="aes avx2"',
            x86_64_v3=True,
            ram_gib=16.0,
            is_vm=True,
            is_container=False,
            gpu_vendors=(),
            video_cards=(),
            has_battery=False,
            has_bluetooth=False,
            has_wifi=False,
            is_efi=True,
        )
        with (
            mock.patch.object(hardware, "probe_hardware", return_value=default_hw),
            mock.patch.object(system, "detect_cpu_flags", return_value='CPU_FLAGS_X86="aes avx2"'),
            mock.patch.object(system, "detect_x86_64_v3", return_value=True),
            mock.patch("os.cpu_count", return_value=4),
            contextlib.redirect_stdout(buf),
            contextlib.redirect_stderr(buf),
        ):
            init_host.cmd_init(ctx, args)

    def test_init_server_preset_inherits_hardening_and_writes_only_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _make_temp_repo(Path(tmp))
            ctx = Context(repo, repo)
            self._run_init(ctx, ["testvps", "--preset", "server", "--arch", "amd64", "--v3", "--ssh-port", "2222"])

            prof_dir = repo / "profiles" / "hosts" / "testvps"
            host_dir = repo / "hosts" / "testvps"
            self.assertIn("../../mixins/binpkg", (prof_dir / "parent").read_text())
            self.assertIn("../../mixins/hardening", (prof_dir / "parent").read_text())
            self.assertIn("hosts/testvps", (repo / "profiles" / "profiles.desc").read_text())

            make_conf = (host_dir / "make.conf").read_text()
            self.assertIn('COMMON_FLAGS="-march=x86-64-v3 -O2 -pipe"', make_conf)
            self.assertIn("--jobs ", make_conf)
            self.assertIn("x86-64-v3", (host_dir / "binrepos.conf" / "gentoobinhost.conf").read_text())
            self.assertIn("github.com/gentoo-mirror/gentoo.git", (host_dir / "repos.conf" / "gentoo.conf").read_text())

            # Custom SSH port writes compact host.toml instead of duplicating 3 hardening files;
            # bloom renders sshd, fail2ban & nftables dynamically from hardening/etc/*.tmpl + tsshd mixin!
            self.assertIn("ssh_port = 2222", (host_dir / "host.toml").read_text())
            self.assertFalse((host_dir / "etc" / "nftables.conf").exists())
            self.assertFalse((host_dir / "etc" / "systemd").exists())
            self.assertTrue((host_dir / "package.accept_keywords" / "00-overlays").is_file())

            spec = system.resolve_host(ctx, "testvps")
            etc_map = system.collect_etc_map(spec)
            self.assertIn("Port 2222", system.read_etc_content(ctx, spec, etc_map[Path("ssh/sshd_config.d/90-locezos-hardening.conf")]).decode("utf-8"))
            self.assertIn("port = 2222", system.read_etc_content(ctx, spec, etc_map[Path("fail2ban/jail.d/10-sshd.local")]).decode("utf-8"))
            self.assertIn("udp dport 61001-61999 accept", system.read_etc_content(ctx, spec, etc_map[Path("nftables.conf")]).decode("utf-8"))

            svcs = dict(system.collect_service_entries(spec, "services"))
            self.assertIn("fail2ban.service", svcs)
            self.assertIn("nftables-load.service", svcs)
            self.assertIn("sshd.service", svcs)

    def test_init_no_binpkg_arm64_and_force_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _make_temp_repo(Path(tmp))
            ctx = Context(repo, repo)
            self._run_init(ctx, ["armbox", "--preset", "minimal", "--arch", "arm64"])
            self.assertTrue((repo / "hosts" / "armbox" / "binrepos.conf").is_dir())
            # Pure ::gentoo minimal preset does not write unnecessary */*::locez keyword wildcard
            self.assertFalse((repo / "hosts" / "armbox" / "package.accept_keywords" / "00-overlays").exists())

            with self.assertRaises(SystemExit) as ctx_err:
                self._run_init(ctx, ["armbox", "--preset", "minimal", "--arch", "arm64"])
            self.assertEqual(ctx_err.exception.code, 1)

            self._run_init(ctx, ["armbox", "--preset", "minimal", "--arch", "arm64", "--no-binpkg", "--force"])
            self.assertFalse((repo / "hosts" / "armbox" / "binrepos.conf").exists())
            self.assertIn('COMMON_FLAGS="-mcpu=native -O2 -pipe"', (repo / "hosts" / "armbox" / "make.conf").read_text())
            self.assertIn("gentoo:default/linux/arm64/23.0/systemd", (repo / "profiles" / "hosts" / "armbox" / "parent").read_text())

    def test_seed_custom_mixins_and_arch_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            framework = _make_temp_repo(base / "locezos")
            garden_dir = base / "myos-blooms"
            cfg_file = base / "garden.cfg"

            parser = cli.build_parser()
            seed_args = parser.parse_args(["seed", str(garden_dir)])
            seed_ctx = Context(framework, framework, prog="myos", brand="myos")
            buf = io.StringIO()
            with (
                mock.patch.object(config, "GARDEN_CONFIG_PATHS", (cfg_file,)),
                contextlib.redirect_stdout(buf),
                contextlib.redirect_stderr(buf),
            ):
                init_host.cmd_seed(seed_ctx, seed_args)

            self.assertEqual((garden_dir / "profiles" / "repo_name").read_text().strip(), "myos-blooms")
            self.assertIn("masters = gentoo locezos", (garden_dir / "metadata" / "layout.conf").read_text())
            self.assertIn("[myos-blooms]", (garden_dir / "hosts" / "common" / "repos.conf" / "myos-blooms.conf").read_text())
            self.assertIn("myos --garden", (garden_dir / "Makefile").read_text())
            self.assertTrue((garden_dir / "plugins").is_dir())
            self.assertEqual(cfg_file.read_text().strip(), str(garden_dir.resolve()))
            self.assertTrue((garden_dir / ".git").is_dir())

            # Refuse overwrite without --force and reject reserved repo name
            with (
                mock.patch.object(config, "GARDEN_CONFIG_PATHS", (cfg_file,)),
                contextlib.redirect_stdout(buf),
                contextlib.redirect_stderr(buf),
            ):
                with self.assertRaises(SystemExit):
                    init_host.cmd_seed(seed_ctx, seed_args)
                bad_args = parser.parse_args(["seed", str(base / "other"), "--name", "locezos"])
                with self.assertRaises(SystemExit):
                    init_host.cmd_seed(seed_ctx, bad_args)

            # Custom garden mixin + upstream mixin override + first-class etc inheritance
            (garden_dir / "profiles" / "mixins" / "homelab" / "etc").mkdir(parents=True)
            (garden_dir / "profiles" / "mixins" / "homelab" / "etc" / "homelab.conf").write_text("ok=1\n", encoding="utf-8")
            (garden_dir / "profiles" / "mixins" / "tools").mkdir()

            garden_ctx = Context(framework, garden_dir, prog="myos", brand="myos")
            self._run_init(garden_ctx, ["myvps", "--mixins", "binpkg,base,hardening,tools,homelab", "--arch", "amd64"])

            parent_lines = (garden_dir / "profiles" / "hosts" / "myvps" / "parent").read_text().splitlines()
            self.assertIn("locezos:mixins/binpkg", parent_lines)
            self.assertIn("locezos:mixins/hardening", parent_lines)
            self.assertIn("../../mixins/tools", parent_lines)
            self.assertIn("../../mixins/homelab", parent_lines)

            # Verify 4-layer /etc merging pulls both upstream hardening/etc and garden homelab/etc!
            spec = system.resolve_host(garden_ctx, "myvps")
            etc_map = system.collect_etc_map(spec)
            self.assertIn(Path("ssh/sshd_config.d/90-locezos-hardening.conf"), etc_map)
            self.assertIn(Path("homelab.conf"), etc_map)

            # Reject amd64-only mixin on arm64
            with self.assertRaises(SystemExit) as ctx_err:
                self._run_init(garden_ctx, ["armgamer", "--mixins", "binpkg,base,gaming", "--arch", "arm64"])
            self.assertEqual(ctx_err.exception.code, 1)


class TestGardenAndPlugins(unittest.TestCase):
    def test_resolve_garden_priority_and_repos(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            framework = _make_temp_repo(base / "locezos")
            garden = _make_temp_repo(base / "locezos-blooms", repo_name="locezos-blooms", with_mixins=False)
            other = _make_temp_repo(base / "other-garden", repo_name="other-garden", with_mixins=False)
            cfg_file = base / "garden.cfg"
            cfg_file.write_text(f"# personal garden\n{garden}\n", encoding="utf-8")

            with mock.patch.dict("os.environ", {}, clear=False):
                os.environ.pop("LOCEZOS_GARDEN", None)
                self.assertEqual(config.resolve_garden_root(other, framework_root=framework, config_paths=(cfg_file,)), other.resolve())

                with mock.patch.dict("os.environ", {"LOCEZOS_GARDEN": str(other)}):
                    self.assertEqual(config.resolve_garden_root(framework_root=framework, config_paths=(cfg_file,)), other.resolve())

                with mock.patch("pathlib.Path.cwd", return_value=framework):
                    self.assertEqual(config.resolve_garden_root(framework_root=framework, config_paths=(cfg_file,)), garden.resolve())

                with mock.patch("pathlib.Path.cwd", return_value=other / "hosts"):
                    self.assertEqual(config.resolve_garden_root(framework_root=framework, config_paths=(cfg_file,)), other.resolve())

                ctx = Context(framework, garden)
                self.assertTrue(ctx.is_split_garden)
                self.assertEqual(ctx.garden_repo_name, "locezos-blooms")
                self.assertEqual(ctx.garden_repo_dst, Path("/var/db/repos/locezos-blooms"))
                self.assertEqual([r[0] for r in portage.managed_repos(ctx)], ["locezos", "locezos-blooms"])
                self.assertEqual(ctx.rel_display(garden / "hosts" / "gentoo"), "hosts/gentoo")
                self.assertEqual(ctx.rel_display(framework / "hosts" / "common"), "hosts/common")

                cfg_file.unlink()
                with mock.patch("pathlib.Path.cwd", return_value=base):
                    self.assertEqual(config.resolve_garden_root(framework_root=framework, config_paths=(cfg_file,)), framework.resolve())

    def test_garden_plugin_discovery_and_execution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            framework = _make_temp_repo(base / "locezos")
            garden = _make_temp_repo(base / "my-garden", repo_name="my-garden", with_mixins=False)
            pdir = garden / "plugins"
            pdir.mkdir()
            out_file = base / "plugin.out"
            plug = pdir / "hello"
            plug.write_text(f'#!/bin/sh\nprintf "%s|%s|%s" "$LOCEZOS_HOST" "$LOCEZOS_GARDEN" "$1" > {out_file}\n', encoding="utf-8")
            plug.chmod(0o755)

            ctx = Context(framework, garden)
            found = plugins.find_plugin(ctx, "hello")
            self.assertEqual(found, plug)
            rc = plugins.run_plugin(ctx, "mortis", plug, ["--flag"])
            self.assertEqual(rc, 0)
            self.assertEqual(out_file.read_text(), f"mortis|{garden}|--flag")


class TestMixinsAndLint(unittest.TestCase):
    def test_lint_catches_profile_syntax_and_hygiene_issues(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _make_temp_repo(Path(tmp))
            ctx = Context(repo, repo)
            self.assertEqual(mixins.lint_repo(ctx, repo, is_upstream=True), [])

            bad = repo / "profiles" / "mixins" / "base"
            (bad / "package.use").write_text("*/* foo\napp-misc/foo VIDEO_CARDS: amdgpu\n", encoding="utf-8")
            (bad / "package.accept_keywords").write_text("app-misc/foo ~amd64\n", encoding="utf-8")
            (bad / "packages").write_text("sys-apps/z\napp-misc/a\napp-misc/a\n", encoding="utf-8")
            (bad / "make.defaults").write_text('*/* CPU_FLAGS_X86="aes"\n', encoding="utf-8")
            (bad / "parent").write_text("../../mixins/nonexistent\n", encoding="utf-8")

            issues = mixins.lint_repo(ctx, repo, is_upstream=True)
            msgs = "\n".join(f"{sev}:{msg}" for sev, _, msg in issues)
            self.assertIn("ERROR:Portage profiles forbid '*/*' wildcards", msgs)
            self.assertIn("ERROR:Portage profile package.use forbids 'USE_EXPAND:'", msgs)
            self.assertIn("ERROR:duplicate package atom: app-misc/a", msgs)
            self.assertIn("WARN:package list is not alphabetically sorted", msgs)
            self.assertIn("WARN:add a '#' comment explaining why these keywords are required", msgs)
            self.assertIn("ERROR:invalid make.defaults assignment", msgs)
            self.assertIn("ERROR:referenced local mixin does not exist", msgs)

    def test_real_upstream_repo_passes_lint_strictly(self) -> None:
        import json
        import tomllib
        import xml.etree.ElementTree as ET

        ctx = Context(config.REPO_ROOT, config.REPO_ROOT)
        self.assertEqual(mixins.lint_repo(ctx, config.REPO_ROOT, is_upstream=True), [])
        tomllib.loads((config.REPO_ROOT / "hosts" / "common" / "etc" / "locezos" / "starship.toml").read_text(encoding="utf-8"))
        json.loads((config.REPO_ROOT / "hosts" / "common" / "etc" / "locezos" / "fastfetch.jsonc").read_text(encoding="utf-8"))
        ET.fromstring((config.REPO_ROOT / "profiles" / "mixins" / "desktop-plasma" / "etc" / "fonts" / "local.conf").read_text(encoding="utf-8"))
        if shutil.which("fish"):
            subprocess.run(
                ["fish", "-n", str(config.REPO_ROOT / "hosts" / "common" / "etc" / "fish" / "conf.d" / "60-locezos-shell.fish")],
                check=True,
            )

    def test_fish_completions_in_sync_with_cli(self) -> None:
        expected = completions.render_fish_completions(cli.build_parser(prog="locezos", brand="LocezOS"), "locezos")
        actual_path = config.REPO_ROOT / "hosts" / "common" / "etc" / "fish" / "completions" / "locezos.fish"
        actual = actual_path.read_text(encoding="utf-8")
        self.assertEqual(actual, expected, "Fish completions are out of sync with cli.py — run 'make completions'")
        for helper in ("__locezos_mix_add", "__locezos_mix_rm", "__locezos_mix_pick", "__locezos_mix_overlay_add"):
            self.assertIn(f"function {helper}", actual)
        if shutil.which("fish"):
            subprocess.run(["fish", "-n", str(config.TEMPLATES_DIR / "completions" / "helpers.fish")], check=True)
            subprocess.run(["fish", "-n", str(actual_path)], check=True)

    def test_architecture_acyclic_imports_and_no_cross_module_privates(self) -> None:
        import ast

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

        # Topological DFS cycle check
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


class TestKernelAndLayers(unittest.TestCase):
    def test_kernel_states(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            host_dir = base / "host"
            linux_dir = base / "usr_src_linux"
            dotconfig = linux_dir / ".config"
            proc_gz = base / "config.gz"
            ctx = Context(base, base, kernel_link=linux_dir, kernel_dotconfig=dotconfig, proc_config_gz=proc_gz)
            spec = system.HostSpec("h", host_dir, base / "prof", ())

            self.assertEqual(layers.inspect_kernel(ctx, spec).state, "NONE")

            repo_cfg = host_dir / "kernel" / "config"
            repo_cfg.parent.mkdir(parents=True)
            repo_cfg.write_text("CONFIG_FOO=y\n", encoding="utf-8")
            self.assertEqual(layers.inspect_kernel(ctx, spec).state, "NO_LIVE")

            linux_dir.mkdir()
            self.assertEqual(layers.inspect_kernel(ctx, spec).state, "SEED")

            dotconfig.write_text("CONFIG_FOO=y\n", encoding="utf-8")
            ks = layers.inspect_kernel(ctx, spec)
            self.assertEqual((ks.state, ks.live_src), ("OK", str(dotconfig)))

            dotconfig.write_text("CONFIG_FOO=n\n", encoding="utf-8")
            self.assertEqual(layers.inspect_kernel(ctx, spec).state, "DIFF")

            dotconfig.unlink()
            linux_dir.rmdir()
            with gzip.open(proc_gz, "wt", encoding="utf-8") as fh:
                fh.write("CONFIG_FOO=y\n")
            ks = layers.inspect_kernel(ctx, spec)
            self.assertEqual((ks.state, ks.live_src), ("OK", str(proc_gz)))

    def test_four_layer_etc_and_service_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fw = _make_temp_repo(base / "locezos")
            garden = _make_temp_repo(base / "garden", repo_name="garden", with_mixins=False)
            (fw / "hosts" / "common" / "etc" / "a.conf").write_text("fw\n", encoding="utf-8")
            (fw / "hosts" / "common" / "etc" / "b.conf").write_text("fw\n", encoding="utf-8")
            (fw / "profiles" / "mixins" / "base" / "etc").mkdir(parents=True)
            (fw / "profiles" / "mixins" / "base" / "etc" / "a.conf").write_text("mixin\n", encoding="utf-8")
            (garden / "hosts" / "common" / "etc" / "b.conf").write_text("garden\n", encoding="utf-8")

            (garden / "profiles" / "hosts" / "h").mkdir(parents=True)
            (garden / "profiles" / "hosts" / "h" / "parent").write_text("locezos:mixins/base\nlocezos:mixins/hardening\n", encoding="utf-8")
            (garden / "hosts" / "h" / "etc").mkdir(parents=True)
            (garden / "hosts" / "h" / "etc" / "b.conf").write_text("host\n", encoding="utf-8")
            (garden / "hosts" / "h" / "services").write_text("sshd.service\n-fail2ban.service\n", encoding="utf-8")

            ctx = Context(fw, garden)
            spec = system.resolve_host(ctx, "h")
            etc_map = system.collect_etc_map(spec)
            self.assertEqual(etc_map[Path("a.conf")].read_text(), "mixin\n")
            self.assertEqual(etc_map[Path("b.conf")].read_text(), "host\n")
            self.assertIn(Path("ssh/sshd_config.d/90-locezos-hardening.conf"), etc_map)

            svcs = dict(system.collect_service_entries(spec, "services"))
            self.assertEqual(svcs["nftables-load.service"], False)
            self.assertEqual(svcs["fail2ban.service"], True)  # host '-fail2ban.service' overrode hardening mixin!
            self.assertEqual(svcs["sshd.service"], False)

    def test_detect_cpu_flags_strips_atom_prefix(self) -> None:
        cp = mock.Mock(stdout="*/* CPU_FLAGS_X86: aes avx avx2\n")
        with mock.patch("shutil.which", return_value="/usr/bin/cpuid2cpuflags"), mock.patch.object(system, "run", return_value=cp):
            self.assertEqual(system.detect_cpu_flags(True), 'CPU_FLAGS_X86="aes avx avx2"')
        cp_plain = mock.Mock(stdout="CPU_FLAGS_ARM: neon sha1\n")
        with mock.patch("shutil.which", return_value="/usr/bin/cpuid2cpuflags"), mock.patch.object(system, "run", return_value=cp_plain):
            self.assertEqual(system.detect_cpu_flags(True), 'CPU_FLAGS_ARM="neon sha1"')

    def test_plan_etc_hooks_ordering_and_validation_guard(self) -> None:
        hooks = layers.plan_etc_hooks([
            Path("nftables.conf"),
            Path("sysctl.d/90-locezos-tuning.conf"),
            Path("systemd/system/nftables-load.service.d/10-etc-conf.conf"),
            Path("ssh/sshd_config.d/90-locezos-hardening.conf"),
            Path("fail2ban/jail.d/10-sshd.local"),
            Path("udev/rules.d/99-test.rules"),
            Path("locale.gen"),
            Path("systemd/journald.conf.d/90-locezos.conf"),
            Path("fonts/local.conf"),
            Path("motd"),
        ])
        names = [h.name for h in hooks]
        self.assertEqual(names[0], "systemd-reload")
        self.assertEqual(names, ["systemd-reload", "sysctl", "udev", "locale-gen", "sshd", "nftables", "fail2ban", "journald", "fontconfig"])
        self.assertEqual(layers.plan_etc_hooks([Path("motd"), Path("fish/conf.d/60-locezos-shell.fish")]), [])

        # Validation failure must block reload command
        sshd_hook = next(h for h in hooks if h.name == "sshd")
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kw: object) -> mock.Mock:
            calls.append(cmd)
            return mock.Mock(returncode=1, stdout="", stderr="bad sshd_config")

        buf = io.StringIO()
        with (
            mock.patch("shutil.which", return_value="/usr/sbin/sshd"),
            mock.patch.object(layers, "batch_systemd_query", return_value={"sshd.service": ("enabled", True, False)}),
            mock.patch.object(system, "run", side_effect=fake_run),
            contextlib.redirect_stdout(buf),
        ):
            layers.run_etc_hooks([sshd_hook])
        self.assertEqual(calls, [["sshd", "-t"]])
        self.assertIn("Validation failed", buf.getvalue())

    def test_parse_systemctl_show_batch(self) -> None:
        sample = (
            "LoadState=loaded\nActiveState=active\nUnitFileState=enabled\n\n"
            "LoadState=loaded\nActiveState=failed\nUnitFileState=enabled\n\n"
            "LoadState=loaded\nActiveState=inactive\nUnitFileState=disabled\n\n"
            "LoadState=not-found\nActiveState=inactive\nUnitFileState=\n"
        )
        parsed = layers._parse_systemctl_show(
            sample,
            ["sshd.service", "fail2ban.service", "systemd-networkd.service", "missing.service"],
        )
        self.assertEqual(parsed["sshd.service"], ("enabled", True, False))
        self.assertEqual(parsed["fail2ban.service"], ("enabled", False, True))
        self.assertEqual(parsed["systemd-networkd.service"], ("disabled", False, False))
        self.assertEqual(parsed["missing.service"], ("not-found", False, False))

    def test_zero_fork_plan_dir_sync_priority_and_excludes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_hi = base / "hi"
            src_lo = base / "lo"
            dst = base / "dst"
            for d in (src_hi, src_lo, dst):
                d.mkdir()
            (src_hi / "a.conf").write_text("hi\n", encoding="utf-8")
            (src_lo / "a.conf").write_text("lo\n", encoding="utf-8")
            (src_lo / "b.conf").write_text("same\n", encoding="utf-8")
            (src_lo / "etc").mkdir()
            (src_lo / "etc" / "ignored.conf").write_text("x\n", encoding="utf-8")

            (dst / "a.conf").write_text("old\n", encoding="utf-8")
            (dst / "b.conf").write_text("same\n", encoding="utf-8")
            (dst / "stale.conf").write_text("bye\n", encoding="utf-8")
            (dst / "cross-aarch64").write_text("keep\n", encoding="utf-8")

            changes = portage._plan_dir_sync(
                "repos", [src_hi, src_lo], dst, excludes=("etc/", "cross-*"),
            )
            self.assertEqual(changes, ["repos: [DELETE] stale.conf", "repos: [UPDATE] a.conf"])

    def test_parser_all_subcommands(self) -> None:
        parser = cli.build_parser()
        cases = [
            (["bloom"], "bloom"),
            (["bloom", "kernel", "--dry-run"], "bloom"),
            (["weave", "world", "--sync", "--yes"], "weave"),
            (["prune", "--dry-run"], "prune"),
            (["card"], "card"),
            (["card", "--json"], "card"),
            (["status"], "status"),
            (["status", "--json"], "status"),
            (["doctor", "--json", "--strict"], "doctor"),
            (["probe", "--json"], "probe"),
            (["update", "--no-bloom", "--dry-run"], "update"),
            (["garden", "status", "--hosts", "gentoo,mortis", "--json"], "garden"),
            (["garden", "update", "--dry-run"], "garden"),
            (["diff", "etc"], "diff"),
            (["gather", "kernel", "--running"], "gather"),
            (["seal"], "seal"),
            (["crossdev", "--dry-run"], "crossdev"),
            (["seed", "/tmp/my-blooms", "--name", "my-blooms", "--no-link"], "seed"),
            (["init", "myvps", "--preset", "server", "--no-binpkg", "--no-probe"], "init"),
            (["deploy", "root@example.com", "--reinstall", "--no-pull-back", "--dry-run"], "deploy"),
            (["mix"], "mix"),
            (["mix", "show"], "mix"),
            (["mix", "add", "tools", "app-misc/mc", "--with-overlays", "-a", "-y"], "mix"),
            (["mix", "rm", "tools", "net-misc/telnet-bsd", "-a"], "mix"),
            (["mix", "pick", "gaming", "gamescope", "--with-overlays", "-a"], "mix"),
            (["mix", "use", "media-video/mpv", "vaapi", "-dvd", "-a"], "mix"),
            (["mix", "use", "media-video/mpv", "--rm"], "mix"),
            (["mix", "service", "enable", "docker", "-a"], "mix"),
            (["mix", "service", "disable", "sshd", "--user"], "mix"),
            (["mix", "adopt", "--all", "-a"], "mix"),
            (["mix", "inspect", "gaming"], "mix"),
            (["mix", "ui", "--with-overlays", "-a", "-y"], "mix"),
            (["mix", "ui", "gaming"], "mix"),
            (["mix", "ui", "overlays"], "mix"),
            (["mix", "search", "fastfetch", "--pick", "-a"], "mix"),
            (["mix", "overlay", "add", "guru", "-a"], "mix"),
            (["mix", "overlay", "add", "custom", "https://example.com/ov.git", "--all-keywords"], "mix"),
            (["mix", "overlay", "rm", "guru", "-a"], "mix"),
            (["mixins", "--tier", "core", "--pure"], "mixins"),
            (["lint", "--strict"], "lint"),
            (["completions", "fish", "--name", "myos"], "completions"),
            (["check"], "check"),
        ]
        for argv, expected_cmd in cases:
            ns = cli.parse_cli_args(parser, argv)
            self.assertEqual(ns.command, expected_cmd)
            self.assertTrue(callable(ns.func))


class TestMixCommand(unittest.TestCase):
    def _make_host_ctx(self, base: Path, host: str = "mybox", *, arch: str = "amd64", split: bool = False) -> Context:
        fw = _make_temp_repo(base / "locezos")
        (fw / "profiles" / "mixins" / "tools" / "packages").write_text(
            "app-misc/mc\nnet-misc/telnet-bsd\n",
            encoding="utf-8",
        )
        (fw / "profiles" / "mixins" / "gaming" / "packages").write_text(
            "app-i18n/librime\napp-i18n/librime-lua\ngames-action/minecraft-launcher\ngui-wm/gamescope\n",
            encoding="utf-8",
        )
        (fw / "profiles" / "mixins" / "gaming" / "package.use").write_text(
            "games-action/minecraft-launcher bwrap\ngui-wm/gamescope pipewire\n",
            encoding="utf-8",
        )
        (fw / "profiles" / "mixins" / "gaming" / "package.accept_keywords").write_text(
            "# Gaming unstable\n"
            "app-i18n/librime ~amd64\n"
            "app-i18n/librime-lua ~amd64\n"
            ">=gui-wm/gamescope-3.17 ~amd64\n"
            "gui-wm/gamescope ~amd64\n",
            encoding="utf-8",
        )
        garden = _make_temp_repo(base / "my-blooms", repo_name="my-blooms", with_mixins=False) if split else fw
        ctx = Context(fw, garden)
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
        return ctx

    def _run_mix(self, ctx: Context, host: str, argv: list[str]) -> str:
        parser = cli.build_parser()
        args = cli.parse_cli_args(parser, ["--host", host, "mix", *argv])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            mix.cmd_mix(ctx, args)
        return buf.getvalue()

    def test_mix_add_rm_mixin_and_arch_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = self._make_host_ctx(Path(tmp), "armbox", arch="arm64", split=True)
            self._run_mix(ctx, "armbox", ["add", "dev"])
            parent = (ctx.garden_root / "profiles" / "hosts" / "armbox" / "parent").read_text(encoding="utf-8")
            self.assertIn("locezos:mixins/dev", parent)

            # Idempotent second add
            out = self._run_mix(ctx, "armbox", ["add", "dev"])
            self.assertIn("already active", out)

            # Arch guard rejects amd64-only gaming on arm64 host
            with self.assertRaises(SystemExit) as err:
                self._run_mix(ctx, "armbox", ["add", "gaming"])
            self.assertEqual(err.exception.code, 1)

            self._run_mix(ctx, "armbox", ["rm", "dev"])
            parent_after = (ctx.garden_root / "profiles" / "hosts" / "armbox" / "parent").read_text(encoding="utf-8")
            self.assertNotIn("locezos:mixins/dev", parent_after)

    def test_mix_packages_exclusions_and_single_overlay_keyword(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = self._make_host_ctx(Path(tmp), "mybox", arch="amd64")
            pkgs_path = ctx.garden_root / "profiles" / "hosts" / "mybox" / "packages"
            ov_kw_path = ctx.garden_root / "hosts" / "mybox" / "package.accept_keywords" / "00-overlays"

            # Adding an inherited package is a clean no-op
            out_inh = self._run_mix(ctx, "mybox", ["add", "app-misc/mc"])
            self.assertIn("already inherited", out_inh)
            self.assertFalse(pkgs_path.exists())

            # Add host package + exclude inherited package + add single-package overlay atom
            self._run_mix(ctx, "mybox", ["add", "app-misc/fastfetch", "app-misc/coolpkg::guru"])
            self._run_mix(ctx, "mybox", ["rm", "net-misc/telnet-bsd"])

            pkgs_text = pkgs_path.read_text(encoding="utf-8")
            self.assertIn("app-misc/fastfetch", pkgs_text)
            self.assertIn("app-misc/coolpkg", pkgs_text)
            self.assertNotIn("::guru", pkgs_text)
            self.assertIn("-net-misc/telnet-bsd", pkgs_text)

            # Single-package keyword unlocked, NOT wildcard */*::guru
            kw_text = ov_kw_path.read_text(encoding="utf-8")
            self.assertIn("app-misc/coolpkg::guru ~amd64", kw_text)
            self.assertNotIn("*/*::guru", kw_text)
            self.assertEqual(mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False), [])

            # Restoring excluded inherited package removes '-net-misc/telnet-bsd' cleanly
            self._run_mix(ctx, "mybox", ["add", "net-misc/telnet-bsd"])
            restored_text = pkgs_path.read_text(encoding="utf-8")
            self.assertNotIn("net-misc/telnet-bsd", restored_text)

            # Removing overlay package also cleans its single-package keyword entry
            self._run_mix(ctx, "mybox", ["rm", "app-misc/coolpkg"])
            self.assertFalse(ov_kw_path.exists())
            self.assertNotIn("app-misc/coolpkg", pkgs_path.read_text(encoding="utf-8"))

            # Show output smoke test
            show_out = self._run_mix(ctx, "mybox", ["show"])
            self.assertIn("app-misc/fastfetch", show_out)
            self.assertIn("tools", show_out)

    def test_mix_pick_short_name_and_exact_atom_rules(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = self._make_host_ctx(Path(tmp), "mybox", arch="amd64")
            self._run_mix(ctx, "mybox", ["pick", "gaming", "gamescope", "librime"])

            prof = ctx.garden_root / "profiles" / "hosts" / "mybox"
            pkgs = (prof / "packages").read_text(encoding="utf-8")
            self.assertIn("gui-wm/gamescope", pkgs)
            self.assertIn("app-i18n/librime", pkgs)
            self.assertNotIn("librime-lua", pkgs)

            puse = (prof / "package.use").read_text(encoding="utf-8")
            self.assertIn("gui-wm/gamescope pipewire", puse)
            self.assertNotIn("minecraft-launcher", puse)

            pkw = (prof / "package.accept_keywords").read_text(encoding="utf-8")
            self.assertIn("# Picked from mixin 'gaming'", pkw)
            self.assertIn("gui-wm/gamescope ~amd64", pkw)
            self.assertIn(">=gui-wm/gamescope-3.17 ~amd64", pkw)
            self.assertIn("app-i18n/librime ~amd64", pkw)
            self.assertNotIn("app-i18n/librime-lua", pkw)
            self.assertEqual(mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False), [])

    def test_mix_overlay_xml_lookup_add_and_rm(self) -> None:
        sample_xml = (
            "<repositories>"
            "<repo><name>guru</name>"
            '<source type="mercurial">https://hg.example.org/guru</source>'
            '<source type="git">https://github.com/gentoo-mirror/guru.git</source>'
            "</repo>"
            "</repositories>"
        )
        self.assertEqual(
            mix_ops.parse_overlay_xml(sample_xml, "guru"),
            ("git", "https://github.com/gentoo-mirror/guru.git"),
        )
        self.assertIsNone(mix_ops.parse_overlay_xml(sample_xml, "missing"))

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / "repositories.xml"
            cache.write_text(sample_xml, encoding="utf-8")
            self.assertEqual(
                mix_ops.lookup_gentoo_overlay("guru", cache_path=cache),
                ("git", "https://github.com/gentoo-mirror/guru.git"),
            )

            ctx = self._make_host_ctx(base, "mybox", arch="amd64")
            with mock.patch.object(mix_ops, "lookup_gentoo_overlay", return_value=("git", "https://github.com/gentoo-mirror/guru.git")):
                self._run_mix(ctx, "mybox", ["overlay", "add", "guru"])
            guru_conf = ctx.garden_root / "hosts" / "mybox" / "repos.conf" / "guru.conf"
            self.assertTrue(guru_conf.is_file())
            self.assertIn("[guru]", guru_conf.read_text(encoding="utf-8"))
            self.assertFalse((ctx.garden_root / "hosts" / "mybox" / "package.accept_keywords" / "00-overlays").exists())

            # --all-keywords unlocks */*::<name> and overlay rm respects overlay name boundaries
            self._run_mix(ctx, "mybox", ["overlay", "add", "custom", "https://example.com/custom.git", "--all-keywords"])
            self._run_mix(ctx, "mybox", ["add", "app-misc/bar::custom2"])
            ov_kw = ctx.garden_root / "hosts" / "mybox" / "package.accept_keywords" / "00-overlays"
            self.assertIn("*/*::custom ~amd64", ov_kw.read_text(encoding="utf-8"))
            self.assertIn("app-misc/bar::custom2 ~amd64", ov_kw.read_text(encoding="utf-8"))

            self._run_mix(ctx, "mybox", ["overlay", "rm", "custom"])
            self.assertFalse((ctx.garden_root / "hosts" / "mybox" / "repos.conf" / "custom.conf").exists())
            kw_after = ov_kw.read_text(encoding="utf-8")
            self.assertNotIn("::custom ~amd64", kw_after)
            self.assertIn("app-misc/bar::custom2 ~amd64", kw_after)

    def test_mix_use_service_adopt_with_overlays_and_inspect(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = self._make_host_ctx(Path(tmp), "mybox", arch="amd64")

            # mix use: add, merge opposing flag, reject invalid profile syntax, remove
            self._run_mix(ctx, "mybox", ["use", "media-video/mpv", "vaapi", "dvd"])
            self._run_mix(ctx, "mybox", ["use", "media-video/mpv", "-dvd", "pipewire"])
            puse = ctx.garden_root / "profiles" / "hosts" / "mybox" / "package.use"
            self.assertIn("media-video/mpv -dvd pipewire vaapi", puse.read_text(encoding="utf-8"))
            self.assertEqual(mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False), [])

            for bad_argv in (["use", "*/*", "foo"], ["use", "media-video/mpv", "VIDEO_CARDS:"]):
                with self.assertRaises(SystemExit) as err:
                    self._run_mix(ctx, "mybox", bad_argv)
                self.assertEqual(err.exception.code, 1)

            self._run_mix(ctx, "mybox", ["use", "media-video/mpv", "--rm"])
            self.assertNotIn("media-video/mpv", puse.read_text(encoding="utf-8"))

            # mix service: auto-.service suffix, disable override, user-services, rm
            self._run_mix(ctx, "mybox", ["service", "enable", "docker"])
            self._run_mix(ctx, "mybox", ["service", "disable", "docker"])
            self._run_mix(ctx, "mybox", ["service", "enable", "gpg-agent.socket", "--user"])
            svc_text = (ctx.garden_root / "hosts" / "mybox" / "services").read_text(encoding="utf-8")
            self.assertIn("-docker.service", svc_text)
            self.assertNotIn("\ndocker.service\n", svc_text)
            self.assertIn("gpg-agent.socket", (ctx.garden_root / "hosts" / "mybox" / "user-services").read_text(encoding="utf-8"))
            self._run_mix(ctx, "mybox", ["service", "rm", "docker"])
            self.assertNotIn("docker.service", (ctx.garden_root / "hosts" / "mybox" / "services").read_text(encoding="utf-8"))

            # mix add --with-overlays auto-declares missing overlays
            with mock.patch.object(mix_ops, "lookup_gentoo_overlay", side_effect=lambda n: ("git", f"https://example.com/{n}.git")):
                self._run_mix(ctx, "mybox", ["add", "gaming", "--with-overlays"])
            self.assertTrue((ctx.garden_root / "hosts" / "mybox" / "repos.conf" / "steam-overlay.conf").is_file())
            self.assertTrue((ctx.garden_root / "hosts" / "mybox" / "repos.conf" / "locez.conf").is_file())

            # mix adopt --all --apply adopts only ad-hoc (skips cross-* & @profile) and deselects
            calls: list[list[str]] = []
            with (
                mock.patch.object(portage, "load_profile_and_world", return_value=({"app-misc/mc"}, {"app-misc/mc", "app-misc/neofetch", "cross-aarch64-unknown-linux-gnu/gcc"}, [])),
                mock.patch.object(portage, "apply_portage", return_value=True),
                mock.patch.object(system, "run", side_effect=lambda cmd, **kw: calls.append(cmd)),
            ):
                self._run_mix(ctx, "mybox", ["adopt", "--all", "--apply"])
            pkgs = (ctx.garden_root / "profiles" / "hosts" / "mybox" / "packages").read_text(encoding="utf-8")
            self.assertIn("app-misc/neofetch", pkgs)
            self.assertNotIn("cross-aarch64", pkgs)
            self.assertIn(["emerge", "--deselect=y", "app-misc/neofetch"], calls)

            # mix inspect strips .tmpl suffixes cleanly & mix search annotates mixins
            insp_hard = self._run_mix(ctx, "mybox", ["inspect", "hardening"])
            self.assertIn("/etc/nftables.conf", insp_hard)
            self.assertNotIn(".tmpl", insp_hard)
            insp_out = self._run_mix(ctx, "mybox", ["inspect", "gaming"])
            self.assertIn("gui-wm/gamescope", insp_out)
            self.assertIn("package.use", insp_out)
            with mock.patch.object(mix_ops, "search_packages", return_value=[("gui-wm/gamescope", "Micro-compositor")]):
                srch_out = self._run_mix(ctx, "mybox", ["search", "gamescope"])
            self.assertIn("[mixin: gaming]", srch_out)

    def test_mix_tui_draft_transactional_revert_pick_exclude_and_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = self._make_host_ctx(Path(tmp), "mybox", arch="amd64")
            spec = system.resolve_host(ctx, "mybox")
            parent_before = (spec.prof_dir / "parent").read_text(encoding="utf-8")

            # Pre-seed an existing USE rule & non-git overlay to verify single-write USE updates and sync_type preservation
            (spec.prof_dir / "package.use").write_text("media-video/mpv dvd\n", encoding="utf-8")
            (spec.host_dir / "repos.conf").mkdir(parents=True, exist_ok=True)
            (spec.host_dir / "repos.conf" / "hgov.conf").write_text(
                "[hgov]\nlocation = /var/db/repos/hgov\nsync-type = mercurial\nsync-uri = https://hg.example.com/hgov\n",
                encoding="utf-8",
            )

            draft = draft_lib.HostDraft.load(ctx, spec)
            self.assertEqual(draft.diff_lines(), [])
            self.assertEqual(draft.orig_overlays["hgov"], ("mercurial", "https://hg.example.com/hgov"))

            # Reserved repos (including garden repo name) are rejected by add_overlay
            ok_bad, _ = draft.add_overlay(ctx.garden_repo_name, "git", "https://example.com/bad.git")
            self.assertFalse(ok_bad)

            # Toggling a mixin off and back on restores exact original order and yields ZERO diff!
            draft.toggle_mixin("base")
            self.assertEqual(len(draft.diff_lines()), 1)
            draft.toggle_mixin("base")
            self.assertEqual(draft.mixins, draft.orig_mixins)
            self.assertEqual(draft.diff_lines(), [])

            # Toggling an unmanaged service twice cleanly returns to ZERO diff (no surprise -unit!)
            draft.toggle_service("docker.service")
            self.assertEqual(draft.services.get("docker.service"), False)
            draft.toggle_service("docker.service")
            self.assertNotIn("docker.service", draft.services)
            self.assertEqual(draft.diff_lines(), [])

            # Toggling a custom overlay off and back on restores orig_overlays cleanly
            draft.orig_overlays["myov"] = ("git", "https://example.com/myov.git")
            draft.overlays["myov"] = ("git", "https://example.com/myov.git")
            draft.toggle_overlay("myov", {})
            self.assertNotIn("myov", draft.overlays)
            draft.toggle_overlay("myov", {})
            self.assertEqual(draft.overlays["myov"], ("git", "https://example.com/myov.git"))
            self.assertEqual(draft.diff_lines(), [])
            del draft.orig_overlays["myov"]
            del draft.overlays["myov"]

            # Draft edits NEVER touch disk until commit()!
            draft.toggle_mixin_package("gaming", "gui-wm/gamescope")   # cherry-pick from inactive
            draft.toggle_mixin_package("tools", "net-misc/telnet-bsd") # exclude from active
            ok_ov, _ = draft.add_overlay("custom", "git", "https://example.com/custom.git")
            self.assertTrue(ok_ov)
            ok_pkg, _ = draft.add_host_package("app-misc/foo::custom")
            self.assertTrue(ok_pkg)
            ok_use, _ = draft.set_use_flags("media-video/mpv", "vaapi -dvd")
            self.assertTrue(ok_use)
            draft.toggle_service("docker.service")

            # Disk is STILL untouched before commit!
            self.assertEqual((spec.prof_dir / "parent").read_text(encoding="utf-8"), parent_before)
            self.assertFalse((spec.prof_dir / "packages").exists())
            self.assertFalse((spec.host_dir / "services").exists())

            ops = draft.diff_lines()
            self.assertEqual(len(ops), 6)

            # Commit persists cleanly in a single USE write (no spurious "Removed") and passes strict lint!
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                res = draft.commit(ctx, spec)
            self.assertNotIn("Removed package.use", buf.getvalue())
            self.assertTrue(res["changed_portage"])
            self.assertTrue(res["changed_services"])
            self.assertEqual(res["new_overlays"], ["custom"])

            pkgs = (spec.prof_dir / "packages").read_text(encoding="utf-8")
            self.assertIn("gui-wm/gamescope", pkgs)
            self.assertIn("-net-misc/telnet-bsd", pkgs)
            self.assertIn("app-misc/foo", pkgs)
            self.assertIn("gui-wm/gamescope pipewire", (spec.prof_dir / "package.use").read_text(encoding="utf-8"))
            self.assertIn("media-video/mpv -dvd vaapi", (spec.prof_dir / "package.use").read_text(encoding="utf-8"))
            self.assertIn("app-misc/foo::custom ~amd64", (spec.host_dir / "package.accept_keywords" / "00-overlays").read_text(encoding="utf-8"))
            self.assertIn("docker.service", (spec.host_dir / "services").read_text(encoding="utf-8"))
            self.assertEqual(mixins.lint_repo(ctx, ctx.garden_root, is_upstream=False), [])

            # Unicode width clipping handles CJK & narrow widths cleanly
            self.assertEqual(mix_tui._clip("你好世界", 5), "你好…")
            self.assertEqual(mix_tui._clip("abc", 10), "abc")


class TestDoctorFleetAndErgonomics(unittest.TestCase):
    def test_doctor_checks_cfg_protect_binpkg_gpg_and_git_parser(self) -> None:
        self.assertEqual(
            doctor._parse_git_porcelain_v2("# branch.oid abc\n# branch.ab +2 -3\n1 .M N... foo\n? untracked\n"),
            (2, 2, 3),
        )
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = _make_temp_repo(base / "locezos")
            etc_dir = base / "etc"
            portage_dir = etc_dir / "portage"
            portage_dir.mkdir(parents=True)
            (etc_dir / "._cfg0000_fstab").write_text("# pending\n", encoding="utf-8")

            host_dir = repo / "hosts" / "box"
            prof_dir = repo / "profiles" / "hosts" / "box"
            (host_dir / "binrepos.conf").mkdir(parents=True)
            prof_dir.mkdir(parents=True)
            (prof_dir / "parent").write_text("gentoo:default/linux/amd64/23.0/systemd\n../../mixins/base\n", encoding="utf-8")

            ctx = Context(repo, repo, portage_dst=portage_dir)
            spec = system.resolve_host(ctx, "box")
            with (
                mock.patch.object(portage, "preserved_rebuild_atoms", return_value=["app-misc/broken"]),
                mock.patch("shutil.which", return_value=None),
            ):
                checks = {c.name: c for c in doctor.run_doctor_checks(ctx, spec, etc_root=etc_dir)}
            self.assertEqual(checks["config-protect"].status, "warn")
            self.assertEqual(checks["config-protect"].fix, "sudo dispatch-conf")
            self.assertEqual(checks["binpkg-gpg"].status, "fail")
            self.assertEqual(checks["binpkg-gpg"].fix, "sudo getuto")
            self.assertEqual(checks["preserved-rebuild"].status, "warn")
            self.assertEqual(checks["profile-lint"].status, "ok")

    def test_fleet_load_hosts_toml_and_discovery_and_json_card_status(self) -> None:
        import json

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fw = _make_temp_repo(base / "locezos")
            garden = _make_temp_repo(base / "my-blooms", repo_name="my-blooms", with_mixins=False)
            for h in ("alpha", "beta"):
                (garden / "hosts" / h).mkdir(parents=True)
                (garden / "profiles" / "hosts" / h).mkdir(parents=True)
                (garden / "profiles" / "hosts" / h / "parent").write_text("gentoo:default/linux/amd64/23.0/systemd\nlocezos:mixins/base\n", encoding="utf-8")
            (garden / "garden.toml").write_text(
                '[hosts.alpha]\nlocal = true\n\n[hosts.beta]\nssh = "root@beta.example.com"\nport = 2222\nalias = "myos"\n',
                encoding="utf-8",
            )

            ctx = Context(fw, garden, portage_dst=base / "etc_portage")
            hosts = {h.name: h for h in fleet.load_fleet_hosts(ctx)}
            self.assertTrue(hosts["alpha"].local)
            self.assertEqual(hosts["beta"].ssh, "root@beta.example.com")
            self.assertEqual(hosts["beta"].port, 2222)
            self.assertEqual(hosts["beta"].alias, "myos")

            buf = io.StringIO()
            with (
                mock.patch.object(portage, "load_profile_and_world", return_value=({"app-misc/mc"}, set(), [])),
                contextlib.redirect_stdout(buf),
            ):
                cli.cmd_card(ctx, cli.build_parser().parse_args(["--host", "alpha", "card", "--json"]))
            card_data = json.loads(buf.getvalue())
            self.assertEqual(card_data["host"], "alpha")
            self.assertEqual(card_data["profile_count"], 1)

            buf2 = io.StringIO()
            with (
                mock.patch.object(portage, "load_profile_and_world", return_value=({"app-misc/mc"}, set(), [])),
                contextlib.redirect_stdout(buf2),
            ):
                cli.cmd_status(ctx, cli.build_parser().parse_args(["--host", "alpha", "status", "--json"]))
            status_data = json.loads(buf2.getvalue())
            self.assertEqual(status_data["host"], "alpha")
            self.assertIn("portage_changes", status_data)

    def test_services_layer_batches_systemctl_and_weave_autounmask_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = _make_temp_repo(base / "locezos")
            host_dir = repo / "hosts" / "box"
            prof_dir = repo / "profiles" / "hosts" / "box"
            host_dir.mkdir(parents=True)
            prof_dir.mkdir(parents=True)
            (prof_dir / "parent").write_text("gentoo:default/linux/amd64/23.0/systemd\n../../mixins/base\n", encoding="utf-8")
            (host_dir / "services").write_text("a.service\nb.service\n-c.service\n", encoding="utf-8")

            portage_dst = base / "etc_portage"
            (portage_dst / "package.accept_keywords").mkdir(parents=True)
            (portage_dst / "package.accept_keywords" / "._cfg0000_zz-autounmask").write_text("app-misc/x ~amd64\n", encoding="utf-8")

            ctx = Context(repo, repo, portage_dst=portage_dst)
            spec = system.resolve_host(ctx, "box")

            calls: list[list[str]] = []
            buf = io.StringIO()
            with (
                mock.patch.object(
                    layers,
                    "batch_systemd_query",
                    return_value={
                        "a.service": ("disabled", False, False),
                        "b.service": ("disabled", False, False),
                        "c.service": ("enabled", True, False),
                    },
                ),
                mock.patch.object(system, "run", side_effect=lambda cmd, **kw: calls.append(cmd)),
                contextlib.redirect_stdout(buf),
            ):
                layers.ServicesLayer().reconcile(ctx, spec, dry_run=False)
            self.assertIn(["systemctl", "disable", "--now", "c.service"], calls)
            self.assertIn(["systemctl", "enable", "a.service", "b.service"], calls)

            # weave catches emerge failure and surfaces dispatch-conf hint when ._cfg0000_* exists
            wbuf = io.StringIO()
            with (
                mock.patch.object(portage, "apply_portage", return_value=False),
                mock.patch.object(system, "run", return_value=subprocess.CompletedProcess(["emerge"], 1, "", "")),
                contextlib.redirect_stdout(wbuf),
                self.assertRaises(subprocess.CalledProcessError),
            ):
                packages.run_weave(ctx, spec, scope="profile", dry_run=False)
            self.assertIn("sudo dispatch-conf", wbuf.getvalue())

    def test_etc_ownership_manifest_prunes_orphans_and_preserves_hand_edited(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = _make_temp_repo(base / "locezos")
            etc_root = base / "etc"
            manifest = base / "managed-etc.json"
            etc_root.mkdir()
            (etc_root / "fstab").write_text("# unmanaged system file\n", encoding="utf-8")

            prof = repo / "profiles" / "hosts" / "box"
            host = repo / "hosts" / "box"
            prof.mkdir(parents=True)
            host.mkdir(parents=True)
            (prof / "parent").write_text("gentoo:default/linux/amd64/23.0/systemd\n../../mixins/hardening\n", encoding="utf-8")

            ctx = Context(repo, repo, etc_manifest_path=manifest)
            spec = system.resolve_host(ctx, "box")

            # Simulate initial bloom installing hardening /etc files and saving manifest
            etc_map = system.collect_etc_map(spec)
            hashes: dict[str, str] = {}
            for rel, src in etc_map.items():
                data = system.read_etc_content(ctx, spec, src)
                dst = etc_root / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(data)
                hashes[rel.as_posix()] = layers._sha256_bytes(data)
            layers.save_etc_manifest(manifest, hashes, sudo=False)
            self.assertEqual(layers.plan_etc(ctx, spec, etc_root=etc_root), [])

            # Hand-edit nftables.conf, leave 10-sshd.local untouched, then remove hardening mixin!
            (etc_root / "nftables.conf").write_text("# hand edited by admin\n", encoding="utf-8")
            (prof / "parent").write_text("gentoo:default/linux/amd64/23.0/systemd\n", encoding="utf-8")
            spec2 = system.resolve_host(ctx, "box")
            diffs = {ch.dst.relative_to(etc_root).as_posix(): ch.action for ch in layers.plan_etc(ctx, spec2, etc_root=etc_root)}

            self.assertEqual(diffs.get("fail2ban/jail.d/10-sshd.local"), "PRUNE")
            self.assertEqual(diffs.get("ssh/sshd_config.d/90-locezos-hardening.conf"), "PRUNE")
            self.assertEqual(diffs.get("nftables.conf"), "KEEP_MODIFIED")
            self.assertNotIn("fstab", diffs)


class TestHardwareProbeAndSmartInit(unittest.TestCase):
    def test_probe_hardware_from_synthetic_proc_and_sys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            proc = base / "proc"
            sysfs = base / "sys"
            proc.mkdir()
            (proc / "cpuinfo").write_text(
                "vendor_id\t: GenuineIntel\n"
                "flags\t\t: mmx sse sse2 pni ssse3 sse4_1 sse4_2 aes avx avx2 fma bmi1 bmi2 f16c movbe xsave abm popcnt\n",
                encoding="utf-8",
            )
            (proc / "meminfo").write_text("MemTotal:       16777216 kB\n", encoding="utf-8")

            # Hybrid Intel iGPU + NVIDIA dGPU, battery, Bluetooth, Wi-Fi, EFI
            for addr, ven in (("0000:00:02.0", "0x8086"), ("0000:01:00.0", "0x10de")):
                d = sysfs / "bus" / "pci" / "devices" / addr
                d.mkdir(parents=True)
                (d / "class").write_text("0x030000\n", encoding="utf-8")
                (d / "vendor").write_text(f"{ven}\n", encoding="utf-8")
            (sysfs / "class" / "power_supply" / "BAT0").mkdir(parents=True)
            (sysfs / "class" / "power_supply" / "BAT0" / "type").write_text("Battery\n", encoding="utf-8")
            (sysfs / "class" / "bluetooth" / "hci0").mkdir(parents=True)
            (sysfs / "class" / "net" / "wlan0" / "wireless").mkdir(parents=True)
            (sysfs / "firmware" / "efi").mkdir(parents=True)

            with mock.patch("os.cpu_count", return_value=8), mock.patch.object(hardware, "_detect_container", return_value=False):
                hw = hardware.probe_hardware("amd64", proc_root=proc, sys_root=sysfs, use_cpuid_bin=False)

            self.assertEqual(hw.cpu_vendor, "GenuineIntel")
            self.assertTrue(hw.x86_64_v3)
            self.assertIn("avx2", hw.cpu_flags_line or "")
            self.assertIn("fma3", hw.cpu_flags_line or "")
            self.assertIn("sse3", hw.cpu_flags_line or "")
            self.assertEqual(hw.ram_gib, 16.0)
            self.assertEqual(hw.form_factor, "laptop")
            self.assertEqual(hw.video_cards, ("intel", "nvidia"))
            self.assertTrue(hw.has_battery and hw.has_bluetooth and hw.has_wifi and hw.is_efi)

            # ARM64 Features mapping & low-RAM job recommendation
            arm_flags = hardware.cpu_flags_from_procinfo("arm64", "Features\t: fp asimd aes sha1 sha2 crc32\n")
            self.assertEqual(arm_flags, 'CPU_FLAGS_ARM="aes crc32 neon sha1 sha2"')
            self.assertEqual(hardware.recommend_portage_jobs(4, 2.0), (1, 1))
            self.assertEqual(hardware.recommend_portage_jobs(16, 64.0), (16, 4))

    def test_init_hardware_auto_tuning_laptop_low_ram_vps_and_no_probe(self) -> None:
        parser = cli.build_parser()
        laptop_hw = hardware.HardwareProfile(
            arch="amd64", cpu_threads=12, cpu_vendor="GenuineIntel",
            cpu_flags_line='CPU_FLAGS_X86="aes avx2 fma3"', x86_64_v3=True,
            ram_gib=16.0, is_vm=False, is_container=False,
            gpu_vendors=("intel", "nvidia"), video_cards=("intel", "nvidia"),
            has_battery=True, has_bluetooth=True, has_wifi=True, is_efi=True,
        )
        vps_hw = hardware.HardwareProfile(
            arch="amd64", cpu_threads=4, cpu_vendor="AuthenticAMD",
            cpu_flags_line='CPU_FLAGS_X86="aes avx2"', x86_64_v3=True,
            ram_gib=2.0, is_vm=True, is_container=False,
            gpu_vendors=("virtio",), video_cards=("virgl",),
            has_battery=False, has_bluetooth=False, has_wifi=False, is_efi=False,
        )

        with tempfile.TemporaryDirectory() as tmp:
            repo = _make_temp_repo(Path(tmp))
            ctx = Context(repo, repo)
            buf = io.StringIO()

            # 1) Bare-metal laptop desktop -> GPU, BT, battery power daemon, firmware, microcode, nvidia
            with (
                mock.patch.object(hardware, "probe_hardware", return_value=laptop_hw),
                mock.patch.object(system, "detect_arch", return_value=("amd64", True)),
                contextlib.redirect_stdout(buf),
            ):
                init_host.cmd_init(ctx, parser.parse_args(["init", "mylaptop", "--preset", "desktop", "--arch", "amd64"]))

            lp = repo / "profiles" / "hosts" / "mylaptop"
            lh = repo / "hosts" / "mylaptop"
            self.assertIn('VIDEO_CARDS="-* intel nvidia"', (lp / "make.defaults").read_text(encoding="utf-8"))
            self.assertIn("sys-power/power-profiles-daemon", (lp / "packages").read_text(encoding="utf-8"))
            self.assertIn("sys-kernel/linux-firmware", (lp / "packages").read_text(encoding="utf-8"))
            self.assertIn("sys-firmware/intel-microcode", (lp / "packages").read_text(encoding="utf-8"))
            self.assertIn("x11-drivers/nvidia-drivers", (lp / "packages").read_text(encoding="utf-8"))
            self.assertIn("kde-plasma/plasma-meta bluetooth", (lp / "package.use").read_text(encoding="utf-8"))
            self.assertIn("bluetooth.service", (lh / "services").read_text(encoding="utf-8"))
            self.assertIn("power-profiles-daemon.service", (lh / "services").read_text(encoding="utf-8"))
            self.assertIn('MAKEOPTS="-j8 -l8"', (lh / "make.conf").read_text(encoding="utf-8"))

            # 2) Low-RAM 2 GiB VPS -> RAM-safe -j1, --jobs 1, auto-enables zram mixin, zero desktop bloat
            with (
                mock.patch.object(hardware, "probe_hardware", return_value=vps_hw),
                mock.patch.object(system, "detect_arch", return_value=("amd64", True)),
                contextlib.redirect_stdout(buf),
            ):
                init_host.cmd_init(ctx, parser.parse_args(["init", "tinyvps", "--preset", "server", "--arch", "amd64"]))

            vp = repo / "profiles" / "hosts" / "tinyvps"
            vh = repo / "hosts" / "tinyvps"
            self.assertIn("../../mixins/zram", (vp / "parent").read_text(encoding="utf-8"))
            self.assertIn('MAKEOPTS="-j1 -l1"', (vh / "make.conf").read_text(encoding="utf-8"))
            self.assertIn("--jobs 1", (vh / "make.conf").read_text(encoding="utf-8"))
            self.assertFalse((vp / "package.use").exists())

            # 3) --no-probe produces clean portable desktop without local hardware overrides
            with (
                mock.patch.object(system, "detect_arch", return_value=("amd64", True)),
                mock.patch.object(system, "detect_cpu_flags", return_value=None),
                mock.patch.object(system, "detect_x86_64_v3", return_value=False),
                contextlib.redirect_stdout(buf),
            ):
                init_host.cmd_init(ctx, parser.parse_args(["init", "generic", "--preset", "desktop", "--arch", "amd64", "--no-probe"]))
            self.assertIn("# VIDEO_CARDS=", (repo / "profiles" / "hosts" / "generic" / "make.defaults").read_text(encoding="utf-8"))
            self.assertNotIn("nvidia-drivers", (repo / "profiles" / "hosts" / "generic" / "packages").read_text(encoding="utf-8"))
            self.assertEqual(mixins.lint_repo(ctx, repo, is_upstream=True), [])


if __name__ == "__main__":
    unittest.main()
