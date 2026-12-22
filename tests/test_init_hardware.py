"""Unit tests for init, seed, hardware probing, hardware.toml, MOTD & cross-module etc templates."""

from __future__ import annotations

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from locezos import cli, config, hardware, init_host, mixins, plugins, portage, system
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
    def _run_init(self, ctx: Context, argv: list[str], *, hw: hardware.HardwareProfile = DEFAULT_AMD64_VM_HW, local_host: str = "workstation") -> str:
        parser = cli.build_parser()
        args = parser.parse_args(["init", *argv])
        buf = io.StringIO()
        with (
            mock.patch("socket.gethostname", return_value=local_host),
            mock.patch.object(hardware, "probe_hardware", return_value=hw),
            contextlib.redirect_stdout(buf),
            contextlib.redirect_stderr(buf),
        ):
            init_host.cmd_init(ctx, args)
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
            seed_args = parser.parse_args(["seed", str(garden_dir)])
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
                    init_host.cmd_seed(seed_ctx, parser.parse_args(["seed", str(base / "other"), "--name", "locezos"]))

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
                init_host.cmd_init(ctx, parser.parse_args(["init", "--host", "mylaptop", "--preset", "desktop", "--arch", "amd64"]))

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
                init_host.cmd_init(ctx, parser.parse_args(["init", "--host", "tinyvps", "--preset", "server", "--arch", "amd64"]))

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
                init_host.cmd_init(ctx, parser.parse_args(["init", "--host", "generic", "--portable", "--preset", "desktop", "--arch", "amd64"]))
            self.assertIn("# VIDEO_CARDS=", (repo / "profiles" / "hosts" / "generic" / "make.defaults").read_text(encoding="utf-8"))
            self.assertNotIn("nvidia-drivers", (repo / "profiles" / "hosts" / "generic" / "packages").read_text(encoding="utf-8"))
            self.assertEqual(mixins.lint_repo(ctx, repo, is_upstream=True), [])


if __name__ == "__main__":
    unittest.main()
