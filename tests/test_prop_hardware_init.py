"""Property-based tests for hardware probing, `hardware.toml` rules, `locezos init` & `locezos seed`.

Covers historical bugs: B17, B18, B19, B26, B27, B29, B31, B47, B60, B61, B62, B66, B71, B74.
"""

from __future__ import annotations

import contextlib
import io
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from locezos import cli, config, hardware, init_host, mixins, system, wish
from locezos.context import Context

from helpers import DEFAULT_AMD64_VM_HW, make_temp_repo
from prop_engine import (
    booleans,
    floats,
    integers,
    property_test,
    sampled_from,
)
from prop_strategies import (
    HardwareFsSpec,
    materialize_hw_fs,
    st_cmd_alias,
    st_cpuid2cpuflags_output,
    st_hardware_fs_spec,
    st_host_name,
    st_repo_name,
    st_valid_port,
)


def _examples(default: int) -> int:
    raw = os.environ.get("LOCEZOS_PROP_EXAMPLES", "").strip()
    return max(1, int(raw)) if raw.isdigit() and int(raw) > 0 else default


def _patch_hostname(hostname: str):
    """Patch both `socket.gethostname` (HEAD) and `os.uname` (Wave 2A/2B)."""
    fake_uname = types.SimpleNamespace(
        sysname="Linux", nodename=hostname, release="6.12.0", version="#1", machine="x86_64",
    )
    return (
        mock.patch("socket.gethostname", return_value=hostname),
        mock.patch("os.uname", return_value=fake_uname),
    )


