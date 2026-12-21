"""Stdlib unit tests for the LocezOS CLI package."""

from __future__ import annotations

import contextlib
import gzip
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from locezos_lib import cli, completions, config, deploy, init_host, layers, mixins, portage, system


def _make_temp_repo(root: Path, *, repo_name: str = "locezos", with_mixins: bool = True) -> Path:
    if with_mixins:
        for mixin in ("binpkg", "base", "tools", "hardening", "tsshd", "containers", "desktop-plasma", "dev", "media", "gaming"):
            (root / "profiles" / "mixins" / mixin).mkdir(parents=True, exist_ok=True)
        (root / "profiles" / "mixins.toml").write_text(
            '[binpkg]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "Binpkgs"\n\n'
            '[base]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "Base"\n\n'
            '[tools]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "Tools"\n\n'
            '[hardening]\ntier = "core"\narches = ["amd64", "arm64"]\nservices = ["nftables-load.service", "fail2ban.service"]\nsummary = "Hardening"\n\n'
            '[tsshd]\ntier = "extra"\narches = ["amd64", "arm64"]\noverlays = ["locez"]\nsummary = "tsshd"\n\n'
            '[containers]\ntier = "core"\narches = ["amd64", "arm64"]\nservices = ["docker.service"]\nsummary = "Containers"\n\n'
            '[dev]\ntier = "core"\narches = ["amd64", "arm64"]\nsummary = "Dev"\n\n'
            '[desktop-plasma]\ntier = "desktop"\narches = ["amd64", "arm64"]\nservices = ["NetworkManager.service", "sddm.service"]\nsummary = "Plasma"\n\n'
            '[media]\ntier = "desktop"\narches = ["amd64", "arm64"]\nsummary = "Media"\n\n'
            '[gaming]\ntier = "extra"\narches = ["amd64"]\noverlays = ["steam-overlay", "locez"]\nsummary = "Gaming"\n',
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
        with mock.patch.object(config, "PROG", "locezos"), mock.patch.object(config, "BRAND", "LocezOS"):
            motd = init_host.render_motd("gentoo", "x86_64", "desktop")
        lines = motd.splitlines()
        self.assertEqual(len(lines), 4)
        self.assertEqual(len({len(line) for line in lines}), 1)
        self.assertIn("LocezOS · gentoo (x86_64)", motd)
        self.assertIn("kernels boot clean", motd)
        self.assertNotIn("Powered by LocezOS", motd)

    def test_render_motd_custom_alias(self) -> None:
        with mock.patch.object(config, "PROG", "myos"), mock.patch.object(config, "BRAND", "myos"):
            motd = init_host.render_motd("vps01", "x86_64", "server")
        lines = motd.splitlines()
        self.assertEqual(len(lines), 4)
        self.assertEqual(len({len(line) for line in lines}), 1)
        self.assertIn("myos · vps01 (x86_64)", motd)
        self.assertIn("Powered by LocezOS", motd)
        self.assertIn("uptime stay long", motd)

    def test_render_nftables_conf(self) -> None:
        vps_nft = init_host.render_nftables_conf(2222, containers=False)
        self.assertIn("tcp dport { 2222 } accept", vps_nft)
        self.assertIn("hook forward priority filter; policy drop;", vps_nft)
        self.assertNotIn("61001-61999", vps_nft)

        srv_nft = init_host.render_nftables_conf(22, containers=True, tsshd=True)
        self.assertIn("tcp dport { 22 } accept", srv_nft)
        self.assertIn("udp dport 61001-61999 accept", srv_nft)
        self.assertIn("hook forward priority filter; policy accept;", srv_nft)


class TestDeployHelpers(unittest.TestCase):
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

    def test_build_tmux_weave_script(self) -> None:
        import subprocess

        att = deploy.build_tmux_weave_script("locezos --host box weave --sync", attach=True)
        self.assertIn("tmux new-session -d -s locezos-deploy", att)
        self.assertIn("tmux attach -t locezos-deploy", att)
        self.assertIn("exit 75", att)
        subprocess.run(["sh", "-n"], input=att, text=True, check=True)

        bg = deploy.build_tmux_weave_script("locezos --host box weave --sync --yes", attach=False)
        self.assertIn("tmux new-session -d -s locezos-deploy", bg)
        self.assertNotIn("tmux attach", bg)
        self.assertIn("/tmp/locezos-weave.log", bg)
        subprocess.run(["sh", "-n"], input=bg, text=True, check=True)


class TestInitHost(unittest.TestCase):
    def _run_init(self, repo: Path, argv: list[str], *, garden: Path | None = None) -> None:
        parser = cli.build_parser()
        args = parser.parse_args(["init", *argv])
        buf = io.StringIO()
        with (
            mock.patch.object(config, "REPO_ROOT", repo),
            mock.patch.object(config, "GARDEN_ROOT", garden or repo),
            mock.patch.object(system, "detect_cpu_flags", return_value='CPU_FLAGS_X86="aes avx2"'),
            mock.patch.object(system, "detect_x86_64_v3", return_value=True),
            mock.patch("os.cpu_count", return_value=4),
            contextlib.redirect_stdout(buf),
            contextlib.redirect_stderr(buf),
        ):
            init_host.cmd_init(args)

    def test_init_server_preset_with_hardening(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _make_temp_repo(Path(tmp))
            self._run_init(repo, ["testvps", "--preset", "server", "--arch", "amd64", "--v3", "--ssh-port", "2222"])

            prof_dir = repo / "profiles" / "hosts" / "testvps"
            host_dir = repo / "hosts" / "testvps"
            self.assertIn("../../mixins/binpkg", (prof_dir / "parent").read_text())
            self.assertIn("../../mixins/hardening", (prof_dir / "parent").read_text())
            self.assertIn("hosts/testvps", (repo / "profiles" / "profiles.desc").read_text())

            make_conf = (host_dir / "make.conf").read_text()
            self.assertIn('COMMON_FLAGS="-march=x86-64-v3 -O2 -pipe"', make_conf)
            self.assertIn("--jobs ", make_conf)
            self.assertIn("x86-64-v3", (host_dir / "binrepos.conf" / "gentoobinhost.conf").read_text())

            sshd = (host_dir / "etc" / "ssh" / "sshd_config.d" / "90-locezos-hardening.conf").read_text()
            self.assertIn("Port 2222", sshd)
            self.assertIn("PasswordAuthentication no", sshd)
            self.assertIn("port = 2222", (host_dir / "etc" / "fail2ban" / "jail.d" / "10-sshd.local").read_text())
            self.assertIn("tcp dport { 2222 } accept", (host_dir / "etc" / "nftables.conf").read_text())
            self.assertIn("udp dport 61001-61999 accept", (host_dir / "etc" / "nftables.conf").read_text())
            self.assertTrue((host_dir / "etc" / "systemd" / "system" / "nftables-load.service.d" / "10-etc-conf.conf").is_file())
            self.assertIn("fail2ban.service", (host_dir / "services").read_text())
            # Default binhost=official writes overseas GitHub sync mirror override
            self.assertIn(
                "github.com/gentoo-mirror/gentoo.git",
                (host_dir / "repos.conf" / "gentoo.conf").read_text(),
            )

    def test_init_no_binpkg_arm64_and_force_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _make_temp_repo(Path(tmp))
            self._run_init(repo, ["armbox", "--preset", "minimal", "--arch", "arm64"])
            self.assertTrue((repo / "hosts" / "armbox" / "binrepos.conf").is_dir())

            # Refuses to overwrite without --force
            with self.assertRaises(SystemExit) as ctx:
                self._run_init(repo, ["armbox", "--preset", "minimal", "--arch", "arm64"])
            self.assertEqual(ctx.exception.code, 1)

            # With --force and --no-binpkg, removes stale binrepos.conf and switches to -mcpu=native
            self._run_init(repo, ["armbox", "--preset", "minimal", "--arch", "arm64", "--no-binpkg", "--force"])
            self.assertFalse((repo / "hosts" / "armbox" / "binrepos.conf").exists())
            self.assertIn('COMMON_FLAGS="-mcpu=native -O2 -pipe"', (repo / "hosts" / "armbox" / "make.conf").read_text())
            self.assertIn("gentoo:default/linux/arm64/23.0/systemd", (repo / "profiles" / "hosts" / "armbox" / "parent").read_text())

    def test_init_in_split_garden_uses_cross_repo_mixins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            framework = _make_temp_repo(base / "locezos")
            garden = _make_temp_repo(base / "locezos-blooms", repo_name="locezos-blooms", with_mixins=False)
            self._run_init(framework, ["edgevps", "--preset", "server", "--arch", "amd64"], garden=garden)

            parent_text = (garden / "profiles" / "hosts" / "edgevps" / "parent").read_text()
            self.assertIn("locezos:mixins/binpkg", parent_text)
            self.assertIn("locezos:mixins/hardening", parent_text)
            self.assertNotIn("../../mixins/", parent_text)
            self.assertTrue((garden / "hosts" / "edgevps" / "make.conf").is_file())
            self.assertFalse((framework / "hosts" / "edgevps").exists())

    def test_seed_and_custom_garden_mixins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            framework = _make_temp_repo(base / "locezos")
            garden_dir = base / "myos-blooms"
            cfg_file = base / "garden.cfg"

            parser = cli.build_parser()
            seed_args = parser.parse_args(["seed", str(garden_dir)])
            buf = io.StringIO()
            with (
                mock.patch.object(config, "REPO_ROOT", framework),
                mock.patch.object(config, "PROG", "myos"),
                mock.patch.object(config, "BRAND", "myos"),
                mock.patch.object(config, "GARDEN_CONFIG_PATHS", (cfg_file,)),
                contextlib.redirect_stdout(buf),
                contextlib.redirect_stderr(buf),
            ):
                init_host.cmd_seed(seed_args)

            # Verify seeded garden structure & auto-link
            self.assertEqual((garden_dir / "profiles" / "repo_name").read_text().strip(), "myos-blooms")
            self.assertIn("masters = gentoo locezos", (garden_dir / "metadata" / "layout.conf").read_text())
            self.assertIn("[myos-blooms]", (garden_dir / "hosts" / "common" / "repos.conf" / "myos-blooms.conf").read_text())
            self.assertIn("myos --garden", (garden_dir / "Makefile").read_text())
            self.assertEqual(cfg_file.read_text().strip(), str(garden_dir.resolve()))
            self.assertTrue((garden_dir / ".git").is_dir())

            # Refuse overwrite without --force, reject reserved repo name 'locezos'
            with (
                mock.patch.object(config, "REPO_ROOT", framework),
                mock.patch.object(config, "GARDEN_CONFIG_PATHS", (cfg_file,)),
                contextlib.redirect_stdout(buf),
                contextlib.redirect_stderr(buf),
            ):
                with self.assertRaises(SystemExit):
                    init_host.cmd_seed(seed_args)
                bad_args = parser.parse_args(["seed", str(base / "other"), "--name", "locezos"])
                with self.assertRaises(SystemExit):
                    init_host.cmd_seed(bad_args)

            # Define custom garden mixin ('homelab') and override an upstream mixin ('tools')
            (garden_dir / "profiles" / "mixins" / "homelab").mkdir()
            (garden_dir / "profiles" / "mixins" / "tools").mkdir()
            self._run_init(
                framework,
                ["myvps", "--mixins", "binpkg,base,tools,homelab", "--arch", "amd64"],
                garden=garden_dir,
            )
            parent_lines = (garden_dir / "profiles" / "hosts" / "myvps" / "parent").read_text().splitlines()
            self.assertIn("locezos:mixins/binpkg", parent_lines)
            self.assertIn("locezos:mixins/base", parent_lines)
            self.assertIn("../../mixins/tools", parent_lines)
            self.assertIn("../../mixins/homelab", parent_lines)
            self.assertNotIn("locezos:mixins/tools", parent_lines)

            # Reject amd64-only mixin on arm64
            with self.assertRaises(SystemExit) as ctx:
                self._run_init(
                    framework,
                    ["armgamer", "--mixins", "binpkg,base,gaming", "--arch", "arm64"],
                    garden=garden_dir,
                )
            self.assertEqual(ctx.exception.code, 1)


class TestMixinsAndLint(unittest.TestCase):
    def test_lint_catches_profile_syntax_and_hygiene_issues(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = _make_temp_repo(Path(tmp))
            with mock.patch.object(config, "REPO_ROOT", repo):
                # Clean repo has zero issues
                self.assertEqual(mixins.lint_repo(repo, is_upstream=True), [])

                # Introduce profile syntax violations
                bad = repo / "profiles" / "mixins" / "base"
                (bad / "package.use").write_text("*/* foo\napp-misc/foo VIDEO_CARDS: amdgpu\n", encoding="utf-8")
                (bad / "package.accept_keywords").write_text("app-misc/foo ~amd64\n", encoding="utf-8")
                (bad / "packages").write_text("sys-apps/z\napp-misc/a\napp-misc/a\n", encoding="utf-8")
                (bad / "make.defaults").write_text('*/* CPU_FLAGS_X86="aes"\n', encoding="utf-8")
                (bad / "parent").write_text("../../mixins/nonexistent\n", encoding="utf-8")

                issues = mixins.lint_repo(repo, is_upstream=True)
                msgs = "\n".join(f"{sev}:{msg}" for sev, _, msg in issues)
                self.assertIn("ERROR:Portage profiles forbid '*/*' wildcards", msgs)
                self.assertIn("ERROR:Portage profile package.use forbids 'USE_EXPAND:'", msgs)
                self.assertIn("ERROR:duplicate package atom: app-misc/a", msgs)
                self.assertIn("WARN:package list is not alphabetically sorted", msgs)
                self.assertIn("WARN:add a '#' comment explaining why these keywords are required", msgs)
                self.assertIn("ERROR:invalid make.defaults assignment", msgs)
                self.assertIn("ERROR:referenced local mixin does not exist", msgs)

    def test_real_upstream_repo_passes_lint_strictly(self) -> None:
        issues = mixins.lint_repo(config.REPO_ROOT, is_upstream=True)
        self.assertEqual(issues, [])

    def test_fish_completions_in_sync_with_cli(self) -> None:
        with mock.patch.object(config, "PROG", "locezos"), mock.patch.object(config, "BRAND", "LocezOS"):
            expected = completions.render_fish_completions(cli.build_parser(), "locezos")
        actual = (config.REPO_ROOT / "hosts" / "common" / "etc" / "fish" / "completions" / "locezos.fish").read_text(encoding="utf-8")
        self.assertEqual(actual, expected, "Fish completions are out of sync with cli.py — run 'make completions'")


class TestGardenResolution(unittest.TestCase):
    def test_resolve_garden_priority_and_repos(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            framework = _make_temp_repo(base / "locezos")
            garden = _make_temp_repo(base / "locezos-blooms", repo_name="locezos-blooms", with_mixins=False)
            other = _make_temp_repo(base / "other-garden", repo_name="other-garden", with_mixins=False)
            cfg_file = base / "garden.cfg"
            cfg_file.write_text(f"# personal garden\n{garden}\n", encoding="utf-8")

            with (
                mock.patch.object(config, "REPO_ROOT", framework),
                mock.patch.object(config, "GARDEN_CONFIG_PATHS", (cfg_file,)),
                mock.patch.dict("os.environ", {}, clear=False),
            ):
                # 1. Explicit flag wins over everything
                self.assertEqual(config.resolve_garden_root(other), other.resolve())

                # 2. LOCEZOS_GARDEN env var wins over cwd/config
                with mock.patch.dict("os.environ", {"LOCEZOS_GARDEN": str(other)}):
                    self.assertEqual(config.resolve_garden_root(), other.resolve())

                # 3. Config file is used when cwd is framework repo
                with mock.patch("pathlib.Path.cwd", return_value=framework):
                    self.assertEqual(config.resolve_garden_root(), garden.resolve())

                # 4. Cwd inside another garden dir wins over config file
                with mock.patch("pathlib.Path.cwd", return_value=other / "hosts"):
                    self.assertEqual(config.resolve_garden_root(), other.resolve())

                # 5. Split garden metadata & managed repos
                with mock.patch.object(config, "GARDEN_ROOT", garden):
                    self.assertTrue(config.is_split_garden())
                    self.assertEqual(config.garden_repo_name(), "locezos-blooms")
                    self.assertEqual(config.garden_repo_dst(), Path("/var/db/repos/locezos-blooms"))
                    self.assertEqual([r[0] for r in portage.managed_repos()], ["locezos", "locezos-blooms"])
                    self.assertEqual(config.rel_display(garden / "hosts" / "gentoo"), "hosts/gentoo")
                    self.assertEqual(config.rel_display(framework / "hosts" / "common"), "hosts/common")

                # 6. Fallback to framework repo when no config exists
                cfg_file.unlink()
                with mock.patch("pathlib.Path.cwd", return_value=base):
                    self.assertEqual(config.resolve_garden_root(), framework)


class TestKernelInspect(unittest.TestCase):
    def test_kernel_states(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            host_dir = base / "host"
            linux_dir = base / "usr_src_linux"
            dotconfig = linux_dir / ".config"
            proc_gz = base / "config.gz"

            with (
                mock.patch.object(config, "KERNEL_LINK", linux_dir),
                mock.patch.object(config, "KERNEL_DOTCONFIG", dotconfig),
                mock.patch.object(config, "PROC_CONFIG_GZ", proc_gz),
            ):
                # 1. No tracked repo config
                self.assertEqual(layers.inspect_kernel(host_dir)[0], "NONE")

                # 2. Tracked repo config, no /usr/src/linux and no /proc/config.gz
                repo_cfg = host_dir / "kernel" / "config"
                repo_cfg.parent.mkdir(parents=True)
                repo_cfg.write_text("CONFIG_FOO=y\n", encoding="utf-8")
                self.assertEqual(layers.inspect_kernel(host_dir)[0], "NO_LIVE")

                # 3. /usr/src/linux exists without .config -> SEED
                linux_dir.mkdir()
                self.assertEqual(layers.inspect_kernel(host_dir)[0], "SEED")

                # 4. .config matches -> OK
                dotconfig.write_text("CONFIG_FOO=y\n", encoding="utf-8")
                state, src, _, _ = layers.inspect_kernel(host_dir)
                self.assertEqual((state, src), ("OK", str(dotconfig)))

                # 5. .config differs -> DIFF
                dotconfig.write_text("CONFIG_FOO=n\n", encoding="utf-8")
                self.assertEqual(layers.inspect_kernel(host_dir)[0], "DIFF")

                # 6. Fallback to /proc/config.gz when /usr/src/linux does not exist
                dotconfig.unlink()
                linux_dir.rmdir()
                with gzip.open(proc_gz, "wt", encoding="utf-8") as fh:
                    fh.write("CONFIG_FOO=y\n")
                state, src, _, _ = layers.inspect_kernel(host_dir)
                self.assertEqual((state, src), ("OK", str(proc_gz)))


class TestSystemAndCli(unittest.TestCase):
    def test_read_entries_and_etc_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            entries_file = base / "services"
            entries_file.write_text("# comment\n\n  sshd.service  \n-bad.service\n", encoding="utf-8")
            self.assertEqual(system.read_entries(entries_file), ["sshd.service", "-bad.service"])

            common = base / "common"
            host = base / "host"
            (common / "etc" / "foo").mkdir(parents=True)
            (host / "etc" / "foo").mkdir(parents=True)
            (common / "etc" / "foo" / "shared.conf").write_text("common\n", encoding="utf-8")
            (common / "etc" / "foo" / "only-common.conf").write_text("c\n", encoding="utf-8")
            (host / "etc" / "foo" / "shared.conf").write_text("host\n", encoding="utf-8")

            etc_map = system.collect_etc_map([common], host)
            self.assertEqual(etc_map[Path("foo/shared.conf")], host / "etc" / "foo" / "shared.conf")
            self.assertEqual(etc_map[Path("foo/only-common.conf")], common / "etc" / "foo" / "only-common.conf")

            # 3-layer precedence: host > garden_common > framework_common
            garden_common = base / "garden_common"
            (garden_common / "etc" / "foo").mkdir(parents=True)
            (garden_common / "etc" / "foo" / "only-common.conf").write_text("gc\n", encoding="utf-8")
            etc_map3 = system.collect_etc_map([common, garden_common], host)
            self.assertEqual(etc_map3[Path("foo/only-common.conf")], garden_common / "etc" / "foo" / "only-common.conf")
            self.assertEqual(etc_map3[Path("foo/shared.conf")], host / "etc" / "foo" / "shared.conf")

            # repos_conf_srcs priority: host > garden_common > framework_common
            for d in (common, garden_common, host):
                (d / "repos.conf").mkdir(parents=True)
            self.assertEqual(
                portage.repos_conf_srcs([common, garden_common], host),
                [f"{host / 'repos.conf'}/", f"{garden_common / 'repos.conf'}/", f"{common / 'repos.conf'}/"],
            )

    def test_detect_cpu_flags_strips_atom_prefix(self) -> None:
        cp = mock.Mock(stdout="*/* CPU_FLAGS_X86: aes avx avx2\n")
        with mock.patch("shutil.which", return_value="/usr/bin/cpuid2cpuflags"), mock.patch.object(system, "run", return_value=cp):
            self.assertEqual(system.detect_cpu_flags(True), 'CPU_FLAGS_X86="aes avx avx2"')
        cp_plain = mock.Mock(stdout="CPU_FLAGS_ARM: neon sha1\n")
        with mock.patch("shutil.which", return_value="/usr/bin/cpuid2cpuflags"), mock.patch.object(system, "run", return_value=cp_plain):
            self.assertEqual(system.detect_cpu_flags(True), 'CPU_FLAGS_ARM="neon sha1"')

    def test_parser_all_subcommands(self) -> None:
        parser = cli.build_parser()
        cases = [
            (["bloom"], "bloom"),
            (["bloom", "kernel", "--dry-run"], "bloom"),
            (["weave", "world", "--sync", "--yes"], "weave"),
            (["prune", "--dry-run"], "prune"),
            (["card"], "card"),
            (["status"], "status"),
            (["diff", "etc"], "diff"),
            (["gather", "kernel", "--running"], "gather"),
            (["seal"], "seal"),
            (["crossdev", "--dry-run"], "crossdev"),
            (["seed", "/tmp/my-blooms", "--name", "my-blooms", "--no-link"], "seed"),
            (["init", "myvps", "--preset", "server", "--no-binpkg"], "init"),
            (["deploy", "root@example.com", "--reinstall", "--dry-run"], "deploy"),
            (["mixins", "--tier", "core", "--pure"], "mixins"),
            (["lint", "--strict"], "lint"),
            (["completions", "fish", "--name", "myos"], "completions"),
            (["check"], "check"),
        ]
        for argv, expected_cmd in cases:
            ns = parser.parse_args(argv)
            self.assertEqual(ns.command, expected_cmd)
            self.assertTrue(callable(ns.func))


if __name__ == "__main__":
    unittest.main()
