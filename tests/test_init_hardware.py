"""Unit tests for init, seed, hardware probing, hardware.toml, MOTD & cross-module etc templates."""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from locezos import cli, config, deploy, grimoire, hardware, init_host, mix_ops, mixins, plugins, portage, realm, system, wish
from locezos.context import Context

from helpers import DEFAULT_AMD64_VM_HW, make_temp_repo


class TestRenderAndTemplates(unittest.TestCase):
    def test_render_motd_default_and_custom_alias(self) -> None:
        ctx_def = Context(config.REPO_ROOT, config.REPO_ROOT, prog="locezos", brand="LocezOS")
        motd = init_host.render_motd(ctx_def, "gentoo", "x86_64", "desktop")
        lines = motd.splitlines()
        self.assertEqual(len(lines), 4)
        self.assertEqual(len({len(line) for line in lines}), 1)
        self.assertIn("LocezOS · gentoo (x86_64)", motd)
        self.assertNotIn("Powered by LocezOS", motd)

        ctx_alias = Context(config.REPO_ROOT, config.REPO_ROOT, prog="myos", brand="myos")
        motd2 = init_host.render_motd(ctx_alias, "vps01", "x86_64", "server")
        self.assertEqual(len({len(line) for line in motd2.splitlines()}), 1)
        self.assertIn("Powered by LocezOS", motd2)

    def test_cross_module_etc_templates_host_toml_and_friendly_toml_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_temp_repo(Path(tmp))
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
            self.assertEqual(system.read_etc_content(ctx, spec, system.collect_etc_map(spec)[Path("nftables.conf")]), b"# custom static\n")

            # Corrupt TOML exits cleanly via ui.die with file path instead of raw traceback
            (host / "host.toml").write_text("[network\nbroken = \n", encoding="utf-8")
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf), self.assertRaises(SystemExit) as cm:
                system.load_host_config(spec)
            self.assertEqual(cm.exception.code, 1)
            self.assertIn("invalid TOML syntax", err_buf.getvalue())