class TestPropHardwareAndInit(unittest.TestCase):
    """P4.1–P4.5: CPU flags, OOM-safe jobs, synthetic /proc+/sys probe, hardware.toml & init/seed."""

    @property_test(
        examples=_examples(40),
        cpuid_out=st_cpuid2cpuflags_output(),
        is_native=booleans(),
        hw_spec=st_hardware_fs_spec(),
    )
    def test_p4_1_cpu_flags_parser_and_procinfo_fallback(
        self,
        cpuid_out: str,
        is_native: bool,
        hw_spec: HardwareFsSpec,
    ) -> None:
        """Covers B26, B61."""
        with (
            mock.patch("shutil.which", return_value="/usr/bin/cpuid2cpuflags"),
            mock.patch.object(system, "run", return_value=mock.Mock(stdout=cpuid_out)),
        ):
            res = system.detect_cpu_flags(is_native)

        if not is_native:
            self.assertIsNone(res)
        elif res is not None:
            self.assertNotIn("*/*", res)
            self.assertTrue(res.startswith("CPU_FLAGS_"))
            self.assertIn('="', res)
            self.assertTrue(res.endswith('"'))

        # Verify fallback cpu_flags_from_procinfo mappings & mmxext inference (B61)
        if hw_spec.arch == "amd64":
            txt = f"flags\t\t: {' '.join(hw_spec.cpu_flags)}\n"
            line = hardware.cpu_flags_from_procinfo("amd64", txt)
            raw_set = set(hw_spec.cpu_flags)
            if line is not None:
                self.assertTrue(line.startswith('CPU_FLAGS_X86="'))
                tokens = line.split('"', 2)[1].split()
                self.assertEqual(tokens, sorted(set(tokens)))
                if {"mmx", "sse"} <= raw_set:
                    self.assertIn("mmxext", tokens)
                if "pni" in raw_set:
                    self.assertIn("sse3", tokens)
                if "fma" in raw_set:
                    self.assertIn("fma3", tokens)
        else:
            txt = f"Features\t: {' '.join(hw_spec.cpu_flags)}\n"
            line = hardware.cpu_flags_from_procinfo("arm64", txt)
            if line is not None:
                self.assertTrue(line.startswith('CPU_FLAGS_ARM="'))
                tokens = line.split('"', 2)[1].split()
                self.assertEqual(tokens, sorted(set(tokens)))
                if "asimd" in hw_spec.cpu_flags:
                    self.assertIn("neon", tokens)

    @property_test(
        examples=_examples(50),
        threads=integers(0, 128),
        ram_gib=floats(-1.0, 256.0),
    )
    def test_p4_2_recommend_portage_jobs_oom_bounds_and_monotonicity(
        self,
        threads: int,
        ram_gib: float,
    ) -> None:
        """Covers B60."""
        m_jobs, e_jobs = hardware.recommend_portage_jobs(threads, ram_gib)
        eff_threads = max(1, threads)
        self.assertGreaterEqual(m_jobs, 1)
        self.assertGreaterEqual(e_jobs, 1)
        self.assertLessEqual(m_jobs, eff_threads)
        self.assertLessEqual(e_jobs, 4)
        if ram_gib <= 0:
            self.assertLessEqual(m_jobs, 2)
        else:
            self.assertLessEqual(m_jobs, max(1, int(ram_gib // 2)))
            if ram_gib < 4.0:
                self.assertEqual(e_jobs, 1)

        # Monotonicity: adding threads or positive RAM never decreases recommended jobs
        m_more_t, e_more_t = hardware.recommend_portage_jobs(threads + 4, ram_gib)
        self.assertGreaterEqual(m_more_t, m_jobs)
        self.assertGreaterEqual(e_more_t, e_jobs)
        if ram_gib > 0:
            m_more_r, e_more_r = hardware.recommend_portage_jobs(threads, ram_gib + 8.0)
            self.assertGreaterEqual(m_more_r, m_jobs)
            self.assertGreaterEqual(e_more_r, e_jobs)

    @property_test(
        examples=_examples(30),
        hw_spec=st_hardware_fs_spec(),
    )
    def test_p4_3_probe_hardware_synthetic_fs_totality(self, hw_spec: HardwareFsSpec) -> None:
        """Covers B62."""
        with tempfile.TemporaryDirectory() as tmp:
            proc, sysfs = materialize_hw_fs(hw_spec, Path(tmp))
            with (
                mock.patch("os.cpu_count", return_value=8),
                mock.patch.object(hardware, "_detect_container", return_value=False),
            ):
                hw = hardware.probe_hardware(hw_spec.arch, proc_root=proc, sys_root=sysfs, use_cpuid_bin=False)

            self.assertEqual(hw.arch, hw_spec.arch)
            self.assertEqual(hw.has_battery, hw_spec.has_battery)
            self.assertEqual(hw.has_bluetooth, hw_spec.has_bluetooth)
            self.assertEqual(hw.has_wifi, hw_spec.has_wifi)
            self.assertEqual(hw.is_efi, hw_spec.is_efi)

            # Both VGA (0x0300xx) and 3D (0x0302xx) known GPUs detected without duplicates
            exp_vendors: list[str] = []
            for cls, ven in hw_spec.gpus:
                if cls.startswith(("0x0300", "0x0302")) and ven in hardware.GPU_VENDOR_MAP:
                    vkey = hardware.GPU_VENDOR_MAP[ven][0]
                    if vkey not in exp_vendors:
                        exp_vendors.append(vkey)
            self.assertEqual(list(hw.gpu_vendors), exp_vendors)
            self.assertEqual(len(hw.video_cards), len(set(hw.video_cards)))

            # x86-64-v3 iff amd64 + required flags + (abm or lzcnt)
            fset = set(hw_spec.cpu_flags)
            exp_v3 = (
                hw_spec.arch == "amd64"
                and {"avx", "avx2", "bmi1", "bmi2", "f16c", "fma", "movbe", "xsave"}.issubset(fset)
                and bool(fset & {"abm", "lzcnt"})
            )
            self.assertEqual(hw.x86_64_v3, exp_v3)

            # Empty /proc and /sys must never crash
            empty_dir = Path(tmp) / "empty"
            empty_dir.mkdir()
            with mock.patch.object(hardware, "_detect_container", return_value=False):
                empty_hw = hardware.probe_hardware("amd64", proc_root=empty_dir, sys_root=empty_dir, use_cpuid_bin=False)
            self.assertEqual(empty_hw.ram_gib, 0.0)
            self.assertEqual(empty_hw.gpu_vendors, ())

    @property_test(
        examples=_examples(35),
        ram_gib=sampled_from((0.0, 2.0, 4.5, 4.6, 16.0)),
        is_vm=booleans(),
        is_container=booleans(),
        preset_mode=booleans(),
        has_binpkg=booleans(),
    )
    def test_p4_4_hardware_rules_predicate_algebra_and_chaining(
        self,
        ram_gib: float,
        is_vm: bool,
        is_container: bool,
        preset_mode: bool,
        has_binpkg: bool,
    ) -> None:
        """Covers B66."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "profiles").mkdir(parents=True)
            (repo / "profiles" / "hardware.toml").write_text(
                '[r1-low-ram]\n'
                'when = ["ram_le:4.5", "not:container", "mixin:binpkg", "preset_mode"]\n'
                'mixins = ["zram"]\n'
                'note = "low-ram"\n\n'
                '[r2-chained]\n'
                'when = ["mixin:zram"]\n'
                'packages = ["app-misc/zram-helper"]\n'
                'note = "chained"\n',
                encoding="utf-8",
            )
            ctx = Context(repo, repo)
            hw = hardware.HardwareProfile(
                arch="amd64",
                cpu_threads=4,
                cpu_vendor="AuthenticAMD",
                cpu_flags_line=None,
                x86_64_v3=False,
                ram_gib=ram_gib,
                is_vm=is_vm,
                is_container=is_container,
                gpu_vendors=(),
                video_cards=(),
                has_battery=False,
                has_bluetooth=False,
                has_wifi=False,
                is_efi=True,
            )
            selected = ["binpkg", "base"] if has_binpkg else ["base"]
            tuning = hardware.evaluate_hardware_rules(ctx, hw, selected_mixins=selected, preset_mode=preset_mode)

            # ram_le:4.5 MUST be False when ram_gib == 0.0 (unknown RAM)
            should_fire = (0.0 < ram_gib <= 4.5) and (not is_container) and has_binpkg and preset_mode
            self.assertEqual("zram" in tuning.mixins, should_fire)
            # Chained rule r2 fires iff r1 added zram
            self.assertEqual("app-misc/zram-helper" in tuning.packages, should_fire)

    @property_test(
        examples=_examples(20),
        host=st_host_name(valid=True),
        brand=st_cmd_alias(),
        preset=sampled_from(("server", "desktop", "minimal")),
        arch=sampled_from(("amd64", "arm64")),
        binhost=sampled_from(("official", "ustc", "tuna")),
        no_binpkg=booleans(),
        ssh_port=st_valid_port(),
    )
    def test_p4_5_init_and_seed_invariants_and_strict_lint(
        self,
        host: str,
        brand: str,
        preset: str,
        arch: str,
        binhost: str,
        no_binpkg: bool,
        ssh_port: int,
    ) -> None:
        """Covers B17, B18, B19, B27, B29, B31, B47, B71, B74."""
        # 1) MOTD uniform box width across arbitrary host/brand/preset (B19)
        ctx_motd = Context(config.REPO_ROOT, config.REPO_ROOT, prog=brand, brand=("LocezOS" if brand == "locezos" else brand))
        motd = init_host.render_motd(ctx_motd, host, "x86_64" if arch == "amd64" else "aarch64", preset)
        motd_lines = motd.splitlines()
        self.assertEqual(len(motd_lines), 4)
        self.assertEqual(len({len(l) for l in motd_lines}), 1, f"Misaligned MOTD box:\n{motd}")
        self.assertEqual("Powered by LocezOS" in motd, brand != "locezos")

        # 2) cmd_init cross-host guard, portable defaults, binpkg/mirror/00-overlays & strict lint
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = make_temp_repo(base / "locezos")
            # Seed common repos.conf/gentoo.conf with USTC sync-uri to test dynamic _common_gentoo_sync_uri (B31, B71)
            (repo / "hosts" / "common" / "repos.conf").mkdir(parents=True, exist_ok=True)
            (repo / "hosts" / "common" / "repos.conf" / "gentoo.conf").write_text(
                "[gentoo]\nsync-uri = https://mirrors.ustc.edu.cn/gentoo.git\n",
                encoding="utf-8",
            )
            ctx = Context(repo, repo)
            parser = cli.build_parser()
            local_hn = f"other-{host}"
            p_sock, p_uname = _patch_hostname(local_hn)

            # Cross-host without --probe or --portable MUST exit 1 (B74)
            with p_sock, p_uname, contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                wish.cmd_seed_host(ctx, cli.parse_cli_args(parser, ["seed", "host", "--classic", "--host", host, "--preset", preset, "--arch", arch]))
            self.assertEqual(cm.exception.code, 1)

            # Portable classic `seed host --classic` succeeds cleanly without leaking local hardware
            argv = [
                "seed", "host", "--classic", "--host", host, "--portable",
                "--preset", preset, "--arch", arch,
                "--binhost", binhost, "--ssh-port", str(ssh_port),
            ]
            if no_binpkg:
                argv.append("--no-binpkg")
            with p_sock, p_uname, contextlib.redirect_stdout(io.StringIO()):
                wish.cmd_seed_host(ctx, cli.parse_cli_args(parser, argv))

            hdir = repo / "hosts" / host
            pdir = repo / "profiles" / "hosts" / host
            mc = (hdir / "make.conf").read_text(encoding="utf-8")
            md = (pdir / "make.defaults").read_text(encoding="utf-8")
            self.assertIn('MAKEOPTS="-j2 -l2"', mc)
            self.assertIn("--jobs 2", mc)
            self.assertNotIn('CPU_FLAGS_X86="', md)
            self.assertNotIn('CPU_FLAGS_ARM="', md)

            # binrepos.conf present iff not no_binpkg
            self.assertEqual((hdir / "binrepos.conf").is_dir(), not no_binpkg)
            # repos.conf/gentoo.conf override present iff mirror sync URI differs from common USTC URI (B31, B71)
            self.assertEqual((hdir / "repos.conf" / "gentoo.conf").is_file(), binhost != "ustc")
            # 00-overlays written iff preset includes a distro overlay mixin (server/desktop have mortis->locez; minimal pure) (B47)
            self.assertEqual((hdir / "package.accept_keywords" / "00-overlays").is_file(), preset != "minimal")
            # host.toml written iff ssh_port != 22
            self.assertEqual((hdir / "host.toml").is_file(), ssh_port != 22)

            # Re-running with --force --no-binpkg removes stale binrepos.conf & never duplicates profiles.desc (B17, B18)
            with p_sock, p_uname, contextlib.redirect_stdout(io.StringIO()):
                wish.cmd_seed_host(
                    ctx,
                    cli.parse_cli_args(parser, ["seed", "host", "--classic", "--host", host, "--portable", "--preset", "minimal", "--arch", arch, "--no-binpkg", "--force"]),
                )
            self.assertFalse((hdir / "binrepos.conf").exists())
            self.assertFalse((hdir / "package.accept_keywords" / "00-overlays").exists())
            desc_hits = [
                l for l in (repo / "profiles" / "profiles.desc").read_text(encoding="utf-8").splitlines()
                if f"hosts/{host}" in l
            ]
            self.assertEqual(len(desc_hits), 1)

            # Generated host passes strict lint cleanly
            self.assertEqual(mixins.lint_repo(ctx, repo, is_upstream=True), [])

            # arm64 + --v3 must fail (B17); arm64 + gaming must fail (B29)
            if arch == "arm64":
                with p_sock, p_uname, contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    wish.cmd_seed_host(ctx, cli.parse_cli_args(parser, ["seed", "host", "--classic", "--host", host, "--portable", "--arch", "arm64", "--v3", "--force"]))
                with p_sock, p_uname, contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    wish.cmd_seed_host(ctx, cli.parse_cli_args(parser, ["seed", "host", "--classic", "--host", host, "--portable", "--arch", "arm64", "--mixins", "base,gaming", "--force"]))

    @property_test(
        examples=_examples(15),
        repo_name=st_repo_name(valid=True),
        bad_repo=st_repo_name(valid=False),
    )
    def test_p4_6_seed_invariants_and_reserved_rejection(self, repo_name: str, bad_repo: str) -> None:
        """Covers B27."""
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fw = make_temp_repo(base / "locezos")
            ctx = Context(fw, fw)
            parser = cli.build_parser()
            cfg_file = base / "garden.cfg"

            with mock.patch.object(config, "GARDEN_CONFIG_PATHS", (cfg_file,)):
                # Cannot seed inside framework_root or with invalid/reserved repo name
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    init_host.cmd_seed(ctx, cli.parse_cli_args(parser, ["seed", str(fw)]))
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    init_host.cmd_seed(ctx, cli.parse_cli_args(parser, ["seed", str(base / "bad"), "--name", bad_repo]))

                dest = base / repo_name
                with contextlib.redirect_stdout(io.StringIO()):
                    init_host.cmd_seed(ctx, cli.parse_cli_args(parser, ["seed", str(dest), "--no-link"]))
                self.assertEqual((dest / "profiles" / "repo_name").read_text(encoding="utf-8").strip(), repo_name)
                self.assertEqual(mixins.lint_repo(Context(fw, dest), dest, is_upstream=False), [])


if __name__ == "__main__":
    unittest.main()