class TestInitSeedAndGarden(unittest.TestCase):
    def _run_init(self, ctx: Context, argv: list[str], *, hw: hardware.HardwareProfile = DEFAULT_AMD64_VM_HW, local_host: str = "workstation", classic: bool = True) -> str:
        parser = cli.build_parser()
        args = cli.parse_cli_args(parser, ["seed", "host", *(["--classic"] if classic else []), *argv])
        buf = io.StringIO()
        with (
            mock.patch("socket.gethostname", return_value=local_host),
            mock.patch.object(hardware, "probe_hardware", return_value=hw),
            contextlib.redirect_stdout(buf),
            contextlib.redirect_stderr(buf),
        ):
            wish.cmd_seed_host(ctx, args)
        return buf.getvalue()

    def test_init_requires_explicit_probe_or_portable_when_host_differs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_temp_repo(Path(tmp))
            ctx = Context(repo, repo)
            with self.assertRaises(SystemExit) as cm:
                self._run_init(ctx, ["--host", "remote-vps", "--preset", "server"], local_host="workstation")
            self.assertEqual(cm.exception.code, 1)

            # Explicit --portable succeeds cleanly without touching local hardware!
            self._run_init(ctx, ["--host", "remote-vps", "--portable", "--preset", "server", "--arch", "amd64"], local_host="workstation")
            make_conf = (repo / "hosts" / "remote-vps" / "make.conf").read_text(encoding="utf-8")
            self.assertIn('MAKEOPTS="-j2 -l2"', make_conf)
            self.assertIn('COMMON_FLAGS="-O2 -pipe"', make_conf)
            self.assertNotIn("CPU_FLAGS_X86=\"", (repo / "profiles" / "hosts" / "remote-vps" / "make.defaults").read_text(encoding="utf-8"))

    def test_init_server_preset_with_probe_and_custom_ssh_port(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_temp_repo(Path(tmp))
            ctx = Context(repo, repo)
            self._run_init(
                ctx,
                ["--host", "testvps", "--probe", "--preset", "server", "--arch", "amd64", "--v3", "--ssh-port", "2222"],
            )
            prof_dir = repo / "profiles" / "hosts" / "testvps"
            host_dir = repo / "hosts" / "testvps"
            self.assertIn("../../mixins/hardening", (prof_dir / "parent").read_text())
            self.assertIn('COMMON_FLAGS="-march=x86-64-v3 -O2 -pipe"', (host_dir / "make.conf").read_text())
            self.assertIn("ssh_port = 2222", (host_dir / "host.toml").read_text())
            self.assertFalse((host_dir / "etc" / "nftables.conf").exists())
            self.assertTrue((host_dir / "package.accept_keywords" / "00-overlays").is_file())

            spec = system.resolve_host(ctx, "testvps")
            etc_map = system.collect_etc_map(spec)
            self.assertIn("Port 2222", system.read_etc_content(ctx, spec, etc_map[Path("ssh/sshd_config.d/90-locezos-hardening.conf")]).decode("utf-8"))
            self.assertIn("udp dport 61001-61999 accept", system.read_etc_content(ctx, spec, etc_map[Path("nftables.conf")]).decode("utf-8"))

    def test_init_no_binpkg_arm64_and_force_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = make_temp_repo(Path(tmp))
            ctx = Context(repo, repo)
            self._run_init(ctx, ["--host", "armbox", "--portable", "--preset", "minimal", "--arch", "arm64"])
            self.assertTrue((repo / "hosts" / "armbox" / "binrepos.conf").is_dir())
            self.assertFalse((repo / "hosts" / "armbox" / "package.accept_keywords" / "00-overlays").exists())

            with self.assertRaises(SystemExit) as cm:
                self._run_init(ctx, ["--host", "armbox", "--portable", "--preset", "minimal", "--arch", "arm64"])
            self.assertEqual(cm.exception.code, 1)

            self._run_init(ctx, ["--host", "armbox", "--portable", "--preset", "minimal", "--arch", "arm64", "--no-binpkg", "--force"])
            self.assertFalse((repo / "hosts" / "armbox" / "binrepos.conf").exists())
            self.assertIn('COMMON_FLAGS="-mcpu=native -O2 -pipe"', (repo / "hosts" / "armbox" / "make.conf").read_text())

    def test_seed_custom_mixins_and_arch_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            framework = make_temp_repo(base / "locezos")
            garden_dir = base / "myos-blooms"
            cfg_file = base / "garden.cfg"

            parser = cli.build_parser()
            seed_args = cli.parse_cli_args(parser, ["seed", str(garden_dir)])
            seed_ctx = Context(framework, framework, prog="myos", brand="myos")
            buf = io.StringIO()
            with (
                mock.patch.object(config, "GARDEN_CONFIG_PATHS", (cfg_file,)),
                contextlib.redirect_stdout(buf),
                contextlib.redirect_stderr(buf),
            ):
                init_host.cmd_seed(seed_ctx, seed_args)
                with self.assertRaises(SystemExit):
                    init_host.cmd_seed(seed_ctx, seed_args)
                with self.assertRaises(SystemExit):
                    init_host.cmd_seed(seed_ctx, cli.parse_cli_args(parser, ["seed", str(base / "other"), "--name", "locezos"]))

            self.assertEqual((garden_dir / "profiles" / "repo_name").read_text().strip(), "myos-blooms")
            self.assertIn("masters = gentoo locezos", (garden_dir / "metadata" / "layout.conf").read_text())
            self.assertEqual(cfg_file.read_text().strip(), str(garden_dir.resolve()))

            (garden_dir / "profiles" / "mixins" / "homelab" / "etc").mkdir(parents=True)
            (garden_dir / "profiles" / "mixins" / "homelab" / "etc" / "homelab.conf").write_text("ok=1\n", encoding="utf-8")
            (garden_dir / "profiles" / "mixins" / "tools").mkdir()

            garden_ctx = Context(framework, garden_dir, prog="myos", brand="myos")
            self._run_init(garden_ctx, ["--host", "myvps", "--portable", "--mixins", "binpkg,base,hardening,tools,homelab", "--arch", "amd64"])

            spec = system.resolve_host(garden_ctx, "myvps")
            etc_map = system.collect_etc_map(spec)
            self.assertIn(Path("ssh/sshd_config.d/90-locezos-hardening.conf"), etc_map)
            self.assertIn(Path("homelab.conf"), etc_map)

            with self.assertRaises(SystemExit) as cm:
                self._run_init(garden_ctx, ["--host", "armgamer", "--portable", "--mixins", "binpkg,base,gaming", "--arch", "arm64"])
            self.assertEqual(cm.exception.code, 1)

    def test_resolve_garden_priority_and_plugins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            framework = make_temp_repo(base / "locezos")
            garden = make_temp_repo(base / "locezos-blooms", repo_name="locezos-blooms", with_mixins=False)
            other = make_temp_repo(base / "other-garden", repo_name="other-garden", with_mixins=False)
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

            pdir = garden / "plugins"
            pdir.mkdir()
            out_file = base / "plugin.out"
            plug = pdir / "hello"
            plug.write_text(f'#!/bin/sh\nprintf "%s|%s|%s" "$LOCEZOS_HOST" "$LOCEZOS_GARDEN" "$1" > {out_file}\n', encoding="utf-8")
            plug.chmod(0o755)
            ctx = Context(framework, garden)
            self.assertEqual([r[0] for r in portage.managed_repos(ctx)], ["locezos", "locezos-blooms"])
            self.assertEqual(plugins.find_plugin(ctx, "hello"), plug)
            self.assertEqual(plugins.run_plugin(ctx, "mortis", plug, ["--flag"]), 0)
            self.assertEqual(out_file.read_text(), f"mortis|{garden}|--flag")

    def test_seed_host_defaults_to_unified_and_honors_classic_and_from(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fw = make_temp_repo(base / "locezos")
            garden = make_temp_repo(base / "blooms", repo_name="blooms", with_mixins=False)
            ctx = Context(fw, garden)

            # Default `seed host <name> --preset server --portable` writes ONLY hosts/<name>/host.toml
            self._run_init(ctx, ["unibox", "--preset", "server", "--portable", "--binhost", "ustc", "--ssh-port", "2222"], classic=False)
            u_dir = garden / "hosts" / "unibox"
            self.assertEqual(list(u_dir.rglob("*")), [u_dir / "host.toml"])
            self.assertFalse((garden / "profiles" / "hosts" / "unibox").exists())
            u_data = tomllib.loads((u_dir / "host.toml").read_text(encoding="utf-8"))
            self.assertEqual(u_data["host"]["arch"], "amd64")
            self.assertEqual(u_data["portage"]["binhost"], "ustc")
            self.assertEqual(u_data["network"]["ssh_port"], 2222)

            # `seed host <name> --from unibox --portable` clones into unified by default
            self._run_init(ctx, ["uniclone", "--from", "unibox", "--portable"], classic=False)
            c_dir = garden / "hosts" / "uniclone"
            self.assertEqual(list(c_dir.rglob("*")), [c_dir / "host.toml"])
            self.assertEqual(tomllib.loads((c_dir / "host.toml").read_text(encoding="utf-8"))["network"]["ssh_port"], 2222)

            # `seed host <name> --classic` scaffolds classic multi-file layout
            self._run_init(ctx, ["clsbox", "--preset", "minimal", "--portable"], classic=True)
            self.assertTrue((garden / "profiles" / "hosts" / "clsbox" / "parent").is_file())
            self.assertTrue((garden / "hosts" / "clsbox" / "make.conf").is_file())
            self.assertEqual(mixins.lint_repo(ctx, garden, is_upstream=False), [])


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

            self.assertEqual(hw.form_factor, "laptop")
            self.assertEqual(hw.video_cards, ("intel", "nvidia"))
            self.assertTrue(hw.x86_64_v3 and hw.has_battery and hw.has_bluetooth and hw.has_wifi and hw.is_efi)
            self.assertEqual(
                hardware.cpu_flags_from_procinfo("arm64", "Features\t: fp asimd aes sha1 sha2 crc32\n"),
                'CPU_FLAGS_ARM="aes crc32 neon sha1 sha2"',
            )
            self.assertEqual(hardware.recommend_portage_jobs(4, 2.0), (1, 1))
            self.assertEqual(hardware.recommend_portage_jobs(16, 64.0), (16, 4))

    def test_init_hardware_auto_tuning_laptop_low_ram_vps_and_portable(self) -> None:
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
            repo = make_temp_repo(Path(tmp))
            ctx = Context(repo, repo)
            buf = io.StringIO()

            # 1) Bare-metal laptop desktop (local hostname matches -> auto-probe!)
            with (
                mock.patch("socket.gethostname", return_value="mylaptop"),
                mock.patch.object(hardware, "probe_hardware", return_value=laptop_hw),
                mock.patch.object(system, "detect_arch", return_value=("amd64", True)),
                contextlib.redirect_stdout(buf),
            ):
                wish.cmd_seed_host(ctx, cli.parse_cli_args(parser, ["seed", "host", "--classic", "--host", "mylaptop", "--preset", "desktop", "--arch", "amd64"]))

            lp = repo / "profiles" / "hosts" / "mylaptop"
            lh = repo / "hosts" / "mylaptop"
            self.assertIn('VIDEO_CARDS="-* intel nvidia"', (lp / "make.defaults").read_text(encoding="utf-8"))
            self.assertIn("sys-power/power-profiles-daemon", (lp / "packages").read_text(encoding="utf-8"))
            self.assertIn("sys-firmware/intel-microcode", (lp / "packages").read_text(encoding="utf-8"))
            self.assertIn("x11-drivers/nvidia-drivers", (lp / "packages").read_text(encoding="utf-8"))
            self.assertIn("kde-plasma/plasma-meta bluetooth", (lp / "package.use").read_text(encoding="utf-8"))
            self.assertIn("bluetooth.service", (lh / "services").read_text(encoding="utf-8"))
            self.assertIn('MAKEOPTS="-j8 -l8"', (lh / "make.conf").read_text(encoding="utf-8"))

            # 2) Low-RAM 2 GiB VPS -> RAM-safe -j1, --jobs 1, auto-enables zram mixin
            with (
                mock.patch("socket.gethostname", return_value="tinyvps"),
                mock.patch.object(hardware, "probe_hardware", return_value=vps_hw),
                mock.patch.object(system, "detect_arch", return_value=("amd64", True)),
                contextlib.redirect_stdout(buf),
            ):
                wish.cmd_seed_host(ctx, cli.parse_cli_args(parser, ["seed", "host", "--classic", "--host", "tinyvps", "--preset", "server", "--arch", "amd64"]))

            vp = repo / "profiles" / "hosts" / "tinyvps"
            vh = repo / "hosts" / "tinyvps"
            self.assertIn("../../mixins/zram", (vp / "parent").read_text(encoding="utf-8"))
            self.assertIn('MAKEOPTS="-j1 -l1"', (vh / "make.conf").read_text(encoding="utf-8"))

            # 3) --portable skips local hardware probing cleanly
            with (
                mock.patch("socket.gethostname", return_value="workstation"),
                mock.patch.object(system, "detect_arch", return_value=("amd64", True)),
                contextlib.redirect_stdout(buf),
            ):
                wish.cmd_seed_host(ctx, cli.parse_cli_args(parser, ["seed", "host", "--classic", "--host", "generic", "--portable", "--preset", "desktop", "--arch", "amd64"]))
            self.assertIn("# VIDEO_CARDS=", (repo / "profiles" / "hosts" / "generic" / "make.defaults").read_text(encoding="utf-8"))
            self.assertNotIn("nvidia-drivers", (repo / "profiles" / "hosts" / "generic" / "packages").read_text(encoding="utf-8"))
            self.assertEqual(mixins.lint_repo(ctx, repo, is_upstream=True), [])

    def test_custom_presets_clone_from_with_overlays_privacy_lint_and_deploy_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fw = make_temp_repo(base / "locezos")
            garden = make_temp_repo(base / "blooms", repo_name="blooms", with_mixins=False)
            (garden / "profiles" / "presets.toml").write_text(
                '[homelab]\nmixins = ["binpkg", "base", "containers"]\nsummary = "Custom homelab"\n',
                encoding="utf-8",
            )
            ctx = Context(fw, garden)

            # 1) Custom garden preset via config.load_presets + cmd_mixins display
            init_ns = argparse.Namespace(
                host="node1", init_host="node1", preset="homelab", mixins=None, from_host=None,
                no_binpkg=False, binhost="official", arch="amd64", ssh_port=2222,
                v3=False, no_v3=False, probe=False, portable=True, force=False, with_overlays=False,
            )
            with mock.patch("socket.gethostname", return_value="workstation"), contextlib.redirect_stdout(io.StringIO()):
                init_host.cmd_init(ctx, init_ns)
            self.assertIn("locezos:mixins/containers", (garden / "profiles/hosts/node1/parent").read_text(encoding="utf-8"))
            mbuf = io.StringIO()
            with contextlib.redirect_stdout(mbuf):
                mixins.cmd_mixins(ctx, argparse.Namespace(arch=None, tier=None, pure=False))
            self.assertIn("homelab", mbuf.getvalue())

            # 2) --from clones mixin stack & host.toml defaults (preserving explicit forward_policy & self-clone --force)
            (garden / "hosts/node1/host.toml").write_text('[network]\nssh_port = 2222\nforward_policy = "drop"\n', encoding="utf-8")
            clone_ns = argparse.Namespace(**{**vars(init_ns), "host": "node2", "init_host": "node2", "preset": "server", "from_host": "node1", "ssh_port": 2200})
            with mock.patch("socket.gethostname", return_value="workstation"), contextlib.redirect_stdout(io.StringIO()):
                init_host.cmd_init(ctx, clone_ns)
            self.assertIn("locezos:mixins/containers", (garden / "profiles/hosts/node2/parent").read_text(encoding="utf-8"))
            n2_toml = (garden / "hosts/node2/host.toml").read_text(encoding="utf-8")
            self.assertIn("ssh_port = 2200", n2_toml)
            self.assertIn('forward_policy = "drop"', n2_toml)
            self_ns = argparse.Namespace(**{**vars(init_ns), "host": "node1", "init_host": "node1", "from_host": "node1", "ssh_port": 22, "force": True})
            with mock.patch("socket.gethostname", return_value="workstation"), contextlib.redirect_stdout(io.StringIO()):
                init_host.cmd_init(ctx, self_ns)
            self.assertIn('forward_policy = "drop"', (garden / "hosts/node1/host.toml").read_text(encoding="utf-8"))

            ov_ns = argparse.Namespace(**{**vars(init_ns), "host": "gamer", "init_host": "gamer", "mixins": "binpkg,base,gaming", "ssh_port": 22, "with_overlays": True})
            with (
                mock.patch("socket.gethostname", return_value="workstation"),
                mock.patch.object(mix_ops, "lookup_gentoo_overlay", side_effect=lambda n: ("git", f"https://example.invalid/{n}.git")),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                init_host.cmd_init(ctx, ov_ns)
            self.assertTrue((garden / "hosts/gamer/repos.conf/steam-overlay.conf").is_file())

            # 3) Privacy lint catches RFC1918 IP, UUID, PEM key, and secret token as WARN
            etc_dir = garden / "hosts/node1/etc"
            (etc_dir / "leak.conf").write_text("ip = 192.168." + "1.42\n", encoding="utf-8")
            p_issues = mixins.lint_repo(ctx, garden, is_upstream=False)
            self.assertTrue(any(sev == "WARN" and "RFC1918 LAN IP" in msg for sev, _, msg in p_issues))
            (etc_dir / "leak.conf").unlink()

            # 4) deploy resolves garden.toml alias, enforces '--' before SSH target, and blocks invalid host/alias
            (garden / "garden.toml").write_text(
                '[hosts.edge]\nssh = "root@edge.example.invalid"\nport = 2222\nalias = "myos"\n',
                encoding="utf-8",
            )
            dep_ns = argparse.Namespace(
                target="edge", name_host=None, alias=None, preset="server", mixins=None, no_binpkg=False,
                binhost="official", ssh_port=22, ssh_key="ssh-ed25519 AAAA", reinstall=False,
                repo_url="https://example.invalid/locezos.git", garden_url=None, skip_weave=True,
                no_pull_back=True, yes=True, dry_run=True,
            )
            seen_cmds: list[list[str]] = []
            def _fake_run(cmd, **_kw):
                seen_cmds.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, "ID=gentoo\nBOOT_ID=1\nHOSTNAME=edge\nARCH=x86_64\nHAS_KEYS=1\n", "")
            dbuf = io.StringIO()
            with mock.patch.object(system, "run", side_effect=_fake_run), contextlib.redirect_stdout(dbuf):
                deploy.cmd_deploy(ctx, dep_ns)
            self.assertIn("2222", seen_cmds[0])
            self.assertIn("--", seen_cmds[0])
            self.assertIn("root@edge.example.invalid", seen_cmds[0])
            self.assertIn("CLI alias: myos", dbuf.getvalue())

            for bad_kwargs in (
                {"target": "-oProxyCommand=id"},
                {"alias": "bad;alias"},
                {"name_host": "common"},
            ):
                bad_ns = argparse.Namespace(**{**vars(dep_ns), **bad_kwargs})
                with mock.patch.object(system, "run", side_effect=_fake_run), contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    deploy.cmd_deploy(ctx, bad_ns)

    def test_init_unified_portable_probed_overlays_force_and_from_clone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fw = make_temp_repo(base / "locezos")
            garden = make_temp_repo(base / "blooms", repo_name="blooms", with_mixins=False)
            ctx = Context(fw, garden)
            avail = set(mixins.discover_mixins(ctx))

            def _mk_ns(**over):
                base_kw = dict(
                    host="box", init_host="box", preset="server", mixins=None, from_host=None,
                    no_binpkg=False, binhost="official", arch="amd64", ssh_port=22,
                    v3=False, no_v3=False, probe=False, portable=True, force=False,
                    with_overlays=False, unified=True,
                )
                base_kw.update(over)
                return argparse.Namespace(**base_kw)

            # 1) Pure single-file portable unified host + --force guard
            with mock.patch("socket.gethostname", return_value="workstation"), contextlib.redirect_stdout(io.StringIO()):
                init_host.cmd_init(ctx, _mk_ns(host="univps", init_host="univps", binhost="ustc", ssh_port=2222))
            hdir = garden / "hosts" / "univps"
            ht = hdir / "host.toml"
            self.assertEqual(list(hdir.rglob("*")), [ht])
            self.assertFalse((garden / "profiles" / "hosts" / "univps").exists())
            data = tomllib.loads(ht.read_text(encoding="utf-8"))
            self.assertEqual(data["host"]["arch"], "amd64")
            self.assertEqual(data["portage"]["base_profile"], "gentoo:default/linux/amd64/23.0/systemd")
            self.assertIn("hardening", data["host"]["mixins"])
            self.assertEqual(data["hardware"], {"make_jobs": 2})
            self.assertEqual(data["portage"]["binhost"], "ustc")
            self.assertEqual(data["portage"]["mirror"], "ustc")
            self.assertEqual(data["portage"]["emerge_jobs"], 2)
            self.assertEqual(data["portage"]["v3"], False)
            self.assertEqual(data["portage"]["keywords"]["*/*::locez"], "~amd64")
            self.assertEqual(data["network"]["ssh_port"], 2222)
            self.assertEqual(grimoire.lint_unified_manifest(data, all_mixins=avail, reserved_repos=ctx.reserved_repos), [])
            compiled = grimoire.compile_host_manifest(ctx, "univps", data)
            self.assertIn("repos.conf/gentoo.conf", compiled.portage_files)
            self.assertIn("binrepos.conf/gentoo.conf", compiled.portage_files)
            self.assertEqual(mixins.lint_repo(ctx, garden, is_upstream=False), [])

            with mock.patch("socket.gethostname", return_value="workstation"), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                init_host.cmd_init(ctx, _mk_ns(host="univps", init_host="univps"))
            with mock.patch("socket.gethostname", return_value="workstation"), contextlib.redirect_stdout(io.StringIO()):
                init_host.cmd_init(ctx, _mk_ns(host="univps", init_host="univps", preset="minimal", arch="arm64", no_binpkg=True, force=True))
            arm_data = tomllib.loads(ht.read_text(encoding="utf-8"))
            self.assertEqual(arm_data["host"]["arch"], "arm64")
            self.assertEqual(arm_data["portage"]["binhost"], "none")
            self.assertNotIn("v3", arm_data["portage"])
            self.assertEqual(grimoire.lint_unified_manifest(arm_data, all_mixins=avail, reserved_repos=ctx.reserved_repos), [])
            grimoire.compile_host_manifest(ctx, "univps", arm_data)

            # 2) Probed laptop desktop unified host
            laptop_hw = hardware.HardwareProfile(
                arch="amd64", cpu_threads=12, cpu_vendor="GenuineIntel",
                cpu_flags_line='CPU_FLAGS_X86="aes avx2 fma3"', x86_64_v3=True,
                ram_gib=16.0, is_vm=False, is_container=False,
                gpu_vendors=("intel", "nvidia"), video_cards=("intel", "nvidia"),
                has_battery=True, has_bluetooth=True, has_wifi=True, is_efi=True,
            )
            with (
                mock.patch("socket.gethostname", return_value="unilaptop"),
                mock.patch.object(hardware, "probe_hardware", return_value=laptop_hw),
                mock.patch.object(system, "detect_arch", return_value=("amd64", True)),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                init_host.cmd_init(ctx, _mk_ns(host="unilaptop", init_host="unilaptop", preset="desktop", portable=False))
            lap_dir = garden / "hosts" / "unilaptop"
            self.assertEqual(list(lap_dir.rglob("*")), [lap_dir / "host.toml"])
            self.assertFalse((garden / "profiles" / "hosts" / "unilaptop").exists())
            lap = tomllib.loads((lap_dir / "host.toml").read_text(encoding="utf-8"))
            self.assertEqual(lap["hardware"]["cpu_flags"], ["aes", "avx2", "fma3"])
            self.assertEqual(lap["hardware"]["video_cards"], ["intel", "nvidia"])
            self.assertIn("x11-drivers/nvidia-drivers", lap["portage"]["packages"])
            self.assertEqual(lap["portage"]["use"]["kde-plasma/plasma-meta"], ["bluetooth"])
            self.assertIn("bluetooth.service", lap["services"]["enable"])
            self.assertEqual(grimoire.lint_unified_manifest(lap, all_mixins=avail, reserved_repos=ctx.reserved_repos), [])
            grimoire.compile_host_manifest(ctx, "unilaptop", lap)

            # 3) --unified --with-overlays writes overlays directly into host.toml (zero repos.conf files)
            with (
                mock.patch("socket.gethostname", return_value="workstation"),
                mock.patch.object(mix_ops, "lookup_gentoo_overlay", side_effect=lambda n: ("git", f"https://example.invalid/{n}.git")),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                init_host.cmd_init(ctx, _mk_ns(host="unigamer", init_host="unigamer", mixins="binpkg,base,gaming", with_overlays=True))
            g_dir = garden / "hosts" / "unigamer"
            self.assertEqual(list(g_dir.rglob("*")), [g_dir / "host.toml"])
            g_data = tomllib.loads((g_dir / "host.toml").read_text(encoding="utf-8"))
            self.assertEqual(g_data["portage"]["overlays"]["steam-overlay"], "https://example.invalid/steam-overlay.git")
            self.assertEqual(grimoire.lint_unified_manifest(g_data, all_mixins=avail, reserved_repos=ctx.reserved_repos), [])
            self.assertIn("repos.conf/steam-overlay.conf", grimoire.compile_host_manifest(ctx, "unigamer", g_data).portage_files)

            # 4) --unified --from clones from BOTH classic host AND unified host (plus self-clone --force!)
            with mock.patch("socket.gethostname", return_value="workstation"), contextlib.redirect_stdout(io.StringIO()):
                init_host.cmd_init(ctx, _mk_ns(host="clsbox", init_host="clsbox", mixins="binpkg,base,containers", ssh_port=2222, unified=False))
            (garden / "profiles/hosts/clsbox/packages").write_text("-net-misc/telnet-bsd\napp-misc/fastfetch\n", encoding="utf-8")
            (garden / "profiles/hosts/clsbox/package.use").write_text("media-video/mpv vaapi\n", encoding="utf-8")
            (garden / "hosts/clsbox/services").write_text("docker.service\n-sshd.service\n", encoding="utf-8")
            (garden / "hosts/clsbox/user-services").write_text("gpg-agent.socket\n", encoding="utf-8")
            (garden / "hosts/clsbox/host.toml").write_text('[network]\nssh_port = 2222\nforward_policy = "drop"\n', encoding="utf-8")

            with mock.patch("socket.gethostname", return_value="workstation"), contextlib.redirect_stdout(io.StringIO()):
                init_host.cmd_init(ctx, _mk_ns(host="clone1", init_host="clone1", from_host="clsbox", ssh_port=2200))
            c1_dir = garden / "hosts" / "clone1"
            self.assertEqual(list(c1_dir.rglob("*")), [c1_dir / "host.toml"])
            self.assertFalse((garden / "profiles" / "hosts" / "clone1").exists())
            c1 = tomllib.loads((c1_dir / "host.toml").read_text(encoding="utf-8"))
            self.assertEqual(c1["host"]["mixins"], ["binpkg", "base", "containers"])
            self.assertEqual(c1["portage"]["packages"], ["app-misc/fastfetch"])
            self.assertEqual(c1["portage"]["exclude"], ["net-misc/telnet-bsd"])
            self.assertEqual(c1["portage"]["use"], {"media-video/mpv": ["vaapi"]})
            self.assertEqual(c1["services"]["enable"], ["docker.service"])
            self.assertEqual(c1["services"]["disable"], ["sshd.service"])
            self.assertEqual(c1["services"]["user_enable"], ["gpg-agent.socket"])
            self.assertEqual(c1["network"], {"ssh_port": 2200, "forward_policy": "drop"})
            self.assertEqual(grimoire.lint_unified_manifest(c1, all_mixins=avail, reserved_repos=ctx.reserved_repos), [])
            grimoire.compile_host_manifest(ctx, "clone1", c1)

            # Clone from the unified host itself (preserving ssh_port=2200 & forward_policy="drop") + self-clone --force
            with mock.patch("socket.gethostname", return_value="workstation"), contextlib.redirect_stdout(io.StringIO()):
                init_host.cmd_init(ctx, _mk_ns(host="clone2", init_host="clone2", from_host="clone1"))
            c2_dir = garden / "hosts" / "clone2"
            self.assertEqual(list(c2_dir.rglob("*")), [c2_dir / "host.toml"])
            c2 = tomllib.loads((c2_dir / "host.toml").read_text(encoding="utf-8"))
            self.assertEqual(c2["network"], {"ssh_port": 2200, "forward_policy": "drop"})
            self.assertEqual(c2["services"], c1["services"])
            self.assertEqual(c2["portage"], c1["portage"])
            self.assertEqual(grimoire.lint_unified_manifest(c2, all_mixins=avail, reserved_repos=ctx.reserved_repos), [])

            with mock.patch("socket.gethostname", return_value="workstation"), contextlib.redirect_stdout(io.StringIO()):
                init_host.cmd_init(ctx, _mk_ns(host="clone2", init_host="clone2", from_host="clone2", force=True))
            self.assertEqual(tomllib.loads((c2_dir / "host.toml").read_text(encoding="utf-8"))["network"], {"ssh_port": 2200, "forward_policy": "drop"})
            self.assertEqual(realm.lint_host_realm(c2), [])
            self.assertEqual(mixins.lint_repo(ctx, garden, is_upstream=False), [])


if __name__ == "__main__":
    unittest.main()
